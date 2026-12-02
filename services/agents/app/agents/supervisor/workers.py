"""Worker agents that use tools (TS-E4-02). Every tool call goes through the MCP server (`Tools`);
no worker imports tool code. Workers not built yet stay stubs (graph.stub_worker).

The Requirement worker confirms the brief the run works to: it reads the requirement through
`requirement.get` and reports how many mandatory skills and open client questions there are.
"""

from __future__ import annotations

from typing import Any

from app.mcp.client import ToolCallFailed, Tools


def requirement_worker(tools: Tools):
    def worker(state: dict[str, Any]) -> dict[str, Any]:
        session = tools.for_agent("requirement", state.get("run_id", ""))  # TS-E4-03: its own scopes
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
