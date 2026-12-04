"""TS-E8-03 (FR-VER-1/2): the weekly batch (all flagged + 20% of the rest per recruiter), drafts
filled from the template with the recruiter's entries, and nothing sendable until a lead approves."""

from datetime import date

import pytest

from app.verification.batches import BatchError, approve_batch, build_batch, email_hash
from app.verification.store import MemoryVerificationStore

MONDAY = date(2026, 12, 7)
LIVE = date(2026, 12, 1)
REQ = {
    "ats:7": {
        "title": "AWS Cloud Architect",
        "client": "Fictional Bank",
        "constraints": {"locations": ["Gurgaon", "Pune"]},
    }
}


def sub(n, owner="tm:12", day=8, **extra):
    return {
        "externalRef": f"ats:{n}",
        "requirementRef": "ats:7",
        "atsCreatedAt": f"2026-12-{day:02d} 10:00:00",
        "currentCtcLpa": 38,
        "expectedCtcLpa": 46,
        "noticeDays": 30,
        "submittedBy": {"recruiterEmail": "r@example.com"},
        "pii": {"name": f"Synthetic Person{n}", "email": f"person{n}@example.com"},
        "_owner": owner,
        **extra,
    }


def store(subs, flagged=(), **kw):
    audits = {
        s["externalRef"]: {"toReview": s["externalRef"] in flagged, "ownerKey": s["_owner"]} for s in subs
    }
    return MemoryVerificationStore(subs, audits, REQ, **kw)


def test_all_flagged_plus_20_percent_of_the_rest_per_recruiter_rounded_up_and_reproducible():
    subs = [sub(n, "tm:12") for n in range(1, 12)] + [sub(n, "tm:13") for n in range(20, 23)]
    st = store(subs, flagged={"ats:1", "ats:2", "ats:20"})
    batch = build_batch(st, MONDAY, "lead-1", LIVE)
    msgs = st.messages(batch["_id"])
    flagged = {m["submissionRef"] for m in msgs if m["reason"] == "flagged"}
    sample = [m for m in msgs if m["reason"] == "sample"]
    assert flagged == {"ats:1", "ats:2", "ats:20"}
    # tm:12 has 9 unflagged -> ceil(1.8) = 2; tm:13 has 2 -> ceil(0.4) = 1
    assert sorted(m["ownerKey"] for m in sample) == ["tm:12", "tm:12", "tm:13"]
    assert batch["counts"] == {
        "messages": 6,
        "flagged": 3,
        "sample": 3,
        "leftOut": {"beforeGoLive": 0, "noEmail": 0, "optedOut": 0, "erased": 0},
    }


def test_the_same_week_gives_the_same_sample():
    subs = [sub(n) for n in range(1, 21)]
    a, b = store(subs), store(subs)
    ra = {m["submissionRef"] for m in a.messages(build_batch(a, MONDAY, "l", LIVE)["_id"])}
    rb = {m["submissionRef"] for m in b.messages(build_batch(b, MONDAY, "l", LIVE)["_id"])}
    assert ra == rb and len(ra) == 4


def test_left_out_before_go_live_without_email_opted_out_or_erased_and_other_weeks():
    subs = [sub(1), sub(2, pii={"name": "X", "email": ""}), sub(3), sub(4), sub(5, day=15)]
    early = sub(6)
    early["atsCreatedAt"] = "2026-12-07 09:00:00"
    st = store(
        subs + [early],
        flagged={"ats:1", "ats:2", "ats:3", "ats:4", "ats:6"},
        opted_out={email_hash("PERSON3@example.com")},
        erased={"ats:4"},
    )
    batch = build_batch(st, MONDAY, "lead-1", live_from=date(2026, 12, 8))
    assert [m["submissionRef"] for m in st.messages(batch["_id"])] == ["ats:1"]
    assert batch["counts"]["leftOut"] == {"beforeGoLive": 1, "noEmail": 1, "optedOut": 1, "erased": 1}


def test_drafts_fill_the_template_with_the_recruiters_entries():
    st = store(
        [
            sub(1, servingNotice=False),
            sub(2, expectedCtcLpa=None, noticeDays=None, servingNotice=True, lastWorkingDay="2027-01-15"),
        ],
        flagged={"ats:1", "ats:2"},
    )
    msgs = {m["submissionRef"]: m for m in st.messages(build_batch(st, MONDAY, "l", LIVE)["_id"])}
    one = msgs["ats:1"]
    assert (
        one["to"] == "person1@example.com"
        and one["status"] == "draft"
        and one["templateVersion"] == "verify-email@2"
    )
    assert one["subject"].startswith("Your application for AWS Cloud Architect with Fictional Bank (ref ")
    for text in (
        "Dear Synthetic,",
        "(Gurgaon, Pune)",
        "Current CTC: 38 LPA",
        "Expected CTC: 46 LPA",
        "Notice period: 30 days",
        "reply STOP",
        "keep it for 12 months",
        "Replying is optional",
    ):
        assert text in one["body"], text
    two = msgs["ats:2"]["body"]
    assert "Expected CTC: not given" in two and "serving notice, last working day 2027-01-15" in two


def test_a_batch_is_sendable_only_after_a_lead_approves_it():
    st = store([sub(1)], flagged={"ats:1"})
    batch = build_batch(st, MONDAY, "lead-1", LIVE)
    assert all(m["status"] == "draft" for m in st.messages(batch["_id"])) and not st.approvals
    done = approve_batch(st, batch["_id"], "lead-1")
    assert done["status"] == "approved" and done["approvalId"].startswith("apr_")
    approval = st.approvals[0]
    assert approval["kind"] == "verification_batch" and approval["batchId"] == batch["_id"]
    assert [d["item"] for d in approval["decisions"]] == [m["_id"] for m in st.messages(batch["_id"])]
    assert all(m["status"] == "approved" for m in st.messages(batch["_id"]))
    with pytest.raises(BatchError):
        approve_batch(st, batch["_id"], "lead-1")  # already approved
    with pytest.raises(BatchError):
        build_batch(st, date(2026, 12, 8), "l", LIVE)  # not a Monday
    empty = build_batch(MemoryVerificationStore(), MONDAY, "l", LIVE)
    with pytest.raises(BatchError):
        approve_batch(MemoryVerificationStore(), empty["_id"], "l")


def test_the_service_endpoints_draft_list_show_and_approve(monkeypatch):
    from fastapi.testclient import TestClient

    import app.main as main
    from app.config import get_settings

    monkeypatch.setenv("AGENTS_SERVICE_TOKEN", "test-service-token-0123456789abcdef")
    monkeypatch.setenv("AUDIT_LIVE_FROM", "2026-12-01")
    get_settings.cache_clear()
    st = store([sub(1), sub(2)], flagged={"ats:1"})
    monkeypatch.setattr(main, "get_verification_store", lambda: st)
    c, h = TestClient(main.app), {"X-Service-Token": "test-service-token-0123456789abcdef"}
    made = c.post("/v1/verification/batches", json={"weekStart": "2026-12-07", "createdBy": "lead-1",
                                                     "requirementRefs": ["ats:7"]}, headers=h)  # fmt: skip
    assert (
        made.status_code == 201
        and made.json()["counts"]["messages"] == 2
        and made.json()["status"] == "draft"
    )
    batch_id = made.json()["batchId"]
    assert [b["batchId"] for b in c.get("/v1/verification/batches", headers=h).json()["items"]] == [batch_id]
    shown = c.get(f"/v1/verification/batches/{batch_id}", headers=h).json()
    assert {m["status"] for m in shown["messages"]} == {"draft"} and shown["messages"][0]["to"].endswith(
        "@example.com"
    )
    approved = c.post(f"/v1/verification/batches/{batch_id}/approve", json={"decidedBy": "lead-1"}, headers=h)
    assert approved.json()["status"] == "approved"
    again = c.post(f"/v1/verification/batches/{batch_id}/approve", json={"decidedBy": "lead-1"}, headers=h)
    assert again.status_code == 409
    assert (
        c.post(
            "/v1/verification/batches", json={"weekStart": "2026-12-08", "createdBy": "x"}, headers=h
        ).status_code
        == 422
    )
    assert c.get("/v1/verification/batches").status_code == 401
    get_settings.cache_clear()


MONGO_URI = __import__("os").getenv("AGENTS_TEST_MONGO_ROOT_URI")


@pytest.mark.skipif(not MONGO_URI, reason="needs MongoDB (AGENTS_TEST_MONGO_ROOT_URI)")
def test_mongo_store_reads_the_week_and_keeps_batches_messages_and_approvals():
    import uuid

    from pymongo import MongoClient

    from app.verification.store import MongoVerificationStore

    client = MongoClient(MONGO_URI, tz_aware=True)
    name = f"ts_verify_{uuid.uuid4().hex[:8]}"
    try:
        db = client[name]
        db["candidates"].insert_many([
            {**{k: v for k, v in sub(1).items() if k != "_owner"}, "source": "ats"},
            {**{k: v for k, v in sub(2, day=15).items() if k != "_owner"}, "source": "ats"},  # next week
        ])  # fmt: skip
        db["requirements"].insert_one({"externalRef": "ats:7", **REQ["ats:7"]})
        db["submission_audits"].insert_many([
            {"submissionRef": "ats:1", "version": 1, "toReview": False, "ownerKey": "tm:12"},
            {"submissionRef": "ats:1", "version": 2, "toReview": True, "ownerKey": "tm:12"},
        ])  # fmt: skip
        st = MongoVerificationStore(db)
        batch = build_batch(st, MONDAY, "lead-1", LIVE)
        msgs = st.messages(batch["_id"])
        assert [m["submissionRef"] for m in msgs] == ["ats:1"] and msgs[0][
            "reason"
        ] == "flagged"  # latest audit
        approve_batch(st, batch["_id"], "lead-1")
        assert st.batch(batch["_id"])["status"] == "approved"
        assert {m["status"] for m in st.messages(batch["_id"])} == {"approved"}
        assert db["approvals"].find_one({"batchId": batch["_id"]})["kind"] == "verification_batch"
        assert [b["_id"] for b in st.recent_batches()] == [batch["_id"]]
    finally:
        client.drop_database(name)


def test_each_message_keeps_the_entries_it_shows_for_the_reply_comparison():
    s = store([sub(1), sub(2, servingNotice=True)], flagged={"ats:1", "ats:2"})
    b = build_batch(s, MONDAY, "lead", LIVE)
    entered = {m["submissionRef"]: m["entered"] for m in s.messages(b["_id"])}
    req = REQ["ats:7"]
    assert entered["ats:1"] == {"role": req.get("title"), "client": req.get("client"), "ctcLpa": 38,
                                "ectcLpa": 46, "noticeDays": 30, "servingNotice": False}  # fmt: skip
    assert entered["ats:2"]["noticeDays"] is None and entered["ats:2"]["servingNotice"] is True
    assert "@" not in str(entered)
