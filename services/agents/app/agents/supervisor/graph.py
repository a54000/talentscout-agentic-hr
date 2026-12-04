"""Supervisor graph (TS-E3-01; ADR-0002, LLD section 4).

  supervisor ──route_next──► requirement | sourcing | screening | quality ──► supervisor
       └────────────────────► replan (back to supervisor) | escalate | approval ──► END

`route_next(state)` decides from the state only (deterministic, testable):
  - a worker broke the frozen constraints, or the run hit its iteration limit  -> escalate
  - the plan has a next step                                                   -> that step's agent
  - the plan is done and the objective is met                                  -> approval
  - the objective is not met and replans < MAX_REPLANS                          -> replan
  - otherwise                                                                   -> escalate
Bottleneck diagnosis and replanning strategies are TS-E3-02. The approval gate (TS-E3-06) pauses
the run with `interrupt()` for a shortlist and for an escalation; a recruiter's decisions resume it.
Workers here are injected callables, so each story replaces one without touching the graph.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

# LangChain's own cloud tracing must never switch on: run data stays on HR Guru hardware (BR-4).
# Tracing goes to the project's own observability stack instead (TS-E5-03).
for _var in ("LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2"):
    os.environ[_var] = "false"

from langgraph.graph import END, START, StateGraph  # noqa: E402
from langgraph.types import interrupt  # noqa: E402

from app.agents.supervisor.state import (  # noqa: E402
    MAX_REPLANS,
    FrozenConstraints,
    LimitExceeded,
    PlanStep,
    RunState,
    default_limits,
)

WORKERS = ("requirement", "sourcing", "screening", "quality")
Worker = Callable[[RunState], dict[str, Any]]


class ConstraintViolation(RuntimeError):
    pass


def make_plan(constraints: FrozenConstraints, target: int) -> list[dict[str, Any]]:
    """The supervisor's plan for a sourcing run (FR-AGT-2): ordered steps, each with its agent and a
    success criterion that can be checked from the state."""
    skills = ", ".join(constraints.mandatory_skills) or "the mandatory skills"
    steps = [
        PlanStep(
            step=1,
            agent="requirement",
            goal="Confirm the brief: mandatory skills and hiring constraints",
            success_criterion="skills, experience, budget, notice and location are all set",
        ),
        PlanStep(
            step=2,
            agent="sourcing",
            goal="Find candidates that meet every mandatory constraint",
            success_criterion=f"at least {target} candidates within experience, budget, notice and location",
        ),
        PlanStep(
            step=3,
            agent="screening",
            goal=f"Check {skills} against each candidate's CV",
            success_criterion="every mandatory skill has a verdict with a CV quote, or unknown",
        ),
        PlanStep(
            step=4,
            agent="quality",
            goal="Verify the evidence and the constraints before the shortlist",
            success_criterion=f"at least {target} candidates with all mandatory skills met and no flags",
        ),
    ]
    return [s.model_dump() for s in steps]


def breached_limit(state: RunState, now: float | None = None) -> str | None:
    """FR-AGT-5: which hard limit, if any, the run has reached (TS-E5-04)."""
    import time

    limits = {**default_limits(), **(state.get("limits") or {})}
    if state.get("limit"):
        return state["limit"]
    if state.get("iterations", 0) >= limits["maxIterations"]:
        return f"iteration limit: {limits['maxIterations']} agent steps"
    if state.get("tokens", 0) > limits["tokenBudget"]:
        return f"token budget: {state.get('tokens', 0)} of {limits['tokenBudget']} tokens used"
    deadline = state.get("deadline")
    if deadline and (now if now is not None else time.time()) > deadline:
        return f"time limit: {limits['maxSeconds']} seconds of work"
    return None


def route_next(state: RunState) -> str:
    if state.get("escalation"):
        return "escalate"
    if state.get(
        "limit"
    ):  # a step broke a limit itself (e.g. too many tool calls): its result is not trusted
        return "stop"
    plan, i = state.get("plan") or [], state.get("step_index", 0)
    if i < len(plan):
        nxt = plan[i]["agent"]
    elif state.get("qualified", 0) >= state.get("target_shortlist", 1):
        return "approval"
    else:
        nxt = "replan" if state.get("replans", 0) < MAX_REPLANS else "escalate"
    # FR-AGT-5 limits stop further work; a finished plan still reaches its approval or escalation.
    if nxt != "escalate" and breached_limit(state):
        return "stop"
    return nxt


def _supervisor(state: RunState) -> dict[str, Any]:
    if state.get("plan"):
        return {}
    constraints = FrozenConstraints(**state["constraints"])
    return {
        "plan": make_plan(constraints, state.get("target_shortlist", 5)),
        "step_index": 0,
        "status": "running",
    }


def _replan(state: RunState) -> dict[str, Any]:
    """Placeholder until TS-E3-02 (bottleneck strategies): run the sourcing-onwards steps again."""
    return {"step_index": 1, "replans": state.get("replans", 0) + 1}


def _escalate(state: RunState) -> dict[str, Any]:
    reason = state.get("escalation") or f"objective not met after {state.get('replans', 0)} replans"
    return {"status": "escalated", "escalation": reason}


def _stop(state: RunState) -> dict[str, Any]:
    """FR-AGT-5: a hard limit ends the run, keeping what it found so far (no approval: nothing to approve)."""
    return {
        "status": "stopped_limit",
        "limit": breached_limit(state),
        "partial": {
            "qualified": state.get("qualified", 0),
            "steps": state.get("iterations", 0),
            "replans": state.get("replans", 0),
            "tokens": state.get("tokens", 0),
            "observations": state.get("observations") or [],
        },
    }


def _approval(state: RunState) -> dict[str, Any]:
    """The human gate (FR-AGT-8, BR-1): the run stops here until a recruiter decides. On resume,
    `interrupt()` returns their decisions; nothing after this node runs without them."""
    kind = "escalation" if state.get("escalation") else "shortlist"
    answer = interrupt({"kind": kind, "run_id": state.get("run_id"), "escalation": state.get("escalation"),
                        "qualified": state.get("qualified", 0)})  # fmt: skip
    return {"status": "completed", "decision": {"kind": kind, **(answer or {})}}


def _guarded(name: str, worker: Worker) -> Callable[[RunState], dict[str, Any]]:
    """Runs a worker, then proves the frozen constraints are unchanged (FR-AGT-4a, BR-2)."""

    def node(state: RunState) -> dict[str, Any]:
        try:
            update = dict(worker(state) or {})
        except LimitExceeded as exc:  # e.g. too many tool calls in this step (FR-AGT-5)
            update = {"limit": f"{name}: {exc}", "summary": f"{name}: stopped ({exc})"}
        changed = "constraints" in update or "constraints_fingerprint" in update
        if (
            not changed
            and FrozenConstraints(**state["constraints"]).fingerprint() != state["constraints_fingerprint"]
        ):
            changed = True
        if changed:
            update = {"escalation": f"{name} tried to change the mandatory constraints"}
        # memories: TS-E4-05 (FR-MEM-3); funnel and found refs: TS-E2-05. Never CV text.
        keep = ("qualified", "summary", "memories", "roleFamily", "funnel", "found")
        observation = {"agent": name, **{k: v for k, v in update.items() if k in keep}}
        for k in ("memories", "roleFamily", "funnel", "found"):
            update.pop(k, None)
        used = update.pop("tokens", 0)
        return {
            **update,
            "tokens": state.get("tokens", 0) + (used if isinstance(used, int) and used > 0 else 0),
            "step_index": state.get("step_index", 0) + 1,
            "iterations": state.get("iterations", 0) + 1,
            "observations": [*(state.get("observations") or []), observation],
        }

    return node


def stub_worker(name: str) -> Worker:
    def worker(state: RunState) -> dict[str, Any]:
        return {"summary": f"{name}: not built yet"}

    return worker


def _remember(worker: Worker | None) -> Callable[[RunState], dict[str, Any]]:
    """TS-E4-05: after the gate, save the recruiter's rejection reasons as feedback memory."""

    def node(state: RunState) -> dict[str, Any]:
        return dict(worker(state) or {}) if worker else {}

    return node


def build_graph(workers: dict[str, Worker] | None = None, checkpointer: Any = None):
    remember = (workers or {}).get("remember")
    workers = {name: (workers or {}).get(name) or stub_worker(name) for name in WORKERS}
    g = StateGraph(RunState)
    g.add_node("supervisor", _supervisor)
    for name in WORKERS:
        g.add_node(name, _guarded(name, workers[name]))
        g.add_edge(name, "supervisor")
    g.add_node("replan", _replan)
    g.add_node("escalate", _escalate)
    g.add_node("approval", _approval)
    g.add_node("stop", _stop)
    g.add_node("remember", _remember(remember))
    g.add_edge(START, "supervisor")
    g.add_conditional_edges(
        "supervisor",
        route_next,
        {**{n: n for n in WORKERS}, "replan": "replan", "escalate": "escalate", "approval": "approval",
         "stop": "stop"},
    )  # fmt: skip
    g.add_edge("stop", END)
    g.add_edge("replan", "supervisor")
    g.add_edge("escalate", "approval")  # an escalation also waits for a person (FR-AGT-8)
    g.add_edge("approval", "remember")
    g.add_edge("remember", END)
    return g.compile(checkpointer=checkpointer)
