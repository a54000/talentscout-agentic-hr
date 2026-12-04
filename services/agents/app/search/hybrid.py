"""Hybrid candidate search over the ATS pool (TS-E2-04, FR-CAND-2/3; ADR-0003).

  1. **Hard filters first.** The requirement's mandatory constraints (experience, budget, notice,
     location; budget and location with the rules the audit uses, `app.audit.checks.constraint_fit`)
     decide who may rank at all. TS-E3-02 adds the role (current title) to the experience stage and
     the recorded mandatory skills as a stage, and reads notice strictly (days entered) unless the
     `serving_notice` strategy is on (`app.search.relevance`). The funnel follows UC-001's order:
     pool -> experience -> skills -> budget -> notice -> location. A candidate whose entered value
     is outside a limit never appears. A missing value is not outside: the candidate can rank, and
     the result says which fields are `unknown`. Duplicates are left out.
  2. **Two searches over the masked CV chunks** (`resume_chunks`), each limited to the eligible
     candidates: vector (`$vectorSearch`, query embedded on the local model with the
     `search_query:` prefix) and keyword (`$search`, Lucene English analyser, for exact words
     such as "EKS").
  3. **Reciprocal rank fusion.** Each list is collapsed to one rank per candidate (their best
     chunk); score = sum over lists of 1 / (60 + rank). RRF needs no score calibration between
     the two engines, which is why it is used (Cormack et al., 2009).
  4. **Evidence.** Each result carries its best chunk (masked text, at most 300 characters) and
     which searches found it. Never contact details: chunks are masked when stored (TS-E2-02).

Large eligible sets: up to `PREFILTER_MAX` refs go into the search as a pre-filter; beyond that
the searches over-fetch and the filter is applied afterwards (an `$in` of tens of thousands of
refs would cost more than it saves).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, Literal, Protocol

from app.audit.checks import constraint_fit, requirement_constraints
from app.search import relevance

RRF_K = 60
PREFILTER_MAX = 2000
EVIDENCE_CHARS = 300
QUERY_PREFIX = "search_query: "
Mode = Literal["hybrid", "vector", "keyword"]
FILTER_FIELDS = ("externalRef", "expectedCtcLpa", "noticeDays", "servingNotice", "lastWorkingDay", "location",
                 "preferredLocations", "totalExperienceYears", "currentTitle", "skills")  # fmt: skip


class SearchStore(Protocol):
    def pool(self) -> list[dict[str, Any]]: ...
    def vector_hits(
        self, vector: list[float], refs: list[str] | None, limit: int
    ) -> list[dict[str, Any]]: ...
    def text_hits(self, query: str, refs: list[str] | None, limit: int) -> list[dict[str, Any]]: ...


@dataclass(frozen=True)
class Limits:
    budget_max_lpa: float | None
    notice_max_days: int | None
    locations: tuple[str, ...]
    work_mode: str | None
    min_years: float | None
    max_years: float | None
    title: str = ""
    skills: tuple[str, ...] = ()
    strategies: frozenset[str] = frozenset()
    alternatives: tuple[str, ...] = ()

    @classmethod
    def from_requirement(cls, req: dict[str, Any], strategies: Any = ()) -> Limits:
        from app.audit.musthave import mandatory_skills

        cons, rec = requirement_constraints(req), req.get("constraints") or {}
        chosen = frozenset(strategies or ())
        alts = tuple(relevance.alternative_titles(req)) if "alternative_titles" in chosen else ()
        return cls(cons["budgetMaxLpa"], cons["noticeMaxDays"], tuple(cons["locations"]), cons["workMode"],
                   rec.get("minExperienceYears"), rec.get("maxExperienceYears"), str(req.get("title") or ""),
                   tuple(mandatory_skills(req)), chosen, alts)  # fmt: skip

    def as_constraints(self) -> dict[str, Any]:
        return {"budgetMaxLpa": self.budget_max_lpa, "noticeMaxDays": self.notice_max_days,
                "locations": list(self.locations), "workMode": self.work_mode}  # fmt: skip


STAGES = ("experience", "skills", "budget", "notice", "location")  # the funnel order (UC-001, TS-E3-02)


def fit(cand: dict[str, Any], limits: Limits, today: date) -> dict[str, str]:
    """{stage: within | outside | unknown}: the audit's rules (constraint_fit) for budget and location,
    plus experience (years and role), recorded skills and a strict notice (TS-E3-02)."""
    out = constraint_fit(cand, limits.as_constraints(), today)
    years = cand.get("totalExperienceYears")
    if limits.min_years is None and limits.max_years is None:
        exp = "unknown"
    elif years is None:
        exp = "unknown"
    else:
        low = limits.min_years is None or years >= limits.min_years
        high = limits.max_years is None or years <= limits.max_years
        exp = "within" if low and high else "outside"
    if limits.title and exp != "outside":
        role = relevance.role_fit(cand.get("currentTitle"), limits.title, list(limits.alternatives))
        exp = "outside" if role == "outside" else ("unknown" if role == "unknown" else exp)
    notice = out["notice"]["result"]
    if (
        cand.get("noticeDays") is None
        and cand.get("servingNotice")
        and notice == "within"
        and ("serving_notice" not in limits.strategies)
    ):
        notice = "outside"  # joins in time, but only the serving-notice strategy reads a last working day
    skills = relevance.skills_fit(
        cand.get("skills"), list(limits.skills), "adjacent_skills" in limits.strategies
    )
    return {"experience": exp, "skills": skills, "budget": out["ctc"]["result"], "notice": notice,
            "location": out["location"]["result"]}  # fmt: skip


def eligibility(cand: dict[str, Any], limits: Limits, today: date, stages: dict[str, str] | None = None
                ) -> tuple[bool, list[str]]:  # fmt: skip
    """(may rank, stages we could not check because the candidate's value is missing)."""
    stages = stages or fit(cand, limits, today)
    if "outside" in stages.values():
        return False, []
    # "unknown" because the requirement set no limit is not worth reporting; a missing entry is.
    has_limit = {"budget": limits.budget_max_lpa is not None, "notice": limits.notice_max_days is not None,
                 "location": bool(limits.locations) and limits.work_mode != "remote",
                 "experience": limits.min_years is not None or limits.max_years is not None,
                 "skills": bool(limits.skills)}  # fmt: skip
    return True, sorted(k for k, v in stages.items() if v == "unknown" and has_limit[k])


def _ranks(hits: list[dict[str, Any]], allowed: set[str]) -> dict[str, tuple[int, dict[str, Any]]]:
    """Chunk hits (best first) -> {candidateRef: (rank from 1, best chunk)} for allowed refs."""
    out: dict[str, tuple[int, dict[str, Any]]] = {}
    for hit in hits:
        ref = hit.get("candidateRef")
        if ref in allowed and ref not in out:
            out[ref] = (len(out) + 1, hit)
    return out


def rrf(lists: dict[str, dict[str, tuple[int, dict[str, Any]]]], k: int = RRF_K) -> list[dict[str, Any]]:
    """Fuse per-candidate ranks from each search; ties broken by ref for a stable order."""
    refs = {ref for ranks in lists.values() for ref in ranks}
    fused = []
    for ref in refs:
        found = {name: ranks[ref] for name, ranks in lists.items() if ref in ranks}
        score = sum(1 / (k + rank) for rank, _ in found.values())
        best = min(found.values(), key=lambda rh: rh[0])[1]
        fused.append({"candidateRef": ref, "score": round(score, 6), "matchedBy": sorted(found),
                      "ranks": {name: rank for name, (rank, _) in found.items()},
                      "evidence": {"section": best.get("section"),
                                   "text": str(best.get("text") or "")[:EVIDENCE_CHARS]}})  # fmt: skip
    return sorted(fused, key=lambda r: (-r["score"], r["candidateRef"]))


def search(store: SearchStore, embed: Any, req: dict[str, Any], query: str, limit: int = 20,
           mode: Mode = "hybrid", today: date | None = None,
           strategies: Any = ()) -> dict[str, Any]:  # fmt: skip
    """Search the pool for a requirement. `embed(texts) -> vectors` must be the local model."""
    limits = Limits.from_requirement(req, strategies)
    today = today or datetime.now(UTC).date()
    unknown: dict[str, list[str]] = {}
    funnel = {"pool": 0, **dict.fromkeys(STAGES, 0)}  # cumulative: each stage keeps the previous ones
    for cand in store.pool():
        funnel["pool"] += 1
        stages = fit(cand, limits, today)
        for stage in STAGES:
            if stages[stage] == "outside":
                break
            funnel[stage] += 1
        ok, missing = eligibility(cand, limits, today, stages)
        if ok:
            unknown[cand["externalRef"]] = missing
    allowed = set(unknown)
    refs = sorted(allowed) if len(allowed) <= PREFILTER_MAX else None
    # chunks to fetch: a few per candidate; more without a pre-filter, as most are then filtered out
    fetch = limit * 5 if refs is not None else limit * 25
    lists: dict[str, dict[str, tuple[int, dict[str, Any]]]] = {}
    vector_down = False
    if allowed and mode in ("hybrid", "vector"):
        try:
            vector = embed([QUERY_PREFIX + query])[0]
        except Exception:  # the local model is down: keyword search still answers, and says so
            vector_down = True
            mode = "keyword" if mode == "hybrid" else mode
        else:
            lists["vector"] = _ranks(store.vector_hits(vector, refs, fetch), allowed)
    if allowed and mode in ("hybrid", "keyword"):
        lists["keyword"] = _ranks(store.text_hits(query, refs, fetch), allowed)
    fused = rrf(lists)
    results = fused[:limit]
    for r in results:
        r["unknown"] = unknown[r["candidateRef"]]
    return {
        "mode": mode,
        "results": results,
        "counts": {"eligible": len(allowed), **{name: len(ranks) for name, ranks in lists.items()}},
        # TS-E2-05, TS-E3-02: pool -> experience -> skills -> budget -> notice -> location (= eligible)
        "funnel": funnel,
        "found": len(fused),
        "strategies": sorted(limits.strategies),
        **({"vectorUnavailable": True} if vector_down else {}),
    }


class MongoSearchStore:
    """`candidates` for the filters; `resume_chunks` with `vector_index` and `text_index` (TS-E2-03)."""

    def __init__(self, db: Any, embedding_model: str) -> None:
        self.db, self.model = db, embedding_model

    def pool(self) -> list[dict[str, Any]]:
        """Every candidate except duplicates, filter fields only (the funnel needs them all)."""
        fields = dict.fromkeys(FILTER_FIELDS, 1) | {"_id": 0}
        return list(self.db["candidates"].find({"isDuplicate": {"$ne": True}}, fields))

    def vector_hits(self, vector: list[float], refs: list[str] | None, limit: int) -> list[dict[str, Any]]:
        flt: dict[str, Any] = {"embeddingModel": {"$eq": self.model}}
        if refs is not None:
            flt = {"$and": [flt, {"candidateRef": {"$in": refs}}]}
        stage = {
            "index": "vector_index",
            "path": "embedding",
            "queryVector": vector,
            "numCandidates": min(max(limit * 10, 100), 10000),
            "limit": limit,
            "filter": flt,
        }
        project = {"$project": {"_id": 0, "candidateRef": 1, "section": 1, "text": 1}}
        return list(self.db["resume_chunks"].aggregate([{"$vectorSearch": stage}, project]))

    def text_hits(self, query: str, refs: list[str] | None, limit: int) -> list[dict[str, Any]]:
        compound: dict[str, Any] = {"must": [{"text": {"query": query, "path": "text"}}]}
        if refs is not None:
            compound["filter"] = [{"in": {"path": "candidateRef", "value": refs}}]
        pipeline = [{"$search": {"index": "text_index", "compound": compound}}, {"$limit": limit},
                    {"$project": {"_id": 0, "candidateRef": 1, "section": 1, "text": 1}}]  # fmt: skip
        return list(self.db["resume_chunks"].aggregate(pipeline))


class MemorySearchStore:
    """For tests: the same contract over lists."""

    def __init__(self, candidates: list[dict[str, Any]], chunks: list[dict[str, Any]]) -> None:
        self.candidates, self.chunks = candidates, chunks
        self.calls: list[tuple[str, int, int | None]] = []

    def pool(self) -> list[dict[str, Any]]:
        return [{k: c.get(k) for k in FILTER_FIELDS} for c in self.candidates if not c.get("isDuplicate")]

    def _within(self, refs: list[str] | None) -> list[dict[str, Any]]:
        return [c for c in self.chunks if refs is None or c["candidateRef"] in refs]

    def vector_hits(self, vector: list[float], refs: list[str] | None, limit: int) -> list[dict[str, Any]]:
        from app.memory.feedback import cosine

        self.calls.append(("vector", limit, None if refs is None else len(refs)))
        ranked = sorted(self._within(refs), key=lambda c: -cosine(vector, c["embedding"]))
        return [{k: c[k] for k in ("candidateRef", "section", "text")} for c in ranked[:limit]]

    def text_hits(self, query: str, refs: list[str] | None, limit: int) -> list[dict[str, Any]]:
        import re

        self.calls.append(("keyword", limit, None if refs is None else len(refs)))
        words = set(re.findall(r"[a-z0-9+#.]+", query.lower()))

        def hits(c: dict[str, Any]) -> int:
            return len(words & set(re.findall(r"[a-z0-9+#.]+", c["text"].lower())))

        ranked = sorted((c for c in self._within(refs) if hits(c)), key=lambda c: -hits(c))
        return [{k: c[k] for k in ("candidateRef", "section", "text")} for c in ranked[:limit]]
