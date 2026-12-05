"""Runs: start, pause at the approval gate, resume with a recruiter's decisions (TS-E3-01, TS-E3-06).

- `start_run`: run id and checkpoint thread id, frozen constraints, the supervisor's plan stored in
  `runs` as soon as it is made (FR-AGT-1/2); the graph runs until it ends or reaches the approval gate.
- At the gate (`interrupt()`, FR-AGT-8) the run is `awaiting_approval` with what it waits for
  (`pendingApproval`: shortlist or escalation). Checkpoints live in a SQLite file on a volume
  (`AGENTS_CHECKPOINT_DB`), so a run waits across restarts until a recruiter decides.
- `resume_run`: validates the decisions (every rejection needs a reason, BR-1), stores an approval
  record with who and when in `approvals`, and resumes the graph from its checkpoint.
- Run events (TS-E3-05, FR-AGT-10): every step is appended to `run_events` in order (`seq` 1, 2, ...):
  plan, tool_call, observation, replan, escalation, awaiting_approval, decision, status. The live
  run view reads them after a cursor, so a dropped connection replays what it missed. Events hold
  agent names, goals, counts and summaries only, never candidate data.
"""

from __future__ import annotations

import logging
import sqlite3
import time
import uuid
from datetime import UTC, datetime
from typing import Any, Protocol

from langgraph.types import Command

from app.agents.supervisor.graph import WORKERS, build_graph
from app.agents.supervisor.state import FrozenConstraints, RunState, default_limits


class RunNotFound(LookupError):
    pass


class RunNotWaiting(RuntimeError):
    pass


class InvalidDecisions(ValueError):
    pass


class RunRepo(Protocol):
    def save(self, run: dict[str, Any]) -> None: ...
    def get(self, run_id: str) -> dict[str, Any] | None: ...
    def list(self, status: str, limit: int = 200) -> list[dict[str, Any]]: ...
    def save_approval(self, approval: dict[str, Any]) -> None: ...
    def add_events(self, events: list[dict[str, Any]]) -> None: ...
    def events(self, run_id: str, after: int = 0, limit: int = 200) -> list[dict[str, Any]]: ...


class MemoryRunRepo:
    def __init__(self) -> None:
        self.runs: dict[str, dict[str, Any]] = {}
        self.approvals: list[dict[str, Any]] = []
        self.run_events: list[dict[str, Any]] = []

    def save(self, run: dict[str, Any]) -> None:
        self.runs[run["_id"]] = {**self.runs.get(run["_id"], {}), **run}

    def get(self, run_id: str) -> dict[str, Any] | None:
        run = self.runs.get(run_id)
        return dict(run) if run else None

    def list(self, status: str, limit: int = 200) -> list[dict[str, Any]]:
        """TS-E3-07: runs with this status, oldest first."""
        found = sorted(
            (r for r in self.runs.values() if r.get("status") == status), key=lambda r: r["createdAt"]
        )
        return [dict(r) for r in found[:limit]]

    def save_approval(self, approval: dict[str, Any]) -> None:
        self.approvals.append(dict(approval))

    def add_events(self, events: list[dict[str, Any]]) -> None:
        self.run_events.extend(dict(e) for e in events)

    def events(self, run_id: str, after: int = 0, limit: int = 200) -> list[dict[str, Any]]:
        mine = [e for e in self.run_events if e["runId"] == run_id and e["seq"] > after]
        mine.sort(key=lambda e: e["seq"])
        return [dict(e) for e in mine[:limit]]


class MongoRunRepo:
    def __init__(self, db: Any) -> None:
        self.col, self.approvals, self.run_events = db["runs"], db["approvals"], db["run_events"]
        self.run_events.create_index([("runId", 1), ("seq", 1)], unique=True)

    def save(self, run: dict[str, Any]) -> None:
        fields = {k: v for k, v in run.items() if k != "_id"}
        self.col.update_one({"_id": {"$eq": run["_id"]}}, {"$set": fields}, upsert=True)

    def get(self, run_id: str) -> dict[str, Any] | None:
        return self.col.find_one({"_id": {"$eq": str(run_id)}})

    def list(self, status: str, limit: int = 200) -> list[dict[str, Any]]:
        """TS-E3-07: runs with this status, oldest first."""
        return list(self.col.find({"status": {"$eq": str(status)}}).sort("createdAt", 1).limit(int(limit)))

    def save_approval(self, approval: dict[str, Any]) -> None:
        self.approvals.insert_one(dict(approval))

    def add_events(self, events: list[dict[str, Any]]) -> None:
        if events:
            self.run_events.insert_many([dict(e) for e in events], ordered=True)

    def events(self, run_id: str, after: int = 0, limit: int = 200) -> list[dict[str, Any]]:
        query = {"runId": {"$eq": str(run_id)}, "seq": {"$gt": int(after)}}
        return list(self.run_events.find(query, {"_id": 0}).sort("seq", 1).limit(int(limit)))


def sqlite_checkpointer(path: str):
    """Persistent checkpoints (a file on the agents volume): a paused run survives restarts."""
    from langgraph.checkpoint.sqlite import SqliteSaver

    return SqliteSaver(sqlite3.connect(path, check_same_thread=False))


def new_run_id() -> str:
    return f"run_{datetime.now(UTC):%Y%m%d%H%M%S}_{uuid.uuid4().hex[:8]}"


class EventLog:
    """Numbers a run's events and stores each step as it happens (TS-E3-05)."""

    def __init__(self, repo: RunRepo, run: dict[str, Any]) -> None:
        self.repo, self.run = repo, run

    def emit(self, type_: str, **data: Any) -> None:
        from app.audit.chain import now_ms, seal

        seq = int(self.run.get("eventSeq", 0)) + 1
        # TS-E5-07: each event is chained to the one before it; the run keeps the head
        event = seal({"runId": self.run["_id"], "seq": seq, "type": type_, "at": now_ms(), "data": data},
                     self.run.get("eventHash"))  # fmt: skip
        self.repo.add_events([event])
        self.run["eventSeq"], self.run["eventHash"] = seq, event["hash"]

    def from_update(self, node: str, update: Any) -> None:
        """Turns one `stream_mode="updates"` chunk into events."""
        if node == "__interrupt__":
            for intr in update or ():
                value = dict(getattr(intr, "value", {}) or {})
                self.emit("awaiting_approval", kind=value.get("kind"), escalation=value.get("escalation"),
                          qualified=value.get("qualified", 0))  # fmt: skip
            return
        update = update or {}
        if node == "supervisor" and update.get("plan"):
            steps = [{k: s.get(k) for k in ("step", "agent", "goal")} for s in update["plan"]]
            self.emit("plan", steps=steps)
        elif node in WORKERS:
            step = int(update.get("step_index", 1))
            self.emit("tool_call", agent=node, step=step, iteration=update.get("iterations"))
            last = (update.get("observations") or [{}])[-1]
            # funnel, found: TS-E2-05; screened, screeningSeconds, concurrency: TS-E6-02
            keep = ("agent", "qualified", "summary", "funnel", "found", "screened", "screeningSeconds",
                    "concurrency")  # fmt: skip
            self.emit("observation", **{k: v for k, v in last.items() if k in keep})
            if "memories" in last:  # TS-E4-05 (FR-MEM-3): what the plan took from feedback memory
                self.emit("memory", agent=node, roleFamily=last.get("roleFamily"), notes=last["memories"])
        elif node == "replan" and update.get(
            "replans"
        ):  # TS-E3-02: the bottleneck, the strategy added, and why
            d = update.get("diagnosis") or {}
            self.emit("replan", replans=update.get("replans"), bottleneck=update.get("bottleneck"),
                      bottleneckName=d.get("name"), before=d.get("before"), after=d.get("after"),
                      strategies=update.get("strategies"), reason=update.get("replan_reason"))  # fmt: skip
        elif node == "escalate":
            detail = update.get("escalation_detail") or {}
            shown = ("funnel", "bottleneck", "strategiesTried", "options")
            self.emit(
                "escalation", reason=update.get("escalation"), **{k: detail[k] for k in shown if k in detail}
            )
        elif node == "stop":  # TS-E5-04: a hard limit ended the run
            partial = update.get("partial") or {}
            self.emit("limit", reason=update.get("limit"), qualified=partial.get("qualified", 0),
                      steps=partial.get("steps", 0))  # fmt: skip
        elif node == "remember" and (update.get("remembered") or {}).get("saved", 0) + (
            update.get("remembered") or {}
        ).get("failed", 0):
            self.emit("memory_saved", **update["remembered"])
        elif node == "approval" and update.get("decision"):
            decision = update["decision"]
            counts = {"approved": 0, "rejected": 0}
            for d in decision.get("decisions") or []:
                counts["approved" if d.get("decision") == "approve" else "rejected"] += 1
            self.emit("decision", kind=decision.get("kind"), decidedBy=decision.get("decidedBy"), **counts)


def _stream(graph: Any, payload: Any, config: dict[str, Any], log: EventLog, repo: RunRepo) -> None:
    from app.observability.tracing import get_tracer

    tracer, run_id = get_tracer(), log.run["_id"]  # TS-E5-03: one trace per run, a span per node
    tracer.trace(run_id, "sourcing_run", {"requirementRef": log.run.get("requirementRef"),
                                          "targetShortlist": log.run.get("targetShortlist")})  # fmt: skip
    started = time.time()
    try:
        for chunk in graph.stream(payload, config, stream_mode="updates"):
            for node, update in chunk.items():
                if node == "supervisor" and (update or {}).get("plan") and "plan" not in log.run:
                    log.run["plan"] = update["plan"]  # stored as soon as the supervisor makes it (FR-AGT-2)
                log.from_update(node, update)
                ended = time.time()
                _trace_node(tracer, run_id, node, update, started, ended)
                started = ended
            repo.save(log.run)  # each step's events and the run's eventSeq move forward together
    finally:
        tracer.flush()


def _trace_node(tracer: Any, run_id: str, node: str, update: Any, start: float, end: float) -> None:
    """Counts and labels only; `scrub` drops every other string (summaries, notes, reasons)."""
    try:
        if node == "__interrupt__":
            tracer.event(run_id, "awaiting_approval", {"node": node})
            return
        u = dict(update or {})
        last = (u.get("observations") or [{}])[-1] if node in WORKERS else {}
        meta = {"node": node, "step": u.get("step_index"), "iteration": u.get("iterations"),
                "qualified": last.get("qualified", u.get("qualified")), "funnel": last.get("funnel"),
                "foundCount": len(last.get("found") or []), "replans": u.get("replans"),
                "bottleneck": u.get("bottleneck"), "strategies": u.get("strategies"),
                "status": u.get("status"), "tokens": u.get("tokens")}  # fmt: skip
        level = "WARNING" if node in ("escalate", "stop") else "DEFAULT"
        tracer.span(run_id, node, start, end, {k: v for k, v in meta.items() if v is not None}, level)
    except Exception as exc:  # tracing never breaks a run
        logging.getLogger(__name__).debug("trace span skipped (%s)", type(exc).__name__)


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
        escalationDetail=final.get("escalation_detail"),
        strategies=final.get("strategies", []),
        observations=final.get("observations", []),
        decision=final.get("decision"),
        tokens=final.get("tokens", 0),
        usage=final.get("usage") or {},  # TS-E6-03
        evidence=final.get("evidence") or {"claims": 0, "supported": 0},
    )
    if final.get("status") == "stopped_limit":  # TS-E5-04: why, and what it had found
        run.update(limit=final.get("limit"), partialResult=final.get("partial"))
    if not pending:
        run["endedAt"] = datetime.now(UTC)
    return run


def _close(
    run: dict[str, Any], graph: Any, config: dict[str, Any], log: EventLog, repo: RunRepo
) -> dict[str, Any]:
    _finish(run, graph, config)
    log.emit("status", status=run["status"])
    repo.save(run)
    return run


def create_run(
    requirement: dict[str, Any], repo: RunRepo, started_by: str, target_shortlist: int = 5
) -> dict[str, Any]:
    """Store a new run (status `running`) and return it; `execute_run` then runs the graph."""
    constraints = FrozenConstraints.from_requirement(requirement)
    run_id = new_run_id()
    run = {
        "_id": run_id,
        "threadId": f"thread_{run_id}",
        "requirementRef": requirement["externalRef"],
        "startedBy": started_by,
        "status": "running",
        "constraints": constraints.model_dump(),
        "targetShortlist": target_shortlist,
        "eventSeq": 0,
        "createdAt": datetime.now(UTC),
    }
    repo.save(run)
    return run


def execute_run(
    run: dict[str, Any],
    repo: RunRepo,
    workers: dict | None = None,
    checkpointer: Any = None,
    limits: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Run the graph until it ends, reaches the approval gate or a hard limit (FR-AGT-5), recording
    every step as an event. `limits`: smaller values for tests; defaults from `default_limits()`."""
    limits = {**default_limits(), **(limits or {})}
    if checkpointer is None:  # tests and one-off runs; the service passes the SQLite checkpointer
        from langgraph.checkpoint.memory import InMemorySaver

        checkpointer = InMemorySaver()
    graph = build_graph(workers, checkpointer)
    constraints = FrozenConstraints(**run["constraints"])
    initial: RunState = {
        "run_id": run["_id"],
        "requirement_ref": run["requirementRef"],
        "constraints": constraints.model_dump(),
        "constraints_fingerprint": constraints.fingerprint(),
        "target_shortlist": run.get("targetShortlist", 5),
        "replans": 0,
        "iterations": 0,
        "qualified": 0,
        # TS-E5-04 (FR-AGT-5): the hard limits and the wall-clock deadline for this run
        "limits": limits,
        "deadline": time.time() + limits["maxSeconds"],
        "tokens": 0,
    }
    config = {"configurable": {"thread_id": run["threadId"]}}
    return _drive(run, graph, initial, config, EventLog(repo, run), repo)


def _drive(run: dict[str, Any], graph: Any, payload: Any, config: dict[str, Any], log: EventLog,
           repo: RunRepo) -> dict[str, Any]:  # fmt: skip
    """Stream until the end or the gate. Tool server down (TS-E4-02): the run pauses with the reason,
    its checkpoint intact, and `retry_run` continues it; any other error fails the run."""
    from app.llm.router import ModelUnavailable
    from app.mcp.client import ToolsUnavailable

    try:
        _stream(graph, payload, config, log, repo)
    except (ToolsUnavailable, ModelUnavailable) as exc:
        what = "the tool server" if isinstance(exc, ToolsUnavailable) else "the model"  # TS-E6-07
        reason = f"Paused: {what} is not reachable ({exc}). Retry when it is back."
        run.update(status="paused", pauseReason=reason)
        log.emit("status", status="paused", reason=reason)
        repo.save(run)
        return run
    except Exception as exc:
        run.update(status="failed", endedAt=datetime.now(UTC), error=type(exc).__name__)
        log.emit("status", status="failed", error=type(exc).__name__)
        repo.save(run)
        raise
    run.pop("pauseReason", None)
    return _close(run, graph, config, log, repo)


def recover_runs(repo: RunRepo, checkpointer: Any, workers: dict | None = None,
                 started_before: datetime | None = None) -> list[str]:  # fmt: skip
    """TS-E4-04 (FR-AGT-9): at start-up, runs still marked `running` were cut off by a crash or a
    restart. Each continues from its last checkpoint: completed steps are not redone; the step that
    was interrupted runs again, and its side effects are protected by idempotency keys.
    One agents instance only (ADR-0002 addendum): at start-up nothing else is running these runs.
    `started_before` (TS-E6-07): only runs created before this process started; a run started on the
    new process while recovery was still looking is already running and must not run twice."""
    resumed = []
    for run in repo.list("running"):
        created = run.get("createdAt")
        if started_before and isinstance(created, datetime):
            if (created if created.tzinfo else created.replace(tzinfo=UTC)) >= started_before:
                continue
        tail = repo.events(run["_id"], after=int(run.get("eventSeq", 0)))
        if tail:  # events were written but the run document was not saved before the crash
            run["eventSeq"] = tail[-1]["seq"]
        graph = build_graph(workers, checkpointer)
        config = {"configurable": {"thread_id": run["threadId"]}}
        log = EventLog(repo, run)
        if not graph.get_state(config).values:  # cut off before the first checkpoint: start over
            log.emit("status", status="resumed", fromCheckpoint=False)
            execute_run(run, repo, workers, checkpointer)
        else:
            log.emit("status", status="resumed", fromCheckpoint=True)
            repo.save(run)
            # Downtime does not count against the run's working time (FR-AGT-5).
            limits = graph.get_state(config).values.get("limits") or default_limits()
            graph.update_state(config, {"deadline": time.time() + limits["maxSeconds"]})
            _drive(run, graph, None, config, log, repo)
        resumed.append(run["_id"])
    return resumed


def retry_run(run_id: str, repo: RunRepo, checkpointer: Any, workers: dict | None = None) -> dict[str, Any]:
    """Continue a paused run from its last checkpoint (the step that could not reach its tools)."""
    run = repo.get(run_id)
    if not run:
        raise RunNotFound(run_id)
    if run.get("status") != "paused":
        raise RunNotWaiting(f"run {run_id} is {run.get('status')}, not paused")
    run.update(status="running", pauseReason=None)
    repo.save(run)
    graph = build_graph(workers, checkpointer)
    config = {"configurable": {"thread_id": run["threadId"]}}
    # Time spent paused does not count: the retry gets the full working time again (FR-AGT-5).
    limits = graph.get_state(config).values.get("limits") or default_limits()
    graph.update_state(config, {"deadline": time.time() + limits["maxSeconds"]})
    return _drive(run, graph, None, config, EventLog(repo, run), repo)


def start_run(
    requirement: dict[str, Any],
    repo: RunRepo,
    started_by: str,
    workers: dict | None = None,
    checkpointer: Any = None,
    target_shortlist: int = 5,
    limits: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Create and execute a run in one call (tests and scripts; the service executes in the background)."""
    run = create_run(requirement, repo, started_by, target_shortlist)
    return execute_run(run, repo, workers, checkpointer, limits)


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
    # TS-E5-05: the approval's id is the token a side-effecting tool must present for this run.
    approval_id = f"apr_{uuid.uuid4().hex}"
    repo.save_approval({"_id": approval_id, "runId": run_id, "kind": kind, "decidedBy": decided_by,
                        "decisions": clean, "createdAt": now})  # fmt: skip
    graph = build_graph(workers, checkpointer)
    config = {"configurable": {"thread_id": run["threadId"]}}
    log = EventLog(repo, run)
    run.update(status="running", pendingApproval=None)
    repo.save(run)
    answer = {
        "decisions": clean,
        "decidedBy": decided_by,
        "decidedAt": now.isoformat(),
        "approvalId": approval_id,
    }
    _stream(graph, Command(resume=answer), config, log, repo)
    return _close(run, graph, config, log, repo)
