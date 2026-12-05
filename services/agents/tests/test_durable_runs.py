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


def test_a_step_that_runs_again_sends_the_same_idempotency_keys():
    from app.agents.supervisor.workers import step_session

    sent = []

    class Tools:
        def for_agent(self, agent, run_id=""):
            return self

        def call(self, name, args):
            sent.append(args.get("idempotencyKey"))
            return {}

    state = {"run_id": "run_20261203080000_0a1b2c3d", "iterations": 12}
    for _attempt in range(2):  # the first attempt was cut off; the resumed run repeats the step
        session = step_session(Tools(), "supervisor", state)
        session.call("shortlist.finalise", {"approvalId": "apr_x"})
        session.call("requirement.get", {"requirementRef": "ats:7"})  # reads carry no key
    key = "run_20261203080000_0a1b2c3d:13:shortlist.finalise:1"
    assert sent == [key, None, key, None]


def test_recovery_leaves_alone_a_run_started_after_this_process_started(tmp_path):
    """TS-E6-07 drill finding: the recovery thread must not run a new run a second time."""
    from datetime import UTC, datetime, timedelta

    path = str(tmp_path / "runs.sqlite")
    repo, steps = MemoryRunRepo(), []
    old = create_run(UC001, repo, "rec-1")
    with pytest.raises(Killed):
        execute_run(old, repo, workers=workers(steps), checkpointer=sqlite_checkpointer(path))
    started = datetime.now(UTC)
    new = create_run(UC001, repo, "rec-1")  # started on the new process, already being executed
    new["createdAt"] = started + timedelta(seconds=1)
    new["status"] = "running"
    repo.save(new)
    resumed = recover_runs(repo, sqlite_checkpointer(path), workers=workers(steps, kill_sourcing_once=False),
                           started_before=started)  # fmt: skip
    assert resumed == [old["_id"]]
    assert repo.events(new["_id"]) == []
