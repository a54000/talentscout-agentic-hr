"""The TalentScout MCP server (TS-E4-01): the recruitment tool catalogue over the Model Context
Protocol, so agents use tools only through it (per-agent scopes follow in TS-E4-03).

  python -m app.mcp.server      # stdio transport, reads the TalentScout MongoDB (AGENTS_MONGODB_URI)

`build_server(backend)` is used by the agent service and the tests (in-memory transport).
Results are JSON in `structuredContent` (and as text for clients that only read text). Errors are
`isError: true` with `{"error": {"code", "message", "fields"?}}`; nothing is written on an error.
Logs hold tool names and error codes only, never arguments or results.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import mcp.types as types
from mcp.server.lowlevel import Server

from app.mcp.catalogue import CATALOGUE, Backend, ToolError, call

log = logging.getLogger("talentscout.mcp")
NAME = "talentscout-tools"


def _result(payload: dict[str, Any], is_error: bool = False) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(payload, default=str))],
        structuredContent=json.loads(json.dumps(payload, default=str)),
        isError=is_error,
    )


def build_server(backend: Backend) -> Server:
    server: Server = Server(NAME)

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
        ]

    # Our own validation (structured errors naming each field), so the SDK's is switched off.
    @server.call_tool(validate_input=False)
    async def call_tool(name: str, arguments: dict[str, Any] | None) -> types.CallToolResult:
        try:
            return _result(call(backend, name, arguments))
        except ToolError as exc:
            log.info("tool %s refused: %s", name if name.isascii() and len(name) < 64 else "?", exc.code)
            return _result(exc.as_dict(), is_error=True)

    return server


class MongoBackend:
    """Reads TalentScout's MongoDB. Candidate documents never leave with `pii`."""

    def __init__(self, db: Any) -> None:
        self.db = db

    def requirement(self, ref: str) -> dict[str, Any] | None:
        return self.db["requirements"].find_one({"externalRef": {"$eq": ref}}, {"_id": 0, "jdText": 0})

    def candidate(self, ref: str) -> dict[str, Any] | None:
        return self.db["candidates"].find_one({"externalRef": {"$eq": ref}}, {"_id": 0, "pii": 0})

    def funnel(self, requirement_ref: str) -> dict[str, int]:
        rows = self.db["candidates"].aggregate([
            {"$match": {"requirementRef": {"$eq": requirement_ref}}},
            {"$group": {"_id": "$status", "n": {"$sum": 1}}},
        ])  # fmt: skip
        return {str(r["_id"] or "unknown"): int(r["n"]) for r in rows}


class MemoryBackend:
    """For tests: dicts keyed by ref; strips `pii` like the Mongo backend."""

    def __init__(
        self, requirements: dict[str, dict] | None = None, candidates: dict[str, dict] | None = None
    ) -> None:
        self.requirements, self.candidates = requirements or {}, candidates or {}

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


def main() -> None:  # pragma: no cover - process entry point
    import anyio
    from mcp.server.stdio import stdio_server
    from pymongo import MongoClient

    from app.config import get_settings

    settings = get_settings()
    db = MongoClient(settings.mongodb_uri, tz_aware=True)[settings.app_db]
    server = build_server(MongoBackend(db))

    async def run() -> None:
        async with stdio_server() as (read, write):
            await server.run(read, write, server.create_initialization_options())

    anyio.run(run)


if __name__ == "__main__":  # pragma: no cover
    main()
