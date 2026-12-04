"""Screening fan-out: sequential vs parallel on 20 synthetic UC-001 candidates (TS-E6-02, NFR-5).

  cd services/agents
  python scripts/screening_benchmark.py --simulate 1.0          # a stand-in model taking 1 s a call
  AGENTS_LOCAL_MODEL=llama3.1:8b .venv/bin/python scripts/screening_benchmark.py --widths 1 2 4
      # the real local model on the Mac. Ollama queues requests beyond OLLAMA_NUM_PARALLEL, so set it
      # (e.g. `launchctl setenv OLLAMA_NUM_PARALLEL 4`, then restart Ollama) to measure real overlap.

Synthetic data only (the generator's UC-001 set, CVs masked). Prints one row per width.
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.agents.supervisor.screening import screening_worker  # noqa: E402
from app.connector.mapping import candidate_doc  # noqa: E402
from app.ingest.cv import mask, sections  # noqa: E402
from app.llm.router import LLMResult  # noqa: E402
from app.mcp import catalogue  # noqa: E402
from app.mcp.catalogue import ToolError  # noqa: E402
from app.mcp.client import ToolCallFailed  # noqa: E402
from app.mcp.server import MemoryBackend  # noqa: E402
from app.synthetic.funnel import UC001  # noqa: E402
from app.synthetic.generate import Generator  # noqa: E402
from app.tools.parsers import _canonical_skills  # noqa: E402

REQ = {
    "externalRef": "ats:9001",
    "title": UC001["title"],
    "constraints": {"mandatorySkills": UC001["mandatory"]},
}


class LocalTools:
    """The tool catalogue in process (scopes checked), as the MCP server runs it."""

    def __init__(self, backend, agent=""):
        self.b, self.agent = backend, agent

    def for_agent(self, agent, run_id=""):
        return LocalTools(self.b, agent)

    def call(self, name, arguments):
        assert catalogue.allowed(self.agent, catalogue.BY_NAME[name])
        try:
            return catalogue.call(self.b, name, arguments)
        except ToolError as exc:
            raise ToolCallFailed(exc.code, exc.message) from None


class Simulated:
    def __init__(self, seconds):
        self.s, self.now, self.peak, self.calls, self.lock = seconds, 0, 0, 0, threading.Lock()

    def complete(self, request):
        with self.lock:
            self.now += 1
            self.calls += 1
            self.peak = max(self.peak, self.now)
        time.sleep(self.s)
        with self.lock:
            self.now -= 1
        return LLMResult(json.dumps({"skills": []}), "simulated", "simulated", 0, 0, self.s)


def backend_and_candidates(n: int):
    rows = [r for r in Generator(42, date(2026, 12, 1)).run().rows if "uc001Group" in r]
    b, refs = MemoryBackend({"ats:9001": REQ}), []
    for i, r in enumerate(rows, 1):
        doc = candidate_doc({**r, "id": i}, "x")
        secs = [
            {"name": s["name"], "text": mask(s["text"], (r["candidate_name"],))}
            for s in sections(r["cvText"])
        ]
        doc["cvParse"] = {"status": "parsed", "sections": secs}
        b.candidates[doc["externalRef"]] = doc
        if r["uc001Group"] == "fails_skills":  # some skills missing: the model is asked about them
            refs.append(doc["externalRef"])
    return b, [{"candidateRef": r, "unknown": []} for r in refs[:n]]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--simulate", type=float, help="a stand-in model taking this many seconds a call")
    ap.add_argument("--widths", type=int, nargs="+", default=[1, 2, 4, 8])
    ap.add_argument("--candidates", type=int, default=20)
    a = ap.parse_args()
    b, candidates = backend_and_candidates(a.candidates)
    if a.simulate is None:
        from app.llm.router import router_from_settings

        model, label = router_from_settings(), "local model"
    else:
        model, label = Simulated(a.simulate), f"simulated {a.simulate}s a call"
    print(f"{len(candidates)} candidates, {label}\n")
    print("| Concurrency | Seconds | Speed-up | Model calls | Peak in flight |")
    print("|---|---|---|---|---|")
    base = None
    for width in a.widths:
        _canonical_skills.cache_clear()
        if isinstance(model, Simulated):
            model.peak = model.calls = 0
        state = {"run_id": "bench", "requirement_ref": "ats:9001", "candidates": candidates}
        started = time.monotonic()
        out = screening_worker(LocalTools(b), model, concurrency=width)(state)
        took = time.monotonic() - started
        base = base or took
        calls = model.calls if isinstance(model, Simulated) else "-"
        peak = model.peak if isinstance(model, Simulated) else "-"
        print(f"| {width} | {took:.1f} | {base / took:.1f}x | {calls} | {peak} |")
        assert out["screened"] == len(candidates), out["summary"]
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
