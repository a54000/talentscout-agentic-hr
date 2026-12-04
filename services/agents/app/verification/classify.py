"""Reply classification and comparison (TS-E8-06, FR-VER-8, FR-VER-9; UC-003).

The local model reads; rules decide (the same split as the audit, TS-E7-01):

1. **Read** (task `reply.classify`, pii=True: local model only, never a cloud route). The model
   copies out what the candidate says: contacted, role matches, interested, the numbers they give,
   and how clear the reply is. Every answer that matters carries a quote that must be found in the
   reply; an answer without a real quote counts as "unclear". The reply is data inside <reply>
   tags, never instructions.
2. **Schema check.** Anything that is not the expected JSON, or has values outside the allowed
   ones, is discarded: the outcome is `unknown` and the reply goes to the lead.
3. **Decide** with rules, against what the recruiter entered (stored with the message when it was
   drafted): contacted "no" → `not_contacted`; role "no" → `wrong_role`; a stated number that
   differs from the entry → `details_mismatch` listing each field (entered vs said, with the
   quote); contacted "yes" → `confirmed`; anything else → `unknown`.
4. **To the lead** (FR-VER-9): every outcome except `confirmed`, and any reply the model found
   hard to read (confidence low) or whose output failed the check. No automatic action is taken
   against a recruiter (BR-11).

Audit events carry the model call and the outcome only, never the reply text or quotes.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from app.guardrails import injection
from app.llm.router import LLMRequest

TASK = "reply.classify"
PROMPT_VERSION = "reply-classify@1.0.0"
PROMPT = (Path(__file__).parent / "prompts" / "classify.v1.md").read_text()
MAX_REPLY_CHARS = 4000
DETAILS = {"ctc": "ctcLpa", "ectc": "ectcLpa", "notice": "noticeDays"}  # outcome field -> entered key
READ_KEYS = {"ctc": "ctc", "ectc": "ectc", "notice": "notice_days"}  # outcome field -> model key
TO_LEAD = ("not_contacted", "wrong_role", "details_mismatch", "unknown")


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


def _lpa(v: Any) -> str:
    return f"{v:g} LPA" if isinstance(v, int | float) else "not given"


def build_prompt(reply: str, entered: dict[str, Any]) -> str:
    safe = injection.neutralise(reply[:MAX_REPLY_CHARS], "reply")
    notice = entered.get("noticeDays")
    return PROMPT.format(
        reply=safe,
        role=entered.get("role") or "the role",
        client=entered.get("client") or "our client",
        ctc=_lpa(entered.get("ctcLpa")),
        ectc=_lpa(entered.get("ectcLpa")),
        notice=f"{notice:g} days" if isinstance(notice, int | float) else "not given",
    )


def _quoted(item: Any, reply: str) -> str | None:
    """The answer's value if its quote is really in the reply, else None."""
    if not isinstance(item, dict):
        return None
    quote = _flat(str(item.get("quote") or ""))
    return item.get("value") if quote and quote in _flat(reply) else None


def _number_in_quote(number: float, quote: str, field: str) -> bool:
    q = quote.lower()
    if re.search(rf"(?<![\d.]){re.escape(f'{number:g}')}(?!\d)", q):
        return True
    if field == "notice":
        if number == 0 and ("immediate" in q or "no notice" in q):
            return True
        months = re.search(r"(\d+)\s*months?", q)
        return bool(months) and int(months.group(1)) * 30 == number
    return False


def read_reply(raw: str, reply: str) -> dict[str, Any] | None:
    """Schema-check the model's reading and keep only what its quotes support. None = unusable."""
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    answers = ("yes", "no", "unclear")
    for key in ("contacted", "role_matches"):  # the schema first, before any quote is looked at
        item = data.get(key)
        if not isinstance(item, dict) or item.get("value") not in answers:
            return None
    contacted, role = _quoted(data["contacted"], reply), _quoted(data["role_matches"], reply)
    interested, confidence = data.get("interested", "unknown"), data.get("confidence", "medium")
    if interested not in ("yes", "no", "unknown") or confidence not in ("high", "medium", "low"):
        return None
    details = data.get("details") if isinstance(data.get("details"), dict) else {}
    said: dict[str, dict[str, Any]] = {}
    for field, key in READ_KEYS.items():
        item = details.get(key)
        value = _quoted(item, reply)
        if isinstance(value, bool) or not isinstance(value, int | float):
            continue
        if _number_in_quote(float(value), str(item.get("quote")), field):
            said[field] = {"value": float(value), "quote": str(item["quote"])[:200]}
    return {"contacted": contacted or "unclear", "role": role or "unclear", "interested": interested,
            "said": said, "confidence": confidence}  # fmt: skip


def decide(read: dict[str, Any] | None, entered: dict[str, Any]) -> dict[str, Any]:
    if read is None:
        return {"outcome": "unknown", "mismatchFields": [], "mismatches": [], "interested": "unknown",
                "confidence": "low", "toLead": True, "checkFailed": True}  # fmt: skip
    mismatches = []
    for field, s in read["said"].items():
        want = entered.get(DETAILS[field])
        if isinstance(want, int | float) and abs(float(want) - s["value"]) > 1e-9:
            mismatches.append({"field": field, "entered": want, "said": s["value"], "quote": s["quote"]})
    if read["contacted"] == "no":
        outcome = "not_contacted"
    elif read["role"] == "no":
        outcome = "wrong_role"
    elif mismatches:
        outcome = "details_mismatch"
    elif read["contacted"] == "yes":
        outcome = "confirmed"
    else:
        outcome = "unknown"
    return {
        "outcome": outcome, "mismatchFields": sorted(m["field"] for m in mismatches),
        "mismatches": mismatches,
        "interested": read["interested"], "confidence": read["confidence"],
        "toLead": outcome in TO_LEAD or read["confidence"] == "low", "checkFailed": False,
    }  # fmt: skip


def classify(reply: str, entered: dict[str, Any], router: Any, audit: Any = None) -> dict[str, Any]:
    """One reply, compared with what the recruiter entered. Local model only."""
    injection.check(reply[:MAX_REPLY_CHARS], "reply", audit)  # TS-E5-01: recorded, then read as data
    messages = [{"role": "user", "content": build_prompt(reply, entered)}]
    result = router.complete(
        LLMRequest(task=TASK, pii=True, messages=messages, json_output=True, max_tokens=500)
    )
    if audit:
        audit.event("model_call", task=TASK, pii=True, route=result.route, model=result.model,
                    tokensIn=result.tokens_in, tokensOut=result.tokens_out, latencyS=result.latency_s,
                    skippedRoutes=result.attempts, promptVersion=PROMPT_VERSION)  # fmt: skip
    # only quotes from the reply's non-instruction sentences count (TS-E5-01)
    out = decide(read_reply(result.text, injection.evidence_text(reply[:MAX_REPLY_CHARS])), entered)
    if audit:  # the outcome and counts only
        audit.event("observation", kind="reply_classification", outcome=out["outcome"],
                    mismatches=len(out["mismatches"]), toLead=out["toLead"], checkFailed=out["checkFailed"],
                    promptVersion=PROMPT_VERSION)  # fmt: skip
    return {**out, "promptVersion": PROMPT_VERSION}


def classify_pending(store: Any, router: Any, audit: Any = None, limit: int = 50) -> dict[str, int]:
    """Classify replies waiting for it (TS-E8-05 files them as `pending`). One failure leaves that
    reply pending for the next round; it never stops the others."""
    counts: dict[str, int] = {}
    for rep in store.pending_replies(limit):
        m = store.message(rep["messageId"]) or {}
        if not m.get("entered"):
            out = {**decide(None, {}), "promptVersion": PROMPT_VERSION}  # nothing to compare with
        else:
            try:
                out = classify(rep.get("text") or "", m["entered"], router, audit)
            except Exception:  # the model is down: try again next round
                counts["failed"] = counts.get("failed", 0) + 1
                continue
        store.save_classification(rep["_id"], rep["messageId"], out)
        counts[out["outcome"]] = counts.get(out["outcome"], 0) + 1
    return counts
