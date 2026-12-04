"""TS-E6-02 (NFR-5): candidates are screened in parallel, at most N at a time, in less time than one
after another; the results do not depend on the order they finish in. Synthetic UC-001 data."""

import json
import threading
import time

import pytest

from app.agents.supervisor.runs import MemoryRunRepo, create_run, execute_run
from app.agents.supervisor.screening import concurrency_from_env, screening_worker
from app.agents.supervisor.workers import sourcing_worker
from app.ingest.cv import mask, sections
from app.llm.router import LLMResult
from app.tools.parsers import _canonical_skills
from tests.test_sourcing_agent import REQ, CountingTools, uc001  # noqa: F401 - uc001 is a fixture

MODEL_S, TOOL_S = 0.04, 0.01


class SlowModel:
    """A local model that takes MODEL_S per call and records how many calls run at once. It says
    nothing it cannot quote: every skill it is asked about comes back `unknown`."""

    def __init__(self):
        self.now = self.peak = self.calls = 0
        self.lock = threading.Lock()

    def complete(self, request):
        assert request.pii is True and request.task == "audit.evidence"
        with self.lock:
            self.now += 1
            self.calls += 1
            self.peak = max(self.peak, self.now)
        time.sleep(MODEL_S)
        with self.lock:
            self.now -= 1
        return LLMResult(json.dumps({"skills": []}), "local", "fake", 10, 5, MODEL_S)


class SlowTools(CountingTools):
    def call(self, name, arguments):
        time.sleep(TOOL_S)  # an MCP round trip
        return super().call(name, arguments)


@pytest.fixture(scope="module")
def found(uc001):  # noqa: F811
    """20 UC-001 candidates as sourcing hands them over. Their CVs miss some mandatory skills, so
    the model is asked about those; the CV sections are masked, as the CV parser stores them."""
    b, groups, rows = uc001
    for i, row in enumerate(rows, 1):
        secs = sections(row["cvText"])
        b.candidates[f"ats:{i}"]["cvParse"] = {
            "status": "parsed",
            "sections": [
                {"name": x["name"], "text": mask(x["text"], (row["candidate_name"],))} for x in secs
            ],
        }
    refs = [r for r in b.candidates if groups[r] == "fails_skills"][:20]
    return b, {"candidates": [{"candidateRef": r, "unknown": []} for r in refs]}


def screen(b, out, width):
    _canonical_skills.cache_clear()  # each mode starts cold: a fair comparison
    model, tools = SlowModel(), SlowTools(b)
    state = {"run_id": "r", "requirement_ref": "ats:9001", "candidates": out["candidates"]}
    started = time.monotonic()
    res = screening_worker(tools, model, concurrency=width)(state)
    return res, model, tools, time.monotonic() - started


def test_20_candidates_bounded_concurrency_and_faster_than_sequential(found):
    b, out = found
    seq, seq_model, seq_tools, seq_s = screen(b, out, 1)
    par, par_model, par_tools, par_s = screen(b, out, 4)
    assert seq_model.peak == 1 and 1 < par_model.peak <= 4  # bounded
    assert par_model.calls == seq_model.calls > 0
    assert par_tools.calls.count("candidates.get_resume_chunks") == 20
    assert par_s < seq_s * 0.5, (seq_s, par_s)
    # the same answer, in sourcing's order, whatever order the threads finished in
    assert par["screening"] == seq["screening"] and par["qualified"] == seq["qualified"]
    assert [r["candidateRef"] for r in par["screening"]] == [c["candidateRef"] for c in out["candidates"]]
    assert par["concurrency"] == 4 and par["screened"] == 20 and par["tokens"] == 15 * par_model.calls


def test_verdicts_come_from_the_cv_and_unknown_is_not_a_rejection(found):
    b, out = found
    res, *_ = screen(b, out, 4)
    for r in res["screening"]:
        assert r["notMet"] == []  # the model said nothing it could quote: unknown, never not_met
        for v in r["verdicts"]:
            assert v["verdict"] in ("met", "unknown")
            assert (v["verdict"] == "met") == bool(v["quote"])
    within = sum(1 for c in out["candidates"] if not c.get("unknown"))
    assert res["qualified"] == within


def test_one_failing_candidate_does_not_stop_the_others(found):
    b, out = found
    bad = out["candidates"][3]["candidateRef"]

    class Flaky(CountingTools):
        def call(self, name, arguments):
            if arguments.get("candidateRef") == bad:
                raise RuntimeError("boom")
            return super().call(name, arguments)

    state = {"run_id": "r", "requirement_ref": "ats:9001", "candidates": out["candidates"]}
    res = screening_worker(Flaky(b), SlowModel(), concurrency=4)(state)
    assert res["screened"] == 19 and "1 could not be screened" in res["summary"]
    assert res["screening"][3] == {"candidateRef": bad, "error": "RuntimeError"}


def test_concurrency_setting_is_bounded(monkeypatch):
    for raw, want in (("1", 1), ("6", 6), ("64", 8), ("0", 1), ("x", 4)):
        monkeypatch.setenv("AGENTS_SCREENING_CONCURRENCY", raw)
        assert concurrency_from_env() == want


def test_in_a_run_the_trace_gets_counts_and_timing_never_quotes(found):
    b, _ = found
    repo = MemoryRunRepo()
    run = create_run(REQ, repo, "rec-1")
    workers = {"sourcing": sourcing_worker(CountingTools(b), limit=20),
               "screening": screening_worker(CountingTools(b), SlowModel(), concurrency=4)}  # fmt: skip
    execute_run(run, repo, workers)
    obs = [e["data"] for e in repo.events(run["_id"]) if e["type"] == "observation"]
    screened = [o for o in obs if o["agent"] == "screening"]
    found_by_sourcing = [o for o in obs if o["agent"] == "sourcing"][0]["found"]
    assert screened and screened[0]["screened"] == len(found_by_sourcing) > 0
    assert "screeningSeconds" in screened[0]
    assert "Worked with" not in json.dumps(repo.events(run["_id"]), default=str)
