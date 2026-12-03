"""TS-E5-04 (FR-AGT-5): hard limits end a run as `stopped_limit` with a partial result: at most 13
agent steps (PO decision 2026-12-03: room for 3 replans), 5 tool calls per step, 10 minutes of
work, and a token budget."""

import time

from app.agents.supervisor.graph import breached_limit
from app.agents.supervisor.runs import (
    MemoryRunRepo,
    create_run,
    execute_run,
    retry_run,
    sqlite_checkpointer,
    start_run,
)
from app.agents.supervisor.state import MAX_ITERATIONS, LimitExceeded
from app.agents.supervisor.workers import CountedTools
from tests.test_supervisor_graph import UC001, finds


def test_with_the_default_limit_an_unmet_objective_escalates_after_3_replans():
    run = start_run(UC001, MemoryRunRepo(), started_by="u1", workers={"quality": finds(2)})
    assert MAX_ITERATIONS == 13
    assert run["status"] == "awaiting_approval" and run["iterations"] == 13  # 4 + 3 replans x 3
    assert run["escalation"] == "objective not met after 3 replans"


def test_a_run_that_reaches_the_step_limit_stops_with_a_partial_result():
    repo = MemoryRunRepo()
    run = start_run(UC001, repo, started_by="u1", workers={"quality": finds(2)}, limits={"maxIterations": 12})
    assert run["status"] == "stopped_limit" and run["iterations"] == 12
    assert run["limit"] == "iteration limit: 12 agent steps"
    assert run["partialResult"]["qualified"] == 2 and run["partialResult"]["steps"] == 12
    assert len(run["partialResult"]["observations"]) == 12
    assert run.get("pendingApproval") is None and run["endedAt"]  # ended, not waiting for a person
    types = [e["type"] for e in repo.events(run["_id"])]
    assert types[-2:] == ["limit", "status"]
    assert repo.events(run["_id"])[-1]["data"] == {"status": "stopped_limit"}


def test_a_run_over_its_token_budget_stops():
    def hungry(state):
        return {"summary": "used the model", "tokens": 3000}

    run = start_run(UC001, MemoryRunRepo(), started_by="u1", workers={"requirement": hungry},
                    limits={"tokenBudget": 2000})  # fmt: skip
    assert run["status"] == "stopped_limit" and run["limit"] == "token budget: 3000 of 2000 tokens used"
    assert run["tokens"] == 3000 and run["iterations"] == 1


def test_more_than_5_tool_calls_in_one_step_stops_the_run():
    class Tools:
        def call(self, name, args):
            return {}

    counted = CountedTools(Tools(), limit=5)
    for _ in range(5):
        counted.call("requirement.get", {})
    try:
        counted.call("requirement.get", {})
        raise AssertionError("the 6th call should have been refused")
    except LimitExceeded as exc:
        assert str(exc) == "more than 5 tool calls in one step"

    def loops(state):
        session = CountedTools(Tools(), limit=5)
        while True:
            session.call("candidates.get", {})

    run = start_run(UC001, MemoryRunRepo(), started_by="u1", workers={"sourcing": loops})
    assert run["status"] == "stopped_limit"
    assert run["limit"] == "sourcing: more than 5 tool calls in one step"


def test_the_time_limit_counts_working_time_only():
    assert (
        breached_limit({"deadline": 100.0, "limits": {"maxSeconds": 600}}, now=101.0)
        == "time limit: 600 seconds of work"
    )
    assert breached_limit({"deadline": 100.0}, now=99.0) is None

    # A run that paused (tool server down) gets a fresh deadline when retried.
    from app.mcp.client import ToolsUnavailable

    class Down:
        def for_agent(self, *a):
            return self

        def call(self, *a):
            raise ToolsUnavailable("down")

    from app.agents.supervisor.workers import default_workers

    repo, saver = MemoryRunRepo(), sqlite_checkpointer(":memory:")
    run = create_run(UC001, repo, "u1")
    assert execute_run(run, repo, workers=default_workers(Down()), checkpointer=saver,
                       limits={"maxSeconds": 1})["status"] == "paused"  # fmt: skip
    time.sleep(1.2)  # longer than the whole time limit, spent paused

    class Up(Down):
        def call(self, *a):
            return {"constraints": {"mandatorySkills": ["AWS"]}}

    again = retry_run(run["_id"], repo, saver, workers=default_workers(Up()))
    assert again["status"] != "stopped_limit" or not again["limit"].startswith("time limit")
