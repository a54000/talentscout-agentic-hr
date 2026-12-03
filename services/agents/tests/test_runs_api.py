"""TS-E3-06: the agents service starts runs, shows them and resumes them with decisions."""

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.agents.supervisor.runs import MemoryRunRepo, sqlite_checkpointer
from app.config import get_settings

TOKEN = "test-service-token-0123456789abcdef"  # noqa: S105 - test-only value
UC = {"budgetMaxLpa": 45, "noticeMaxDays": 30, "locations": ["Gurgaon"], "mandatorySkills": ["AWS"]}


class FakeTools:
    """Stands in for the MCP tool server: answers requirement.get."""

    def list(self):
        return [{"name": "requirement.get"}]

    def for_agent(self, agent, run_id=""):
        assert agent == "requirement"
        return self

    def call(self, name, arguments):
        assert name == "requirement.get"
        return {"constraints": UC, "openQuestions": []}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTS_SERVICE_TOKEN", TOKEN)
    get_settings.cache_clear()
    repo, saver = MemoryRunRepo(), sqlite_checkpointer(str(tmp_path / "runs.sqlite"))
    monkeypatch.setattr(main, "get_run_repo", lambda: repo)
    monkeypatch.setattr(main, "get_checkpointer", lambda: saver)
    monkeypatch.setattr(main, "get_tools", lambda: FakeTools())  # TS-E4-02: the MCP tool server
    # Stub workers never meet the objective; with the default limit of 12 steps (FR-AGT-5) such a run
    # stops before its 3rd replan. These tests are about the gate, so they allow the escalation path.
    import app.agents.supervisor.state as state

    monkeypatch.setattr(state, "MAX_ITERATIONS", 20)
    yield TestClient(main.app), repo
    get_settings.cache_clear()


def h():
    return {"X-Service-Token": TOKEN}


def test_a_run_waits_at_the_gate_then_resumes_with_decisions(client):
    c, repo = client
    started = c.post(
        "/v1/runs", json={"requirementRef": "ats:7", "constraints": UC, "startedBy": "rec-1"}, headers=h()
    )
    assert started.status_code == 201
    started_run = started.json()
    assert started_run["status"] == "running"  # TS-E3-05: the graph runs in the background
    # (TestClient runs background tasks before returning.) Stub workers find nobody, so the run
    # escalates after 3 replans and waits for a person.
    run = c.get(f"/v1/runs/{started_run['runId']}", headers=h()).json()
    assert run["status"] == "awaiting_approval" and run["pendingApproval"]["kind"] == "escalation"
    assert len(run["plan"]) == 4
    body = {
        "decidedBy": "rec-1",
        "decisions": [
            {"item": "escalation", "decision": "reject", "reason": "Keep the budget; pause the requirement"}
        ],
    }
    done = c.post(f"/v1/runs/{run['runId']}/decisions", json=body, headers=h())
    assert done.status_code == 200 and done.json()["status"] == "completed"
    assert repo.approvals[0]["decidedBy"] == "rec-1"
    again = c.post(f"/v1/runs/{run['runId']}/decisions", json=body, headers=h())
    assert again.status_code == 409


def test_bad_input_and_missing_token_are_refused(client):
    c, _ = client
    assert (
        c.post(
            "/v1/runs", json={"requirementRef": "ats:7", "constraints": UC, "startedBy": "rec-1"}
        ).status_code
        == 401
    )
    run = c.post(
        "/v1/runs", json={"requirementRef": "ats:7", "constraints": UC, "startedBy": "r"}, headers=h()
    ).json()
    no_reason = {"decidedBy": "r", "decisions": [{"item": "escalation", "decision": "reject"}]}
    assert c.post(f"/v1/runs/{run['runId']}/decisions", json=no_reason, headers=h()).status_code == 422
    assert c.get("/v1/runs/run_missing", headers=h()).status_code == 404


def test_events_arrive_in_order_and_replay_after_a_cursor(client):
    """TS-E3-05: plan, tool_call, observation, replan ... in order; a reader that reconnects with the
    last seq it saw gets exactly what it missed."""
    c, _ = client
    run_id = c.post(
        "/v1/runs", json={"requirementRef": "ats:7", "constraints": UC, "startedBy": "rec-1"}, headers=h()
    ).json()["runId"]
    page = c.get(f"/v1/runs/{run_id}/events", headers=h()).json()
    assert page["status"] == "awaiting_approval"
    items = page["items"]
    assert [e["seq"] for e in items] == list(range(1, len(items) + 1))
    types = [e["type"] for e in items]
    assert types[:3] == ["plan", "tool_call", "observation"]
    assert types.count("replan") == 3
    assert types[-3:] == ["escalation", "awaiting_approval", "status"]
    assert items[1]["data"] == {"agent": "requirement", "step": 1, "iteration": 1}
    assert items[-1]["data"] == {"status": "awaiting_approval"}

    # Reconnect after event 5: events 6.. only, same content.
    rest = c.get(f"/v1/runs/{run_id}/events?after=5", headers=h()).json()
    assert rest["items"] == items[5:]
    assert c.get(f"/v1/runs/{run_id}/events?after={page['next']}", headers=h()).json()["items"] == []

    body = {"decidedBy": "rec-1", "decisions": [{"item": "escalation", "decision": "approve"}]}
    c.post(f"/v1/runs/{run_id}/decisions", json=body, headers=h())
    after = c.get(f"/v1/runs/{run_id}/events?after={page['next']}", headers=h()).json()
    assert [e["type"] for e in after["items"]] == ["decision", "status"]
    decided = {"kind": "escalation", "decidedBy": "rec-1", "approved": 1, "rejected": 0}
    assert after["items"][0]["data"] == decided
    assert after["items"][1]["seq"] == page["next"] + 2 and after["status"] == "completed"
    assert c.get("/v1/runs/run_missing/events", headers=h()).status_code == 404


def test_a_failing_run_is_marked_failed_with_a_status_event(client, monkeypatch):
    c, repo = client
    import app.agents.supervisor.runs as runs

    def boom(*a, **k):
        raise RuntimeError("worker crashed")

    monkeypatch.setattr(runs, "_stream", boom)
    run_id = c.post(
        "/v1/runs", json={"requirementRef": "ats:7", "constraints": UC, "startedBy": "rec-1"}, headers=h()
    ).json()["runId"]
    page = c.get(f"/v1/runs/{run_id}/events", headers=h()).json()
    assert page["status"] == "failed"
    assert page["items"][-1]["data"] == {"status": "failed", "error": "RuntimeError"}


MONGO_URI = __import__("os").getenv("AGENTS_TEST_MONGO_ROOT_URI")


@pytest.mark.skipif(not MONGO_URI, reason="needs MongoDB (AGENTS_TEST_MONGO_ROOT_URI)")
def test_mongo_run_events_are_ordered_unique_and_paged():
    import uuid

    from pymongo import MongoClient
    from pymongo.errors import BulkWriteError

    from app.agents.supervisor.runs import MongoRunRepo

    client = MongoClient(MONGO_URI, tz_aware=True)
    db_name = f"ts_runs_{uuid.uuid4().hex[:8]}"
    try:
        repo = MongoRunRepo(client[db_name])
        repo.add_events([{"runId": "run_a", "seq": n, "type": "plan", "data": {}} for n in (2, 1, 3)])
        repo.add_events([{"runId": "run_b", "seq": 1, "type": "plan", "data": {}}])
        assert [e["seq"] for e in repo.events("run_a")] == [1, 2, 3]
        assert [e["seq"] for e in repo.events("run_a", after=1, limit=1)] == [2]
        assert "_id" not in repo.events("run_a")[0]
        # TS-E3-07: waiting runs, oldest first.
        from datetime import UTC, datetime, timedelta

        t0 = datetime(2026, 12, 2, tzinfo=UTC)
        for i, status in enumerate(["awaiting_approval", "completed", "awaiting_approval"]):
            repo.save({"_id": f"run_{i}", "status": status, "createdAt": t0 - timedelta(minutes=i)})
        assert [r["_id"] for r in repo.list("awaiting_approval")] == ["run_2", "run_0"]
        with pytest.raises(BulkWriteError) as dup:  # one writer per run; a repeated seq is a bug
            repo.add_events([{"runId": "run_a", "seq": 3, "type": "plan", "data": {}}])
        assert dup.value.details["writeErrors"][0]["code"] == 11000
    finally:
        client.drop_database(db_name)


def test_runs_waiting_for_a_decision_are_listed_oldest_first(client):
    """TS-E3-07: the approval screen lists waiting runs."""
    c, _ = client
    ids = [
        c.post(
            "/v1/runs", json={"requirementRef": f"ats:{n}", "constraints": UC, "startedBy": "r"}, headers=h()
        ).json()["runId"]
        for n in (7, 8)
    ]
    waiting = c.get("/v1/runs?status=awaiting_approval", headers=h()).json()["items"]
    assert [r["runId"] for r in waiting] == ids
    assert waiting[0]["pendingApproval"]["kind"] == "escalation"
    body = {"decidedBy": "r", "decisions": [{"item": "escalation", "decision": "approve"}]}
    c.post(f"/v1/runs/{ids[0]}/decisions", json=body, headers=h())
    assert [
        r["runId"] for r in c.get("/v1/runs?status=awaiting_approval", headers=h()).json()["items"]
    ] == ids[1:]
    assert c.get("/v1/runs?status=nonsense", headers=h()).status_code == 422
    assert c.get("/v1/runs?status=completed").status_code == 401
