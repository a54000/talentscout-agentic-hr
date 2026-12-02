"""Agent service entry point (internal: only the API calls it, with the service token).

Sprint 2: health and the Requirement agent. Sprint 4 adds the LangGraph supervisor
(see docs/03-architecture/LLD.md).
"""

import hmac
import logging
from functools import lru_cache
from typing import Annotated, Any

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from app.agents.requirement.agent import analyse
from app.agents.requirement.schema import Clarification, RecruiterConstraints
from app.audit.events import Audit, AuditSink, AuditUnavailable, MongoAuditSink, new_run_id
from app.config import get_settings
from app.llm.router import AllRoutesFailed, Router, router_from_settings
from app.tools.parsers import JD_MAX_CHARS, ParseError

log = logging.getLogger("talentscout.agents")
app = FastAPI(title="TalentScout Agent Service", version="0.2.0", docs_url="/docs")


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


@app.get("/ready")
def ready() -> Any:
    """TS-E0-05: can this service do its work? Ollama on the Mac with both models, and MongoDB.
    /health stays a cheap liveness check for Docker; this one is for people and the stack check."""
    from fastapi.responses import JSONResponse

    s = get_settings()
    checks = {"ollama": _check_ollama(s.ollama_url, [s.local_model, s.embedding_model]),
              "mongo": _check_mongo(s.mongodb_uri)}  # fmt: skip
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
            "iterations", "replans", "decision", "createdAt", "endedAt")  # fmt: skip
    return {("runId" if k == "_id" else k): run.get(k) for k in keys}


def _execute_in_background(run: dict[str, Any]) -> None:
    from app.agents.supervisor.runs import execute_run

    try:
        execute_run(run, get_run_repo(), checkpointer=get_checkpointer())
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


@app.get("/v1/runs", dependencies=[Depends(require_service_token)])
def list_supervisor_runs(
    status: str = Query(pattern=r"^(running|awaiting_approval|completed|failed)$"),
    limit: int = Query(default=200, ge=1, le=500),
) -> dict[str, Any]:
    """TS-E3-07: runs with a status, oldest first (the API filters them to the caller's scope)."""
    return {"items": [_public_run(r) for r in get_run_repo().list(status, limit)]}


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
