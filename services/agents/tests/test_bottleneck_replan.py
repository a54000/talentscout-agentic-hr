"""TS-E3-02 (FR-AGT-3/4/4a/4b, UC-001): the supervisor names the bottleneck from the funnel, replans
with search strategies that keep every constraint, and escalates with options when that is not
enough. On the synthetic UC-001 set (500 profiles, TS-E2-01); tools through the catalogue only."""

from datetime import date

import pytest

from app.agents.supervisor import bottleneck
from app.agents.supervisor.runs import MemoryRunRepo, start_run
from app.agents.supervisor.state import MAX_REPLANS, FrozenConstraints
from app.agents.supervisor.workers import sourcing_worker
from app.connector.mapping import candidate_doc
from app.ingest.cv import mask
from app.mcp import catalogue
from app.mcp.catalogue import ToolError
from app.mcp.client import ToolCallFailed
from app.mcp.server import MemoryBackend
from app.synthetic.funnel import UC001
from app.synthetic.generate import NCR, Generator

AS_OF = date(2026, 12, 1)
# The synthetic set spreads UC-001 candidates across NCR; its funnel (TS-E2-01) has no location stage.
CONSTRAINTS = {
    "budgetMaxLpa": UC001["budget_lpa"],
    "noticeMaxDays": UC001["notice_days"],
    "locations": list(NCR),
    "minExperienceYears": UC001["min_years"],
    "maxExperienceYears": UC001["max_years"],
    "mandatorySkills": UC001["mandatory"],
}
REQ = {"externalRef": "ats:9001", "title": UC001["title"], "constraints": CONSTRAINTS}


class Tools:
    def __init__(self, b, agent=""):
        self.b, self.agent = b, agent

    def for_agent(self, agent, run_id=""):
        return Tools(self.b, agent)

    def call(self, name, arguments):
        assert catalogue.allowed(self.agent, catalogue.BY_NAME[name]), (self.agent, name)
        try:
            return catalogue.call(self.b, name, arguments)
        except ToolError as exc:
            raise ToolCallFailed(exc.code, exc.message) from None


@pytest.fixture(scope="module")
def backend():
    rows = [r for r in Generator(42, AS_OF).run().rows if "uc001Group" in r]
    b = MemoryBackend({"ats:9001": REQ})
    for i, r in enumerate(rows, 1):
        doc = {**candidate_doc({**r, "id": i}, "x"), "pii": {"name": r["candidate_name"]}}
        doc["group"] = r["uc001Group"]
        b.candidates[doc["externalRef"]] = doc
        body = mask("\n".join(r["cvText"].splitlines()[2:]), (r["candidate_name"],))
        b.chunks.append({"candidateRef": doc["externalRef"], "section": "experience", "text": body,
                         "embedding": b.embed([body])[0]})  # fmt: skip
    return b


@pytest.fixture(autouse=True)
def as_of(monkeypatch):
    """Last working days are dates: search as of the day the set was generated, not today."""
    import app.search.hybrid as hybrid

    real = hybrid.search

    def search(store, embed, req, query, limit=20, mode="hybrid", today=None, strategies=()):
        return real(store, embed, req, query, limit, mode, AS_OF, strategies)

    monkeypatch.setattr(hybrid, "search", search)


def run_uc001(backend, target=5):
    repo = MemoryRunRepo()
    run = start_run(REQ, repo, started_by="rec-1", workers={"sourcing": sourcing_worker(Tools(backend))},
                    target_shortlist=target)  # fmt: skip
    return run, repo.events(run["_id"])


def test_the_primary_bottleneck_is_the_stage_that_takes_the_count_below_the_target():
    uc = {"pool": 500, "experience": 80, "skills": 25, "budget": 12, "notice": 2, "location": 2}
    d = bottleneck.diagnose(uc, 5)
    assert (d["stage"], d["name"], d["before"], d["after"]) == ("notice", "notice period", 12, 2)
    assert bottleneck.diagnose({**uc, "notice": 6, "location": 6}, 5) is None
    assert bottleneck.diagnose({"pool": 3, "experience": 1}, 5)["stage"] == "pool"
    assert bottleneck.next_strategy("notice", []) == "serving_notice"
    assert bottleneck.next_strategy("notice", ["serving_notice"]) == "alternative_titles"
    assert bottleneck.next_strategy("notice", list(bottleneck.STRATEGIES)) is None
    assert bottleneck.options("notice", {"notice_max_days": 30})[0] == "Relax notice to 45 days?"


def test_uc001_names_notice_then_replans_with_serving_notice_and_alternative_titles(backend):
    run, events = run_uc001(backend)
    searches = [e["data"] for e in events if e["type"] == "observation" and e["data"]["agent"] == "sourcing"]
    first = searches[0]
    assert first["qualified"] == 2  # UC-001 step 4: only 2 qualify
    assert first["funnel"]["budget"] == 12 and first["funnel"]["notice"] == 2
    replans = [e["data"] for e in events if e["type"] == "replan"]
    assert replans[0]["bottleneck"] == "notice" and (replans[0]["before"], replans[0]["after"]) == (12, 2)
    assert "notice period takes the count from 12 to 2" in replans[0]["reason"]
    assert [r["strategies"] for r in replans] == [
        ["serving_notice"],
        ["serving_notice", "alternative_titles"],
    ]
    assert [s["qualified"] for s in searches] == [2, 4, 6]  # UC-001: +2 serving notice, +2 alternative titles
    assert run["status"] == "awaiting_approval" and run["pendingApproval"]["kind"] == "shortlist"
    groups = {backend.candidates[r]["group"] for r in searches[-1]["found"]}
    assert not {g for g in groups if g.startswith(("fails_budget", "fails_experience", "fails_skills"))}
    assert "fails_notice:long" not in groups and "fails_notice:serving_late" not in groups


def test_no_replan_changes_a_mandatory_constraint(backend):
    run, _ = run_uc001(backend)
    assert FrozenConstraints(**run["constraints"]) == FrozenConstraints.from_requirement(REQ)
    assert REQ["constraints"] == CONSTRAINTS and run["strategies"] == ["serving_notice", "alternative_titles"]


def test_fewer_than_target_after_three_replans_escalates_with_funnel_strategies_and_options(backend):
    run, events = run_uc001(backend, target=7)  # 6 is the most the set can give without relaxing anything
    assert run["status"] == "awaiting_approval" and run["pendingApproval"]["kind"] == "escalation"
    assert run["replans"] == MAX_REPLANS
    d = run["escalationDetail"]
    assert d["strategiesTried"] == ["serving_notice", "alternative_titles", "adjacent_skills"]
    assert d["qualified"] == 6 and d["target"] == 7 and d["bottleneck"] == "notice"
    assert d["funnel"]["pool"] == 500 and len(d["candidates"]) >= 6
    assert d["options"][0] == "Relax notice to 45 days?" and run["pendingApproval"]["options"] == d["options"]
    assert "only 6 of 7 qualify after 3 replans; primary bottleneck: notice period" == run["escalation"]
    (esc,) = [e["data"] for e in events if e["type"] == "escalation"]
    assert esc["options"] == d["options"] and esc["strategiesTried"] == d["strategiesTried"]
    assert run["status"] != "failed"
