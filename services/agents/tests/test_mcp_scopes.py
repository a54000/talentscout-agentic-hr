"""TS-E4-03 (NFR-1): each agent's MCP session sees and may call only its own tools. A call outside
its scopes is refused (`scope_denied`) and a `guardrail_block` audit event is written."""

import anyio
import httpx
import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from app.audit.events import MemoryAuditSink
from app.mcp.catalogue import AGENT_SCOPES, CATALOGUE
from app.mcp.client import McpTools, ToolCallFailed, ToolsUnavailable
from app.mcp.server import MemoryBackend, build_server
from tests.test_mcp_client import TOKEN, tool_server  # noqa: F401 - shared HTTP fixture

SHORTLIST = {"approvalId": "a1", "runId": "run_20261202093000_0a1b2c3d", "candidateRefs": ["ats:1"]}


def session(agent, sink, fn):
    async def go():
        server = build_server(MemoryBackend(), sink, caller=lambda: {"agent": agent, "runId": "run_x"})
        async with create_connected_server_and_client_session(server) as client:
            return await fn(client)

    return anyio.run(go)


def test_the_sourcing_agent_cannot_finalise_a_shortlist_and_the_attempt_is_audited():
    sink = MemoryAuditSink()
    result = session("sourcing", sink, lambda c: c.call_tool("shortlist.finalise", SHORTLIST))
    assert result.isError and result.structuredContent["error"]["code"] == "scope_denied"
    assert sink.events == [
        {"runId": "run_x", "ts": sink.events[0]["ts"], "actor": "agent:sourcing", "type": "guardrail_block",
         "data": {"tool": "shortlist.finalise", "scope": "shortlist:write", "reason": "scope_denied"}}
    ]  # fmt: skip


def test_each_agent_lists_only_its_own_tools():
    for agent, scopes in AGENT_SCOPES.items():
        tools = session(agent, None, lambda c: c.list_tools()).tools
        assert {t.name for t in tools} == {t.name for t in CATALOGUE if t.scope in scopes}, agent
    assert session("nobody", None, lambda c: c.list_tools()).tools == []


def test_side_effecting_tools_belong_to_the_supervisor_alone():
    writers = {a for a, scopes in AGENT_SCOPES.items() if scopes & {"shortlist:write", "memory:write"}}
    assert writers == {"supervisor"}


def test_a_permitted_call_is_not_audited_as_a_block():
    sink = MemoryAuditSink()
    result = session("sourcing", sink, lambda c: c.call_tool("candidates.get", {"candidateRef": "ats:1"}))
    assert result.structuredContent["error"]["code"] == "not_found"  # allowed; the record just is not there
    assert sink.events == []


def test_over_http_the_agent_header_decides_the_scopes(tool_server):  # noqa: F811
    with pytest.raises(ToolCallFailed) as err:
        McpTools(tool_server, TOKEN, agent="sourcing").call("shortlist.finalise", SHORTLIST)
    assert err.value.code == "scope_denied"
    with pytest.raises(ToolsUnavailable):  # an unknown agent gets no session at all
        McpTools(tool_server, TOKEN, agent="intruder").list()
    res = httpx.post(tool_server + "/", headers={"X-Service-Token": TOKEN}, json={})
    assert res.status_code == 403  # no agent named
