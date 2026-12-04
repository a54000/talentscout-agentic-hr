"""Bottleneck diagnosis, replan strategies and escalation options (TS-E3-02; FR-AGT-3/4/4a/4b, UC-001).

The search reports a cumulative funnel in UC-001's order (pool -> experience -> skills -> budget ->
notice -> location). The **primary bottleneck** is the stage that takes the count below the target:
the first stage whose count is under the target while the stage before it was not. In UC-001,
500 -> 80 -> 25 -> 12 -> 2 with a target of 5 names notice period (12 -> 2). Plain counts, no model:
the same funnel always gives the same answer, and the trace can show why.

A replan adds one strategy at a time, the most promising for the bottleneck first. A strategy only
changes how the search reads a value (`app.search.relevance`); the frozen constraints never change
(FR-AGT-4a), and the graph checks that after every node. When no strategy is left, or after
MAX_REPLANS, the run escalates with the funnel, the strategies tried, the candidates found and the
decisions only a recruiter can take, such as relaxing a limit (BR-2: the agent only proposes).
"""

from __future__ import annotations

from typing import Any

from app.search.relevance import LABELS, STRATEGIES

ORDER = ("pool", "experience", "skills", "budget", "notice", "location")
NAMES = {
    "pool": "candidate pool",
    "experience": "relevant experience",
    "skills": "mandatory skills",
    "budget": "budget",
    "notice": "notice period",
    "location": "location",
}
# Most promising first. Every stage can try all three: a wider pool upstream helps any later stage.
PRIORITY = {
    "notice": ("serving_notice", "alternative_titles", "adjacent_skills"),
    "skills": ("adjacent_skills", "alternative_titles", "serving_notice"),
    "experience": ("alternative_titles", "adjacent_skills", "serving_notice"),
}


def diagnose(funnel: dict[str, int], target: int) -> dict[str, Any] | None:
    """{stage, name, before, after, lost, stages} or None when the funnel meets the target."""
    stages = [(s, int(funnel[s])) for s in ORDER if s in funnel]
    if not stages or stages[-1][1] >= target:
        return None
    before = stages[0][1]
    stage = stages[0][0]
    if before >= target:
        for (_, prev), (name, count) in zip(stages, stages[1:], strict=False):
            if prev >= target > count:
                stage, before = name, prev
                break
    after = dict(stages)[stage]
    return {"stage": stage, "name": NAMES[stage], "before": before, "after": after,
            "lost": before - after if stage != "pool" else 0,
            "stages": [{"stage": s, "count": c} for s, c in stages]}  # fmt: skip


def next_strategy(stage: str, tried: list[str]) -> str | None:
    for s in PRIORITY.get(stage, ("alternative_titles", "adjacent_skills", "serving_notice")):
        if s in STRATEGIES and s not in tried:
            return s
    return None


def reason(d: dict[str, Any], strategy: str) -> str:
    if d["stage"] == "pool":
        why = f"only {d['after']} candidates in the pool"
    else:
        why = f"{d['name']} takes the count from {d['before']} to {d['after']}"
    return f"Primary bottleneck: {why}. Next: also search {LABELS[strategy]} (no constraint changed)."


def options(stage: str, constraints: dict[str, Any]) -> list[str]:
    """Decisions for the recruiter (FR-AGT-4b). The agent proposes; only a person relaxes a limit."""
    c = constraints or {}
    out: list[str] = []
    if stage == "notice" and c.get("notice_max_days") is not None:
        out.append(f"Relax notice to {int(c['notice_max_days']) + 15} days?")
    elif stage == "budget" and c.get("budget_max_lpa") is not None:
        out.append(f"Raise the budget to {round(float(c['budget_max_lpa']) * 1.1)} LPA?")
    elif stage == "experience":
        low, high = c.get("min_experience_years"), c.get("max_experience_years")
        if low is not None or high is not None:
            lo = f"{max(0, int(low) - 2)}" if low is not None else "any"
            hi = f"{int(high) + 2}" if high is not None else "more"
            out.append(f"Widen experience to {lo}–{hi} years?")
    elif stage == "skills" and c.get("mandatory_skills"):
        out.append("Move one mandatory skill to nice-to-have?")
    elif stage == "location" and c.get("locations"):
        out.append("Add nearby locations or allow remote work?")
    out.append("Go ahead with the candidates found so far?")
    out.append("Close the search and tell the client?")
    return out
