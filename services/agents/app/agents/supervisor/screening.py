"""Screening worker with a bounded parallel fan-out (TS-E6-02, NFR-5; plan step 3).

For each candidate sourcing found, the worker reads the masked CV through the MCP tool
`candidates.get_resume_chunks`, then runs the evidence-based must-have check (`app.audit.musthave`).
A skill the CV names is `met` with that line. The local model is asked only about the rest,
`pii=True`, so the router keeps it on Ollama. Its quotes must be found in the CV.

**Fan-out.** Candidates are screened in parallel, at most `concurrency` at a time
(`AGENTS_SCREENING_CONCURRENCY`, default 4; 1 = sequential). The limit protects the local model
and the tool server: Ollama serves `OLLAMA_NUM_PARALLEL` requests at once and queues the rest.
Each candidate has its own tool session with the step's tool-call limit (FR-AGT-5), because one
session for 20 candidates would need 20 calls in one step. One candidate's failure does not stop
the others. Results come back in the order sourcing ranked them, whatever order they finish in.

**Qualified** after screening: candidates sourcing found within every limit (no `unknown` value)
with no mandatory skill `not_met`. A skill the CV does not show is `unknown`, never `not_met`
(TS-E7-08), so it stays in for the recruiter to check. The trace gets counts only. Verdicts stay in
the run state, with quotes, for the shortlist.
"""

from __future__ import annotations

import contextvars
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from app.agents.supervisor.state import LimitExceeded
from app.llm.router import ModelUnavailable
from app.mcp.client import ToolCallFailed, Tools

DEFAULT_CONCURRENCY = 4
MAX_CONCURRENCY = 8


def concurrency_from_env() -> int:
    try:
        n = int(os.getenv("AGENTS_SCREENING_CONCURRENCY", DEFAULT_CONCURRENCY))
    except ValueError:
        n = DEFAULT_CONCURRENCY
    return max(1, min(n, MAX_CONCURRENCY))


class TokenCounter:
    """Wraps the model router: adds up tokens across threads for the run's budget (TS-E5-04)."""

    def __init__(self, router: Any) -> None:
        self.router, self.tokens, self.calls = router, 0, 0
        self.usage: dict[str, dict[str, int]] = {}  # TS-E6-03: per model route {calls, tokensIn, tokensOut}
        self._lock = threading.Lock()

    def complete(self, request: Any) -> Any:
        result = self.router.complete(request)
        t_in, t_out = int(result.tokens_in or 0), int(result.tokens_out or 0)
        with self._lock:
            self.tokens += t_in + t_out
            self.calls += 1
            u = self.usage.setdefault(str(getattr(result, "route", "") or "unknown"),
                                      {"calls": 0, "tokensIn": 0, "tokensOut": 0})  # fmt: skip
            u["calls"] += 1
            u["tokensIn"] += t_in
            u["tokensOut"] += t_out
        return result


def screen_one(
    tools: Tools, state: dict[str, Any], req: dict[str, Any], ref: str, router: Any
) -> dict[str, Any]:
    from app.agents.supervisor.workers import step_session
    from app.audit.musthave import must_have

    session = step_session(tools, "screening", state)
    try:
        chunks = session.call("candidates.get_resume_chunks", {"candidateRef": ref})
    except ToolCallFailed as exc:
        return {"candidateRef": ref, "error": exc.code}
    sections = chunks.get("sections") or []
    if not sections:
        return {"candidateRef": ref, "error": "no_cv"}
    result = must_have(req, sections, router)
    verdicts = (result or {}).get("skills") or []
    return {
        "candidateRef": ref,
        "verdicts": [{k: v.get(k) for k in ("skill", "verdict", "quote", "source")} for v in verdicts],
        "notMet": [v["skill"] for v in verdicts if v["verdict"] == "not_met"],
        "unknown": [v["skill"] for v in verdicts if v["verdict"] == "unknown"],
        "evidence": (result or {}).get("evidence") or {"claims": 0, "supported": 0},
    }


def screening_worker(tools: Tools, router: Any, concurrency: int | None = None):
    def worker(state: dict[str, Any]) -> dict[str, Any]:
        from app.agents.supervisor.workers import step_session

        width = concurrency or concurrency_from_env()
        candidates = state.get("candidates") or []
        if not candidates:
            return {"summary": "screening: no candidates to screen", "qualified": 0, "screening": []}
        try:
            req = step_session(tools, "screening", state).call(
                "requirement.get", {"requirementRef": state["requirement_ref"]}
            )
        except ToolCallFailed as exc:
            return {"summary": f"screening: could not read the brief ({exc.code})",
                    "qualified": state.get("qualified", 0)}  # fmt: skip
        counter = TokenCounter(router)
        refs = [c["candidateRef"] for c in candidates]
        started = time.monotonic()

        def one(ref: str) -> dict[str, Any]:
            try:
                return screen_one(tools, state, req, ref, counter)
            except LimitExceeded:
                raise
            except Exception as exc:  # one candidate's failure does not stop the others
                return {"candidateRef": ref, "error": type(exc).__name__}

        with ThreadPoolExecutor(max_workers=min(width, len(refs)), thread_name_prefix="screen") as pool:
            # each task keeps the run's context (trace id) and the results keep sourcing's order
            futures = [pool.submit(contextvars.copy_context().run, one, ref) for ref in refs]
            results = [f.result() for f in futures]
        seconds = round(time.monotonic() - started, 2)
        within = {c["candidateRef"] for c in candidates if not c.get("unknown")}
        down = sum(1 for r in results if r.get("error") == "AllRoutesFailed")
        if down:  # TS-E6-07: the model is down; pause rather than drop these candidates
            raise ModelUnavailable(f"screening: no model answered for {down} of {len(refs)} candidates")
        ok = [r for r in results if "error" not in r]
        qualified = [r["candidateRef"] for r in ok if not r["notMet"] and r["candidateRef"] in within]
        failed = len(results) - len(ok)
        said = (f"screening: {len(ok)} of {len(refs)} screened in {seconds}s ({min(width, len(refs))} at a "
                f"time); {len(qualified)} qualify with no mandatory skill missing")  # fmt: skip
        if failed:
            said += f"; {failed} could not be screened"
        return {
            "summary": said,
            "qualified": len(qualified),
            "screening": results,
            "screened": len(ok),
            "screeningSeconds": seconds,
            "concurrency": min(width, len(refs)),
            "tokens": counter.tokens,
            "usage": counter.usage,  # TS-E6-03: model routes and tokens, for the dashboard
            "evidence": {
                k: sum((r.get("evidence") or {}).get(k, 0) for r in ok) for k in ("claims", "supported")
            },
        }

    return worker
