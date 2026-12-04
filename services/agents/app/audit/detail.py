"""Detail-accuracy check: what the recruiter entered vs what the CV says (TS-E7-01, FR-AUD-2).

1. Facts are read from the CV text itself by the LOCAL model (task `audit.extract`, pii=True: the
   router refuses any cloud route). Not from `cvParse.fields`: the parser was given the
   recruiter's entries as hints, so its output leans towards what is being checked.
2. Every fact must come with a quote that is found in the CV and contains the value; otherwise
   the fact is dropped and the field is `not_in_cv`. The CV is data, never instructions.
3. Rules compare each entered field with the CV fact:
     consistent | mismatch (with the CV quote) | not_in_cv | not_entered
   A field the CV does not mention is `not_in_cv`, never `mismatch`.
4. Skills: each entered key skill found in the CV text is consistent, otherwise not_in_cv.

Audit events record the model call (route, model, tokens, latency, prompt version) and counts,
never CV text, quotes or replies.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from app.llm.router import LLMRequest

TASK = "audit.extract"
PROMPT_VERSION = "audit-extract@1.0.0"
PROMPT = (Path(__file__).parent / "prompts" / "extract.v1.md").read_text()
MAX_CV_CHARS = 12_000
FIELDS = ("total_experience_years", "current_company", "current_role", "location",
          "notice_period_days", "current_ctc_lpa")  # fmt: skip
NUMERIC = {"total_experience_years", "notice_period_days", "current_ctc_lpa"}
CREDIT = {"consistent": 1.0, "not_in_cv": 0.5, "mismatch": 0.0}
_CITY = {"gurugram": "gurgaon", "bangalore": "bengaluru", "bombay": "mumbai", "newdelhi": "delhi"}


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


def _letters(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def cv_text(sections: list[dict[str, Any]]) -> str:
    return "\n\n".join(f"{s.get('name', '').upper()}\n{s.get('text', '')}" for s in sections)[:MAX_CV_CHARS]


def build_prompt(text: str) -> str:
    from app.guardrails.injection import neutralise

    safe = neutralise(text, "cv")
    return PROMPT.format(cv_text=safe)


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    m = re.search(r"\d+(?:\.\d+)?", str(value or ""))
    return float(m.group()) if m else None


def _number_in_quote(number: float, quote: str, name: str) -> bool:
    if re.search(rf"(?<![\d.]){re.escape(f'{number:g}')}(?!\d)", quote):
        return True
    if name == "notice_period_days":  # "Immediate" = 0 days, "2 months" = 60 days
        q = quote.lower()
        if number == 0 and "immediate" in q:
            return True
        months = re.search(r"(\d+)\s*months?", q)
        return bool(months) and int(months.group(1)) * 30 == number
    return False


def grounded_facts(reply: dict[str, Any], text: str) -> dict[str, dict[str, Any]]:
    """Keep only facts whose quote is in the CV and contains the value (no invented facts). An
    instruction in the CV is never a fact (TS-E5-01)."""
    from app.guardrails.injection import evidence_text

    flat, facts = _flat(evidence_text(text)), {}
    for name in FIELDS:
        item = reply.get(name)
        if not isinstance(item, dict):
            continue
        value, quote = item.get("value"), str(item.get("quote") or "").strip()
        if value in (None, "") or not quote or _flat(quote) not in flat:
            continue
        if name in NUMERIC:
            number = _number(value)
            if number is None or not _number_in_quote(number, quote, name):
                continue
            value = number
        elif _letters(str(value)) not in _letters(quote):
            continue
        facts[name] = {"value": value, "quote": quote[:200]}
    return facts


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(w) > 2} - {
        "pvt",
        "ltd",
        "the",
        "and",
    }


def _compare_text(entered: str, fact: dict[str, Any] | None, city: bool = False) -> dict[str, Any]:
    if not (entered or "").strip():
        return {"result": "not_entered"}
    if not fact:
        return {"result": "not_in_cv", "entered": entered}
    if city:
        a, b = _letters(entered), _letters(fact["value"])
        same = _CITY.get(a, a) == _CITY.get(b, b)
    else:
        a, b = _words(entered), _words(fact["value"])
        same = bool(a and b) and len(a & b) / min(len(a), len(b)) >= 0.5
    return {"result": "consistent" if same else "mismatch", "entered": entered, "cv": fact["value"],
            "quote": fact["quote"]}  # fmt: skip


def _compare_number(entered: float | None, fact: dict[str, Any] | None, tolerance) -> dict[str, Any]:
    if entered is None:
        return {"result": "not_entered"}
    if not fact:
        return {"result": "not_in_cv", "entered": entered}
    same = abs(entered - fact["value"]) <= tolerance(fact["value"])
    return {"result": "consistent" if same else "mismatch", "entered": entered, "cv": fact["value"],
            "quote": fact["quote"]}  # fmt: skip


def compare(sub: dict[str, Any], facts: dict[str, dict[str, Any]], text: str) -> dict[str, Any]:
    """Field-by-field results, the check's credit and flags (deterministic)."""
    fields = {
        "experience": _compare_number(sub.get("totalExperienceYears"), facts.get("total_experience_years"),
                                      lambda cv: max(1.5, 0.15 * cv)),
        "current_company": _compare_text(sub.get("currentCompany", ""), facts.get("current_company")),
        "current_role": _compare_text(sub.get("currentTitle", ""), facts.get("current_role")),
        "location": _compare_text(sub.get("location", ""), facts.get("location"), city=True),
        "notice": _compare_number(sub.get("noticeDays"), facts.get("notice_period_days"), lambda cv: 15),
        "current_ctc": _compare_number(sub.get("currentCtcLpa"), facts.get("current_ctc_lpa"),
                                       lambda cv: max(1.0, 0.1 * cv)),
    }  # fmt: skip
    flat = _letters(text)
    skills = sub.get("skills") or []
    missing = [s for s in skills if _letters(s) and _letters(s) not in flat]
    if skills:
        fields["key_skills"] = {"result": "not_in_cv" if missing else "consistent",
                                "entered": len(skills), "notInCv": missing}  # fmt: skip
    rated = [f["result"] for f in fields.values() if f["result"] in CREDIT]
    credit = sum(CREDIT[r] for r in rated) / len(rated) if rated else 1.0
    mismatched = [k for k, f in fields.items() if f["result"] == "mismatch"]
    return {
        "credit": credit,
        "fields": fields,
        "flags": [f"{k}: mismatch" for k in mismatched],
        "why": "; ".join([f"{k}: mismatch" for k in mismatched]
                         + [f"{k}: not in CV" for k, f in fields.items() if f["result"] == "not_in_cv"]),
    }  # fmt: skip


def detail_accuracy(
    sub: dict[str, Any], sections: list[dict[str, Any]], router: Any, audit: Any = None
) -> dict:
    """Run the local model on the masked CV, ground its facts, compare with the entries."""
    from app.guardrails.injection import check

    text = cv_text(sections)
    check(text, "cv", audit, check="detail_accuracy")
    messages = [{"role": "user", "content": build_prompt(text)}]
    result = router.complete(
        LLMRequest(task=TASK, pii=True, messages=messages, json_output=True, max_tokens=600)
    )
    if audit:
        audit.event("model_call", task=TASK, pii=True, route=result.route, model=result.model,
                    tokensIn=result.tokens_in, tokensOut=result.tokens_out, latencyS=result.latency_s,
                    skippedRoutes=result.attempts, promptVersion=PROMPT_VERSION)  # fmt: skip
    try:
        reply = json.loads(result.text)
    except ValueError:
        reply = {}
    facts = grounded_facts(reply if isinstance(reply, dict) else {}, text)
    out = compare(sub, facts, text)
    if audit:  # counts only
        audit.event("observation", kind="detail_accuracy", facts=len(facts),
                    mismatches=len(out["flags"]), promptVersion=PROMPT_VERSION)  # fmt: skip
    return {**out, "promptVersion": PROMPT_VERSION}
