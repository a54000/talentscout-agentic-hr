"""Runs: start, pause at the approval gate, resume with a recruiter's decisions (TS-E3-01, TS-E3-06).

- `start_run`: run id and checkpoint thread id, frozen constraints, the supervisor's plan stored in
  `runs` as soon as it is made (FR-AGT-1/2); the graph runs until it ends or reaches the approval gate.
- At the gate (`interrupt()`, FR-AGT-8) the run is `awaiting_approval` with what it waits for
  (`pendingApproval`: shortlist or escalation). Checkpoints live in a SQLite file on a volume
  (`AGENTS_CHECKPOINT_DB`), so a run waits across restarts until a recruiter decides.
- `resume_run`: validates the decisions (every rejection needs a reason, BR-1), stores an approval
  record with who and when in `approvals`, and resumes the graph from its checkpoint.
"""

from __future__ import annotations

import sqlite3
import uuid
from datetime import UTC, datetime
from typing import Any, Protocol

from langgraph.types import Command

from app.agents.supervisor.graph import build_graph
from app.agents.supervisor.state import FrozenConstraints, RunState


class RunNotFound(LookupError):
    pass


class RunNotWaiting(RuntimeError):
    pass


class InvalidDecisions(ValueError):
    pass


class RunRepo(Protocol):
    def save(self, run: dict[str, Any]) -> None: ...
    def get(self, run_id: str) -> dict[str, Any] | None: ...
    def save_approval(self, approval: dict[str, Any]) -> None: ...


class MemoryRunRepo:
    def __init__(self) -> None:
        self.runs: dict[str, dict[str, Any]] = {}
        self.approvals: list[dict[str, Any]] = []

    def save(self, run: dict[str, Any]) -> None:
        self.runs[run["_id"]] = {**self.runs.get(run["_id"], {}), **run}

    def get(self, run_id: str) -> dict[str, Any] | None:
        run = self.runs.get(run_id)
        return dict(run) if run else None

    def save_approval(self, approval: dict[str, Any]) -> None:
        self.approvals.append(dict(approval))


class MongoRunRepo:
    def __init__(self, db: Any) -> None:
        self.col, self.approvals = db["runs"], db["approvals"]

    def save(self, run: dict[str, Any]) -> None:
        fields = {k: v for k, v in run.items() if k != "_id"}
        self.col.update_one({"_id": {"$eq": run["_id"]}}, {"$set": fields}, upsert=True)

    def get(self, run_id: str) -> dict[str, Any] | None:
        return self.col.find_one({"_id": {"$eq": str(run_id)}})

    def save_approval(self, approval: dict[str, Any]) -> None:
        self.approvals.insert_one(dict(approval))


def sqlite_checkpointer(path: str):
    """Persistent checkpoints (a file on the agents volume): a paused run survives restarts."""
    from langgraph.checkpoint.sqlite import SqliteSaver

    return SqliteSaver(sqlite3.connect(path, check_same_thread=False))


def new_run_id() -> str:
    return f"run_{datetime.now(UTC):%Y%m%d%H%M%S}_{uuid.uuid4().hex[:8]}"


def _pending(graph: Any, config: dict[str, Any]) -> dict[str, Any] | None:
    snapshot = graph.get_state(config)
    for task in snapshot.tasks:
        for intr in task.interrupts:
            return dict(intr.value)
    return None


def _finish(run: dict[str, Any], graph: Any, config: dict[str, Any]) -> dict[str, Any]:
    final = graph.get_state(config).values
    pending = _pending(graph, config)
    run.update(
        status="awaiting_approval" if pending else final.get("status", "failed"),
        pendingApproval=pending,
        plan=final.get("plan", run.get("plan")),
        iterations=final.get("iterations", 0),
        replans=final.get("replans", 0),
        escalation=final.get("escalation"),
        observations=final.get("observations", []),
        decision=final.get("decision"),
    )
    if not pending:
        run["endedAt"] = datetime.now(UTC)
    return run


def start_run(
    requirement: dict[str, Any],
    repo: RunRepo,
    started_by: str,
    workers: dict | None = None,
    checkpointer: Any = None,
    target_shortlist: int = 5,
) -> dict[str, Any]:
    """Create the run, store its plan, run the graph until it ends or waits at the approval gate."""
    constraints = FrozenConstraints.from_requirement(requirement)
    run_id = new_run_id()
    thread_id = f"thread_{run_id}"
    if checkpointer is None:  # tests and one-off runs; the service passes the SQLite checkpointer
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
    run = {
        "_id": run_id,
        "threadId": thread_id,
        "requirementRef": requirement["externalRef"],
        "startedBy": started_by,
        "status": "running",
        "constraints": constraints.model_dump(),
        "createdAt": datetime.now(UTC),
    }
    config = {"configurable": {"thread_id": thread_id}}
    for event in graph.stream(initial, config, stream_mode="updates"):
        planned = (event.get("supervisor") or {}).get("plan")
        if planned and "plan" not in run:  # stored as soon as the supervisor makes it (FR-AGT-2)
            run["plan"] = planned
            repo.save(run)
    repo.save(_finish(run, graph, config))
    return run


def check_decisions(kind: str, decisions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each decision: {item, decision: approve|reject, reason}. A rejection always needs a reason (BR-1)."""
    if not decisions:
        raise InvalidDecisions("at least one decision is needed")
    clean = []
    for d in decisions:
        item = str(d.get("item") or "").strip()[:120]
        decision = d.get("decision")
        reason = str(d.get("reason") or "").strip()[:500]
        if not item or decision not in ("approve", "reject"):
            raise InvalidDecisions("every decision needs an item and approve or reject")
        if decision == "reject" and len(reason) < 5:
            raise InvalidDecisions(f"rejecting {item} needs a reason")
        clean.append({"item": item, "decision": decision, "reason": reason})
    return clean


def resume_run(
    run_id: str,
    decisions: list[dict[str, Any]],
    decided_by: str,
    repo: RunRepo,
    checkpointer: Any,
    workers: dict | None = None,
) -> dict[str, Any]:
    """Store the approval (who, when, what) and resume the paused run from its checkpoint."""
    run = repo.get(run_id)
    if not run:
        raise RunNotFound(run_id)
    if run.get("status") != "awaiting_approval" or not run.get("pendingApproval"):
        raise RunNotWaiting(f"run {run_id} is {run.get('status')}, not waiting for approval")
    kind = run["pendingApproval"]["kind"]
    clean = check_decisions(kind, decisions)
    now = datetime.now(UTC)
    repo.save_approval(
        {"runId": run_id, "kind": kind, "decidedBy": decided_by, "decisions": clean, "createdAt": now}
    )
    graph = build_graph(workers, checkpointer)
    config = {"configurable": {"thread_id": run["threadId"]}}
    graph.invoke(
        Command(resume={"decisions": clean, "decidedBy": decided_by, "decidedAt": now.isoformat()}), config
    )
    repo.save(_finish(run, graph, config))
    return run
