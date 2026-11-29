"""Chunk, mask and embed parsed CVs into `resume_chunks` (TS-E2-02, FR-CAND-1).

Input: `cvParse.sections` from TS-E2-07 (already masked). For each candidate:
  sections -> chunks of at most MAX_CHARS, split on line boundaries -> masked again (defence in
  depth: a chunk that still holds an email address or phone number is never stored) -> embedded
  with nomic-embed-text on Ollama on this machine (Router.embed refuses any cloud route) ->
  `resume_chunks`, which the vector_index and text_index (TS-E2-03) search.

- The header section (name and contact details) is not chunked: it holds no evidence.
- Re-embedding happens only when a chunk's text or the model changes: unchanged chunks keep their
  vectors, so a parser upgrade that changes one section re-embeds only that section.
- A candidate whose CV can no longer be parsed loses their chunks (nothing stale stays searchable).
"""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime
from typing import Any, Protocol

from app.ingest.cv import _EMAIL, _PHONE, _URL, mask
from app.search.indexes import EMBEDDING_DIMS

CHUNK_VERSION = "chunks@1.0"
MAX_CHARS = 1200  # about 300 tokens: one or two roles, well inside nomic-embed-text's window
EMBED_SECTIONS = ("summary", "experience", "skills", "projects", "education", "certifications")
EMBED_TASK = "cv.embed"
DOC_PREFIX = "search_document: "  # nomic-embed-text task prefix; queries use "search_query: "
BATCH = 32


class Embedder(Protocol):
    def embed(self, task: str, texts: list[str], model: str) -> Any: ...


def _pieces(text: str, limit: int = MAX_CHARS) -> list[str]:
    """Split on lines; a single line longer than the limit is split on words."""
    out: list[str] = []
    cur = ""
    for line in text.splitlines():
        line = line.strip()
        while len(line) > limit:
            cut = line.rfind(" ", 0, limit)
            cut = cut if cut > 0 else limit
            if cur:
                out.append(cur)
                cur = ""
            out.append(line[:cut].strip())
            line = line[cut:].strip()
        if not line:
            continue
        if cur and len(cur) + 1 + len(line) > limit:
            out.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        out.append(cur)
    return out


def leaks(text: str) -> bool:
    """True if contact details survived masking (then the chunk is dropped, not stored)."""
    return bool(_EMAIL.search(text) or _PHONE.search(text) or _URL.search(text))


def build_chunks(doc: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
    """Chunks for one candidate (without embeddings), and how many were dropped as unsafe."""
    ref = doc["externalRef"]
    name = ((doc.get("pii") or {}).get("name") or "").strip()
    chunks, dropped = [], 0
    for section in (doc.get("cvParse") or {}).get("sections") or []:
        if section.get("name") not in EMBED_SECTIONS:
            continue
        for n, piece in enumerate(_pieces(section.get("text") or "")):
            text = mask(piece, (name,) if name else ())
            if leaks(text):
                dropped += 1
                continue
            if len(re.sub(r"\W", "", text)) < 3:
                continue
            chunks.append({
                "chunkKey": f"{ref}:{section['name']}:{n}",
                "candidateRef": ref,
                "section": section["name"],
                "text": text,
                "textSha256": hashlib.sha256(text.encode()).hexdigest(),
            })  # fmt: skip
    return chunks, dropped


def chunk_state(doc: dict[str, Any], model: str) -> dict[str, Any]:
    cv = doc.get("cvParse") or {}
    return {"version": CHUNK_VERSION, "model": model, "fileSha256": cv.get("fileSha256"),
            "ingestVersion": cv.get("ingestVersion")}  # fmt: skip


def needs_embed(doc: dict[str, Any], model: str) -> bool:
    parsed = (doc.get("cvParse") or {}).get("status") == "parsed"
    state = doc.get("chunkState")
    if not parsed:
        return bool(state)  # had chunks, CV no longer parsed: remove them
    return not state or any(state.get(k) != v for k, v in chunk_state(doc, model).items())


def embed_candidate(doc: dict[str, Any], store: Any, embedder: Embedder, model: str) -> dict[str, int]:
    ref = doc["externalRef"]
    if (doc.get("cvParse") or {}).get("status") != "parsed":
        removed = store.replace_chunks(ref, [])
        store.save_chunk_state(doc["atsId"], None)
        return {"embedded": 0, "kept": 0, "removed": removed, "dropped": 0}
    chunks, dropped = build_chunks(doc)
    have = store.chunk_hashes(ref)  # chunkKey -> (textSha256, embeddingModel)
    todo = [c for c in chunks if have.get(c["chunkKey"]) != (c["textSha256"], model)]
    now = datetime.now(UTC)
    for i in range(0, len(todo), BATCH):
        batch = todo[i : i + BATCH]
        result = embedder.embed(EMBED_TASK, [DOC_PREFIX + c["text"] for c in batch], model)
        bad = {len(v) for v in result.vectors} - {EMBEDDING_DIMS}
        if bad:  # e.g. a different model configured: its vectors would not fit vector_index
            raise ValueError(
                f"{model} returned {sorted(bad)}-dim vectors; vector_index expects {EMBEDDING_DIMS}"
            )
        for c, vec in zip(batch, result.vectors, strict=True):
            c.update(embedding=vec, embeddingModel=model, chunkVersion=CHUNK_VERSION, embeddedAt=now)
    removed = store.replace_chunks(ref, todo, keep={c["chunkKey"] for c in chunks})
    store.save_chunk_state(doc["atsId"], {**chunk_state(doc, model), "chunks": len(chunks), "at": now})
    return {"embedded": len(todo), "kept": len(chunks) - len(todo), "removed": removed, "dropped": dropped}


def embed_cvs(store: Any, embedder: Embedder, model: str, limit: int) -> dict[str, Any]:
    """Embed up to `limit` candidates whose chunks are missing or out of date. Counts only."""
    pending = [d for d in store.candidates_for_embedding() if needs_embed(d, model)]
    totals = {"pending": len(pending), "candidates": 0, "embedded": 0, "kept": 0, "removed": 0, "dropped": 0}
    for light in pending[:limit]:
        doc = store.candidate_for_embedding(light["atsId"])  # with the sections, one at a time
        if doc is None:  # deleted by the connector meanwhile
            continue
        for k, v in embed_candidate(doc, store, embedder, model).items():
            totals[k] += v
        totals["candidates"] += 1
    totals["remaining"] = max(0, len(pending) - limit)
    return totals
