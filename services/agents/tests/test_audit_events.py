"""TS-E1-06: audit events for agent runs, append-only in MongoDB."""

import json
import os
import uuid

import pytest
from fastapi.testclient import TestClient

from app.agents.requirement.agent import analyse
from app.audit.events import Audit, AuditUnavailable, MemoryAuditSink, MongoAuditSink, new_run_id
from tests.test_requirement_agent import UC001, ScriptedOllama, good_answer, router_with


def test_an_analysis_records_model_calls_and_the_outcome_with_metadata_only():
    sink = MemoryAuditSink()
    audit = Audit(sink, new_run_id(), "agent:requirement")
    fake = ScriptedOllama(["not json", good_answer(UC001)])
    out = analyse(UC001["text"], router_with(fake), audit=audit)
    assert out.run_id == audit.run_id
    kinds = [(e["type"], e["data"].get("kind")) for e in sink.events]
    assert kinds == [("model_call", None), ("observation", "validation_failed"), ("model_call", None),
                     ("observation", "outcome")]  # fmt: skip
    call = sink.events[0]["data"]
    assert {"model", "route", "tokensIn", "tokensOut", "latencyS", "promptVersion"} <= set(call)
    assert call["model"] == "qwen3:8b" and call["route"] == "local" and call["pii"] is False
    assert sink.events[-1]["data"]["status"] == "analysed"
    # No JD or reply text in any event.
    blob = json.dumps(sink.events, default=str)
    assert "Investment bank" not in blob and "not json" not in blob


def test_needs_human_is_recorded_too():
    sink = MemoryAuditSink()
    analyse(
        UC001["text"], router_with(ScriptedOllama(["{}"] * 3)), audit=Audit(sink, "r", "agent:requirement")
    )
    assert sink.events[-1]["data"] == {"kind": "outcome", "status": "needs_human", "attempts": 3}


def test_no_audit_log_means_no_analysis():
    class Broken:
        def write(self, event):
            raise ConnectionError("mongo down")

    fake = ScriptedOllama([good_answer(UC001)])
    with pytest.raises(AuditUnavailable):
        analyse(UC001["text"], router_with(fake), audit=Audit(Broken(), "r", "agent:requirement"))


def test_endpoint_returns_503_when_the_audit_log_is_unavailable(monkeypatch):
    from app import main
    from app.config import get_settings

    monkeypatch.setenv("AGENTS_SERVICE_TOKEN", "t" * 32)
    get_settings.cache_clear()

    def unavailable():
        raise AuditUnavailable("down")

    monkeypatch.setattr(main, "get_audit_sink", unavailable)
    monkeypatch.setattr(main, "get_router", lambda: router_with(ScriptedOllama([good_answer(UC001)])))
    try:
        res = TestClient(main.app).post(
            "/v1/requirements/analyse", json={"jdText": UC001["text"]}, headers={"X-Service-Token": "t" * 32}
        )
        assert res.status_code == 503
    finally:
        get_settings.cache_clear()


ROOT_URI = os.getenv("AGENTS_TEST_MONGO_ROOT_URI")


@pytest.mark.skipif(not ROOT_URI, reason="needs a MongoDB with authentication (AGENTS_TEST_MONGO_ROOT_URI)")
def test_the_app_user_cannot_change_or_delete_audit_events():
    from pymongo import MongoClient
    from pymongo.errors import OperationFailure

    from app.db.setup import ensure

    password = uuid.uuid4().hex
    root = MongoClient(ROOT_URI)
    ensure(root, password)
    ensure(root, password)  # idempotent
    host = ROOT_URI.split("@", 1)[1]
    app_uri = f"mongodb://talentscout_app:{password}@{host}"
    sink = MongoAuditSink(app_uri)
    run = new_run_id()
    analyse(
        UC001["text"],
        router_with(ScriptedOllama([good_answer(UC001)])),
        audit=Audit(sink, run, "agent:requirement"),
    )
    events = MongoClient(app_uri).talentscout_audit.audit_events
    assert events.count_documents({"runId": run}) == 2  # model_call + outcome
    for change in (
        lambda: events.update_one({"runId": run}, {"$set": {"type": "edited"}}),
        lambda: events.replace_one({"runId": run}, {"runId": run}),
        lambda: events.delete_many({"runId": run}),
        lambda: events.drop(),
    ):
        with pytest.raises(OperationFailure) as denied:
            change()
        assert denied.value.code == 13  # Unauthorized
    # The same user can still work normally in the app database.
    app_db = MongoClient(app_uri).talentscout
    app_db.requirements.update_one({"_probe": run}, {"$set": {"x": 1}}, upsert=True)
    app_db.requirements.delete_many({"_probe": run})
