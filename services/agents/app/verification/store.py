"""Where verification batches read and write (TS-E8-03): MongoDB in the service, memory in tests."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

ATS_TIME = "%Y-%m-%d %H:%M:%S"  # how the connector stores atsCreatedAt (text, sorts by time)


class MongoVerificationStore:
    def __init__(self, db: Any) -> None:
        self.db = db
        self.db["verification_messages"].create_index("batchId")
        self.db["verification_replies"].create_index("messageId")
        # TS-E8-05: replies are kept 12 months after receipt (DPDP pack section 4)
        self.db["verification_replies"].create_index("retentionUntil", expireAfterSeconds=0)

    def submissions_created(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
        query = {
            "source": "ats",
            "requirementRef": {"$type": "string"},
            "atsCreatedAt": {"$gte": start.strftime(ATS_TIME), "$lt": end.strftime(ATS_TIME)},
        }
        fields = [
            "externalRef",
            "requirementRef",
            "roleName",
            "atsCreatedAt",
            "submittedBy",
            "currentCtcLpa",
            "expectedCtcLpa",
            "noticeDays",
            "servingNotice",
            "lastWorkingDay",
            "pii.name",
            "pii.email",
        ]
        return list(self.db["candidates"].find(query, {f: 1 for f in fields} | {"_id": 0}))

    def latest_audit(self, submission_ref: str) -> dict[str, Any] | None:
        return self.db["submission_audits"].find_one(
            {"submissionRef": {"$eq": submission_ref}},
            {"_id": 0, "toReview": 1, "ownerKey": 1, "status": 1},
            sort=[("version", -1)],
        )

    def requirement(self, ref: str) -> dict[str, Any] | None:
        return self.db["requirements"].find_one(
            {"externalRef": {"$eq": ref}}, {"_id": 0, "title": 1, "client": 1, "constraints": 1}
        )

    def opted_out(self) -> set[str]:
        return {d["_id"] for d in self.db["opt_outs"].find({}, {"_id": 1})}

    def erased(self) -> set[str]:
        return {d["_id"] for d in self.db["erasures"].find({}, {"_id": 1})}

    def save_batch(self, batch: dict[str, Any], messages: list[dict[str, Any]]) -> None:
        self.db["verification_batches"].insert_one(dict(batch))
        if messages:
            self.db["verification_messages"].insert_many([dict(m) for m in messages])

    def batch(self, batch_id: str) -> dict[str, Any] | None:
        return self.db["verification_batches"].find_one({"_id": {"$eq": batch_id}})

    def recent_batches(self, limit: int = 20) -> list[dict[str, Any]]:
        return list(self.db["verification_batches"].find({}).sort("createdAt", -1).limit(limit))

    def messages(self, batch_id: str) -> list[dict[str, Any]]:
        return list(self.db["verification_messages"].find({"batchId": {"$eq": batch_id}}).sort("_id", 1))

    def update_batch(self, batch_id: str, fields: dict[str, Any], message_status: str | None = None) -> None:
        self.db["verification_batches"].update_one({"_id": {"$eq": batch_id}}, {"$set": fields})
        if message_status:
            self.db["verification_messages"].update_many(
                {"batchId": {"$eq": batch_id}}, {"$set": {"status": message_status}}
            )

    def save_approval(self, approval: dict[str, Any]) -> None:
        self.db["approvals"].insert_one(dict(approval))

    # TS-E8-09: opt-outs, keyed by the address hash (never the address)
    def message(self, message_id: str) -> dict[str, Any] | None:
        return self.db["verification_messages"].find_one({"_id": {"$eq": message_id}})

    # TS-E8-05: replies
    def message_by_reference(self, reference: str) -> dict[str, Any] | None:
        if not re.fullmatch(r"[0-9a-f]{8}", reference):
            return None
        return self.db["verification_messages"].find_one({"_id": {"$regex": f"^vm_{reference}"}})

    def save_reply(self, reply: dict[str, Any]) -> bool:
        from pymongo.errors import DuplicateKeyError

        try:
            self.db["verification_replies"].insert_one(dict(reply))
        except DuplicateKeyError:
            return False
        return True

    def mark_message(self, message_id: str, fields: dict[str, Any]) -> None:
        self.db["verification_messages"].update_one({"_id": {"$eq": message_id}}, {"$set": fields})

    # TS-E8-07: results for the lead
    def messages_with_outcome(self, to_lead_only: bool, limit: int) -> list[dict[str, Any]]:
        query: dict[str, Any] = {"outcome": {"$exists": True}}
        if to_lead_only:
            query["toLead"] = True
        return list(self.db["verification_messages"].find(query).sort("_id", -1).limit(limit))

    def reply(self, reply_id: str) -> dict[str, Any] | None:
        return self.db["verification_replies"].find_one({"_id": {"$eq": reply_id}})

    # TS-E8-07: follow-ups
    def awaiting_follow_up(self, sent_before: datetime) -> list[dict[str, Any]]:
        query = {"status": "sent", "sentAt": {"$lte": sent_before},
                 "$or": [{"followUp": {"$exists": False}}, {"followUp.status": "queued"}]}  # fmt: skip
        return list(self.db["verification_messages"].find(query, {"_id": 1, "batchId": 1}).limit(200))

    def awaiting_answer_after_follow_up(self, followed_up_before: datetime) -> list[dict[str, Any]]:
        query = {"status": "sent", "followUp.status": "sent", "followUp.sentAt": {"$lte": followed_up_before},
                 "outcome": {"$exists": False}}  # fmt: skip
        return list(self.db["verification_messages"].find(query, {"_id": 1}).limit(500))

    # TS-E8-06: classification
    def pending_replies(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self.db["verification_replies"].find({"classification": "pending"}).sort("receivedAt", 1)
        return list(rows.limit(limit))

    def save_classification(self, reply_id: str, message_id: str, result: dict[str, Any]) -> None:
        self.db["verification_replies"].update_one(
            {"_id": {"$eq": reply_id}}, {"$set": {"classification": "done", "result": result}}
        )
        self.db["verification_messages"].update_one(
            {"_id": {"$eq": message_id}},
            {"$set": {"outcome": result["outcome"], "toLead": result["toLead"], "replyId": reply_id}},
        )

    def add_opt_out(self, record: dict[str, Any]) -> bool:
        from pymongo.errors import DuplicateKeyError

        try:
            self.db["opt_outs"].insert_one(dict(record))
        except DuplicateKeyError:
            return False
        return True

    def cancel_unsent(self, to: str) -> int:
        res = self.db["verification_messages"].update_many(
            {"to": {"$eq": to.strip().lower()}, "status": {"$in": ["draft", "approved", "queued"]}},
            {"$set": {"status": "opted_out"}},
        )
        return int(res.modified_count)

    def set_opt_out(self, key: str, fields: dict[str, Any]) -> None:
        self.db["opt_outs"].update_one({"_id": {"$eq": key}}, {"$set": fields})

    def pending_confirmations(self) -> list[dict[str, Any]]:
        rows = self.db["opt_outs"].find({"confirmation": "pending"}, {"_id": 1, "messageId": 1})
        return list(rows.limit(50))


class MemoryVerificationStore:
    def __init__(self, submissions=None, audits=None, requirements=None, opted_out=None, erased=None) -> None:
        self.subs = list(submissions or [])
        self.audits, self.requirements = dict(audits or {}), dict(requirements or {})
        self._opted_out, self._erased = set(opted_out or ()), set(erased or ())
        self.batches: dict[str, dict] = {}
        self.msgs: dict[str, dict] = {}
        self.approvals: list[dict] = []
        self.opt_out_records: dict[str, dict] = {}
        self.replies: dict[str, dict] = {}

    def submissions_created(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
        lo, hi = start.strftime(ATS_TIME), end.strftime(ATS_TIME)
        return [
            dict(s)
            for s in self.subs
            if s.get("requirementRef") and lo <= str(s.get("atsCreatedAt", "")) < hi
        ]

    def latest_audit(self, submission_ref: str) -> dict[str, Any] | None:
        return self.audits.get(submission_ref)

    def requirement(self, ref: str) -> dict[str, Any] | None:
        return self.requirements.get(ref)

    def opted_out(self) -> set[str]:
        return set(self._opted_out)

    def erased(self) -> set[str]:
        return set(self._erased)

    def save_batch(self, batch, messages) -> None:
        self.batches[batch["_id"]] = dict(batch)
        for m in messages:
            self.msgs[m["_id"]] = dict(m)

    def batch(self, batch_id):
        b = self.batches.get(batch_id)
        return dict(b) if b else None

    def recent_batches(self, limit=20):
        return sorted((dict(b) for b in self.batches.values()), key=lambda b: b["createdAt"], reverse=True)[
            :limit
        ]

    def messages(self, batch_id):
        return sorted(
            (dict(m) for m in self.msgs.values() if m["batchId"] == batch_id), key=lambda m: m["_id"]
        )

    def update_batch(self, batch_id, fields, message_status=None) -> None:
        self.batches[batch_id].update(fields)
        if message_status:
            for m in self.msgs.values():
                if m["batchId"] == batch_id:
                    m["status"] = message_status

    def save_approval(self, approval) -> None:
        self.approvals.append(dict(approval))

    def message(self, message_id):
        m = self.msgs.get(message_id)
        return dict(m) if m else None

    def message_by_reference(self, reference):
        return next((dict(m) for k, m in sorted(self.msgs.items()) if k.startswith(f"vm_{reference}")), None)

    def save_reply(self, reply) -> bool:
        if reply["_id"] in self.replies:
            return False
        self.replies[reply["_id"]] = dict(reply)
        return True

    def mark_message(self, message_id, fields) -> None:
        self.msgs[message_id].update(fields)

    def messages_with_outcome(self, to_lead_only, limit):
        rows = [
            dict(m) for m in self.msgs.values() if m.get("outcome") and (m.get("toLead") or not to_lead_only)
        ]
        return sorted(rows, key=lambda m: m["_id"], reverse=True)[:limit]

    def reply(self, reply_id):
        r = self.replies.get(reply_id)
        return dict(r) if r else None

    def awaiting_follow_up(self, sent_before):
        return [dict(m) for k, m in sorted(self.msgs.items())
                if m.get("status") == "sent" and m.get("sentAt") and m["sentAt"] <= sent_before
                and (m.get("followUp") or {}).get("status") in (None, "queued")]  # fmt: skip

    def awaiting_answer_after_follow_up(self, followed_up_before):
        return [dict(m) for k, m in sorted(self.msgs.items())
                if m.get("status") == "sent" and (m.get("followUp") or {}).get("status") == "sent"
                and m["followUp"]["sentAt"] <= followed_up_before and "outcome" not in m]  # fmt: skip

    def pending_replies(self, limit=50):
        rows = [dict(r) for r in self.replies.values() if r.get("classification") == "pending"]
        return sorted(rows, key=lambda r: r["receivedAt"])[:limit]

    def save_classification(self, reply_id, message_id, result) -> None:
        self.replies[reply_id].update({"classification": "done", "result": dict(result)})
        self.msgs[message_id].update(
            {"outcome": result["outcome"], "toLead": result["toLead"], "replyId": reply_id}
        )

    def add_opt_out(self, record) -> bool:
        if record["_id"] in self._opted_out:
            return False
        self._opted_out.add(record["_id"])
        self.opt_out_records[record["_id"]] = dict(record)
        return True

    def cancel_unsent(self, to) -> int:
        n = 0
        for m in self.msgs.values():
            if m["to"] == to.strip().lower() and m["status"] in ("draft", "approved", "queued"):
                m["status"], n = "opted_out", n + 1
        return n

    def set_opt_out(self, key, fields) -> None:
        self.opt_out_records[key].update(fields)

    def pending_confirmations(self):
        return [dict(r) for r in self.opt_out_records.values() if r.get("confirmation") == "pending"]
