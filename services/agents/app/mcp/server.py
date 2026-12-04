"""The TalentScout MCP server (TS-E4-01): the recruitment tool catalogue over the Model Context
Protocol, so agents use tools only through it (per-agent scopes follow in TS-E4-03).

  python -m app.mcp.server          # stdio transport, reads the TalentScout MongoDB (AGENTS_MONGODB_URI)
  python -m app.mcp.server --http   # streamable HTTP on :8100/mcp for the agent service (TS-E4-02);
                                    # every request needs X-Service-Token (AGENTS_SERVICE_TOKEN)

`build_server(backend)` is used by the agent service and the tests (in-memory transport).
Results are JSON in `structuredContent` (and as text for clients that only read text). Errors are
`isError: true` with `{"error": {"code", "message", "fields"?}}`; nothing is written on an error.
Logs hold tool names and error codes only, never arguments or results.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

import mcp.types as types
from mcp.server.lowlevel import Server

from app.mcp.catalogue import AGENT_SCOPES, BY_NAME, CATALOGUE, Backend, ToolError, allowed, call

log = logging.getLogger("talentscout.mcp")
NAME = "talentscout-tools"
# TS-E4-03: who is calling, set per HTTP request from X-Agent / X-Run-Id (see http_app).
CALLER: ContextVar[dict[str, str] | None] = ContextVar("mcp_caller", default=None)


def _result(payload: dict[str, Any], is_error: bool = False) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(payload, default=str))],
        structuredContent=json.loads(json.dumps(payload, default=str)),
        isError=is_error,
    )


def build_server(
    backend: Backend, audit_sink: Any = None, caller: Callable[[], dict[str, str] | None] = CALLER.get
) -> Server:
    """`caller()` gives `{"agent", "runId"}` for the current request (TS-E4-03). `audit_sink`
    receives `guardrail_block` events (metadata only: agent, tool, scope)."""
    server: Server = Server(NAME)

    def agent() -> str | None:
        return (caller() or {}).get("agent")

    def block(name: str, scope: str, reason: str = "scope_denied") -> None:
        who = caller() or {}
        event = {
            "runId": who.get("runId") or "mcp",
            "ts": datetime.now(UTC),
            "actor": f"agent:{who.get('agent')}",
            "type": "guardrail_block",
            "data": {"tool": name, "scope": scope, "reason": reason},
        }
        if audit_sink is None:
            log.warning("guardrail_block without an audit sink: agent=%s tool=%s", who.get("agent"), name)
            return
        try:
            audit_sink.write(event)
        except Exception:  # still refused; the failure to record is logged loudly
            log.exception("guardrail_block could not be audited: agent=%s tool=%s", who.get("agent"), name)

    @server.list_tools()
    async def list_tools() -> list[types.Tool]:
        return [
            types.Tool(
                name=t.name,
                description=t.description,
                inputSchema=t.input_schema(),
                annotations=types.ToolAnnotations(readOnlyHint=not t.side_effecting, destructiveHint=False),
                _meta={"talentscout/scope": t.scope, "talentscout/sideEffecting": t.side_effecting},
            )
            for t in CATALOGUE
            if allowed(agent(), t)  # TS-E4-03: each agent sees only its own tools
        ]

    # Our own validation (structured errors naming each field), so the SDK's is switched off.
    @server.call_tool(validate_input=False)
    async def call_tool(name: str, arguments: dict[str, Any] | None) -> types.CallToolResult:
        tool = BY_NAME.get(name)
        if tool is not None and not allowed(agent(), tool):
            block(name, tool.scope)
            err = ToolError("scope_denied", f"agent {agent()!r} may not use {name} (needs {tool.scope})")
            return _result(err.as_dict(), is_error=True)
        try:
            return _result(call(backend, name, arguments))
        except ToolError as exc:
            if exc.code.startswith("approval_") or exc.code == "opted_out":  # TS-E5-05, TS-E8-09: audited
                block(name, tool.scope if tool else "", reason=exc.code)
            log.info("tool %s refused: %s", name if name.isascii() and len(name) < 64 else "?", exc.code)
            return _result(exc.as_dict(), is_error=True)

    return server


class MongoBackend:
    """Reads TalentScout's MongoDB. Candidate documents never leave with `pii`."""

    def __init__(self, db: Any, mailer: Any = None, embedder: Any = None, embed_model: str = "") -> None:
        self.db = db
        self.mailer = mailer
        self.embedder, self.embed_model = embedder, embed_model

    # TS-E4-05: feedback memory. The embedder is the router, which embeds with local routes only.
    def embed(self, texts: list[str]) -> list[list[float]]:
        from app.memory.feedback import EMBED_TASK

        if self.embedder is None:
            raise RuntimeError("no embedder configured")
        return self.embedder.embed(EMBED_TASK, texts, self.embed_model).vectors

    def search_pool(
        self,
        requirement: dict[str, Any],
        query: str,
        limit: int,
        mode: str,
        strategies: list[str] | None = None,
    ) -> dict[str, Any]:
        from app.ingest.chunks import EMBED_TASK
        from app.search.hybrid import MongoSearchStore, search

        def embed(texts: list[str]) -> list[list[float]]:  # the CV model, local only (Router.embed)
            if self.embedder is None:
                raise RuntimeError("no embedder configured")
            return self.embedder.embed(EMBED_TASK, texts, self.embed_model).vectors

        store = MongoSearchStore(self.db, self.embed_model)
        return search(store, embed, requirement, query, limit, mode, strategies=strategies or ())  # type: ignore[arg-type]

    def pool(self) -> list[dict[str, Any]]:
        from app.search.hybrid import MongoSearchStore

        return MongoSearchStore(self.db, self.embed_model).pool()

    def trust_signals(self, refs: list[str]) -> dict[str, dict[str, Any]]:
        """TS-E9-01: the latest audit status and the latest confirmed verification per candidate."""
        out: dict[str, dict[str, Any]] = {r: {} for r in refs}
        for c in self.db["candidates"].find(
            {"externalRef": {"$in": list(refs)}}, {"externalRef": 1, "auditState": 1}
        ):
            out[c["externalRef"]]["auditStatus"] = (c.get("auditState") or {}).get("status")
        rows = (
            self.db["verification_messages"]
            .find(
                {"submissionRef": {"$in": list(refs)}, "outcome": {"$exists": True}},
                {"submissionRef": 1, "outcome": 1, "sentAt": 1},
            )
            .sort("sentAt", -1)
        )
        for m in rows:
            sig = out.get(m["submissionRef"])
            if sig is not None and "verification" not in sig:  # the latest outcome wins
                sig.update(verification=m.get("outcome"), verifiedAt=m.get("sentAt"))
        return out

    def candidate_names(self, ref: str) -> tuple[str, ...]:
        """Only to mask the name out of a feedback note; never returned by a tool."""
        doc = self.db["candidates"].find_one({"externalRef": {"$eq": ref}}, {"pii.name": 1}) or {}
        name = str((doc.get("pii") or {}).get("name") or "").strip()
        return (name,) if name else ()

    def save_feedback(self, note: dict[str, Any]) -> None:
        self.db["feedback_memory"].replace_one({"_id": note["_id"]}, note, upsert=True)

    def feedback(self, role_family: str | None, limit: int = 500) -> list[dict[str, Any]]:
        query = {"roleFamily": {"$eq": role_family}} if role_family else {}
        return list(
            self.db["feedback_memory"].find(query, {"candidateRef": 0}).sort("createdAt", -1).limit(limit)
        )

    # TS-E8-04: verification email. Addresses and text stay in MongoDB and the mail; never logged.
    def message(self, message_id: str) -> dict[str, Any] | None:
        return self.db["verification_messages"].find_one({"_id": {"$eq": message_id}})

    def mark_message(self, message_id: str, fields: dict[str, Any]) -> None:
        self.db["verification_messages"].update_one({"_id": {"$eq": message_id}}, {"$set": fields})

    def sent_count(self, since: datetime) -> int:
        """Emails that went out since `since`, whatever happened next (a reply does not free a slot),
        follow-ups included (TS-E8-07)."""
        coll = self.db["verification_messages"]
        return coll.count_documents({"sentAt": {"$gte": since}}) + coll.count_documents(
            {"followUp.sentAt": {"$gte": since}}
        )

    def is_opted_out(self, email: str) -> bool:
        from app.verification.batches import email_hash

        return self.db["opt_outs"].find_one({"_id": {"$eq": email_hash(email)}}) is not None

    def send_email(self, to: str, subject: str, body: str, message_id: str) -> str:
        from app.verification.mailer import MailNotConfigured

        if self.mailer is None:
            raise MailNotConfigured("no mailer")
        return self.mailer.send(to, subject, body, message_id)

    def requirement(self, ref: str) -> dict[str, Any] | None:
        return self.db["requirements"].find_one({"externalRef": {"$eq": ref}}, {"_id": 0, "jdText": 0})

    def candidate(self, ref: str) -> dict[str, Any] | None:
        return self.db["candidates"].find_one({"externalRef": {"$eq": ref}}, {"_id": 0, "pii": 0})

    def approval(self, approval_id: str) -> dict[str, Any] | None:
        return self.db["approvals"].find_one({"_id": {"$eq": approval_id}})

    def done_call(self, key: str) -> dict[str, Any] | None:
        return self.db["tool_calls"].find_one({"_id": {"$eq": key}})

    def record_call(self, key: str, tool: str, result: dict[str, Any]) -> dict[str, Any]:
        """The key is the document id, so two racing calls cannot both record: the loser returns
        the winner's result."""
        from pymongo.errors import DuplicateKeyError

        try:
            self.db["tool_calls"].insert_one(
                {"_id": key, "tool": tool, "result": result, "at": datetime.now(UTC)}
            )
        except DuplicateKeyError:
            return {**self.db["tool_calls"].find_one({"_id": {"$eq": key}})["result"], "replayed": True}
        return result

    def run(self, run_id: str) -> dict[str, Any] | None:
        return self.db["runs"].find_one({"_id": {"$eq": run_id}}, {"requirementRef": 1, "status": 1})

    def funnel(self, requirement_ref: str) -> dict[str, int]:
        rows = self.db["candidates"].aggregate([
            {"$match": {"requirementRef": {"$eq": requirement_ref}}},
            {"$group": {"_id": "$status", "n": {"$sum": 1}}},
        ])  # fmt: skip
        return {str(r["_id"] or "unknown"): int(r["n"]) for r in rows}


class MemoryBackend:
    """For tests: dicts keyed by ref; strips `pii` like the Mongo backend."""

    def __init__(self, requirements: dict | None = None, candidates: dict | None = None,
                 approvals: dict | None = None, runs: dict | None = None) -> None:  # fmt: skip
        self.requirements, self.candidates = requirements or {}, candidates or {}
        self.approvals, self.runs = approvals or {}, runs or {}
        self.calls: dict[str, dict[str, Any]] = {}
        self.messages: dict[str, dict[str, Any]] = {}
        self.opted_out: set[str] = set()
        self.outbox: list[dict[str, str]] = []
        self.mail_down = False
        self.notes: dict[str, dict[str, Any]] = {}
        self.chunks: list[dict[str, Any]] = []  # TS-E2-04: masked CV chunks with embeddings
        self.embed_calls: list[list[str]] = []

    def embed(self, texts: list[str]) -> list[list[float]]:
        """A tiny bag-of-words stand-in for the local model: similar words, similar vectors."""
        import re as _re

        self.embed_calls.append(list(texts))
        vocab = ("eks", "kubernetes", "aws", "notice", "budget", "terraform", "java", "spring", "react",
                 "hands-on", "architect", "cloud", "sales", "location")  # fmt: skip
        out = []
        for t in texts:
            words = _re.findall(r"[a-z-]+", t.lower())
            out.append([float(words.count(v)) for v in vocab] + [0.01])
        return out

    def search_pool(
        self,
        requirement: dict[str, Any],
        query: str,
        limit: int,
        mode: str,
        strategies: list[str] | None = None,
    ) -> dict[str, Any]:
        from app.search.hybrid import MemorySearchStore, search

        store = MemorySearchStore(list(self.candidates.values()), self.chunks)
        return search(store, self.embed, requirement, query, limit, mode, strategies=strategies or ())  # type: ignore[arg-type]

    def pool(self) -> list[dict[str, Any]]:
        from app.search.hybrid import MemorySearchStore

        return MemorySearchStore(list(self.candidates.values()), self.chunks).pool()

    def trust_signals(self, refs: list[str]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for r in refs:
            sig: dict[str, Any] = {
                "auditStatus": ((self.candidates.get(r) or {}).get("auditState") or {}).get("status")
            }
            done = [m for m in self.messages.values() if m.get("submissionRef") == r and m.get("outcome")]
            if done:
                latest = max(done, key=lambda m: m.get("sentAt") or datetime.min.replace(tzinfo=UTC))
                sig.update(verification=latest["outcome"], verifiedAt=latest.get("sentAt"))
            out[r] = sig
        return out

    def candidate_names(self, ref: str) -> tuple[str, ...]:
        name = ((self.candidates.get(ref) or {}).get("pii") or {}).get("name")
        return (name,) if name else ()

    def save_feedback(self, note: dict[str, Any]) -> None:
        self.notes[note["_id"]] = dict(note)

    def feedback(self, role_family: str | None, limit: int = 500) -> list[dict[str, Any]]:
        rows = [n for n in self.notes.values() if role_family is None or n["roleFamily"] == role_family]
        return [{k: v for k, v in n.items() if k != "candidateRef"} for n in rows][:limit]

    def message(self, message_id: str) -> dict[str, Any] | None:
        m = self.messages.get(message_id)
        return dict(m) if m else None

    def mark_message(self, message_id: str, fields: dict[str, Any]) -> None:
        for key, value in fields.items():  # "followUp.status" sets a nested field, as in MongoDB
            if "." in key:
                outer, inner = key.split(".", 1)
                self.messages[message_id].setdefault(outer, {})[inner] = value
            else:
                self.messages[message_id][key] = value

    def sent_count(self, since: datetime) -> int:
        firsts = sum(1 for m in self.messages.values() if m.get("sentAt") and m["sentAt"] >= since)
        follow_ups = [(m.get("followUp") or {}).get("sentAt") for m in self.messages.values()]
        follow = sum(1 for at in follow_ups if at and at >= since)
        return firsts + follow

    def is_opted_out(self, email: str) -> bool:
        return email.strip().lower() in self.opted_out

    def send_email(self, to: str, subject: str, body: str, message_id: str) -> str:
        from app.verification.mailer import MailError

        if self.mail_down:
            raise MailError("SMTPServerDisconnected")
        self.outbox.append({"to": to, "subject": subject, "messageId": message_id})
        return f"<{message_id}@test>"

    def approval(self, approval_id: str) -> dict[str, Any] | None:
        return self.approvals.get(approval_id)

    def done_call(self, key: str) -> dict[str, Any] | None:
        return self.calls.get(key)

    def record_call(self, key: str, tool: str, result: dict[str, Any]) -> dict[str, Any]:
        self.calls[key] = {"tool": tool, "result": result}
        return result

    def run(self, run_id: str) -> dict[str, Any] | None:
        return self.runs.get(run_id)

    def requirement(self, ref: str) -> dict[str, Any] | None:
        r = self.requirements.get(ref)
        return {k: v for k, v in r.items() if k != "jdText"} if r else None

    def candidate(self, ref: str) -> dict[str, Any] | None:
        c = self.candidates.get(ref)
        return {k: v for k, v in c.items() if k != "pii"} if c else None

    def funnel(self, requirement_ref: str) -> dict[str, int]:
        out: dict[str, int] = {}
        for c in self.candidates.values():
            if c.get("requirementRef") == requirement_ref:
                out[c.get("status") or "unknown"] = out.get(c.get("status") or "unknown", 0) + 1
        return out


def http_app(server: Server, token: str):
    """Streamable HTTP (stateless, JSON responses) at /mcp, plus /healthz. Requests without the
    service token are refused before they reach MCP (compared in constant time)."""
    import contextlib
    import hmac

    from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
    from starlette.applications import Starlette
    from starlette.responses import JSONResponse
    from starlette.routing import Mount, Route

    manager = StreamableHTTPSessionManager(app=server, stateless=True, json_response=True)

    async def mcp_endpoint(scope, receive, send) -> None:
        headers = dict(scope.get("headers") or [])
        given = headers.get(b"x-service-token", b"")
        if not hmac.compare_digest(given, token.encode()):
            await JSONResponse({"error": "unauthorized"}, status_code=401)(scope, receive, send)
            return
        # TS-E4-03: every session belongs to one known agent; its scopes decide what it may use.
        agent = headers.get(b"x-agent", b"").decode("ascii", "replace")
        if agent not in AGENT_SCOPES:
            await JSONResponse({"error": "unknown agent"}, status_code=403)(scope, receive, send)
            return
        run_id = headers.get(b"x-run-id", b"").decode("ascii", "replace")[:40]
        reset = CALLER.set({"agent": agent, "runId": run_id})
        try:
            await manager.handle_request(scope, receive, send)
        finally:
            CALLER.reset(reset)

    async def healthz(_request) -> JSONResponse:
        return JSONResponse({"ok": True, "tools": len(CATALOGUE)})

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        async with manager.run():
            yield

    return Starlette(routes=[Route("/healthz", healthz), Mount("/mcp", app=mcp_endpoint)], lifespan=lifespan)


def main(argv: list[str] | None = None) -> None:  # pragma: no cover - process entry point
    import sys

    import anyio
    from pymongo import MongoClient

    from app.config import get_settings

    settings = get_settings()
    db = MongoClient(settings.mongodb_uri, tz_aware=True)[settings.app_db]
    from app.audit.events import MongoAuditSink
    from app.llm.router import router_from_settings
    from app.verification.mailer import SmtpMailer

    server = build_server(
        MongoBackend(db, SmtpMailer(), router_from_settings(), settings.embedding_model),
        MongoAuditSink(settings.mongodb_uri, settings.audit_db),
    )
    if "--http" in (argv if argv is not None else sys.argv[1:]):
        import uvicorn

        uvicorn.run(http_app(server, settings.service_token), host="0.0.0.0", port=8100, log_level="warning")  # noqa: S104 - container port; compose keeps it internal
        return
    from mcp.server.stdio import stdio_server

    async def run() -> None:
        async with stdio_server() as (read, write):
            await server.run(read, write, server.create_initialization_options())

    anyio.run(run)


if __name__ == "__main__":  # pragma: no cover
    main()
