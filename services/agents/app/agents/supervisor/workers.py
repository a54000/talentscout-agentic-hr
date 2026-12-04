"""Worker agents that use tools (TS-E4-02). Every tool call goes through the MCP server (`Tools`);
no worker imports tool code. Workers not built yet stay stubs (graph.stub_worker).

The Requirement worker confirms the brief the run works to: it reads the requirement through
`requirement.get` and reports how many mandatory skills and open client questions there are.

TS-E4-05 (FR-MEM-2/3): the Sourcing worker starts its plan by reading the feedback recruiters gave
on earlier, similar requirements (`memory.search_feedback`) and puts it in the trace; candidate
search itself comes with the UC-001 sourcing stories. After the approval gate the supervisor saves
each rejection reason the recruiter gave (`memory.save_feedback`, with the approval id).
"""

from __future__ import annotations

import re
from typing import Any

from app.agents.supervisor.state import MAX_TOOL_CALLS_PER_STEP, LimitExceeded
from app.mcp.client import ToolCallFailed, Tools

SIDE_EFFECTING = frozenset({"shortlist.finalise", "memory.save_feedback"})


class CountedTools:
    """One agent step's tool session.

    - FR-AGT-5: at most `limit` tool calls in the step (TS-E5-04).
    - TS-E4-04: calls that change data carry an idempotency key `<run>:<step>:<tool>:<n>`. A step
      that runs again after a crash makes the same calls in the same order, so it sends the same
      keys, and the tool server returns the stored results instead of acting twice.
    """

    def __init__(
        self, tools: Tools, limit: int = MAX_TOOL_CALLS_PER_STEP, run_id: str = "", step: int = 0
    ) -> None:
        self.tools, self.limit, self.calls, self.run_id, self.step = tools, limit, 0, run_id, step
        self.per_tool: dict[str, int] = {}

    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if self.calls >= self.limit:
            raise LimitExceeded(f"more than {self.limit} tool calls in one step")
        self.calls += 1
        if name in SIDE_EFFECTING and "idempotencyKey" not in arguments:
            n = self.per_tool[name] = self.per_tool.get(name, 0) + 1
            arguments = {**arguments, "idempotencyKey": f"{self.run_id}:{self.step}:{name}:{n}"}
        return self.tools.call(name, arguments)


def step_session(tools: Tools, agent: str, state: dict[str, Any]) -> CountedTools:
    """The session a worker uses for one step: its own agent's scopes (TS-E4-03), the step's tool-call
    limit (TS-E5-04) and deterministic idempotency keys (TS-E4-04)."""
    run_id = state.get("run_id", "")
    limit = (state.get("limits") or {}).get("maxToolCallsPerStep", MAX_TOOL_CALLS_PER_STEP)
    return CountedTools(tools.for_agent(agent, run_id), limit, run_id, state.get("iterations", 0) + 1)


def requirement_worker(tools: Tools):
    def worker(state: dict[str, Any]) -> dict[str, Any]:
        session = step_session(tools, "requirement", state)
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


def sourcing_worker(tools: Tools):
    def worker(state: dict[str, Any]) -> dict[str, Any]:
        earlier = [
            o for o in state.get("observations") or [] if o.get("agent") == "sourcing" and "memories" in o
        ]
        if earlier:  # a replan: the feedback was read at the first sourcing step and is in the trace
            n = len(earlier[0]["memories"])
            return {"summary": f"sourcing: {n} past feedback notes still apply; candidate search comes "
                    "with the sourcing stories"}  # fmt: skip
        session = step_session(tools, "sourcing", state)
        try:
            found = session.call("memory.search_feedback", {"requirementRef": state["requirement_ref"]})
        except ToolCallFailed as exc:  # memory is advice: the plan goes on without it
            return {"summary": f"sourcing: past feedback not available ({exc.code})", "memories": []}
        notes = [{"text": n["text"], "score": n.get("score")} for n in found.get("feedback") or []]
        family = found.get("roleFamily")
        said = (
            f"{len(notes)} past feedback notes for {family} roles taken into account"
            if notes
            else (f"no past feedback for {family} roles yet")
        )
        return {"summary": f"sourcing: {said}; candidate search comes with the sourcing stories",
                "memories": notes, "roleFamily": family}  # fmt: skip

    return worker


REF = re.compile(r"^ats:\d+$")


def remember_feedback(tools: Tools):
    """After the gate: save every rejection reason of a shortlist decision (FR-MEM-2). One failure
    does not stop the others; the run is already decided, so nothing here can change it."""

    def remember(state: dict[str, Any]) -> dict[str, Any]:
        decision = state.get("decision") or {}
        if decision.get("kind") != "shortlist" or not decision.get("approvalId"):
            return {"remembered": {"saved": 0, "failed": 0}}
        rejects = [
            d
            for d in decision.get("decisions") or []
            if d.get("decision") == "reject" and REF.match(str(d.get("item"))) and d.get("reason")
        ]
        run_id = state.get("run_id", "")
        session = CountedTools(tools.for_agent("supervisor", run_id), max(len(rejects), 1), run_id,
                               state.get("iterations", 0) + 1)  # fmt: skip
        saved = failed = 0
        for d in rejects:
            try:
                session.call("memory.save_feedback", {"approvalId": decision["approvalId"],
                             "requirementRef": state["requirement_ref"], "candidateRef": d["item"],
                             "text": d["reason"]})  # fmt: skip
                saved += 1
            except ToolCallFailed:
                failed += 1
        return {"remembered": {"saved": saved, "failed": failed}}

    return remember


def default_workers(tools: Tools) -> dict[str, Any]:
    return {"requirement": requirement_worker(tools), "sourcing": sourcing_worker(tools),
            "remember": remember_feedback(tools)}  # fmt: skip
