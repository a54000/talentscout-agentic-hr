"""Quality agent: verify every piece of evidence before an audit reaches a lead (TS-E3-04, FR-AGT-7).

The checks that produce evidence already ground it (TS-E7-01, TS-E3-03). This is an independent last
pass over the finished results, against the stored CV, so a bug in one check or a manipulated model
reply can never put a fabricated quote in front of a lead:
  - must-have `met`: the quote must be in the CV and name the skill (or a known alias); an inferred
    `met` (TS-E7-08, "met (inferred)") only needs its quote in the CV;
  - detail accuracy `mismatch`: the quote must be in the CV and contain the CV value it claims.
Unsupported evidence is removed from the facts (the verdict becomes `unknown` / `not_in_cv`) and the
audit gets a `quality: unsupported evidence` flag for the lead. A clean result is left untouched.
Rules only: no model, so this pass cannot itself invent anything.
"""

from __future__ import annotations

import copy
import re
from typing import Any

from app.audit.detail import cv_text
from app.audit.musthave import CREDIT as MUST_CREDIT
from app.audit.musthave import names_skill

DETAIL_CREDIT = {"consistent": 1.0, "not_in_cv": 0.5, "mismatch": 0.0}


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


def _value_in(value: Any, quote: str) -> bool:
    if isinstance(value, int | float):
        return f"{value:g}" in quote
    return re.sub(r"[^a-z0-9]", "", str(value).lower()) in re.sub(r"[^a-z0-9]", "", quote.lower())


def verify(extra: dict[str, dict[str, Any]], sections: list[dict[str, Any]]) -> tuple[dict, list[str]]:
    """Returns (checked copy of the extra checks, problems found). Never mutates its input."""
    out, problems = copy.deepcopy(extra), []
    cv = _flat(cv_text(sections))

    must = out.get("must_have")
    if must:
        for v in must.get("skills", []):
            if v["verdict"] != "met":
                continue
            quote = v.get("quote") or ""
            # An inferred verdict (TS-E7-08) describes the skill in other words: its quote must be in
            # the CV, but need not name the skill.
            named = v.get("inferred") or names_skill(quote, v["skill"])
            if not quote or _flat(quote) not in cv or not named:
                problems.append(f"must_have {v['skill']}: quote not supported by the CV")
                v.update(verdict="unknown", quote="", why="removed by the quality check: quote not supported")
                v.pop("inferred", None)
        if "notes" in must:
            still = {v["skill"] for v in must.get("skills", []) if v.get("inferred")}
            must["notes"] = [n for n in must["notes"] if n.removeprefix("must_have: inferred: ") in still]
        skills = must.get("skills", [])
        if skills:
            must["credit"] = sum(MUST_CREDIT[v["verdict"]] for v in skills) / len(skills)

    detail = out.get("detail_accuracy")
    if detail:
        for name, f in detail.get("fields", {}).items():
            if f.get("result") != "mismatch":
                continue
            quote = f.get("quote") or ""
            if not quote or _flat(quote) not in cv or not _value_in(f.get("cv"), quote):
                problems.append(f"detail {name}: quote not supported by the CV")
                f.update(result="not_in_cv", why="removed by the quality check: quote not supported")
                f.pop("cv", None)
                f.pop("quote", None)
                detail["flags"] = [x for x in detail.get("flags", []) if x != f"{name}: mismatch"]
        rated = [f["result"] for f in detail.get("fields", {}).values() if f.get("result") in DETAIL_CREDIT]
        if rated:
            detail["credit"] = sum(DETAIL_CREDIT[r] for r in rated) / len(rated)

    if problems:
        out["quality"] = {
            "credit": 1.0,
            "flags": ["quality: unsupported evidence"],
            "problems": problems,
            "why": f"{len(problems)} unsupported piece(s) of evidence removed",
        }
    return out, problems
