"""How agents use tools (TS-E4-02): only through the MCP server, never by importing tool code.

`McpTools` talks streamable HTTP to the tool server (`AGENTS_MCP_URL`, with the service token).
Calls are synchronous for the graph's worker nodes (they run in worker threads, not on an event loop).

- The server cannot be reached → `ToolsUnavailable`. The supervisor then pauses the run with a
  clear reason instead of failing it; a retry continues from the last checkpoint.
- The tool answers with an error → `ToolCallFailed(code, message)`: the worker decides.
"""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from typing import Any, Protocol

import anyio


class ToolsUnavailable(RuntimeError):
    """The tool server is down or unreachable."""


class ToolCallFailed(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code, self.message = code, message


class Tools(Protocol):
    def list(self) -> list[dict[str, Any]]: ...
    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]: ...
    def for_agent(self, agent: str, run_id: str = "") -> Tools: ...


class McpTools:
    """One agent's session (TS-E4-03): the server lists and allows only that agent's tools."""

    def __init__(
        self, url: str, token: str, timeout_s: float = 15, agent: str = "supervisor", run_id: str = ""
    ) -> None:
        self.url, self.token, self.timeout_s, self.agent, self.run_id = url, token, timeout_s, agent, run_id

    def for_agent(self, agent: str, run_id: str = "") -> McpTools:
        return McpTools(self.url, self.token, self.timeout_s, agent, run_id or self.run_id)

    @contextlib.asynccontextmanager
    async def _session(self) -> AsyncIterator[Any]:
        import httpx
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        headers = {"X-Service-Token": self.token, "X-Agent": self.agent, "X-Run-Id": self.run_id}
        http = httpx.AsyncClient(headers=headers, timeout=self.timeout_s)
        async with http, streamable_http_client(self.url, http_client=http) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session

    async def alist(self) -> list[dict[str, Any]]:
        try:
            async with self._session() as s:
                tools = (await s.list_tools()).tools
        except Exception as exc:  # connection refused, DNS, 401, timeout, task groups wrapping them
            raise ToolsUnavailable(
                f"tool server not reachable at {self.url} ({type(exc).__name__})"
            ) from None
        out = []
        for t in tools:
            meta = t.meta or {}
            out.append({"name": t.name, "scope": meta.get("talentscout/scope"),
                        "sideEffecting": meta.get("talentscout/sideEffecting", False)})  # fmt: skip
        return out

    async def acall(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            async with self._session() as s:
                result = await s.call_tool(name, arguments)
        except Exception as exc:
            raise ToolsUnavailable(
                f"tool server not reachable at {self.url} ({type(exc).__name__})"
            ) from None
        payload = result.structuredContent or {}
        if result.isError:
            err = payload.get("error") or {}
            raise ToolCallFailed(str(err.get("code", "tool_error")), str(err.get("message", "")))
        return payload

    def list(self) -> list[dict[str, Any]]:
        return anyio.run(self.alist)

    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return anyio.run(self.acall, name, arguments)
