"""Agent service entry point (internal: only the API calls it, with the service token).

Sprint 2: health and the Requirement agent. Sprint 4 adds the LangGraph supervisor
(see docs/03-architecture/LLD.md).
"""

import contextlib
import hmac
import logging
from functools import lru_cache
from typing import Annotated, Any

import anyio
from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from app.agents.requirement.agent import analyse
from app.agents.requirement.schema import Clarification, RecruiterConstraints
from app.audit.events import Audit, AuditSink, AuditUnavailable, MongoAuditSink, new_run_id
from app.config import get_settings
from app.llm.router import AllRoutesFailed, Router, router_from_settings
from app.tools.parsers import JD_MAX_CHARS, ParseError

log = logging.getLogger("talentscout.agents")


@lru_cache
def get_tools() -> Any:
    """TS-E4-02: the agents' only way to tools: the MCP tool server."""
    from app.mcp.client import McpTools

    s = get_settings()
    return McpTools(s.mcp_url, s.service_token)


@contextlib.asynccontextmanager
async def lifespan(app_: FastAPI):
    """TS-E4-02: discover the tools at start. A missing tool server is not fatal: runs that need it
    pause until it is back, and /ready reports it."""
    from app.mcp.client import ToolsUnavailable

    try:
        with anyio.fail_after(10):
            app_.state.tools = await get_tools().alist()
        log.info("discovered %d tools from the MCP tool server", len(app_.state.tools))
    except (ToolsUnavailable, TimeoutError):
        app_.state.tools = []
        log.warning("MCP tool server not reachable at start; runs will pause until it is")
    # TS-E4-04: runs cut off by a crash or restart continue from their checkpoints, in the background.
    import threading
    from datetime import UTC, datetime

    started = datetime.now(UTC)  # TS-E6-07: runs started from now on are not "interrupted"
    threading.Thread(target=_recover_runs, args=(started,), name="recover-runs", daemon=True).start()
    if get_settings().mongodb_uri:  # TS-E8-04: queued verification email goes out as the limits allow
        threading.Thread(target=_dispatch_loop, name="verification-dispatch", daemon=True).start()
    yield


def _recover_runs(started: Any = None) -> None:
    from app.agents.supervisor.runs import recover_runs

    try:
        resumed = recover_runs(get_run_repo(), get_checkpointer(), workers=_workers(), started_before=started)
        if resumed:
            log.info("resumed %d interrupted run(s) from their checkpoints", len(resumed))
    except Exception:  # never stops the service; the runs stay `running` and are tried at next start
        log.exception("could not resume interrupted runs")


app = FastAPI(title="TalentScout Agent Service", version="0.2.0", docs_url="/docs", lifespan=lifespan)


@lru_cache
def get_router() -> Router:
    return router_from_settings()


@lru_cache
def get_audit_sink() -> AuditSink:
    settings = get_settings()
    if not settings.mongodb_uri:
        raise AuditUnavailable("AGENTS_MONGODB_URI is not set")
    return MongoAuditSink(settings.mongodb_uri, settings.audit_db)


def require_service_token(x_service_token: Annotated[str | None, Header()] = None) -> None:
    expected = get_settings().service_token
    if not x_service_token or not hmac.compare_digest(x_service_token.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="missing or wrong service token")


class AnalyseBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    jdText: str = Field(min_length=1, max_length=JD_MAX_CHARS)
    atsTitle: str | None = Field(default=None, max_length=200)
    constraints: RecruiterConstraints | None = None
    clarifications: list[Clarification] = Field(default_factory=list, max_length=10)


@app.get("/health")
def health() -> dict[str, str]:
    settings = get_settings()
    return {
        "status": "ok",
        "service": "agents",
        "env": settings.env,
        "local_model": settings.local_model,
    }


def _check_ollama(url: str, wanted: list[str]) -> dict[str, Any]:
    import httpx

    try:
        res = httpx.get(f"{url.rstrip('/')}/api/tags", timeout=3)
        res.raise_for_status()
        have = {m.get("name", "") for m in res.json().get("models", [])}
    except (httpx.HTTPError, ValueError) as exc:
        return {"ok": False, "url": url, "error": type(exc).__name__}
    models = {m: any(h == m or h == f"{m}:latest" for h in have) for m in wanted}
    return {"ok": all(models.values()), "url": url, "models": models}


def _check_mongo(uri: str) -> dict[str, Any]:
    if not uri:
        return {"ok": False, "error": "AGENTS_MONGODB_URI is not set"}
    from pymongo import MongoClient
    from pymongo.errors import PyMongoError

    client = MongoClient(uri, serverSelectionTimeoutMS=2000)
    try:
        client.admin.command("ping")
        return {"ok": True}
    except PyMongoError as exc:
        return {"ok": False, "error": type(exc).__name__}  # never the URI (it holds the password)
    finally:
        client.close()


def _check_tools() -> dict[str, Any]:
    """TS-E4-02: the MCP tool server answers and lists its tools."""
    from app.mcp.client import ToolsUnavailable

    try:
        return {"ok": True, "tools": len(get_tools().list())}
    except ToolsUnavailable as exc:
        return {"ok": False, "error": str(exc)}


@app.get("/ready")
def ready() -> Any:
    """TS-E0-05: can this service do its work? Ollama on the Mac with both models, and MongoDB.
    /health stays a cheap liveness check for Docker; this one is for people and the stack check."""
    from fastapi.responses import JSONResponse

    s = get_settings()
    checks = {"ollama": _check_ollama(s.ollama_url, [s.local_model, s.embedding_model]),
              "mongo": _check_mongo(s.mongodb_uri), "tools": _check_tools()}  # fmt: skip
    ok = all(c["ok"] for c in checks.values())
    return JSONResponse(
        {"status": "ok" if ok else "degraded", "checks": checks}, status_code=200 if ok else 503
    )


@app.post("/v1/requirements/analyse", dependencies=[Depends(require_service_token)])
def analyse_requirement(body: AnalyseBody) -> dict[str, Any]:
    try:
        audit = Audit(get_audit_sink(), new_run_id(), "agent:requirement")
        out = analyse(
            body.jdText, get_router(), body.atsTitle, body.constraints, audit=audit,
            clarifications=body.clarifications,
        )  # fmt: skip
    except AuditUnavailable:
        raise HTTPException(status_code=503, detail="audit log unavailable; nothing was analysed") from None
    except ParseError as exc:
        raise HTTPException(status_code=422, detail=exc.code) from None
    except AllRoutesFailed:
        raise HTTPException(status_code=503, detail="no model available; try again later") from None
    return {
        "status": out.status,
        "analysis": out.analysis.model_dump() if out.analysis else None,
        "parser": out.parser,
        "attempts": out.attempts,
        "errors": out.errors,
        "removed": out.removed,
        "addedFromParser": out.added_from_parser,
        "routes": out.routes,
        "promptVersion": out.prompt_version,
        "runId": out.run_id,
    }


# --- Supervisor runs and the approval gate (TS-E3-01, TS-E3-06) --------------------------------------
@lru_cache
def get_run_repo() -> Any:
    from pymongo import MongoClient

    from app.agents.supervisor.runs import MongoRunRepo

    settings = get_settings()
    if not settings.mongodb_uri:
        raise HTTPException(status_code=503, detail="run store not configured")
    return MongoRunRepo(MongoClient(settings.mongodb_uri, tz_aware=True)[settings.app_db])


@lru_cache
def get_checkpointer() -> Any:
    from pathlib import Path

    from app.agents.supervisor.runs import sqlite_checkpointer

    path = get_settings().checkpoint_db
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    return sqlite_checkpointer(path)


class StartRunBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requirementRef: str = Field(pattern=r"^ats:\d+$")
    constraints: dict[str, Any]
    startedBy: str = Field(min_length=1, max_length=64)
    targetShortlist: int = Field(default=5, ge=1, le=50)


class DecisionItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item: str = Field(min_length=1, max_length=120)
    decision: str = Field(pattern=r"^(approve|reject)$")
    reason: str = Field(default="", max_length=500)


class DecisionsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decidedBy: str = Field(min_length=1, max_length=64)
    decisions: list[DecisionItem] = Field(min_length=1, max_length=100)


def _public_run(run: dict[str, Any]) -> dict[str, Any]:
    keys = ("_id", "requirementRef", "startedBy", "status", "plan", "pendingApproval", "escalation",
            "iterations", "replans", "decision", "pauseReason", "limit", "tokens", "createdAt",
            "endedAt")  # fmt: skip
    return {("runId" if k == "_id" else k): run.get(k) for k in keys}


def _workers() -> dict[str, Any]:
    """The run's workers; screening gets the model router (TS-E6-02)."""
    from app.agents.supervisor.workers import default_workers
    from app.llm.router import router_from_settings

    return default_workers(get_tools(), router_from_settings())


def _execute_in_background(run: dict[str, Any]) -> None:
    from app.agents.supervisor.runs import execute_run

    try:
        execute_run(run, get_run_repo(), workers=_workers(), checkpointer=get_checkpointer())
    except Exception:  # recorded on the run as status failed with a `status` event; ids only in the log
        log.exception("run %s failed", run["_id"])


@app.post("/v1/runs", dependencies=[Depends(require_service_token)], status_code=201)
def start_supervisor_run(body: StartRunBody, background: BackgroundTasks) -> dict[str, Any]:
    """TS-E3-05: returns at once with status `running`; the graph runs in the background and its
    steps appear at `/v1/runs/{id}/events`."""
    from app.agents.supervisor.runs import create_run

    req = {"externalRef": body.requirementRef, "constraints": body.constraints}
    run = create_run(req, get_run_repo(), body.startedBy, target_shortlist=body.targetShortlist)
    background.add_task(_execute_in_background, run)
    return _public_run(run)


@app.get("/v1/runs/{run_id}/events", dependencies=[Depends(require_service_token)])
def supervisor_run_events(
    run_id: str, after: int = Query(default=0, ge=0), limit: int = Query(default=200, ge=1, le=500)
) -> dict[str, Any]:
    """Events after the cursor, in order; `status` is the run's current status (TS-E3-05)."""
    repo = get_run_repo()
    run = repo.get(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="run not found")
    items = [
        {"seq": e["seq"], "type": e["type"], "at": e["at"], "data": e.get("data") or {}}
        for e in repo.events(run_id, after, limit)
    ]
    nxt = items[-1]["seq"] if items else after
    return {"runId": run_id, "status": run.get("status"), "items": items, "next": nxt}


@app.get("/v1/runs/{run_id}/integrity", dependencies=[Depends(require_service_token)])
def supervisor_run_integrity(run_id: str) -> dict[str, Any]:
    """TS-E5-07: is the run's event trail intact (hash chain), and does every step have its event?"""
    from app.audit.chain import completeness, verify

    repo = get_run_repo()
    run = repo.get(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="run not found")
    events: list[dict[str, Any]] = []
    while page := repo.events(run_id, events[-1]["seq"] if events else 0, 500):
        events.extend(page)
    return {"runId": run_id, "status": run.get("status"), "chain": verify(run, events),
            "completeness": completeness(run, events)}  # fmt: skip


@app.post("/v1/pitches/search", dependencies=[Depends(require_service_token)])
def pitch_search(body: dict[str, Any]) -> dict[str, Any]:
    """TS-E9-01 (FR-PIT-1/2): a pitch brief in, the trust-ranked pool out, through the MCP tool
    `pitch.search` (sourcing scopes). A brief the pool cannot fill comes back `escalated` with options."""
    from app.mcp.client import ToolCallFailed

    try:
        return get_tools().for_agent("sourcing").call("pitch.search", body)
    except ToolCallFailed as exc:
        status = 422 if exc.code == "invalid_arguments" else 502
        raise HTTPException(status_code=status, detail=exc.code) from None


def get_pitch_store() -> Any:
    from pymongo import MongoClient

    from app.pitch.pack import MongoPitchStore

    s = get_settings()
    if not s.mongodb_uri:
        raise HTTPException(status_code=503, detail="store not configured")
    return MongoPitchStore(MongoClient(s.mongodb_uri, tz_aware=True)[s.app_db])


class PackBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=2, max_length=120)
    candidateRefs: list[str] = Field(min_length=1, max_length=50)
    skills: list[str] = Field(default_factory=list, max_length=10)
    createdBy: str = Field(min_length=1, max_length=120)


class PackDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    by: str = Field(min_length=1, max_length=120)
    approvalId: str | None = Field(default=None, pattern=r"^apr_[0-9a-f]{32}$")


_PACK_STATUS = {"not_found": 404, "source_missing": 422, "approval_required": 409,
                "approval_mismatch": 409, "not_draft": 409, "changed": 409}  # fmt: skip


def _pack_call(fn: Any, *args: Any) -> dict[str, Any]:
    from app.pitch.leak import ExportBlocked
    from app.pitch.pack import PackError

    try:
        return fn(get_pitch_store(), *args)
    except PackError as exc:
        raise HTTPException(status_code=_PACK_STATUS.get(exc.code, 409), detail=exc.code) from None
    except ExportBlocked as exc:  # kinds and counts only, never the values
        kinds = sorted({f.kind for f in exc.findings})
        raise HTTPException(status_code=422, detail={"code": "export_blocked", "kinds": kinds}) from None


@app.post("/v1/pitches/packs", dependencies=[Depends(require_service_token)], status_code=201)
def create_pack(body: PackBody) -> dict[str, Any]:
    """TS-E9-02 (FR-PIT-3): a draft anonymised pack from chosen candidates."""
    from app.pitch.pack import build_pack

    return _pack_call(build_pack, body.candidateRefs, body.title, body.createdBy, body.skills)


@app.get("/v1/pitches/packs/{pack_id}", dependencies=[Depends(require_service_token)])
def get_pack(pack_id: str) -> dict[str, Any]:
    from app.pitch.pack import public

    pack = get_pitch_store().pack(pack_id)
    if pack is None:
        raise HTTPException(status_code=404, detail="not_found")
    return public(pack)


@app.post("/v1/pitches/packs/{pack_id}/approve", dependencies=[Depends(require_service_token)])
def approve_pack(pack_id: str, body: PackDecision) -> dict[str, Any]:
    from app.pitch.pack import approve_pack as approve

    return _pack_call(approve, pack_id, body.by)


@app.post("/v1/pitches/packs/{pack_id}/export", dependencies=[Depends(require_service_token)])
def export_pack(pack_id: str, body: PackDecision) -> dict[str, Any]:
    """TS-E9-02 (FR-PIT-4): only with the pack's approval; leak-tested again and logged."""
    from app.pitch.pack import export_pack as export

    audit = Audit(get_audit_sink(), new_run_id(), f"user:{body.by}")
    return _pack_call(export, pack_id, body.approvalId, body.by, audit)


@app.post("/v1/pitches/drive-summary", dependencies=[Depends(require_service_token)])
def drive_summary(body: dict[str, Any]) -> dict[str, Any]:
    """TS-E9-03 (FR-PIT-5): counts by skill, experience band, location and notice; no candidate."""
    from app.mcp.client import ToolCallFailed

    try:
        return get_tools().for_agent("sourcing").call("pitch.drive_summary", body)
    except ToolCallFailed as exc:
        status = 422 if exc.code == "invalid_arguments" else 502
        raise HTTPException(status_code=status, detail=exc.code) from None


def get_dashboard_store() -> Any:
    from pymongo import MongoClient

    from app.dashboard import MongoDashboardStore

    s = get_settings()
    if not s.mongodb_uri:
        raise HTTPException(status_code=503, detail="store not configured")
    client = MongoClient(s.mongodb_uri, tz_aware=True)
    return MongoDashboardStore(client[s.app_db], client[s.audit_db])


def _period(start: str | None, end: str | None) -> tuple[Any, Any]:
    """[from, to) in UTC; default the last 14 days. Dates (YYYY-MM-DD) or ISO timestamps."""
    from datetime import UTC, datetime, timedelta

    def parse(v: str) -> datetime:
        try:
            d = datetime.fromisoformat(v)
        except ValueError:
            raise HTTPException(status_code=422, detail="dates must be YYYY-MM-DD or ISO 8601") from None
        return d if d.tzinfo else d.replace(tzinfo=UTC)

    to = parse(end) if end else datetime.now(UTC)
    since = parse(start) if start else to - timedelta(days=14)
    if since >= to or to - since > timedelta(days=366):
        raise HTTPException(status_code=422, detail="the period must be positive and at most a year")
    return since, to


@app.get("/v1/dashboard/runs", dependencies=[Depends(require_service_token)])
def dashboard_runs(
    start: Annotated[str | None, Query(alias="from")] = None,
    end: Annotated[str | None, Query(alias="to")] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> dict[str, Any]:
    """TS-E6-03 (FR-DASH-1): one row per run, newest first. Counts and ids only."""
    import os

    from app.dashboard import run_row

    since, to = _period(start, end)
    trace = os.getenv("LANGFUSE_HOST") if os.getenv("LANGFUSE_PUBLIC_KEY") else None
    rows = [run_row(r, trace) for r in get_dashboard_store().runs(since, to, limit)]
    return {"from": since, "to": to, "items": rows}


@app.get("/v1/dashboard/summary", dependencies=[Depends(require_service_token)])
def dashboard_summary(
    start: Annotated[str | None, Query(alias="from")] = None,
    end: Annotated[str | None, Query(alias="to")] = None,
) -> dict[str, Any]:
    """TS-E6-03 (FR-DASH-2): KPIs over the period."""
    from app.dashboard import summary

    since, to = _period(start, end)
    store = get_dashboard_store()
    out = summary(store.runs(since, to), store.approvals(since, to), store.guardrail_reasons(since, to),
                  store.pitch(since, to))  # fmt: skip
    return {"from": since, "to": to, **out}


@app.get("/v1/runs", dependencies=[Depends(require_service_token)])
def list_supervisor_runs(
    status: str = Query(pattern=r"^(running|paused|awaiting_approval|completed|failed|stopped_limit)$"),
    limit: int = Query(default=200, ge=1, le=500),
) -> dict[str, Any]:
    """TS-E3-07: runs with a status, oldest first (the API filters them to the caller's scope)."""
    return {"items": [_public_run(r) for r in get_run_repo().list(status, limit)]}


# --- Verification batches (TS-E8-03) ------------------------------------------------------------------
@lru_cache
def get_verification_store() -> Any:
    from pymongo import MongoClient

    from app.verification.store import MongoVerificationStore

    s = get_settings()
    if not s.mongodb_uri:
        raise HTTPException(status_code=503, detail="store not configured")
    return MongoVerificationStore(MongoClient(s.mongodb_uri, tz_aware=True)[s.app_db])


class BatchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    weekStart: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    createdBy: str = Field(min_length=1, max_length=64)
    requirementRefs: list[str] | None = Field(default=None, max_length=2000)


def _public_batch(b: dict[str, Any]) -> dict[str, Any]:
    keys = ("_id", "weekStart", "status", "createdBy", "createdAt", "approvedBy", "approvedAt", "approvalId",
            "templateVersion", "counts", "requirementRefs")  # fmt: skip
    return {("batchId" if k == "_id" else k): b.get(k) for k in keys}


@app.post("/v1/verification/batches", dependencies=[Depends(require_service_token)], status_code=201)
def create_verification_batch(body: BatchBody) -> dict[str, Any]:
    """Draft a week's verification batch (nothing is sent)."""
    from datetime import date

    from app.audit.pipeline import config_from_env
    from app.verification.batches import BatchError, build_batch

    try:
        batch = build_batch(get_verification_store(), date.fromisoformat(body.weekStart), body.createdBy,
                            config_from_env().live_from, body.requirementRefs)  # fmt: skip
    except (BatchError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    return _public_batch(batch)


@app.get("/v1/verification/batches", dependencies=[Depends(require_service_token)])
def list_verification_batches() -> dict[str, Any]:
    """The 20 most recent batches, newest first (the API filters them to the caller's scope)."""
    return {"items": [_public_batch(b) for b in get_verification_store().recent_batches()]}


@app.get("/v1/verification/batches/{batch_id}", dependencies=[Depends(require_service_token)])
def get_verification_batch(batch_id: str) -> dict[str, Any]:
    store = get_verification_store()
    batch = store.batch(batch_id)
    if not batch:
        raise HTTPException(status_code=404, detail="batch not found")
    keep = ("_id", "submissionRef", "requirementRef", "ownerKey", "reason", "to", "subject", "body", "status")
    messages = [
        {("messageId" if k == "_id" else k): m.get(k) for k in keep} for m in store.messages(batch_id)
    ]
    return {**_public_batch(batch), "messages": messages}


@app.get("/v1/verification/results", dependencies=[Depends(require_service_token)])
def verification_results(all: bool = False, limit: int = 200) -> dict[str, Any]:
    """TS-E8-07: outcomes for the lead (all=true: every outcome). The API filters by the lead's clients."""
    from app.verification.results import list_results

    return {
        "items": list_results(get_verification_store(), to_lead_only=not all, limit=max(1, min(limit, 500)))
    }


class DecisionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: str = Field(pattern=r"^(issue_confirmed|no_issue)$")
    reason: str = Field(min_length=10, max_length=1000)
    decidedBy: str = Field(min_length=1, max_length=64)


@app.post("/v1/verification/messages/{message_id}/decision", dependencies=[Depends(require_service_token)])
def verification_decision(message_id: str, body: DecisionBody) -> dict[str, Any]:
    """TS-E8-07: the lead's decision with a reason. Records it and nothing else (BR-11)."""
    from app.verification.results import ResultError, record_decision

    try:
        return record_decision(get_verification_store(), message_id, body.decision, body.reason,
                               body.decidedBy, get_audit_sink())  # fmt: skip
    except LookupError:
        raise HTTPException(status_code=404, detail="message not found") from None
    except ResultError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


class ApproveBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decidedBy: str = Field(min_length=1, max_length=64)


@app.post("/v1/verification/batches/{batch_id}/approve", dependencies=[Depends(require_service_token)])
def approve_verification_batch(
    batch_id: str, body: ApproveBody, background: BackgroundTasks
) -> dict[str, Any]:
    from app.verification.batches import BatchError, approve_batch

    try:
        approved = approve_batch(get_verification_store(), batch_id, body.decidedBy)
    except BatchError as exc:
        code = 404 if "no such" in str(exc) else 409
        raise HTTPException(status_code=code, detail=str(exc)) from None
    # TS-E8-04: sending starts at once, within the rate limits; the rest go in later rounds.
    background.add_task(_dispatch_batch, batch_id)
    return _public_batch(approved)


def _dispatch_batch(batch_id: str) -> None:
    from app.verification.dispatch import dispatch_batch

    try:
        dispatch_batch(get_verification_store(), get_tools(), batch_id)
    except Exception:
        log.exception("sending batch %s failed", batch_id)


@lru_cache
def _mailer() -> Any:
    from app.verification.mailer import SmtpMailer

    return SmtpMailer()


class UnsubscribeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    messageId: str = Field(pattern=r"^vm_[0-9a-f]{16}$")
    token: str = Field(pattern=r"^[0-9a-f]{32}$")


@app.post("/v1/verification/unsubscribe", dependencies=[Depends(require_service_token)])
def unsubscribe(body: UnsubscribeBody) -> dict[str, Any]:
    """TS-E8-09: the unsubscribe link (via the API's public page). A wrong token or unknown message
    is a plain 404, so the endpoint tells a guesser nothing."""
    from app.verification.optout import _secret, opt_out, valid_token

    if not valid_token(body.messageId, body.token, _secret()):
        raise HTTPException(status_code=404, detail="link not recognised")
    try:
        result = opt_out(get_verification_store(), _mailer(), get_audit_sink(), body.messageId, "link")
    except LookupError:
        raise HTTPException(status_code=404, detail="link not recognised") from None
    return {"status": result["status"]}


def _dispatch_loop() -> None:
    """TS-E8-04/05: every few minutes (AGENTS_MAIL_DISPATCH_SECONDS), send what the rate limits held
    back, then read the mailbox for replies and bounces, then classify new replies (local model)."""
    import os
    import time

    from app.verification.dispatch import dispatch_pending

    every = max(60, int(os.getenv("AGENTS_MAIL_DISPATCH_SECONDS", "300")))
    while True:
        time.sleep(every)
        try:
            dispatch_pending(get_verification_store(), get_tools(), _mailer())
        except Exception:  # never stops the loop; nothing is sent twice (idempotency keys)
            log.exception("verification dispatch round failed")
        try:  # TS-E8-05: replies and bounces, linked within one round (5 minutes; AC: 10)
            from app.verification.replies import ImapInbox, poll_inbox

            poll_inbox(get_verification_store(), _mailer(), get_audit_sink(), ImapInbox())
        except Exception:  # filing is idempotent: a mail seen again changes nothing
            log.exception("verification inbox round failed")
        try:  # TS-E8-06: replies filed as pending are read by the local model and compared
            from app.audit.events import Audit, new_run_id
            from app.verification.classify import classify_pending

            audit = Audit(get_audit_sink(), new_run_id(), "agent:verification")
            counts = classify_pending(get_verification_store(), get_router(), audit)
            if counts:
                log.info("verification replies classified: %s", counts)  # counts only
        except Exception:  # a reply that failed stays pending for the next round
            log.exception("verification classification round failed")


# --- DPDP erasure (TS-E5-10) -------------------------------------------------------------------------
@lru_cache
def get_privacy_store() -> Any:
    from app.connector.store import MongoStore

    s = get_settings()
    if not s.mongodb_uri:
        raise HTTPException(status_code=503, detail="store not configured")
    return MongoStore(s.mongodb_uri, s.app_db)


class ErasureBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    candidateRef: str = Field(pattern=r"^ats:\d+$")
    requestedBy: str = Field(min_length=1, max_length=64)


@app.post("/v1/privacy/erasures", dependencies=[Depends(require_service_token)], status_code=201)
def erase_candidate(body: ErasureBody) -> dict[str, Any]:
    """Delete every TalentScout copy of one candidate on request and stop the connector copying it
    again (NFR-2). Fail-closed: no audit trail, no erasure."""
    from app.privacy.dpdp import erase

    try:
        record = erase(
            get_privacy_store(), body.candidateRef, "request", f"user:{body.requestedBy}", get_audit_sink()
        )
    except AuditUnavailable:
        raise HTTPException(status_code=503, detail="audit log unavailable; nothing was erased") from None
    return {"candidateRef": record["_id"], "at": record["at"], "counts": record["counts"]}


def _retry_in_background(run_id: str) -> None:
    from app.agents.supervisor.runs import retry_run

    try:
        retry_run(run_id, get_run_repo(), get_checkpointer(), workers=_workers())
    except Exception:
        log.exception("retry of run %s failed", run_id)


@app.post("/v1/runs/{run_id}/retry", dependencies=[Depends(require_service_token)], status_code=202)
def retry_supervisor_run(run_id: str, background: BackgroundTasks) -> dict[str, Any]:
    """TS-E4-02: continue a run that paused because the tool server was down."""
    run = get_run_repo().get(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="run not found")
    if run.get("status") != "paused":
        raise HTTPException(status_code=409, detail=f"run is {run.get('status')}, not paused")
    background.add_task(_retry_in_background, run_id)
    return {**_public_run(run), "status": "running"}


@app.get("/v1/runs/{run_id}", dependencies=[Depends(require_service_token)])
def get_supervisor_run(run_id: str) -> dict[str, Any]:
    run = get_run_repo().get(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="run not found")
    return _public_run(run)


@app.post("/v1/runs/{run_id}/decisions", dependencies=[Depends(require_service_token)])
def decide_supervisor_run(run_id: str, body: DecisionsBody) -> dict[str, Any]:
    from app.agents.supervisor.runs import InvalidDecisions, RunNotFound, RunNotWaiting, resume_run

    try:
        run = resume_run(run_id, [d.model_dump() for d in body.decisions], body.decidedBy, get_run_repo(),
                         get_checkpointer())  # fmt: skip
    except RunNotFound:
        raise HTTPException(status_code=404, detail="run not found") from None
    except RunNotWaiting as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except InvalidDecisions as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    return _public_run(run)
