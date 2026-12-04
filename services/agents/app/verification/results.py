"""Verification results for the lead (TS-E8-07, FR-VER-11; BR-11).

- **The list:** every message with an outcome, newest first; by default only those for the lead
  (`toLead`: not_contacted, wrong_role, details_mismatch, unknown, or a reply the model found hard
  to read). Each item shows, side by side: what the email told the candidate (the recruiter's
  entries), what the candidate replied (new text only) and the differences found, plus the
  follow-up and any decision already taken.
- **A decision** is the lead's: `issue_confirmed` or `no_issue`, always with a reason. It is
  recorded on the message and as a `verification_decision` audit event (ids and the decision,
  never the reason text or the reply).
- **No automatic action against a recruiter (BR-11):** recording a decision changes nothing else:
  no score, no ATS write, no message to anyone. What to do about it stays a human conversation.

Items hold the candidate's email address, the message and the reply, so they are shown only to
delivery leads and admins (the API checks the role and the lead's clients) and never logged.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

DECISIONS = ("issue_confirmed", "no_issue")
OUTCOMES = (
    "confirmed",
    "not_contacted",
    "wrong_role",
    "details_mismatch",
    "unknown",
    "no_response",
    "unreachable",
)


class ResultError(ValueError):
    pass


def item(m: dict[str, Any], reply: dict[str, Any] | None) -> dict[str, Any]:
    result = (reply or {}).get("result") or {}
    follow = m.get("followUp") or {}
    return {
        "messageId": m["_id"], "batchId": m.get("batchId"), "submissionRef": m.get("submissionRef"),
        "requirementRef": m.get("requirementRef"), "ownerKey": m.get("ownerKey"), "reason": m.get("reason"),
        "outcome": m.get("outcome"), "toLead": bool(m.get("toLead")), "to": m.get("to"),
        "subject": m.get("subject"), "body": m.get("body"), "entered": m.get("entered") or {},
        "sentAt": m.get("sentAt"), "followUpSentAt": follow.get("sentAt"),
        "reply": None if reply is None else {
            "receivedAt": reply.get("receivedAt"), "text": reply.get("text"),
            "fromCandidate": reply.get("fromCandidate"), "mismatches": result.get("mismatches", []),
            "interested": result.get("interested"), "confidence": result.get("confidence"),
        },
        "decision": m.get("leadDecision"),
    }  # fmt: skip


def list_results(store: Any, to_lead_only: bool = True, limit: int = 200) -> list[dict[str, Any]]:
    rows = store.messages_with_outcome(to_lead_only, limit)
    return [item(m, store.reply(m["replyId"]) if m.get("replyId") else None) for m in rows]


def record_decision(
    store: Any, message_id: str, decision: str, reason: str, decided_by: str, audit_sink: Any
) -> dict[str, Any]:
    if decision not in DECISIONS:
        raise ResultError(f"decision must be one of {', '.join(DECISIONS)}")
    reason = (reason or "").strip()
    if len(reason) < 10:
        raise ResultError("give a reason of at least 10 characters")
    m = store.message(message_id)
    if m is None:
        raise LookupError("no such message")
    if not m.get("outcome"):
        raise ResultError("this message has no outcome yet")
    record = {"decision": decision, "reason": reason[:1000], "decidedBy": decided_by, "at": datetime.now(UTC)}
    store.mark_message(message_id, {"leadDecision": record})
    data = {"messageId": message_id, "outcome": m["outcome"], "decision": decision}
    event = {"runId": f"verify:{m.get('batchId', '')}", "ts": record["at"], "actor": f"user:{decided_by}"}
    audit_sink.write({**event, "type": "verification_decision", "data": data})
    return record
