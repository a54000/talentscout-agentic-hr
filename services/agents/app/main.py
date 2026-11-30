"""Agent service entry point (internal: only the API calls it, with the service token).

Sprint 2: health and the Requirement agent. Sprint 4 adds the LangGraph supervisor
(see docs/03-architecture/LLD.md).
"""

import hmac
from functools import lru_cache
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.agents.requirement.agent import analyse
from app.agents.requirement.schema import Clarification, RecruiterConstraints
from app.audit.events import Audit, AuditSink, AuditUnavailable, MongoAuditSink, new_run_id
from app.config import get_settings
from app.llm.router import AllRoutesFailed, Router, router_from_settings
from app.tools.parsers import JD_MAX_CHARS, ParseError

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
