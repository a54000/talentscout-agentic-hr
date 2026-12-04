"""Verification batches (TS-E8-03, FR-VER-1/2; UC-003): who gets a verification email this week,
and the email each of them gets. Nothing is sent from here: a batch is a draft until a delivery
lead approves it (with a fresh password, TS-E5-06), and only then can `message.send` (TS-E8-04)
send it, presenting the batch's approval id (TS-E5-05).

The weekly sample rule (UC-003): every submission of the week the audit flagged for review, plus
a 20% random sample of the others per recruiter (rounded up). The sample is drawn with a seed
from the week, so building the same week twice gives the same batch. Left out: submissions before
the audit went live, candidates without an email address, erased candidates and opt-outs.

Drafts fill a versioned template (`templates/verify_v1.json`) with the role, client, role
location, and what the recruiter entered: CTC, expected CTC and notice. Drafts hold the
candidate's email and first name (they are the message), so they live only in TalentScout's
MongoDB, are shown only to authorised users, and are never logged.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import uuid
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

TEMPLATE = json.loads((Path(__file__).parent / "templates" / "verify_v1.json").read_text())
SAMPLE_SHARE = 0.20
MISSING = "not given"


class BatchError(ValueError):
    pass


class VerificationStore(Protocol):
    def submissions_created(self, start: datetime, end: datetime) -> list[dict[str, Any]]: ...
    def latest_audit(self, submission_ref: str) -> dict[str, Any] | None: ...
    def requirement(self, ref: str) -> dict[str, Any] | None: ...
    def opted_out(self) -> set[str]: ...  # sha256 of lower-cased emails (TS-E8-09)
    def erased(self) -> set[str]: ...
    def save_batch(self, batch: dict[str, Any], messages: list[dict[str, Any]]) -> None: ...
    def batch(self, batch_id: str) -> dict[str, Any] | None: ...
    def messages(self, batch_id: str) -> list[dict[str, Any]]: ...
    def update_batch(
        self, batch_id: str, fields: dict[str, Any], message_status: str | None = None
    ) -> None: ...
    def save_approval(self, approval: dict[str, Any]) -> None: ...


def email_hash(email: str) -> str:
    return hashlib.sha256(email.strip().lower().encode()).hexdigest()


def week_bounds(week_start: date) -> tuple[datetime, datetime]:
    if week_start.weekday() != 0:
        raise BatchError("a batch week starts on a Monday")
    start = datetime(week_start.year, week_start.month, week_start.day, tzinfo=UTC)
    return start, start + timedelta(days=7)


def _created(sub: dict[str, Any]) -> datetime | None:
    raw = str(sub.get("atsCreatedAt") or "").replace(" ", "T")
    try:
        d = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def choose(subs: list[dict[str, Any]], audits: dict[str, dict | None], seed: str) -> list[tuple[dict, str]]:
    """The weekly rule: all flagged, plus 20% (rounded up) of the rest per recruiter, seeded."""
    flagged, rest_by_owner = [], {}
    for sub in subs:
        audit = audits.get(sub["externalRef"]) or {}
        if audit.get("toReview"):
            flagged.append((sub, "flagged"))
        else:
            owner = (
                audit.get("ownerKey") or f"email:{(sub.get('submittedBy') or {}).get('recruiterEmail', '')}"
            )
            rest_by_owner.setdefault(owner, []).append(sub)
    rng = random.Random(seed)  # noqa: S311 - a reproducible sample, not security
    sampled = []
    for owner in sorted(rest_by_owner):
        pool = sorted(rest_by_owner[owner], key=lambda s: s["externalRef"])
        k = math.ceil(SAMPLE_SHARE * len(pool))
        sampled += [(s, "sample") for s in rng.sample(pool, k)]
    return flagged + sampled


def _lpa(value: Any) -> str:
    return f"{value:g} LPA" if isinstance(value, int | float) else MISSING


def _notice(sub: dict[str, Any]) -> str:
    if sub.get("servingNotice"):
        lwd = sub.get("lastWorkingDay")
        return f"serving notice, last working day {lwd}" if lwd else "serving notice"
    days = sub.get("noticeDays")
    return f"{days} days" if isinstance(days, int | float) else MISSING


def _unsubscribe_line(message_id: str | None) -> str:
    from app.verification.optout import unsubscribe_url

    url = unsubscribe_url(message_id) if message_id else None
    return f"\nOr unsubscribe with this link: {url}" if url else ""


def draft(
    sub: dict[str, Any], req: dict[str, Any], reference: str, message_id: str | None = None
) -> dict[str, str]:
    """Fill the template. Values are the recruiter's entries, so the candidate confirms or corrects them."""
    name = str(((sub.get("pii") or {}).get("name")) or "").strip()
    locations = ((req.get("constraints") or {}).get("locations")) or []
    values = {
        "first_name": name.split()[0] if name else "Candidate",
        "role": req.get("title") or sub.get("roleName") or "the role",
        "client": req.get("client") or "our client",
        "location": ", ".join(locations) or MISSING,
        "ctc": _lpa(sub.get("currentCtcLpa")),
        "ectc": _lpa(sub.get("expectedCtcLpa")),
        "notice": _notice(sub),
        "reference": reference,
        "unsubscribe": _unsubscribe_line(message_id),  # TS-E8-09
    }
    return {"subject": TEMPLATE["subject"].format(**values), "body": TEMPLATE["body"].format(**values)}


def entered(sub: dict[str, Any], req: dict[str, Any]) -> dict[str, Any]:
    """The recruiter's entries the email shows the candidate (no contact details)."""
    num = lambda v: v if isinstance(v, int | float) and not isinstance(v, bool) else None  # noqa: E731
    return {
        "role": req.get("title") or sub.get("roleName"), "client": req.get("client"),
        "ctcLpa": num(sub.get("currentCtcLpa")), "ectcLpa": num(sub.get("expectedCtcLpa")),
        "noticeDays": None if sub.get("servingNotice") else num(sub.get("noticeDays")),
        "servingNotice": bool(sub.get("servingNotice")),
    }  # fmt: skip


def build_batch(
    store: VerificationStore,
    week_start: date,
    created_by: str,
    live_from: date,
    requirement_refs: list[str] | None = None,
) -> dict[str, Any]:
    """Draft this week's batch and its messages. Nothing is sent. `requirement_refs`: a delivery
    lead's batch covers their clients' requirements only (None = every requirement, an admin)."""
    start, end = week_bounds(week_start)
    erased, opted_out = store.erased(), store.opted_out()
    left_out = {"beforeGoLive": 0, "noEmail": 0, "optedOut": 0, "erased": 0}
    eligible = []
    scope = set(requirement_refs) if requirement_refs is not None else None
    for sub in store.submissions_created(start, end):
        if scope is not None and sub.get("requirementRef") not in scope:
            continue
        created = _created(sub)
        email = str(((sub.get("pii") or {}).get("email")) or "").strip()
        if created is None or created.date() < live_from:
            left_out["beforeGoLive"] += 1
        elif sub["externalRef"] in erased:
            left_out["erased"] += 1
        elif not email or "@" not in email:
            left_out["noEmail"] += 1
        elif email_hash(email) in opted_out:
            left_out["optedOut"] += 1
        else:
            eligible.append(sub)
    audits = {s["externalRef"]: store.latest_audit(s["externalRef"]) for s in eligible}
    chosen = choose(eligible, audits, seed=f"verify:{week_start.isoformat()}")
    batch_id = f"vb_{week_start:%Y%m%d}_{uuid.uuid4().hex[:8]}"
    messages, requirements = [], {}
    for sub, why in chosen:
        ref = sub.get("requirementRef")
        if ref not in requirements:
            requirements[ref] = store.requirement(ref) or {}
        message_id = f"vm_{uuid.uuid4().hex[:16]}"
        text = draft(sub, requirements[ref], reference=message_id[3:11].upper(), message_id=message_id)
        audit = audits.get(sub["externalRef"]) or {}
        messages.append({
            "_id": message_id, "batchId": batch_id, "submissionRef": sub["externalRef"],
            "requirementRef": ref, "ownerKey": audit.get("ownerKey"), "reason": why, "channel": "email",
            "to": str(sub["pii"]["email"]).strip().lower(), **text,
            "templateVersion": TEMPLATE["version"], "status": "draft",
            "entered": entered(sub, requirements[ref]),  # TS-E8-06: what the reply is compared with
        })  # fmt: skip
    batch = {
        "_id": batch_id, "weekStart": week_start.isoformat(), "status": "draft", "createdBy": created_by,
        "requirementRefs": sorted(scope) if scope is not None else None,
        "createdAt": datetime.now(UTC), "templateVersion": TEMPLATE["version"],
        "counts": {"messages": len(messages), "flagged": sum(1 for m in messages if m["reason"] == "flagged"),
                   "sample": sum(1 for m in messages if m["reason"] == "sample"), "leftOut": left_out},
    }  # fmt: skip
    store.save_batch(batch, messages)
    return batch


def approve_batch(store: VerificationStore, batch_id: str, decided_by: str) -> dict[str, Any]:
    """A lead approves the whole draft (FR-VER-3). The approval's id is what `message.send` must present."""
    batch = store.batch(batch_id)
    if batch is None:
        raise BatchError("no such batch")
    if batch.get("status") != "draft":
        raise BatchError(f"batch is {batch.get('status')}, not a draft")
    messages = store.messages(batch_id)
    if not messages:
        raise BatchError("an empty batch cannot be approved")
    approval_id = f"apr_{uuid.uuid4().hex}"
    store.save_approval({
        "_id": approval_id, "kind": "verification_batch", "batchId": batch_id, "runId": None,
        "decidedBy": decided_by, "createdAt": datetime.now(UTC),
        "decisions": [{"item": m["_id"], "decision": "approve"} for m in messages],
    })  # fmt: skip
    fields = {
        "status": "approved",
        "approvalId": approval_id,
        "approvedBy": decided_by,
        "approvedAt": datetime.now(UTC),
    }
    store.update_batch(batch_id, fields, message_status="approved")
    return {**batch, **fields}
