"""TS-E2-02: parsed CVs become masked, section-based chunks with 768-dim local embeddings."""

import hashlib
import json
import os
import time
import uuid

import httpx
import pytest

from app.connector.store import MemoryStore
from app.connector.sync import parse_cvs
from app.ingest import chunks as ch
from app.llm.router import AllRoutesFailed, Router, default_routes
from app.synthetic.generate import docx_bytes
from tests.test_cv_ingest import CV_LINES, candidate

MODEL = "nomic-embed-text"


class FakeOllama:
    """Ollama /api/embed on 127.0.0.1: a deterministic 768-dim vector per text; records the inputs."""

    def __init__(self, down=False):
        self.down, self.inputs = down, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "127.0.0.1" and request.url.path == "/api/embed"
        if self.down:
            raise httpx.ConnectError("refused", request=request)
        texts = json.loads(request.content)["input"]
        self.inputs.extend(texts)
        return httpx.Response(200, json={"embeddings": [vec(t) for t in texts], "prompt_eval_count": 1})


def vec(text: str) -> list[float]:
    digest = hashlib.sha256(text.encode()).digest()
    return [((digest[i % 32] + i) % 17 - 8) / 8 for i in range(768)]


def router(ollama: FakeOllama) -> Router:
    client = httpx.Client(transport=httpx.MockTransport(ollama))
    return Router(default_routes("http://127.0.0.1:11434", "llama3.1:8b"), client=client, env={})


@pytest.fixture
def store(tmp_path):
    """Two candidates with parsed CVs (TS-E2-07), one with an unreadable CV."""
    (tmp_path / "a.docx").write_bytes(docx_bytes("\n".join(CV_LINES)))
    (tmp_path / "b.docx").write_bytes(docx_bytes("\n".join(CV_LINES).replace("Terraform", "Pulumi")))
    (tmp_path / "c.doc").write_bytes(b"\xd0\xcf\x11\xe0 old word file")
    s = MemoryStore()
    for i, name in enumerate(["a.docx", "b.docx", "c.doc"], 1):
        s.upsert("candidates", candidate(i, name))
    parse_cvs(s, str(tmp_path), limit=10)
    return s


def test_a_parsed_cv_becomes_section_chunks_with_768_dim_local_embeddings(store):
    ollama = FakeOllama()
    out = ch.embed_cvs(store, router(ollama), MODEL, limit=10)
    assert (out["pending"], out["candidates"], out["remaining"]) == (2, 2, 0)
    mine = list(store.chunks["ats:1"].values())
    assert {c["section"] for c in mine} == {"summary", "experience", "skills", "education"}  # no header
    assert all(len(c["embedding"]) == 768 and c["embeddingModel"] == MODEL for c in mine)
    assert all(t.startswith("search_document: ") for t in ollama.inputs)  # nomic task prefix
    assert "ats:3" not in store.chunks  # unreadable CV: nothing to search
    assert store.docs["candidates"][1]["chunkState"]["chunks"] == len(mine)


def test_no_email_phone_link_or_name_is_stored_or_sent_for_embedding(store):
    doc = store.docs["candidates"][1]
    # Simulate a masking slip upstream: raw contact details inside a section.
    doc["cvParse"]["sections"].append(
        {
            "name": "projects",
            "text": "Ask Aarav Testwala: aarav.t@example.com, +91 98765 43210, www.example.com/x",
        }
    )
    ollama = FakeOllama()
    ch.embed_cvs(store, router(ollama), MODEL, limit=10)
    stored = json.dumps(store.chunks["ats:1"], default=str) + json.dumps(ollama.inputs)
    for secret in ("aarav.t@example.com", "98765 43210", "example.com", "Aarav", "Testwala"):
        assert secret not in stored, secret
    assert any("[email]" in c["text"] for c in store.chunks["ats:1"].values())


def test_long_sections_are_split_on_lines_within_the_limit():
    lines = [f"Led project {i}: migrated {i * 3} services to EKS with Terraform and Helm." for i in range(80)]
    pieces = ch._pieces("\n".join(lines) + "\n" + "word " * 600)
    assert len(pieces) > 3 and all(len(p) <= ch.MAX_CHARS for p in pieces)
    assert "Led project 0:" in pieces[0] and "Led project 79:" in "".join(pieces)


def test_only_new_or_changed_chunks_are_embedded_again(store):
    ollama = FakeOllama()
    ch.embed_cvs(store, router(ollama), MODEL, limit=10)
    first = len(ollama.inputs)
    assert ch.embed_cvs(store, router(ollama), MODEL, limit=10)["pending"] == 0
    assert len(ollama.inputs) == first  # nothing changed: no model calls

    # The CV is replaced and only the skills section differs: one chunk re-embedded, the rest kept.
    doc = store.docs["candidates"][1]
    skills = next(s for s in doc["cvParse"]["sections"] if s["name"] == "skills")
    skills["text"] += ", Ansible"
    doc["cvParse"]["fileSha256"] = "new-file"
    out = ch.embed_cvs(store, router(ollama), MODEL, limit=10)
    assert (out["candidates"], out["embedded"], out["removed"]) == (1, 1, 0) and out["kept"] >= 3
    assert any("Ansible" in c["text"] for c in store.chunks["ats:1"].values())

    # A new embedding model re-embeds everything (vectors from two models never mix).
    out = ch.embed_cvs(store, router(ollama), "nomic-embed-text:v2", limit=10)
    assert out["candidates"] == 2 and out["kept"] == 0
    assert {c["embeddingModel"] for c in store.chunks["ats:1"].values()} == {"nomic-embed-text:v2"}


def test_chunks_are_removed_when_the_cv_can_no_longer_be_parsed(store):
    ch.embed_cvs(store, router(FakeOllama()), MODEL, limit=10)
    assert store.chunks["ats:2"]
    store.docs["candidates"][2]["cvParse"] = {"status": "needs_review", "reason": "no_text"}
    out = ch.embed_cvs(store, router(FakeOllama()), MODEL, limit=10)
    assert out["removed"] > 0 and not store.chunks["ats:2"]
    assert "chunkState" not in store.docs["candidates"][2]
    assert ch.embed_cvs(store, router(FakeOllama()), MODEL, limit=10)["pending"] == 0


def test_ollama_down_stores_nothing_and_never_falls_back_to_the_cloud(store):
    with pytest.raises(AllRoutesFailed):
        ch.embed_cvs(store, router(FakeOllama(down=True)), MODEL, limit=10)
    assert not any(store.chunks.values())
    assert "chunkState" not in store.docs["candidates"][1]  # tried again next cycle


def test_the_limit_spreads_the_work_over_cycles(store):
    out = ch.embed_cvs(store, router(FakeOllama()), MODEL, limit=1)
    assert (out["candidates"], out["remaining"]) == (1, 1)
    assert ch.embed_cvs(store, router(FakeOllama()), MODEL, limit=1)["remaining"] == 0


ATLAS = os.getenv("AGENTS_TEST_ATLAS_URI")


@pytest.mark.skipif(not ATLAS, reason="needs mongodb-atlas-local (AGENTS_TEST_ATLAS_URI)")
def test_on_atlas_local_embedded_chunks_are_found_by_vector_and_text_search(store):
    from app.connector.store import MongoStore
    from app.search.indexes import ensure

    name = f"ts_embed_test_{uuid.uuid4().hex[:8]}"
    mongo = MongoStore(ATLAS, name)
    try:
        ensure(mongo.db, wait=True)
        for doc in store.docs["candidates"].values():
            mongo.upsert("candidates", {k: v for k, v in doc.items() if k != "cvParse"})
            mongo.save_cv_parse(doc["atsId"], doc["cvParse"])
        out = ch.embed_cvs(mongo, router(FakeOllama()), MODEL, limit=10)
        assert out["candidates"] == 2
        assert ch.embed_cvs(mongo, router(FakeOllama()), MODEL, limit=10)["pending"] == 0
        target = next(c for c in mongo.db.resume_chunks.find({"candidateRef": "ats:2", "section": "skills"}))
        stage = {"index": "vector_index", "path": "embedding", "queryVector": target["embedding"]}
        query = {"$vectorSearch": {**stage, "numCandidates": 20, "limit": 1}}
        text = [{"$search": {"index": "text_index", "text": {"query": "pulumi", "path": "text"}}}]
        for _ in range(60):  # indexing is asynchronous
            hits = list(mongo.db.resume_chunks.aggregate([query]))
            words = list(mongo.db.resume_chunks.aggregate(text))
            if hits and hits[0]["chunkKey"] == target["chunkKey"] and words:
                break  # every chunk indexed (the nearest one is the query's own chunk)
            time.sleep(1)
        assert hits[0]["chunkKey"] == target["chunkKey"]
        assert {w["candidateRef"] for w in words} == {"ats:2"}
        # The connector deletes a candidate: their chunks go too (FR-ATS-3).
        mongo.delete("candidates", [2])
        assert mongo.db.resume_chunks.count_documents({"candidateRef": "ats:2"}) == 0
    finally:
        mongo._client.drop_database(name)
        mongo.close()


def test_a_model_with_the_wrong_vector_size_is_refused(store, monkeypatch):
    monkeypatch.setattr(ch, "EMBEDDING_DIMS", 1024)
    with pytest.raises(ValueError, match="768"):
        ch.embed_cvs(store, router(FakeOllama()), "mxbai-embed-large", limit=10)
    assert not any(store.chunks.values())
