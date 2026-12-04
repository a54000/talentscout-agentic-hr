"""TS-E4-02: agents discover and call tools through the MCP server over HTTP; when the server is
down, a run pauses with a clear reason and a retry continues it from its checkpoint."""

import socket
import threading
import time

import pytest
import uvicorn

from app.agents.supervisor.runs import MemoryRunRepo, create_run, execute_run, retry_run, sqlite_checkpointer
from app.agents.supervisor.workers import default_workers
from app.mcp.client import McpTools, ToolCallFailed, ToolsUnavailable
from app.mcp.server import MemoryBackend, build_server, http_app

TOKEN = "test-service-token-0123456789abcdef"  # noqa: S105 - test-only value
REQ = {"externalRef": "ats:7", "title": "Cloud Architect", "client": "Fictional Bank",
       "constraints": {"budgetMaxLpa": 45, "noticeMaxDays": 30, "locations": ["Gurgaon"],
                       "mandatorySkills": ["AWS", "Terraform"]},
       "openQuestionList": [{"id": "q1", "text": "Is hybrid work allowed?"}]}  # fmt: skip


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def tool_server():
    port = free_port()
    app = http_app(build_server(MemoryBackend({"ats:7": REQ})), TOKEN)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}/mcp"
    server.should_exit = True
    thread.join(timeout=5)


def test_the_agents_discover_the_catalogue_and_call_a_tool(tool_server):
    tools = McpTools(tool_server, TOKEN, agent="supervisor")
    listed = {t["name"]: t for t in tools.list()}
    # The supervisor's session (TS-E4-03): its 13 tools (with message.send, TS-E8-04, pitch.search and
    # pitch.drive_summary, TS-E9-01/03), not policy.check or memory.search_feedback.
    assert len(listed) == 13 and "pitch.search" in listed and "message.send" in listed
    assert "policy.check" not in listed
    assert listed["requirement.get"]["scope"] == "requirements:read"
    assert listed["shortlist.finalise"]["sideEffecting"] is True
    req = tools.call("requirement.get", {"requirementRef": "ats:7"})
    assert req["constraints"]["mandatorySkills"] == ["AWS", "Terraform"]
    with pytest.raises(ToolCallFailed) as err:
        tools.call("requirement.get", {"requirementRef": "ats:99"})
    assert err.value.code == "not_found"


def test_without_the_service_token_or_with_the_server_down_tools_are_unavailable(tool_server):
    with pytest.raises(ToolsUnavailable):
        McpTools(tool_server, "wrong-token").list()
    with pytest.raises(ToolsUnavailable) as err:
        McpTools(f"http://127.0.0.1:{free_port()}/mcp", TOKEN, timeout_s=2).list()
    assert "not reachable" in str(err.value)


def test_a_run_pauses_while_the_tool_server_is_down_and_a_retry_continues_it(tool_server, tmp_path):
    repo, saver = MemoryRunRepo(), sqlite_checkpointer(str(tmp_path / "runs.sqlite"))
    down = McpTools(f"http://127.0.0.1:{free_port()}/mcp", TOKEN, timeout_s=2)
    run = create_run(REQ, repo, "rec-1")
    out = execute_run(run, repo, workers=default_workers(down), checkpointer=saver)
    assert out["status"] == "paused" and "tool server is not reachable" in out["pauseReason"]
    events = repo.events(run["_id"])
    assert [e["type"] for e in events][:2] == [
        "plan",
        "status",
    ]  # planned, then paused at the first tool call
    assert events[-1]["data"]["status"] == "paused"

    # The tool server is back: the retry continues from the checkpoint and the worker uses the tool.
    again = retry_run(run["_id"], repo, saver, workers=default_workers(McpTools(tool_server, TOKEN)))
    assert again["status"] == "awaiting_approval" and "pauseReason" not in again
    observations = [e["data"] for e in repo.events(run["_id"]) if e["type"] == "observation"]
    assert (
        observations[0]["summary"]
        == "requirement: brief confirmed, 2 mandatory skills, 1 open client questions"
    )
