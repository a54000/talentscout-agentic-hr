"""TS-E2-06: the retrieval evaluation set, its metrics and its gate. On atlas-local (CI), every
query runs through the real $search (and $vectorSearch once vectors are recorded on the Mac)."""

import json
import os
import uuid

import pytest

from app.search import golden

ATLAS = os.getenv("AGENTS_TEST_ATLAS_URI")


def test_the_set_has_20_requirements_with_every_kind_of_candidate():
    cases = golden.load()["cases"]
    assert len(cases) == 20
    for case in cases:
        kinds = [c["kind"] for c in case["candidates"]]
        assert kinds.count("exact") == 2 and kinds.count("other_words") == 2
        assert {"partial", "decoy", "over_budget"} <= set(kinds)
    refs = [c["ref"] for case in cases for c in case["candidates"]]
    assert len(refs) == len(set(refs)) == 140
    assert "@" not in json.dumps(cases)  # synthetic text, no contact details


def test_recall_and_ndcg():
    grades = {"a": 2, "b": 2, "c": 1, "d": 0}
    assert golden.recall_ndcg(["a", "b", "c"], grades) == (1.0, 1.0)
    recall, ndcg = golden.recall_ndcg(["d", "c", "x"], grades)
    assert recall == pytest.approx(1 / 3) and 0 < ndcg < 0.3
    assert golden.recall_ndcg([], grades) == (0.0, 0.0)


def test_the_gate():
    ok = {"keyword": {"recallAt10": 0.7, "ndcgAt10": 0.76, "filterLeaks": 0}}
    assert golden.compare({"modes": ok}, {"modes": ok}) == []
    worse = {"keyword": {**ok["keyword"], "ndcgAt10": 0.70}}
    assert "keyword ndcgAt10" in golden.compare({"modes": worse}, {"modes": ok})[0]
    leak = {"keyword": {**ok["keyword"], "filterLeaks": 1}}
    assert "over-budget" in golden.compare({"modes": leak}, {})[0]
    hybrid_worse = {**ok, "hybrid": {"recallAt10": 0.7, "ndcgAt10": 0.5, "filterLeaks": 0}}
    assert any("not justified" in f for f in golden.compare({"modes": hybrid_worse}, {}))


def test_recorded_vectors_cover_every_text_when_present():
    vectors = golden.load_vectors()
    if vectors is None:
        pytest.skip("no recorded vectors yet (scripts/eval_retrieval.py --record on the Mac)")
    missing = [t for t in golden.texts_to_embed(golden.load()) if golden.key(t) not in vectors]
    assert missing == []


@pytest.mark.skipif(not ATLAS, reason="needs mongodb-atlas-local (AGENTS_TEST_ATLAS_URI)")
def test_on_atlas_local_retrieval_is_at_or_above_the_baseline():
    from pymongo import MongoClient

    from app.search.hybrid import MongoSearchStore

    vectors = golden.load_vectors()
    client = MongoClient(ATLAS, serverSelectionTimeoutMS=30000)
    name = f"ts_eval_{uuid.uuid4().hex[:8]}"
    try:
        golden.seed_atlas(client[name], vectors)
        modes = golden.MODES if vectors else ("keyword",)
        result = golden.run(MongoSearchStore(client[name], "nomic-embed-text"),
                            golden.recorded_embedder(vectors or {}), modes)  # fmt: skip
    finally:
        client.drop_database(name)
        client.close()
    print(golden.table(result))
    fails = golden.compare(result, json.loads(golden.BASELINE_PATH.read_text()))
    assert fails == [], fails
