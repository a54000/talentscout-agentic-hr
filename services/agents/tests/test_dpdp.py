"""TS-E5-10 (NFR-2, DPDP Act 2023): erasure on request and retention purges. An erased candidate
is not copied back from the ATS by the next sync."""

from datetime import UTC, datetime

from app.audit.events import MemoryAuditSink
from app.connector.store import MemoryStore
from app.connector.sync import sync_once
from app.privacy.dpdp import erase, may_import, purge_expired, retention_until
from tests.test_connector_mapping import ROW, FakeSource


def ats(updated="2026-11-01 10:00:00"):
    return FakeSource({
        "requirements": {7: {"id": 7, "title": "Java Developer"}},
        "candidates": {1: {**ROW, "id": 1, "requirement_id": 7, "updated_at": updated},
                       2: {**ROW, "id": 2, "requirement_id": 7, "updated_at": updated}},
    })  # fmt: skip


def test_an_erasure_deletes_every_copy_is_logged_and_survives_the_next_sync():
    store, src, sink = MemoryStore(), ats(), MemoryAuditSink()
    sync_once(src, store)
    store.chunks["ats:1"] = {"c1": {"text": "masked", "embedding": [0.1]}}
    store.audits.append({"submissionRef": "ats:1", "version": 1})

    record = erase(store, "ats:1", "request", "user:admin-1", sink)
    assert 1 not in store.docs["candidates"] and "ats:1" not in store.chunks
    assert all(a["submissionRef"] != "ats:1" for a in store.audits)
    assert record["counts"] == {"candidates": 1, "resume_chunks": 1, "submission_audits": 1}
    assert sink.events[0]["type"] == "erasure" and sink.events[0]["data"]["reason"] == "request"
    assert "Test Candidate" not in str(sink.events) and "Test Candidate" not in str(record)  # counts only

    # The ATS still has the candidate (the ATS deletes on its own procedure): not copied back,
    # even when the ATS row changes.
    stats = sync_once(src, store)
    assert 1 not in store.docs["candidates"] and 2 in store.docs["candidates"]
    assert stats["candidates"]["erasedNotCopied"] == 1
    src.rows["candidates"][1] = {**src.rows["candidates"][1], "status": "Interviewed"}
    sync_once(src, store)
    assert 1 not in store.docs["candidates"]


def test_retention_is_12_months_after_the_last_ats_activity_and_expired_records_are_purged():
    store, sink = MemoryStore(), MemoryAuditSink()
    sync_once(ats(updated="2025-10-01 09:00:00"), store)  # over a year ago
    until = store.docs["candidates"][1]["retentionUntil"]
    assert until == datetime(2026, 10, 1, 9, 0, tzinfo=UTC)

    assert purge_expired(store, now=datetime(2026, 12, 3, tzinfo=UTC), audit_sink=sink) == 2
    assert store.docs["candidates"] == {}
    assert {e["data"]["reason"] for e in sink.events} == {"retention"}
    assert purge_expired(store, now=datetime(2026, 12, 3, tzinfo=UTC)) == 0


def test_after_a_retention_purge_only_new_ats_activity_brings_a_candidate_back():
    store = MemoryStore()
    src = ats(updated="2025-10-01 09:00:00")
    sync_once(src, store)
    purge_expired(store, now=datetime(2026, 12, 3, tzinfo=UTC))
    sync_once(src, store)  # nothing changed in the ATS: stays purged
    assert store.docs["candidates"] == {}
    src.rows["candidates"][1] = {
        **src.rows["candidates"][1],
        "updated_at": "2026-12-02 10:00:00",
    }  # new activity
    sync_once(src, store)
    assert list(store.docs["candidates"]) == [1]


def test_import_rules():
    assert may_import(None, "h1")
    assert not may_import({"reason": "request", "sourceHash": "h1"}, "h2")  # never after a request
    assert not may_import({"reason": "retention", "sourceHash": "h1"}, "h1")
    assert may_import({"reason": "retention", "sourceHash": "h1"}, "h2")
    assert retention_until({}) is None
    assert retention_until({"atsCreatedAt": "2026-01-01 00:00:00"}, days=30) == datetime(
        2026, 1, 31, tzinfo=UTC
    )
    assert retention_until({"atsUpdatedAt": "not a date"}) is None


def test_an_unknown_reason_is_refused():
    import pytest

    with pytest.raises(ValueError):
        erase(MemoryStore(), "ats:1", "because", "user:x")


def test_the_erasure_endpoint_needs_the_service_token_and_records_who_asked(monkeypatch):
    from fastapi.testclient import TestClient

    import app.main as main
    from app.config import get_settings

    monkeypatch.setenv("AGENTS_SERVICE_TOKEN", "test-service-token-0123456789abcdef")
    get_settings.cache_clear()
    store, sink = MemoryStore(), MemoryAuditSink()
    sync_once(ats(), store)
    monkeypatch.setattr(main, "get_privacy_store", lambda: store)
    monkeypatch.setattr(main, "get_audit_sink", lambda: sink)
    client = TestClient(main.app)
    body = {"candidateRef": "ats:1", "requestedBy": "admin-1"}
    assert client.post("/v1/privacy/erasures", json=body).status_code == 401
    res = client.post(
        "/v1/privacy/erasures", json=body, headers={"X-Service-Token": "test-service-token-0123456789abcdef"}
    )
    assert res.status_code == 201 and res.json()["counts"]["candidates"] == 1
    assert store.erasures()["ats:1"]["by"] == "user:admin-1"
    assert sink.events[0]["actor"] == "user:admin-1"
    get_settings.cache_clear()
