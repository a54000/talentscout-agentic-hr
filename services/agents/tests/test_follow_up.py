"""TS-E8-07 (FR-VER-10, FR-VER-11, BR-11): one follow-up after 72 h without a reply, then
no_response after another 72 h; the lead sees email, reply and entry side by side and records a
decision with a reason; nothing happens to the recruiter automatically. Synthetic data only."""

import copy
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.audit.events import MemoryAuditSink
from app.mcp.server import MemoryBackend
from app.verification.dispatch import follow_up_round
from app.verification.results import ResultError, list_results, record_decision
from app.verification.store import MemoryVerificationStore
from tests.test_message_send import APR, BATCH, Tools

NOW = datetime.now(UTC)
ENTERED = {"role": "AWS Cloud Architect", "client": "Fictional Bank", "ctcLpa": 38, "ectcLpa": 46,
           "noticeDays": 30, "servingNotice": False}  # fmt: skip


def setup(*ages_hours, status="sent"):
    """Messages sent `age` hours ago, sharing one dict between the tool server and the store."""
    store, b = MemoryVerificationStore(), None
    ids = [f"vm_{i:016x}" for i in range(1, len(ages_hours) + 1)]
    decisions = [{"item": i, "decision": "approve"} for i in ids]
    b = MemoryBackend(
        approvals={APR: {"_id": APR, "kind": "verification_batch", "batchId": BATCH, "decisions": decisions}}
    )
    b.messages = store.msgs
    store.batches[BATCH] = {"_id": BATCH, "status": "sent", "approvalId": APR, "createdAt": NOW}
    for n, (mid, age) in enumerate(zip(ids, ages_hours, strict=True), start=1):
        store.msgs[mid] = {"_id": mid, "batchId": BATCH, "to": f"person{n}@example.com", "status": status,
                           "subject": f"Your application (ref {n})", "body": "Dear Synthetic, ...",
                           "sentAt": NOW - timedelta(hours=age), "entered": ENTERED}  # fmt: skip
    return store, b, Tools(b)


def test_one_follow_up_after_72_hours_without_a_reply_and_never_a_second():
    store, b, tools = setup(73, 71)
    assert follow_up_round(store, tools, NOW)["followUps"] == 1
    assert [m["subject"] for m in b.outbox] == ["Reminder: Your application (ref 1)"]
    assert b.outbox[0]["messageId"] == "vm_0000000000000001-f1"  # its own Message-ID, matched to the message
    assert store.msgs["vm_0000000000000001"]["followUp"]["status"] == "sent"
    assert "followUp" not in store.msgs["vm_0000000000000002"]  # 71 h: not yet
    assert follow_up_round(store, tools, NOW)["followUps"] == 0 and len(b.outbox) == 1


def test_no_response_72_hours_after_the_follow_up_and_a_reply_stops_everything():
    store, b, tools = setup(73, 73)
    follow_up_round(store, tools, NOW)
    store.msgs["vm_0000000000000002"]["status"] = "replied"  # the second candidate answered the reminder
    later = NOW + timedelta(hours=73)
    counts = follow_up_round(store, tools, later)
    assert counts["noResponse"] == 1
    assert store.msgs["vm_0000000000000001"]["outcome"] == "no_response"
    assert store.msgs["vm_0000000000000001"]["toLead"] is False
    assert "outcome" not in store.msgs["vm_0000000000000002"]
    assert follow_up_round(store, tools, later + timedelta(days=1))["noResponse"] == 0  # once


def test_replied_bounced_or_opted_out_candidates_get_no_reminder():
    store, b, tools = setup(80, 80, 80)
    store.msgs["vm_0000000000000001"]["status"] = "replied"
    store.msgs["vm_0000000000000002"]["status"] = "bounced"
    b.opted_out.add("person3@example.com")
    follow_up_round(store, tools, NOW)
    assert b.outbox == []
    assert store.msgs["vm_0000000000000003"]["followUp"]["status"] == "opted_out"


def test_reminders_count_against_the_rate_limit_and_replied_emails_still_count(monkeypatch):
    monkeypatch.setenv("AGENTS_MAIL_PER_HOUR", "2")
    store, b, tools = setup(73, 73, 73)
    store.msgs["vm_0000000000000003"]["status"] = "replied"
    store.msgs["vm_0000000000000003"]["sentAt"] = NOW - timedelta(minutes=10)  # a fresh, answered email
    counts = follow_up_round(store, tools, NOW)
    assert counts == {"followUps": 1, "queued": 1, "noResponse": 0}  # 1 recent + 1 reminder = the cap
    assert store.msgs["vm_0000000000000002"]["followUp"]["status"] == "queued"
    monkeypatch.setenv("AGENTS_MAIL_PER_HOUR", "30")
    assert follow_up_round(store, tools, NOW)["followUps"] == 1  # the queued reminder goes next round


def test_a_follow_up_is_refused_before_the_first_email_went_out():
    store, b, tools = setup(80, status="approved")
    store.msgs["vm_0000000000000001"].pop("sentAt")
    from app.mcp.client import ToolCallFailed

    with pytest.raises(ToolCallFailed) as err:
        args = {"approvalId": APR, "messageId": "vm_0000000000000001",
                "idempotencyKey": "vm_0000000000000001:followup", "kind": "followup"}  # fmt: skip
        tools.call("message.send", args)
    assert err.value.code == "not_due" and b.outbox == []


def with_outcomes():
    store, _, _ = setup(100, 100, 100)
    m1, m2, m3 = (store.msgs[f"vm_{i:016x}"] for i in (1, 2, 3))
    m1.update(outcome="not_contacted", toLead=True, replyId="r1", requirementRef="ats:7", ownerKey="tm:12")
    result = {"outcome": "not_contacted", "mismatches": [], "interested": "unknown", "confidence": "high"}
    store.replies["r1"] = {"_id": "r1", "messageId": m1["_id"], "text": "No, nobody called me.",
                           "fromCandidate": True, "receivedAt": NOW, "result": result}  # fmt: skip
    m2.update(outcome="confirmed", toLead=False)
    m3.update(outcome="no_response", toLead=False)
    return store


def test_the_lead_sees_email_reply_and_entry_side_by_side():
    store = with_outcomes()
    (item,) = list_results(store)
    assert item["outcome"] == "not_contacted" and item["entered"] == ENTERED
    assert item["body"] == "Dear Synthetic, ..." and item["reply"]["text"] == "No, nobody called me."
    assert item["ownerKey"] == "tm:12" and item["decision"] is None
    assert {i["outcome"] for i in list_results(store, to_lead_only=False)} == {
        "not_contacted", "confirmed", "no_response"}  # fmt: skip


def test_a_decision_needs_a_reason_and_changes_nothing_else():
    store, sink = with_outcomes(), MemoryAuditSink()
    mid = "vm_0000000000000001"
    with pytest.raises(ResultError):
        record_decision(store, mid, "issue_confirmed", "bad", "lead-1", sink)
    with pytest.raises(ResultError):
        record_decision(store, mid, "fire_recruiter", "the candidate says nobody called", "lead-1", sink)
    with pytest.raises(LookupError):
        record_decision(store, "vm_00000000000000ff", "no_issue", "a reason long enough", "lead-1", sink)
    store.msgs["vm_00000000000000aa"] = {"_id": "vm_00000000000000aa", "batchId": BATCH, "status": "sent"}
    with pytest.raises(ResultError):  # no outcome yet: nothing to decide
        record_decision(store, "vm_00000000000000aa", "no_issue", "a reason long enough", "lead-1", sink)
    del store.msgs["vm_00000000000000aa"]
    before = copy.deepcopy((store.msgs, store.replies, store.batches, store.opt_out_records, store.approvals))
    reason = "Candidate says nobody called; recruiter to explain"
    rec = record_decision(store, mid, "issue_confirmed", reason, "lead-1", sink)
    after = (store.msgs, store.replies, store.batches, store.opt_out_records, store.approvals)
    assert after[0][mid].pop("leadDecision") == rec and after == before  # BR-11: only the decision changed
    assert [e["type"] for e in sink.events] == ["verification_decision"]
    assert "nobody called" not in str(sink.events)  # the reason stays on the message, not in the audit log


def test_results_and_decision_endpoints(monkeypatch):
    import app.main as main

    store, sink = with_outcomes(), MemoryAuditSink()
    monkeypatch.setattr(main, "get_verification_store", lambda: store)
    monkeypatch.setattr(main, "get_audit_sink", lambda: sink)
    client = TestClient(main.app)
    h = {"X-Service-Token": main.get_settings().service_token}
    assert [i["messageId"] for i in client.get("/v1/verification/results", headers=h).json()["items"]] == [
        "vm_0000000000000001"]  # fmt: skip
    assert len(client.get("/v1/verification/results?all=true", headers=h).json()["items"]) == 3
    url = "/v1/verification/messages/vm_0000000000000001/decision"
    body = {
        "decision": "no_issue",
        "reason": "Candidate forgot the call; recruiter showed the log",
        "decidedBy": "l1",
    }
    assert client.post(url, json=body, headers=h).json()["decision"] == "no_issue"
    assert client.post(url, json={**body, "reason": "short"}, headers=h).status_code == 422
    assert client.post(url.replace("0001", "0009"), json=body, headers=h).status_code == 404
