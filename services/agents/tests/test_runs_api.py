"""TS-E3-06: the agents service starts runs, shows them and resumes them with decisions."""

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.agents.supervisor.runs import MemoryRunRepo, sqlite_checkpointer
from app.config import get_settings

TOKEN = "test-service-token-0123456789abcdef"  # noqa: S105 - test-only value
UC = {"budgetMaxLpa": 45, "noticeMaxDays": 30, "locations": ["Gurgaon"], "mandatorySkills": ["AWS"]}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTS_SERVICE_TOKEN", TOKEN)
    get_settings.cache_clear()
    repo, saver = MemoryRunRepo(), sqlite_checkpointer(str(tmp_path / "runs.sqlite"))
    monkeypatch.setattr(main, "get_run_repo", lambda: repo)
    monkeypatch.setattr(main, "get_checkpointer", lambda: saver)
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
    run = started.json()
    # Stub workers find nobody, so the run escalates after 3 replans and waits for a person.
    assert run["status"] == "awaiting_approval" and run["pendingApproval"]["kind"] == "escalation"
    assert len(run["plan"]) == 4
    assert c.get(f"/v1/runs/{run['runId']}", headers=h()).json()["status"] == "awaiting_approval"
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
