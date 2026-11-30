"""Starting a run (TS-E3-01; FR-AGT-1, FR-AGT-2): a run id and a checkpoint thread id, the frozen
constraints, and the supervisor's plan stored in `runs` before any worker acts."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, Protocol

from app.agents.supervisor.graph import build_graph
from app.agents.supervisor.state import FrozenConstraints, RunState


class RunRepo(Protocol):
    def save(self, run: dict[str, Any]) -> None: ...


class MemoryRunRepo:
    def __init__(self) -> None:
        self.runs: dict[str, dict[str, Any]] = {}

    def save(self, run: dict[str, Any]) -> None:
        self.runs[run["_id"]] = {**self.runs.get(run["_id"], {}), **run}


class MongoRunRepo:
    def __init__(self, db: Any) -> None:
        self.col = db["runs"]

    def save(self, run: dict[str, Any]) -> None:
        self.col.update_one(
            {"_id": {"$eq": run["_id"]}}, {"$set": {k: v for k, v in run.items() if k != "_id"}}, upsert=True
        )


def new_run_id() -> str:
    return f"run_{datetime.now(UTC):%Y%m%d%H%M%S}_{uuid.uuid4().hex[:8]}"


def start_run(
    requirement: dict[str, Any],
    repo: RunRepo,
    started_by: str,
    workers: dict | None = None,
    checkpointer: Any = None,
    target_shortlist: int = 5,
) -> dict[str, Any]:
    """Create the run, store its plan, then execute the graph. Returns the stored run."""
    constraints = FrozenConstraints.from_requirement(requirement)
    run_id = new_run_id()
    thread_id = f"thread_{run_id}"
    # FR-AGT-1: every run is checkpointed under its thread id. In memory for now; a persistent
    # MongoDB checkpointer comes with the approval gate (TS-E3-06), when runs wait for a lead.
    if checkpointer is None:
        from langgraph.checkpoint.memory import InMemorySaver

        checkpointer = InMemorySaver()
    graph = build_graph(workers, checkpointer)
    initial: RunState = {
        "run_id": run_id,
        "requirement_ref": requirement["externalRef"],
        "constraints": constraints.model_dump(),
        "constraints_fingerprint": constraints.fingerprint(),
        "target_shortlist": target_shortlist,
        "replans": 0,
        "iterations": 0,
        "qualified": 0,
    }
    now = datetime.now(UTC)
    run = {
        "_id": run_id,
        "threadId": thread_id,
        "requirementRef": requirement["externalRef"],
        "startedBy": started_by,
        "status": "running",
        "constraints": constraints.model_dump(),
        "createdAt": now,
    }
    config = {"configurable": {"thread_id": thread_id}}
    for event in graph.stream(initial, config, stream_mode="updates"):
        planned = (event.get("supervisor") or {}).get("plan")
        if planned and "plan" not in run:  # stored as soon as the supervisor makes it (FR-AGT-2)
            run["plan"] = planned
            repo.save(run)
    final = graph.get_state(config).values
    run.update(
        status=final.get("status", "failed"),
        plan=final.get("plan", run.get("plan")),
        iterations=final.get("iterations", 0),
        replans=final.get("replans", 0),
        escalation=final.get("escalation"),
        observations=final.get("observations", []),
        endedAt=datetime.now(UTC),
    )
    repo.save(run)
    return run
