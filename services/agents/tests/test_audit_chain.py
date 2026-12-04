"""TS-E5-07 (FR-OBS-1, KPI-6): run events form a hash chain, so a change made directly in the
database is reported by the integrity endpoint; and every graph step of a finished run has its event."""

import os
from datetime import UTC, datetime

import pytest

from app.audit.chain import GENESIS, completeness, seal, verify
from tests.test_runs_api import UC, client, h  # noqa: F401 - `client` is a fixture


def finished_run(c):
    run_id = c.post(
        "/v1/runs", json={"requirementRef": "ats:7", "constraints": UC, "startedBy": "rec-1"}, headers=h()
    ).json()["runId"]
    body = {"decidedBy": "rec-1", "decisions": [{"item": "escalation", "decision": "approve"}]}
    assert c.post(f"/v1/runs/{run_id}/decisions", json=body, headers=h()).json()["status"] == "completed"
    return run_id


def stored(repo, run_id):
    return [e for e in repo.run_events if e["runId"] == run_id]


def test_a_finished_run_verifies_and_every_step_has_its_event(client):  # noqa: F811
    c, repo = client
    run_id = finished_run(c)
    out = c.get(f"/v1/runs/{run_id}/integrity", headers=h()).json()
    chain, comp = out["chain"], out["completeness"]
    assert chain["ok"] is True and chain["events"] == len(stored(repo, run_id))
    assert chain["head"] == repo.get(run_id)["eventHash"]
    assert comp["ok"] and comp["traceability"] == 1.0 and comp["stepsWithoutEvent"] == []
    assert comp["expected"] >= 12  # plan, 4+ steps x (tool_call, observation), 3 replans, escalation ...
    assert c.get("/v1/runs/run_missing/integrity", headers=h()).status_code == 404


@pytest.mark.parametrize("tamper", ["edit_data", "edit_type", "delete_middle", "delete_last", "insert"])
def test_a_change_made_in_the_database_breaks_the_chain(client, tamper):  # noqa: F811
    c, repo = client
    run_id = finished_run(c)
    events = stored(repo, run_id)
    target = events[3]
    if tamper == "edit_data":
        target["data"] = {**target["data"], "qualified": 99}
    elif tamper == "edit_type":
        target["type"] = "observation" if target["type"] != "observation" else "tool_call"
    elif tamper == "delete_middle":
        repo.run_events.remove(target)
    elif tamper == "delete_last":
        repo.run_events.remove(events[-1])
    else:  # a forged event slipped in, re-sealed with the previous hash, and seqs renumbered
        forged = seal({"runId": run_id, "seq": 4, "type": "decision", "at": datetime.now(UTC),
                       "data": {"approved": 9}}, events[2]["hash"])  # fmt: skip
        for e in events[3:]:
            e["seq"] += 1
        repo.run_events.append(forged)
    chain = c.get(f"/v1/runs/{run_id}/integrity", headers=h()).json()["chain"]
    assert chain["ok"] is False and chain["reason"]
    assert chain["brokenAt"] == (len(events) if tamper == "delete_last" else 4 if tamper != "insert" else 5)


def test_dropping_a_steps_events_shows_in_completeness():
    run = {"iterations": 2, "replans": 0, "plan": [1], "status": "completed"}
    events = [{"type": "plan"}, {"type": "tool_call", "data": {"iteration": 1}}, {"type": "observation"},
              {"type": "status"}]  # fmt: skip
    out = completeness(run, events)
    assert not out["ok"] and out["stepsWithoutEvent"] == [2]
    assert out["missing"] == {"tool_call": 1, "observation": 1} and out["traceability"] == 0.6667


def test_events_from_before_the_chain_are_reported_unchained_not_broken():
    old = [{"seq": 1, "type": "plan", "data": {}}, {"seq": 2, "type": "status", "data": {}}]
    assert verify({"eventSeq": 2}, old)["ok"] is None
    assert verify({}, [])["ok"] is True


def test_naive_datetimes_read_back_from_mongo_hash_the_same():
    at = datetime(2026, 12, 4, 10, 0, 0, 123000, tzinfo=UTC)
    e = seal({"runId": "r", "seq": 1, "type": "plan", "at": at, "data": {}}, None)
    back = {**e, "at": at.replace(tzinfo=None)}
    assert e["prevHash"] == GENESIS and verify({"eventSeq": 1, "eventHash": e["hash"]}, [back])["ok"]


MONGO_URI = os.getenv("AGENTS_TEST_MONGO_ROOT_URI")


@pytest.mark.skipif(not MONGO_URI, reason="needs the local MongoDB (AGENTS_TEST_MONGO_ROOT_URI)")
def test_a_mongo_round_trip_verifies_and_an_update_in_the_db_is_caught():
    from pymongo import MongoClient

    from app.agents.supervisor.runs import EventLog, MongoRunRepo

    db = MongoClient(MONGO_URI)[f"ts_chain_{os.getpid()}"]
    try:
        repo = MongoRunRepo(db)
        run = {"_id": "run_chain", "status": "running"}
        repo.col.insert_one(dict(run))
        log = EventLog(repo, run)
        for i in range(3):
            log.emit("tool_call", agent="sourcing", step=1, iteration=i + 1)
        assert verify(run, repo.events("run_chain"))["ok"] is True
        db["run_events"].update_one({"runId": "run_chain", "seq": 2}, {"$set": {"data.agent": "outreach"}})
        assert verify(run, repo.events("run_chain"))["brokenAt"] == 2
    finally:
        db.client.drop_database(db.name)
