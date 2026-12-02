"""Checks that depend on an open client question (TS-E1-10, FR-REQ-3).

While a clarification question is unanswered, the brief is unclear on that point, so the audit
must not judge a recruiter's submission against it: a check on that point that would count
against the submission (outside, not met, unknown) becomes `unknown` with the question as the
reason and does not count in the score. A clear pass (within budget, skill shown in the CV)
stands. Answering or dismissing the question re-audits.

Which point a question affects is decided by plain rules on its text (no model call, nothing to
evaluate or drift): budget/CTC, notice, location, or a mandatory skill it names. A question that
matches none (e.g. "Which certifications are preferred?") affects no check.
"""

from __future__ import annotations

import re
from typing import Any

from app.audit.musthave import names_skill

RULES = {
    "ctc": re.compile(r"\b(budget|ctc|salary|salaries|compensation|lpa|package|pay|band)\b", re.I),
    "notice": re.compile(r"\b(notice|joining|join|start date|immediate(ly)?|lwd)\b", re.I),
    "location": re.compile(
        r"\b(locations?|relocat\w*|remote|hybrid|on-?site|office|cit(y|ies)|work ?mode|wfh|work from home)\b",
        re.I,
    ),
}


def open_questions(req: dict[str, Any]) -> list[dict[str, str]]:
    return [q for q in (req.get("openQuestionList") or []) if q.get("id") and q.get("text")]


def affected(req: dict[str, Any], skills: list[str]) -> dict[str, dict[str, str]]:
    """{point: question} for every check an open question makes unclear. Points: ctc, notice,
    location, and `skill:<name>` for each mandatory skill a question names."""
    out: dict[str, dict[str, str]] = {}
    for q in open_questions(req):
        for point, rule in RULES.items():
            if rule.search(q["text"]):
                out.setdefault(point, q)
        for skill in skills:
            if names_skill(q["text"], skill):
                out.setdefault(f"skill:{skill}", q)
    return out


def reason(q: dict[str, str]) -> str:
    return f"open client question: {q['text']}"
