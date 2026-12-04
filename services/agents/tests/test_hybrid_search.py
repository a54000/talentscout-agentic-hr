"""TS-E2-04 (FR-CAND-2/3): hybrid search honours the requirement's hard filters, fuses vector and
keyword results with RRF and returns masked evidence. Synthetic candidates only."""

import math
import os
import time
import uuid
from datetime import date

import pytest

from app.mcp import catalogue
from app.mcp.server import MemoryBackend
from app.search import hybrid
from app.search.hybrid import Limits, MemorySearchStore, eligibility, rrf, search

TODAY = date(2026, 12, 4)
REQ = {
    "externalRef": "ats:7",
    "title": "AWS Cloud Architect",
    "constraints": {
        "budgetMaxLpa": 45,
        "noticeMaxDays": 30,
        "locations": ["Gurgaon"],
        "minExperienceYears": 10,
        "maxExperienceYears": 18,
        "mandatorySkills": ["EKS"],
    },
}


def cand(n, **kw):
    base = {"externalRef": f"ats:{n}", "expectedCtcLpa": 40, "noticeDays": 30, "location": "Gurugram",
            "preferredLocations": [], "totalExperienceYears": 12, "pii": {"name": f"Person {n}"},
            "currentTitle": "Cloud Architect", "skills": ["EKS", "Terraform"]}  # fmt: skip
    return {**base, **kw}


def unit(i, dims=8):
    v = [0.0] * dims
    v[i] = 1.0
    return v


POOL = [
    cand(1),  # EKS in words, close vector
    cand(2, expectedCtcLpa=60),  # the best match on paper, but over budget
    cand(3, noticeDays=90),  # over the notice limit
    cand(4, location="Chennai"),  # wrong city
    cand(5, noticeDays=None),  # notice not entered: may rank, flagged unknown
    cand(6, totalExperienceYears=4),  # too junior
    cand(7, isDuplicate=True),  # a duplicate of someone else
    cand(8, noticeDays=None, servingNotice=True, lastWorkingDay="--12-20"),  # serving notice, joins in time
]
SERVING = ("serving_notice",)  # TS-E3-02: the first search reads notice days only


def chunk(ref, section, text, vec):
    return {"candidateRef": ref, "section": section, "text": text, "embedding": vec}


CHUNKS = [
    chunk("ats:1", "experience", "Ran EKS clusters with Terraform", unit(0)),
    chunk("ats:2", "experience", "EKS, Terraform, AWS architect", unit(0)),
    chunk("ats:3", "skills", "EKS Kubernetes AWS", unit(0)),
    chunk("ats:4", "skills", "EKS AWS", unit(0)),
    chunk("ats:5", "summary", "Kubernetes on Amazon cloud", unit(1)),
    chunk("ats:6", "skills", "EKS", unit(0)),
    chunk("ats:7", "skills", "EKS", unit(0)),
    chunk("ats:8", "projects", "Payroll system migration", unit(2)),
]


def near_eks(texts):
    return [[0.9, 0.4] + [0.0] * 6 for _ in texts]


def run(mode="hybrid", limit=10, req=REQ, strategies=SERVING):
    return search(
        MemorySearchStore(POOL, CHUNKS), near_eks, req, "EKS Terraform", limit, mode, TODAY, strategies
    )


def test_nobody_outside_budget_notice_location_or_experience_ranks():
    out = run()
    refs = [r["candidateRef"] for r in out["results"]]
    assert set(refs) <= {"ats:1", "ats:5", "ats:8"}
    assert not {"ats:2", "ats:3", "ats:4", "ats:6", "ats:7"} & set(refs)
    assert out["counts"]["eligible"] == 3


def test_a_missing_value_is_not_a_violation_but_is_reported():
    by_ref = {r["candidateRef"]: r for r in run()["results"]}
    assert by_ref["ats:5"]["unknown"] == ["notice"]
    assert by_ref["ats:1"]["unknown"] == []
    ok, unknown = eligibility(cand(9, expectedCtcLpa=None), Limits.from_requirement(REQ), TODAY)
    assert ok and unknown == ["budget"]


def test_serving_notice_counts_by_last_working_day_only_with_that_strategy():
    limits = Limits.from_requirement(REQ, SERVING)
    assert eligibility(POOL[7], limits, TODAY)[0] is True  # 20 Dec is within 30 days of 4 Dec
    late = cand(10, noticeDays=None, servingNotice=True, lastWorkingDay="--03-01")
    assert eligibility(late, limits, TODAY)[0] is False
    assert eligibility(POOL[7], Limits.from_requirement(REQ), TODAY)[0] is False  # first search: days only
    assert run(strategies=())["counts"]["eligible"] == 2


def test_hybrid_fuses_both_searches_and_ranks_a_match_in_both_first():
    out = run()
    first = out["results"][0]
    assert first["candidateRef"] == "ats:1" and first["matchedBy"] == ["keyword", "vector"]
    assert first["evidence"] == {"section": "experience", "text": "Ran EKS clusters with Terraform"}
    assert run("keyword")["counts"].keys() == {"eligible", "keyword"}
    assert [r["candidateRef"] for r in run("keyword")["results"]] == ["ats:1"]  # only exact words
    assert "ats:5" in [r["candidateRef"] for r in run("vector")["results"]]  # different words, same meaning


def test_rrf_scores_and_order():
    lists = {"vector": {"a": (1, {}), "b": (2, {})}, "keyword": {"b": (1, {}), "c": (2, {})}}
    out = rrf(lists, k=60)
    assert [r["candidateRef"] for r in out] == ["b", "a", "c"]
    assert out[0]["score"] == pytest.approx(1 / 62 + 1 / 61, abs=1e-6)
    assert out[0]["ranks"] == {"vector": 2, "keyword": 1}


def test_large_eligible_sets_are_filtered_after_the_search(monkeypatch):
    store = MemorySearchStore(POOL, CHUNKS)
    search(store, near_eks, REQ, "EKS", 5, "hybrid", TODAY, SERVING)
    assert store.calls == [("vector", 25, 3), ("keyword", 25, 3)]  # pre-filtered by 3 refs
    monkeypatch.setattr(hybrid, "PREFILTER_MAX", 1)
    store = MemorySearchStore(POOL, CHUNKS)
    out = search(store, near_eks, REQ, "EKS", 5, "hybrid", TODAY, SERVING)
    assert store.calls == [("vector", 125, None), ("keyword", 125, None)]  # over-fetch, no pre-filter
    assert {r["candidateRef"] for r in out["results"]} <= {"ats:1", "ats:5", "ats:8"}  # still filtered


def test_no_eligible_candidate_means_no_search_at_all():
    store = MemorySearchStore([cand(2, expectedCtcLpa=99)], CHUNKS)
    out = search(store, near_eks, REQ, "EKS", 5, "hybrid", TODAY)
    assert out["results"] == [] and store.calls == []


def test_the_funnel_counts_each_stage_in_uc001_order():
    out = run()
    # pool 7 (no duplicate) -> experience drops ats:6 -> budget ats:2 -> notice ats:3 -> location ats:4
    assert out["funnel"] == {"pool": 7, "experience": 6, "skills": 6, "budget": 5, "notice": 4, "location": 3}
    assert out["found"] == 3 and out["strategies"] == ["serving_notice"]


def test_role_and_recorded_skills_are_stages_and_strategies_widen_how_they_are_read():
    req = {**REQ, "constraints": {**REQ["constraints"], "mandatorySkills": ["Kubernetes", "Terraform"]}}
    pool = [cand(1, skills=["EKS", "Terraform"]), cand(2, currentTitle="Cloud Infrastructure Lead"),
            cand(3, currentTitle="Payroll Executive"), cand(4, currentTitle="", skills=[])]  # fmt: skip
    strict = search(MemorySearchStore(pool, CHUNKS), near_eks, req, "x", 10, "keyword", TODAY)
    assert strict["funnel"]["experience"] == 2 and strict["funnel"]["skills"] == 1  # only ats:4 (unknown)
    wide = search(MemorySearchStore(pool, CHUNKS), near_eks, req, "x", 10, "keyword", TODAY,
                  ["alternative_titles", "adjacent_skills"])  # fmt: skip
    assert wide["funnel"]["experience"] == 3 and wide["funnel"]["skills"] == 3  # EKS names Kubernetes
    assert "Kubernetes" not in str(REQ)  # the brief itself never changes


def test_when_the_local_model_is_down_keyword_search_still_answers():
    def down(texts):
        raise ConnectionError("ollama")

    out = search(MemorySearchStore(POOL, CHUNKS), down, REQ, "EKS Terraform", 10, "hybrid", TODAY)
    assert out["vectorUnavailable"] is True and out["mode"] == "keyword"
    assert [r["candidateRef"] for r in out["results"]] == ["ats:1"]


def test_the_tool_returns_evidence_never_contact_details():
    b = MemoryBackend({"ats:7": REQ}, {c["externalRef"]: c for c in POOL})
    b.chunks = CHUNKS
    out = catalogue.call(b, "candidates.search_hybrid", {"requirementRef": "ats:7", "query": "EKS Terraform"})
    assert out["requirementRef"] == "ats:7" and out["results"]
    assert "Person" not in str(out) and "embedding" not in str(out)
    with pytest.raises(catalogue.ToolError):
        catalogue.call(
            b, "candidates.search_hybrid", {"requirementRef": "ats:7", "query": "x", "mode": "magic"}
        )


ATLAS = os.getenv("AGENTS_TEST_ATLAS_URI")


@pytest.mark.skipif(not ATLAS, reason="needs mongodb-atlas-local (AGENTS_TEST_ATLAS_URI)")
def test_on_atlas_local_hybrid_search_honours_the_filters():
    from pymongo import MongoClient

    from app.search import indexes as ix
    from app.search.hybrid import MongoSearchStore

    client = MongoClient(ATLAS, serverSelectionTimeoutMS=30000)
    name = f"ts_hybrid_test_{uuid.uuid4().hex[:8]}"
    db = client[name]
    try:
        ix.ensure(db, wait=True)
        db.candidates.insert_many([{k: v for k, v in c.items() if k != "pii"} for c in POOL])

        def wide(v):  # pad the 8-dim test vectors to the index's 768 dims
            return v + [0.0] * (768 - len(v))

        db.resume_chunks.insert_many(
            [{**c, "embedding": wide(c["embedding"]), "embeddingModel": "nomic-embed-text"} for c in CHUNKS]
        )
        store = MongoSearchStore(db, "nomic-embed-text")

        def embed(texts):
            return [wide(v) for v in near_eks(texts)]

        out = {}
        for _ in range(60):  # indexing is asynchronous
            out = search(store, embed, REQ, "EKS Terraform", 10, "hybrid", TODAY)
            if out["results"] and out["counts"].get("keyword") and out["counts"].get("vector", 0) >= 3:
                break
            time.sleep(1)
        refs = [r["candidateRef"] for r in out["results"]]
        assert refs[0] == "ats:1" and set(refs) <= {"ats:1", "ats:5", "ats:8"}
        assert out["results"][0]["matchedBy"] == ["keyword", "vector"]
        assert not math.isnan(out["results"][0]["score"])
    finally:
        client.drop_database(name)
        client.close()
