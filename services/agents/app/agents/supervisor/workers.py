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

import logging
import re
import time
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
        self,
        tools: Tools,
        limit: int = MAX_TOOL_CALLS_PER_STEP,
        run_id: str = "",
        step: int = 0,
        agent: str = "",
    ) -> None:
        self.tools, self.limit, self.calls, self.run_id, self.step = tools, limit, 0, run_id, step
        self.agent = agent
        self.per_tool: dict[str, int] = {}

    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if self.calls >= self.limit:
            raise LimitExceeded(f"more than {self.limit} tool calls in one step")
        self.calls += 1
        if name in SIDE_EFFECTING and "idempotencyKey" not in arguments:
            n = self.per_tool[name] = self.per_tool.get(name, 0) + 1
            arguments = {**arguments, "idempotencyKey": f"{self.run_id}:{self.step}:{name}:{n}"}
        started, meta = time.time(), {"tool": name, "agent": self.agent, "step": self.step}
        try:
            out = self.tools.call(name, arguments)
        except ToolCallFailed as exc:
            _trace_tool(self.run_id, started, {**meta, "ok": False, "errorCode": exc.code}, "WARNING")
            raise
        except Exception as exc:
            _trace_tool(self.run_id, started, {**meta, "ok": False, "errorCode": type(exc).__name__}, "ERROR")
            raise
        _trace_tool(self.run_id, started, {**meta, "ok": True, **_tool_counts(out)})
        return out


def _tool_counts(out: Any) -> dict[str, Any]:
    """Counts only: how many results, the funnel (TS-E5-03). Never the results themselves."""
    if not isinstance(out, dict):
        return {}
    counts = {f"{k}Count": len(v) for k, v in out.items() if isinstance(v, list)}
    return {**counts, **({"funnel": out["funnel"]} if isinstance(out.get("funnel"), dict) else {})}


def _trace_tool(run_id: str, started: float, meta: dict[str, Any], level: str = "DEFAULT") -> None:
    if not run_id:
        return
    try:
        from app.observability.tracing import get_tracer

        get_tracer().span(run_id, f"tool:{meta['tool']}", started, time.time(), meta, level)
    except Exception as exc:  # tracing never breaks a step
        logging.getLogger(__name__).debug("tool span skipped (%s)", type(exc).__name__)


def step_session(tools: Tools, agent: str, state: dict[str, Any]) -> CountedTools:
    """The session a worker uses for one step: its own agent's scopes (TS-E4-03), the step's tool-call
    limit (TS-E5-04) and deterministic idempotency keys (TS-E4-04)."""
    run_id = state.get("run_id", "")
    limit = (state.get("limits") or {}).get("maxToolCallsPerStep", MAX_TOOL_CALLS_PER_STEP)
    return CountedTools(tools.for_agent(agent, run_id), limit, run_id, state.get("iterations", 0) + 1, agent)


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


def search_query(req: dict[str, Any], strategies: list[str] | None = None) -> str:
    """The query the Sourcing agent writes from the brief (FR-AGT-6): title and mandatory skills, the
    same shape the retrieval evaluation measures (TS-E2-06). No boolean strings for anyone to write.
    With the alternative-titles strategy (TS-E3-02) the query names those titles too."""
    from app.search.relevance import alternative_titles

    skills = ((req.get("constraints") or {}).get("mandatorySkills")) or req.get("mustHave") or []
    title = str(req.get("title") or "").strip() or "Candidate"
    if "alternative_titles" in (strategies or []):
        alts = alternative_titles(req)
        title = f"{title} or {', '.join(alts)}" if alts else title
    return f"{title}. Must have: {', '.join(skills)}" if skills else title


def _funnel_text(f: dict[str, int]) -> str:
    stages = ("experience", "skills", "budget", "notice", "location")
    return f"{f.get('pool', 0)} in the pool → " + " → ".join(f"{s} {f.get(s, 0)}" for s in stages)


def sourcing_worker(tools: Tools, limit: int = 25):
    """TS-E2-05 (FR-AGT-6): finds candidates through tools only, at most 3 calls a step:
    1. `requirement.get` (the brief), 2. `memory.search_feedback` (first step only; TS-E4-05),
    3. `candidates.search_hybrid` (TS-E2-04: hard filters first, then vector + keyword).
    Returns the funnel per stage and the candidates found with their CV evidence (kept in the run
    state, not in the trace: the trace holds refs and counts only)."""

    def worker(state: dict[str, Any]) -> dict[str, Any]:
        session = step_session(tools, "sourcing", state)
        out: dict[str, Any] = {}
        earlier = [
            o for o in state.get("observations") or [] if o.get("agent") == "sourcing" and "memories" in o
        ]
        try:
            req = session.call("requirement.get", {"requirementRef": state["requirement_ref"]})
        except ToolCallFailed as exc:
            return {"summary": f"sourcing: could not read the brief ({exc.code})", "qualified": 0}
        notes_said = ""
        if not earlier:  # a replan reuses the feedback already in the trace
            try:
                found = session.call("memory.search_feedback", {"requirementRef": state["requirement_ref"]})
            except ToolCallFailed as exc:  # memory is advice: the plan goes on without it
                out["memories"], notes_said = [], f"past feedback not available ({exc.code})"
            else:
                notes = [{"text": n["text"], "score": n.get("score")} for n in found.get("feedback") or []]
                family = found.get("roleFamily")
                out.update(memories=notes, roleFamily=family)
                notes_said = (
                    f"{len(notes)} past feedback notes for {family} roles taken into account"
                    if notes
                    else f"no past feedback for {family} roles yet"
                )
        strategies = list(state.get("strategies") or [])  # TS-E3-02: added by replans
        query = search_query(req, strategies)
        try:
            args = {"requirementRef": state["requirement_ref"], "query": query, "limit": limit,
                    **({"strategies": strategies} if strategies else {})}  # fmt: skip
            res = session.call("candidates.search_hybrid", args)
        except ToolCallFailed as exc:
            said = f"sourcing: search failed ({exc.code})"
            return {**out, "summary": f"{said}; {notes_said}" if notes_said else said, "qualified": 0}
        results = res.get("results") or []
        funnel = res.get("funnel") or {}
        # qualified: within every limit with every value known (TS-E3-02); unknowns are found, not counted
        qualified = sum(1 for r in results if not r.get("unknown"))
        found_said = f"{qualified} qualify, {len(results)} found ({_funnel_text(funnel)})"
        if strategies:
            found_said += f"; strategies: {', '.join(strategies)}"
        if res.get("vectorUnavailable"):
            found_said += "; meaning-based search was unavailable, keyword only"
        candidates = [{k: r.get(k) for k in ("candidateRef", "score", "matchedBy", "evidence", "unknown")}
                      for r in results]  # fmt: skip
        return {
            **out,
            "summary": f"sourcing: {found_said}" + (f"; {notes_said}" if notes_said else ""),
            "qualified": qualified,
            "funnel": funnel,
            "candidates": candidates,
            "found": [r["candidateRef"] for r in results],
        }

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


def default_workers(tools: Tools, router: Any = None) -> dict[str, Any]:
    """With a model router, screening runs too (TS-E6-02); without one it stays a stub."""
    workers = {"requirement": requirement_worker(tools), "sourcing": sourcing_worker(tools),
               "remember": remember_feedback(tools)}  # fmt: skip
    if router is not None:
        from app.agents.supervisor.screening import screening_worker

        workers["screening"] = screening_worker(tools, router)
    return workers
