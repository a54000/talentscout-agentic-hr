"""UC-001 funnel over candidates as TalentScout sees them (connector mapping), TS-E2-01.

Stages of the first search (UC-001 section 2):
  available -> relevant experience (primary title, 12-18 years) -> all 7 mandatory skills
  -> budget (expected CTC <= 45 LPA) -> notice (<= 30 days)

Replan strategies (UC-001 step 6) add candidates the first search misses, without relaxing any
mandatory constraint:
  serving_notice      notice "serving, last working day within 30 days" counts as <= 30 days
  alternative_titles  titles like "Cloud Infrastructure Lead" count as relevant
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

UC001 = {
    "title": "AWS Cloud Architect",
    "client": "Investment Bank (fictional)",
    "min_years": 12,
    "max_years": 18,
    "location": "Gurgaon",
    "budget_lpa": 45,
    "notice_days": 30,
    "mandatory": [
        "AWS",
        "Terraform",
        "Kubernetes",
        "Networking",
        "Security",
        "Cloud Migration",
        "Disaster Recovery",
    ],
}
PRIMARY_TITLES = ("cloud architect", "aws architect", "aws cloud architect", "cloud solutions architect")
ALTERNATIVE_TITLES = ("cloud infrastructure lead", "principal devops engineer", "solutions architect - aws")


def _title_ok(title: str, strategies: set[str]) -> bool:
    t = title.lower().replace("–", "-")
    if any(p == t or t.endswith(p) for p in PRIMARY_TITLES):
        return True
    return "alternative_titles" in strategies and any(a == t for a in ALTERNATIVE_TITLES)


def _lwd(md: str | None, as_of: date) -> date | None:
    """'--12-15' (connector format, no year) -> the next such date on or after as_of."""
    if not md or not md.startswith("--"):
        return None
    month, day = int(md[2:4]), int(md[5:7])
    for year in (as_of.year, as_of.year + 1):
        try:
            d = date(year, month, day)
        except ValueError:
            return None
        if d >= as_of:
            return d
    return None


def _notice_ok(c: dict[str, Any], strategies: set[str], as_of: date) -> bool:
    if c.get("noticeDays") is not None and c["noticeDays"] <= UC001["notice_days"]:
        return True
    if "serving_notice" in strategies and c.get("servingNotice"):
        lwd = _lwd(c.get("lastWorkingDay"), as_of)
        return lwd is not None and lwd <= as_of + timedelta(days=UC001["notice_days"])
    return False


def funnel(
    candidates: list[dict[str, Any]], as_of: date, strategies: set[str] | None = None
) -> dict[str, Any]:
    """Counts per stage and the qualifying candidates. `candidates` are connector documents."""
    s = strategies or set()
    must = [m.lower() for m in UC001["mandatory"]]
    stages = [("available", list(candidates))]
    stages.append(("relevant_experience", [
        c for c in stages[-1][1]
        if _title_ok(c.get("currentTitle", ""), s)
        and c.get("totalExperienceYears") is not None
        and UC001["min_years"] <= c["totalExperienceYears"] <= UC001["max_years"]
    ]))  # fmt: skip
    stages.append(("mandatory_skills", [
        c for c in stages[-1][1] if set(must) <= {k.lower() for k in c.get("skills", [])}
    ]))  # fmt: skip
    stages.append(("budget", [
        c for c in stages[-1][1]
        if c.get("expectedCtcLpa") is not None and c["expectedCtcLpa"] <= UC001["budget_lpa"]
    ]))  # fmt: skip
    stages.append(("notice", [c for c in stages[-1][1] if _notice_ok(c, s, as_of)]))
    return {
        "counts": {name: len(rows) for name, rows in stages},
        "qualifying": [c["externalRef"] for c in stages[-1][1]],
    }
