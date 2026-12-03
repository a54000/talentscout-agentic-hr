"""TS-E4-04 (FR-AGT-9, NFR-4): a run cut off by a crash resumes from its last checkpoint when the
agents service starts again; finished steps are not redone."""

import pytest

from app.agents.supervisor.runs import (
    MemoryRunRepo,
    create_run,
    execute_run,
    recover_runs,
    sqlite_checkpointer,
)
from tests.test_supervisor_graph import UC001


class Killed(BaseException):
    """Stands in for the process being killed (not an Exception: nothing in the run catches it)."""


def workers(log, kill_sourcing_once=True):
    def requirement(state):
        log.append("requirement")
        return {"summary": "requirement: brief confirmed"}

    def sourcing(state):
        log.append("sourcing")
        if kill_sourcing_once and log.count("sourcing") == 1:
            raise Killed()
        return {"summary": "sourcing: searched"}

    return {"requirement": requirement, "sourcing": sourcing}


def test_a_run_killed_mid_step_resumes_from_its_last_checkpoint_after_a_restart(tmp_path):
    path = str(tmp_path / "runs.sqlite")
    repo, steps = MemoryRunRepo(), []
    run = create_run(UC001, repo, "rec-1")
    with pytest.raises(Killed):
        execute_run(run, repo, workers=workers(steps), checkpointer=sqlite_checkpointer(path))
    assert repo.get(run["_id"])["status"] == "running"  # what a killed process leaves behind
    assert steps == ["requirement", "sourcing"]

    # The service starts again: a new process, a new connection to the same checkpoint file.
    resumed = recover_runs(repo, sqlite_checkpointer(path), workers=workers(steps, kill_sourcing_once=False))
    assert resumed == [run["_id"]]
    after = repo.get(run["_id"])
    assert after["status"] == "awaiting_approval"  # it went on to the end (an escalation here)
    assert steps.count("requirement") == 1  # the finished step was not redone
    assert steps[:3] == ["requirement", "sourcing", "sourcing"]  # only the interrupted step ran again

    events = repo.events(run["_id"])
    assert [e["seq"] for e in events] == list(range(1, len(events) + 1))  # one unbroken event log
    resumed_events = [e for e in events if e["type"] == "status" and e["data"].get("status") == "resumed"]
    assert resumed_events and resumed_events[0]["data"]["fromCheckpoint"] is True


def test_runs_that_are_not_running_are_left_alone(tmp_path):
    repo = MemoryRunRepo()
    saver = sqlite_checkpointer(str(tmp_path / "runs.sqlite"))
    run = create_run(UC001, repo, "rec-1")
    execute_run(run, repo, checkpointer=saver)  # waits at the gate
    assert repo.get(run["_id"])["status"] == "awaiting_approval"
    assert recover_runs(repo, saver) == []


def test_a_run_cut_off_before_its_first_checkpoint_starts_over(tmp_path):
    repo = MemoryRunRepo()
    run = create_run(UC001, repo, "rec-1")  # created, then the process died before the graph ran
    assert recover_runs(repo, sqlite_checkpointer(str(tmp_path / "runs.sqlite"))) == [run["_id"]]
    assert repo.get(run["_id"])["status"] == "awaiting_approval"
