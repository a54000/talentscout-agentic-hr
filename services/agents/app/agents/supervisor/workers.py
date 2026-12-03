"""Worker agents that use tools (TS-E4-02). Every tool call goes through the MCP server (`Tools`);
no worker imports tool code. Workers not built yet stay stubs (graph.stub_worker).

The Requirement worker confirms the brief the run works to: it reads the requirement through
`requirement.get` and reports how many mandatory skills and open client questions there are.
"""

from __future__ import annotations

from typing import Any

from app.agents.supervisor.state import MAX_TOOL_CALLS_PER_STEP, LimitExceeded
from app.mcp.client import ToolCallFailed, Tools


class CountedTools:
    """FR-AGT-5: at most `limit` tool calls in one agent step (a fresh counter per step)."""

    def __init__(self, tools: Tools, limit: int = MAX_TOOL_CALLS_PER_STEP) -> None:
        self.tools, self.limit, self.calls = tools, limit, 0

    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if self.calls >= self.limit:
            raise LimitExceeded(f"more than {self.limit} tool calls in one step")
        self.calls += 1
        return self.tools.call(name, arguments)


def requirement_worker(tools: Tools):
    def worker(state: dict[str, Any]) -> dict[str, Any]:
        limit = (state.get("limits") or {}).get("maxToolCallsPerStep", MAX_TOOL_CALLS_PER_STEP)
        session = CountedTools(
            tools.for_agent("requirement", state.get("run_id", "")), limit
        )  # TS-E4-03/E5-04
        try:
            req = session.call("requirement.get", {"requirementRef": state["requirement_ref"]})
        except ToolCallFailed as exc:  # the tool answered: the run carries on and says why
            return {"summary": f"requirement: could not read the brief ({exc.code})"}
        skills = len(((req.get("constraints") or {}).get("mandatorySkills")) or req.get("mustHave") or [])
        questions = len(req.get("openQuestions") or [])
        return {
            "summary": f"requirement: brief confirmed, {skills} mandatory skills, "
            f"{questions} open client questions"
        }

    return worker


def default_workers(tools: Tools) -> dict[str, Any]:
    return {"requirement": requirement_worker(tools)}
