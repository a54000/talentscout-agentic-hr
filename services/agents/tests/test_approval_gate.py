"""TS-E3-06: the run pauses at the approval gate and resumes with a recruiter's decisions."""

import pytest

from app.agents.supervisor.runs import (
    InvalidDecisions,
    MemoryRunRepo,
    RunNotWaiting,
    resume_run,
    sqlite_checkpointer,
    start_run,
)
from tests.test_supervisor_graph import UC001, finds

DECISIONS = [
    {"item": "ats:101", "decision": "approve", "reason": ""},
    {"item": "ats:102", "decision": "reject", "reason": "Notice period 90 days, client needs 30"},
]


def test_a_shortlist_interrupts_the_graph_until_the_recruiter_decides(tmp_path):
    repo, db = MemoryRunRepo(), str(tmp_path / "runs.sqlite")
    run = start_run(UC001, repo, "rec-1", workers={"quality": finds(5)}, checkpointer=sqlite_checkpointer(db))
    assert run["status"] == "awaiting_approval"
    assert run["pendingApproval"] == {
        "kind": "shortlist",
        "run_id": run["_id"],
        "escalation": None,
        "qualified": 5,
    }
    assert "endedAt" not in run and repo.approvals == []


def test_decisions_resume_the_run_and_store_an_approval_with_user_and_time(tmp_path):
    repo, db = MemoryRunRepo(), str(tmp_path / "runs.sqlite")
    run = start_run(UC001, repo, "rec-1", workers={"quality": finds(5)}, checkpointer=sqlite_checkpointer(db))
    # A new checkpointer on the same file: as after a restart of the agents service.
    done = resume_run(
        run["_id"], DECISIONS, "rec-1", repo, sqlite_checkpointer(db), workers={"quality": finds(5)}
    )
    assert done["status"] == "completed" and done["pendingApproval"] is None and done["endedAt"]
    assert done["decision"]["kind"] == "shortlist" and done["decision"]["decidedBy"] == "rec-1"
    (approval,) = repo.approvals
    assert approval["runId"] == run["_id"] and approval["decidedBy"] == "rec-1" and approval["createdAt"]
    assert [d["decision"] for d in approval["decisions"]] == ["approve", "reject"]
    with pytest.raises(RunNotWaiting):  # decided once; a second submission is refused
        resume_run(run["_id"], DECISIONS, "rec-1", repo, sqlite_checkpointer(db))


def test_an_escalation_waits_at_the_same_gate(tmp_path):
    repo, db = MemoryRunRepo(), str(tmp_path / "runs.sqlite")
    run = start_run(UC001, repo, "rec-1", workers={"quality": finds(2)}, checkpointer=sqlite_checkpointer(db))
    assert run["pendingApproval"]["kind"] == "escalation"
    assert run["pendingApproval"]["escalation"] == "objective not met after 3 replans"
    done = resume_run(
        run["_id"],
        [{"item": "escalation", "decision": "approve", "reason": "Widen the search to Noida"}],
        "rec-1",
        repo,
        sqlite_checkpointer(db),
    )
    assert done["status"] == "completed" and repo.approvals[0]["kind"] == "escalation"


@pytest.mark.parametrize(
    "bad", [[], [{"item": "ats:1", "decision": "maybe"}], [{"item": "ats:1", "decision": "reject"}]]
)
def test_decisions_are_checked_and_a_rejection_needs_a_reason(tmp_path, bad):
    repo, db = MemoryRunRepo(), str(tmp_path / "runs.sqlite")
    run = start_run(UC001, repo, "rec-1", workers={"quality": finds(5)}, checkpointer=sqlite_checkpointer(db))
    with pytest.raises(InvalidDecisions):
        resume_run(run["_id"], bad, "rec-1", repo, sqlite_checkpointer(db))
    assert repo.approvals == [] and repo.get(run["_id"])["status"] == "awaiting_approval"
