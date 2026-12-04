"""Pitch brief and trust-ranked pool search (TS-E9-01; FR-PIT-1, FR-PIT-2, UC-004).

A business development lead describes a pitch (`PitchBrief`): who it is for, the role, its skills,
an experience band, locations, how many profiles, and an optional budget and notice limit. The search
runs on HR Guru's own ATS pool with the same hybrid search, hard filters and funnel as sourcing
(TS-E2-04, TS-E3-02). The brief's limits are hard: nobody outside them is shown.

**Trust ranking.** A pitch promises candidates HR Guru can deliver, so among candidates of equal fit,
the more trustworthy rank first:

- **Fit band.** First the number of limits the candidate could not be checked against, because their
  value is missing (fewer is better). Then the search relevance band: the top band holds candidates
  within 80% of the best score, the next within 50%.
- **Trust.** Within a fit band, a `confirmed` verification reply in the last `RECENT_DAYS` counts 2,
  and a `clean` latest submission audit counts 1. Trust never lifts a weaker fit over a stronger one.
- **Relevance.** The search score breaks the remaining ties.

**No padding.** When fewer than `count` candidates qualify, the search adds one strategy at a time
(serving notice, alternative titles, other names for skills; never a limit), as a sourcing replan
does. When no strategy is left, it escalates with the funnel, the bottleneck and the decisions only
a person can take (`bottleneck.options`). It returns the candidates it found, never anyone outside the
brief.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.agents.supervisor import bottleneck
from app.search.relevance import STRATEGIES

RECENT_DAYS = 180
TOP_BAND, MID_BAND = 0.8, 0.5


class PitchBrief(BaseModel):
    """FR-PIT-1. No candidate data: a brief is about a client's need."""

    model_config = ConfigDict(extra="forbid")

    client: str = Field(
        min_length=1, max_length=120, description="Client or industry, e.g. 'a fintech client'"
    )
    title: str = Field(min_length=2, max_length=120, description="The role, e.g. 'AWS Cloud Architect'")
    roleFamilies: list[str] = Field(default_factory=list, max_length=5)
    skills: list[str] = Field(min_length=1, max_length=10, description="Must-have skills")
    minExperienceYears: float | None = Field(default=None, ge=0, le=50)
    maxExperienceYears: float | None = Field(default=None, ge=0, le=50)
    locations: list[str] = Field(default_factory=list, max_length=10)
    count: int = Field(ge=1, le=50, description="Profiles wanted in the pack")
    budgetMaxLpa: float | None = Field(default=None, gt=0, le=500, description="Optional budget band, upper")
    noticeMaxDays: int | None = Field(default=None, ge=0, le=180)

    def pitch_id(self) -> str:
        body = json.dumps(self.model_dump(), sort_keys=True)
        return "pitch_" + hashlib.sha256(body.encode()).hexdigest()[:16]

    def requirement(self) -> dict[str, Any]:
        """The brief in the shape the search reads a requirement in."""
        return {
            "externalRef": self.pitch_id(),
            "title": self.title,
            "constraints": {
                "budgetMaxLpa": self.budgetMaxLpa,
                "noticeMaxDays": self.noticeMaxDays,
                "locations": list(self.locations),
                "minExperienceYears": self.minExperienceYears,
                "maxExperienceYears": self.maxExperienceYears,
                "mandatorySkills": list(self.skills),
            },
        }

    def query(self, strategies: list[str]) -> str:
        from app.agents.supervisor.workers import search_query

        return search_query(self.requirement(), strategies)


def trust(signal: dict[str, Any] | None, now: datetime) -> dict[str, Any]:
    """{verified, cleanAudit, score} from a candidate's latest verification outcome and audit."""
    s = signal or {}
    at = s.get("verifiedAt")
    if isinstance(at, datetime) and at.tzinfo is None:
        at = at.replace(tzinfo=UTC)
    verified = s.get("verification") == "confirmed" and isinstance(at, datetime)
    verified = verified and now - at <= timedelta(days=RECENT_DAYS)
    clean = s.get("auditStatus") == "clean"
    return {"verified": bool(verified), "cleanAudit": clean, "score": 2 * bool(verified) + int(clean)}


def rank(
    results: list[dict[str, Any]], signals: dict[str, dict[str, Any]], now: datetime
) -> list[dict[str, Any]]:
    best = max((float(r.get("score") or 0) for r in results), default=0.0) or 1.0
    out = []
    for r in results:
        rel = float(r.get("score") or 0) / best
        band = 0 if rel >= TOP_BAND else 1 if rel >= MID_BAND else 2
        t = trust(signals.get(r["candidateRef"]), now)
        out.append({**r, "fitBand": [len(r.get("unknown") or []), band], "trust": t})
    out.sort(key=lambda r: (r["fitBand"], -r["trust"]["score"], -float(r.get("score") or 0)))
    return out


def search_pitch(backend: Any, brief: PitchBrief, now: datetime | None = None, limit: int = 50,
                 mode: str = "hybrid") -> dict[str, Any]:  # fmt: skip
    """Search, replan with strategies while too few qualify, then rank by fit and trust."""
    now = now or datetime.now(UTC)
    req = brief.requirement()
    strategies: list[str] = []
    steps = []
    while True:
        res = backend.search_pool(req, brief.query(strategies), max(limit, brief.count), mode, strategies)
        results = res.get("results") or []
        qualified = [r for r in results if not r.get("unknown")]
        steps.append({"strategies": list(strategies), "found": len(results), "qualified": len(qualified),
                      "funnel": res.get("funnel") or {}})  # fmt: skip
        if len(qualified) >= brief.count:
            break
        d = bottleneck.diagnose(res.get("funnel") or {}, brief.count)
        nxt = bottleneck.next_strategy(d["stage"] if d else "pool", strategies)
        if nxt is None or len(strategies) >= len(STRATEGIES):
            break
        strategies.append(nxt)
    refs = [r["candidateRef"] for r in results]
    ranked = rank(results, backend.trust_signals(refs) if refs else {}, now)
    shown = [r for r in ranked if not r.get("unknown")][: brief.count]
    out: dict[str, Any] = {
        "pitchId": brief.pitch_id(),
        "status": "ready" if len(shown) >= brief.count else "escalated",
        "count": brief.count,
        "qualified": len(shown),
        "candidates": [
            {k: r.get(k) for k in ("candidateRef", "score", "fitBand", "trust", "matchedBy")} for r in shown
        ],  # fmt: skip
        "unchecked": [
            {"candidateRef": r["candidateRef"], "unknown": r["unknown"]} for r in ranked if r.get("unknown")
        ][:20],  # fmt: skip
        "funnel": steps[-1]["funnel"],
        "strategies": strategies,
        "steps": steps,
    }
    if out["status"] == "escalated":  # FR-AGT-4b: escalate with options; never pad the pack
        d = bottleneck.diagnose(out["funnel"], brief.count)
        stage = d["stage"] if d else "pool"
        cons = {
            "notice_max_days": brief.noticeMaxDays,
            "budget_max_lpa": brief.budgetMaxLpa,
            "min_experience_years": brief.minExperienceYears,
            "max_experience_years": brief.maxExperienceYears,
            "mandatory_skills": brief.skills,
            "locations": brief.locations,
        }
        out["escalation"] = {
            "reason": f"only {len(shown)} of {brief.count} qualify within the brief; primary bottleneck: "
            f"{bottleneck.NAMES[stage]}",
            "bottleneck": stage,
            "options": bottleneck.options(stage, cons),
        }
    return out
