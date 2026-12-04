"""Retrieval evaluation: hybrid vs keyword vs vector search (TS-E2-06, FR-CAND-2; ADR-0003).

The set (`tests/data/retrieval_eval_set.json`, synthetic only) has 20 requirements across role
families. Each requirement has 7 labelled candidates, and every candidate has 2 CV chunks:
  - exact (grade 2): the requirement's words;
  - other_words (grade 2): the same skills described differently ("Amazon's managed Kubernetes");
  - partial (grade 1);
  - decoy (grade 0): the right keywords in the wrong job (a salesperson "selling EKS consulting");
  - over_budget (grade 2 on paper): a strong match the hard filter must exclude.
Every requirement is searched over the whole pool of 140 candidates, so the other 133 candidates
are not relevant for it.

Metrics per mode, averaged over the 20 queries:
  - recall@10: relevant (grade >= 1) eligible candidates found in the top 10, out of all of them;
  - nDCG@10: graded, gain 2^grade - 1;
  - filter leaks: over-budget candidates returned (must be 0);
  - decoys in the top 3.

Vectors come from the local model (`nomic-embed-text`) and are recorded once on the Mac
(`scripts/eval_retrieval.py --record`); CI replays them on atlas-local, so the numbers are
Atlas's real `$vectorSearch` and `$search`. Without a recording, only keyword search is measured.
"""

from __future__ import annotations

import hashlib
import json
import math
import time
from datetime import date
from pathlib import Path
from typing import Any

DATA = Path(__file__).resolve().parents[2] / "tests" / "data"
SET_PATH = DATA / "retrieval_eval_set.json"
VECTORS_PATH = DATA / "retrieval_eval_vectors.json"
BASELINE_PATH = DATA / "retrieval_eval_baseline.json"
DOC_PREFIX, QUERY_PREFIX = "search_document: ", "search_query: "
K = 10
TODAY = date(2026, 12, 4)
MODES = ("keyword", "vector", "hybrid")


def load() -> dict[str, Any]:
    return json.loads(SET_PATH.read_text())


def key(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def pool(dataset: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(candidate documents, chunk documents without vectors) for the whole pool."""
    cands, chunks = [], []
    for case in dataset["cases"]:
        for c in case["candidates"]:
            cands.append({"externalRef": c["ref"], "expectedCtcLpa": c.get("expectedCtcLpa", 30),
                          "noticeDays": 30, "servingNotice": False, "location": "Gurgaon",
                          "preferredLocations": [], "totalExperienceYears": 10})  # fmt: skip
            chunks.append({"candidateRef": c["ref"], "section": "skills", "text": c["skills"]})
            chunks.append({"candidateRef": c["ref"], "section": "experience", "text": c["experience"]})
    return cands, chunks


def texts_to_embed(dataset: dict[str, Any]) -> list[str]:
    """Everything the local model embeds: chunks as documents, queries as queries."""
    _, chunks = pool(dataset)
    return [DOC_PREFIX + c["text"] for c in chunks] + [
        QUERY_PREFIX + case["query"] for case in dataset["cases"]
    ]


def recall_ndcg(ranked: list[str], grades: dict[str, int], k: int = K) -> tuple[float, float]:
    relevant = {r for r, g in grades.items() if g >= 1}
    top = ranked[:k]
    recall = len(relevant & set(top)) / len(relevant) if relevant else 1.0
    dcg = sum((2 ** grades.get(r, 0) - 1) / math.log2(i + 2) for i, r in enumerate(top))
    ideal = sorted(grades.values(), reverse=True)[:k]
    idcg = sum((2**g - 1) / math.log2(i + 2) for i, g in enumerate(ideal))
    return recall, (dcg / idcg if idcg else 1.0)


def run(store: Any, embed: Any, modes: tuple[str, ...] = MODES) -> dict[str, Any]:
    """Every query in every mode through `app.search.hybrid.search` with the given store."""
    from app.search.hybrid import search

    dataset = load()
    out: dict[str, Any] = {"perQuery": [], "modes": {}}
    for mode in modes:
        rows = []
        for case in dataset["cases"]:
            eligible = {c["ref"]: c["grade"] for c in case["candidates"] if c["kind"] != "over_budget"}
            req = {"externalRef": case["id"], "title": case["title"], "constraints": case["constraints"]}
            started = time.monotonic()
            res = search(store, embed, req, case["query"], K, mode, TODAY)  # type: ignore[arg-type]
            ranked = [r["candidateRef"] for r in res["results"]]
            recall, ndcg = recall_ndcg(ranked, eligible)
            kinds = {c["ref"]: c["kind"] for c in case["candidates"]}
            rows.append({"id": case["id"], "mode": mode, "recall": round(recall, 4), "ndcg": round(ndcg, 4),
                         "filterLeaks": sum(kinds.get(r) == "over_budget" for r in ranked),
                         "decoysTop3": sum(kinds.get(r) == "decoy" for r in ranked[:3]),
                         "otherWordsFound": sum(kinds.get(r) == "other_words" for r in ranked),
                         "ms": round((time.monotonic() - started) * 1000)})  # fmt: skip
        n = len(rows)
        out["modes"][mode] = {
            "recallAt10": round(sum(r["recall"] for r in rows) / n, 4),
            "ndcgAt10": round(sum(r["ndcg"] for r in rows) / n, 4),
            "filterLeaks": sum(r["filterLeaks"] for r in rows),
            "decoysTop3": sum(r["decoysTop3"] for r in rows),
            "otherWordsFound": sum(r["otherWordsFound"] for r in rows),
            "otherWordsTotal": 2 * n,
        }
        out["perQuery"] += rows
    return out


def compare(result: dict[str, Any], baseline: dict[str, Any], tolerance: float = 0.05) -> list[str]:
    """The gate. Fails when a mode drops more than 5 points against the baseline, any over-budget
    candidate leaks through the filter, or (with vectors) hybrid is worse than keyword."""
    fails = []
    for mode, now in result["modes"].items():
        if now["filterLeaks"]:
            fails.append(f"{mode}: {now['filterLeaks']} over-budget candidates returned")
        was = (baseline.get("modes") or {}).get(mode)
        if was:
            for metric in ("recallAt10", "ndcgAt10"):
                if now[metric] < was[metric] - tolerance:
                    fails.append(
                        f"{mode} {metric} {now[metric]:.2f} < baseline {was[metric]:.2f} - {tolerance}"
                    )
    modes = result["modes"]
    if (
        "hybrid" in modes
        and "keyword" in modes
        and modes["hybrid"]["ndcgAt10"] < modes["keyword"]["ndcgAt10"]
    ):
        fails.append("hybrid nDCG@10 is below keyword: the hybrid design is not justified")
    return fails


def table(result: dict[str, Any]) -> str:
    lines = [
        "| Mode | Recall@10 | nDCG@10 | Found in other words | Decoys in top 3 | Filter leaks |",
        "|---|---|---|---|---|---|",
    ]
    for mode, m in result["modes"].items():
        lines.append(
            f"| {mode} | {m['recallAt10']:.2f} | {m['ndcgAt10']:.2f} | "
            f"{m['otherWordsFound']} of {m['otherWordsTotal']} | {m['decoysTop3']} | {m['filterLeaks']} |"
        )
    return "\n".join(lines)


def load_vectors() -> dict[str, list[float]] | None:
    if not VECTORS_PATH.exists():
        return None
    return json.loads(VECTORS_PATH.read_text())["vectors"]


def recorded_embedder(vectors: dict[str, list[float]]) -> Any:
    def embed(texts: list[str]) -> list[list[float]]:
        return [vectors[key(t)] for t in texts]

    return embed


def seed_atlas(db: Any, vectors: dict[str, list[float]] | None, model: str = "nomic-embed-text") -> int:
    """Load the pool into an empty database (a ts_eval_* one) and wait until both search indexes
    see every chunk. Without vectors, chunks get a placeholder vector (keyword mode only)."""
    from app.search import indexes as ix

    cands, chunks = pool(load())
    placeholder = [1.0] + [0.0] * (ix.EMBEDDING_DIMS - 1)
    docs = [
        {
            **c,
            "embeddingModel": model,
            "embedding": vectors[key(DOC_PREFIX + c["text"])] if vectors else placeholder,
        }
        for c in chunks
    ]
    db.candidates.insert_many(cands)
    db.resume_chunks.insert_many(docs)
    ix.ensure(db, wait=True)
    for _ in range(180):  # atlas-local indexes asynchronously
        count = {"index": "text_index", "exists": {"path": "text"}, "count": {"type": "total"}}
        meta = list(db.resume_chunks.aggregate([{"$searchMeta": count}]))
        probe = {
            "index": "vector_index",
            "path": "embedding",
            "queryVector": placeholder,
            "numCandidates": 400,
            "limit": 400,
        }
        vec = list(db.resume_chunks.aggregate([{"$vectorSearch": probe}, {"$count": "n"}]))
        if meta and meta[0]["count"]["total"] >= len(docs) and vec and vec[0]["n"] >= len(docs):
            return len(docs)
        time.sleep(1)
    raise TimeoutError("search indexes did not catch up")
