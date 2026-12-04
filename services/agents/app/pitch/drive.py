"""Hiring-drive pool summary (TS-E9-03, FR-PIT-5).

A delivery lead planning a drive describes it (`DriveBrief`: skills, and optionally locations, an
experience band, a notice and a budget limit) and gets **counts only**: how many candidates in the
ATS pool are available, by skill, experience band, location and notice band. No candidate is listed.

- **Pool.** Every candidate except duplicates (the same pool as search, TS-E2-04).
- **Within the drive.** The brief's limits use the search's own rules (`hybrid.fit`): a candidate
  outside any limit is left out; one whose value is missing stays in and is counted as `unchecked`.
- **Available.** Within the drive and recording at least one of the drive's skills.
- **Counts.** Over the available candidates: per skill (those recording it), with all the skills,
  per experience band, per location (the 15 largest, the rest as `other`), per notice band (the bands
  of the pitch pack, TS-E9-02). Each grouping adds up to `available`, except skills, which overlap.
"""

from __future__ import annotations

from collections import Counter
from datetime import date
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.pitch.pack import notice_band
from app.search import relevance
from app.search.hybrid import Limits, fit

EXPERIENCE_BANDS = ((2, "0-2 years"), (5, "2-5 years"), (8, "5-8 years"), (12, "8-12 years"),
                    (18, "12-18 years"))  # fmt: skip
BAND_ORDER = [b for _, b in EXPERIENCE_BANDS] + ["18+ years", "not stated"]
TOP_LOCATIONS = 15
LIMIT_STAGES = ("experience", "budget", "notice", "location")


class DriveBrief(BaseModel):
    """FR-PIT-5. No candidate data: a brief is about the drive."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(default="", max_length=120, description="The drive, e.g. 'Q1 cloud hiring drive'")
    skills: list[str] = Field(min_length=1, max_length=20)
    locations: list[str] = Field(default_factory=list, max_length=10)
    minExperienceYears: float | None = Field(default=None, ge=0, le=50)
    maxExperienceYears: float | None = Field(default=None, ge=0, le=50)
    noticeMaxDays: int | None = Field(default=None, ge=0, le=180)
    budgetMaxLpa: float | None = Field(default=None, gt=0, le=500)

    def limits(self) -> Limits:
        return Limits(self.budgetMaxLpa, self.noticeMaxDays, tuple(self.locations), None,
                      self.minExperienceYears, self.maxExperienceYears)  # fmt: skip


def experience_band(years: Any) -> str:
    if not isinstance(years, int | float):
        return "not stated"
    for limit, band in EXPERIENCE_BANDS:
        if years < limit:
            return band
    return "18+ years"


def summarise(pool: list[dict[str, Any]], brief: DriveBrief, today: date | None = None) -> dict[str, Any]:
    today = today or date.today()
    limits = brief.limits()
    wanted = {relevance.norm(s): s for s in brief.skills}
    within, unchecked, available = 0, Counter[str](), []
    for c in pool:
        stages = fit(c, limits, today)
        if any(stages[s] == "outside" for s in LIMIT_STAGES):
            continue
        within += 1
        have = {relevance.norm(str(s)) for s in c.get("skills") or []} & set(wanted)
        if not have:
            continue
        available.append((c, have))
        for s in LIMIT_STAGES:
            if stages[s] == "unknown" and _has_limit(brief, s):
                unchecked[s] += 1
    by_location = Counter(str(c.get("location") or "not stated") for c, _ in available)
    top = dict(by_location.most_common(TOP_LOCATIONS))
    if rest := sum(by_location.values()) - sum(top.values()):
        top["other"] = rest
    return {
        "title": brief.title,
        "funnel": {"pool": len(pool), "withinLimits": within, "available": len(available)},
        "available": len(available),
        "bySkill": {s: sum(1 for _, h in available if k in h) for k, s in wanted.items()},
        "withAllSkills": sum(1 for _, h in available if h == set(wanted)),
        "byExperience": _ordered(
            Counter(experience_band(c.get("totalExperienceYears")) for c, _ in available),
            [b for _, b in EXPERIENCE_BANDS] + ["18+ years", "not stated"],
        ),  # fmt: skip
        "byLocation": top,
        "byNotice": dict(Counter(notice_band(c) for c, _ in available).most_common()),
        "unchecked": dict(unchecked),
    }


def _has_limit(brief: DriveBrief, stage: str) -> bool:
    return {"experience": brief.minExperienceYears is not None or brief.maxExperienceYears is not None,
            "budget": brief.budgetMaxLpa is not None, "notice": brief.noticeMaxDays is not None,
            "location": bool(brief.locations)}[stage]  # fmt: skip


def _ordered(counts: Counter[str], order: list[str]) -> dict[str, int]:
    return {k: counts[k] for k in order if counts[k]}
