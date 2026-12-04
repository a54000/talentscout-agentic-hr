"""TS-E2-05 (FR-AGT-6): the Sourcing agent writes the search from the brief, finds candidates through
MCP tools only (at most 5 calls), returns them with CV evidence and reports the funnel per stage.
On the synthetic UC-001 set (500 profiles, TS-E2-01)."""

from datetime import date

import pytest

from app.agents.supervisor.runs import MemoryRunRepo, create_run, execute_run
from app.agents.supervisor.workers import search_query, sourcing_worker
from app.connector.mapping import candidate_doc
from app.ingest.cv import mask
from app.mcp import catalogue
from app.mcp.catalogue import ToolError
from app.mcp.client import ToolCallFailed
from app.mcp.server import MemoryBackend
from app.synthetic.funnel import UC001
from app.synthetic.generate import Generator

AS_OF = date(2026, 12, 1)
CONSTRAINTS = {
    "budgetMaxLpa": UC001["budget_lpa"],
    "noticeMaxDays": UC001["notice_days"],
    "locations": [UC001["location"]],
    "minExperienceYears": UC001["min_years"],
    "maxExperienceYears": UC001["max_years"],
    "mandatorySkills": UC001["mandatory"],
}
REQ = {"externalRef": "ats:9001", "title": UC001["title"], "constraints": CONSTRAINTS}


@pytest.fixture(scope="module")
def uc001():
    """The UC-001 rows as the connector stores them, with masked CV chunks (no header, no contacts)."""
    rows = [r for r in Generator(42, AS_OF).run().rows if "uc001Group" in r]
    b = MemoryBackend({"ats:9001": REQ})
    groups = {}
    for i, r in enumerate(rows, 1):
        doc = {**candidate_doc({**r, "id": i}, "x"), "pii": {"name": r["candidate_name"]}}
        b.candidates[doc["externalRef"]] = doc
        groups[doc["externalRef"]] = r["uc001Group"]
        body = mask("\n".join(r["cvText"].splitlines()[2:]), (r["candidate_name"],))
        exp, _, skills = body.partition("Skills:")
        b.chunks.append({"candidateRef": doc["externalRef"], "section": "experience", "text": exp,
                         "embedding": b.embed([exp])[0]})  # fmt: skip
        b.chunks.append({"candidateRef": doc["externalRef"], "section": "skills", "text": "Skills:" + skills,
                         "embedding": b.embed([skills])[0]})  # fmt: skip
    return b, groups, rows


class CountingTools:
    """The tool server without the transport; scopes checked as the MCP server does; calls counted."""

    def __init__(self, b, agent="", calls=None):
        self.b, self.agent, self.calls = b, agent, calls if calls is not None else []

    def for_agent(self, agent, run_id=""):
        return type(self)(self.b, agent, self.calls)

    def call(self, name, arguments):
        assert catalogue.allowed(self.agent, catalogue.BY_NAME[name]), (self.agent, name)
        self.calls.append(name)
        try:
            return catalogue.call(self.b, name, arguments)
        except ToolError as exc:
            raise ToolCallFailed(exc.code, exc.message) from None


def step(b, state=None):
    tools = CountingTools(b)
    out = sourcing_worker(tools)({"run_id": "run_x", "requirement_ref": "ats:9001", **(state or {})})
    return out, tools.calls


def test_the_query_comes_from_the_brief_not_from_a_person():
    assert search_query(
        {"title": "AWS Cloud Architect", "constraints": {"mandatorySkills": ["AWS", "EKS"]}}
    ) == ("AWS Cloud Architect. Must have: AWS, EKS")
    assert search_query({"title": "Payroll Lead", "mustHave": []}) == "Payroll Lead"


def test_at_most_5_tool_calls_and_candidates_come_with_cv_evidence(uc001):
    b, groups, _ = uc001
    out, calls = step(b)
    assert calls == ["requirement.get", "memory.search_feedback", "candidates.search_hybrid"]
    assert out["qualified"] == len(out["candidates"]) > 0
    for c in out["candidates"]:
        assert (
            c["evidence"]["text"] and "@" not in c["evidence"]["text"] and "9000" not in c["evidence"]["text"]
        )
    again, calls = step(b, {"observations": [{"agent": "sourcing", "memories": []}]})
    assert calls == ["requirement.get", "candidates.search_hybrid"]  # a replan does not re-read memory


def test_on_uc001_the_funnel_is_reported_per_stage_and_nobody_outside_a_limit_is_found(uc001):
    b, groups, rows = uc001
    out, _ = step(b)
    f = out["funnel"]
    assert list(f) == ["pool", "experience", "budget", "notice", "location", "skills"]
    assert f["pool"] == 500 and f["pool"] >= f["experience"] >= f["budget"] >= f["notice"] >= f["location"]
    assert f["skills"] <= f["location"]
    found = {groups[r] for r in out["found"]}
    assert not {g for g in found if g.startswith(("fails_budget", "fails_experience"))}
    assert "fails_notice:long" not in found
    for ref in out["found"]:  # every candidate found is within every limit the brief sets
        c = b.candidates[ref]
        assert c["expectedCtcLpa"] is None or c["expectedCtcLpa"] <= 45
        assert c["totalExperienceYears"] is None or 12 <= c["totalExperienceYears"] <= 18
    assert "500 in the pool → experience" in out["summary"]


def test_the_trace_gets_refs_and_counts_never_cv_text(uc001):
    b, _, _ = uc001
    repo = MemoryRunRepo()
    run = create_run(REQ, repo, "rec-1")
    execute_run(run, repo, {"sourcing": sourcing_worker(CountingTools(b))})
    (obs,) = [
        e["data"]
        for e in repo.events(run["_id"])
        if e["type"] == "observation" and e["data"]["agent"] == "sourcing"
    ][:1]
    assert obs["funnel"]["pool"] == 500 and obs["found"]
    assert "Worked with" not in str(repo.events(run["_id"]))  # CV text stays in the run state


def test_a_failed_search_is_reported_and_the_run_goes_on(uc001):
    class NoSearch(CountingTools):
        def call(self, name, arguments):
            if name == "candidates.search_hybrid":
                raise ToolCallFailed("tool_error", "boom")
            return super().call(name, arguments)

    b, _, _ = uc001
    out = sourcing_worker(NoSearch(b))({"run_id": "r", "requirement_ref": "ats:9001"})
    assert out["qualified"] == 0 and "search failed (tool_error)" in out["summary"]
