"""TS-E4-05 (FR-MEM-2, FR-MEM-3): an approved rejection reason is saved masked, embedded locally and
tagged by role family; a later, similar requirement retrieves it when the Sourcing agent plans, and
the run trace shows it. Synthetic data only."""

import pytest

from app.agents.supervisor.runs import MemoryRunRepo, create_run, execute_run, resume_run, sqlite_checkpointer
from app.agents.supervisor.workers import default_workers
from app.llm.router import PolicyViolation, Router, default_routes
from app.mcp import catalogue
from app.mcp.catalogue import ToolError
from app.mcp.client import ToolCallFailed
from app.mcp.server import MemoryBackend
from app.memory.feedback import DOC_PREFIX, QUERY_PREFIX, role_family

APR = "apr_" + "c" * 32
RUN = "run_20261204100000_0a1b2c3d"
CLOUD = {"title": "AWS Cloud Architect", "constraints": {"mandatorySkills": ["AWS", "EKS", "Terraform"]}}
JAVA = {"title": "Senior Java Developer", "constraints": {"mandatorySkills": ["Java", "Spring"]}}
REASON = "No hands-on EKS, only read about it. Call Asha Verma on 98765 43210 or asha@example.com"


def backend():
    reqs = {"ats:7": {"externalRef": "ats:7", **CLOUD}, "ats:8": {"externalRef": "ats:8", **CLOUD,
            "title": "Cloud Architect (AWS)"}, "ats:9": {"externalRef": "ats:9", **JAVA}}  # fmt: skip
    cands = {"ats:3": {"externalRef": "ats:3", "pii": {"name": "Asha Verma"}}}
    decisions = [
        {"item": "ats:3", "decision": "reject", "reason": REASON},
        {"item": "ats:4", "decision": "approve"},
    ]
    b = MemoryBackend(reqs, cands, approvals={APR: {"_id": APR, "runId": RUN, "kind": "shortlist",
                      "decisions": decisions}}, runs={RUN: {"requirementRef": "ats:7"}})  # fmt: skip
    return b


def save(b, **over):
    args = {"approvalId": APR, "requirementRef": "ats:7", "candidateRef": "ats:3", "text": REASON,
            "idempotencyKey": f"{RUN}:5:memory.save_feedback:1", **over}  # fmt: skip
    return catalogue.call(b, "memory.save_feedback", args)


def test_role_families_come_from_the_ats_taxonomy_with_a_fallback():
    assert role_family("AWS Cloud Architect") == "Software Architecture"
    assert role_family("Senior Java Developer") == "Software Engineering"
    assert role_family("Platform lead", ["Kubernetes"]) == "DevOps / Cloud Engineering"
    assert role_family("Chef") == "Other"


def test_an_approved_reason_is_saved_masked_embedded_and_tagged_by_role_family():
    b = backend()
    out = save(b)
    assert out["saved"] is True and out["roleFamily"] == "Software Architecture"
    (note,) = b.notes.values()
    assert "Asha" not in note["text"] and "98765" not in note["text"] and "@" not in note["text"]
    assert note["text"].startswith("No hands-on EKS")
    assert note["embedding"] and b.embed_calls[0] == [DOC_PREFIX + note["text"]]
    assert (note["candidateRef"], note["sourceApprovalId"]) == ("ats:3", APR)  # erasure finds it
    assert save(b)["replayed"] is True and len(b.notes) == 1  # once per idempotency key


@pytest.mark.parametrize(
    ("over", "code"),
    [({"text": "Not a culture fit, never use this agency"}, "approval_mismatch"),
     ({"candidateRef": "ats:4", "text": "approved really"}, "approval_mismatch"),
     ({"requirementRef": "ats:9"}, "approval_mismatch"),
     ({"approvalId": ""}, "approval_required")],
    ids=["words not at the gate", "an approved candidate", "another requirement", "no approval"],
)  # fmt: skip
def test_only_what_the_recruiter_said_at_the_gate_is_saved(over, code):
    b = backend()
    with pytest.raises(ToolError) as err:
        save(b, **over)
    assert err.value.code == code and b.notes == {}


def test_a_similar_requirement_finds_the_note_and_another_role_family_does_not():
    b = backend()
    save(b)
    found = catalogue.call(b, "memory.search_feedback", {"requirementRef": "ats:8"})
    assert found["roleFamily"] == "Software Architecture"
    assert [n["text"][:15] for n in found["feedback"]] == ["No hands-on EKS"]
    assert set(found["feedback"][0]) == {
        "text",
        "roleFamily",
        "requirementRef",
        "score",
    }  # no vectors, no refs
    assert b.embed_calls[-1][0].startswith(QUERY_PREFIX + "Cloud Architect (AWS)")
    assert catalogue.call(b, "memory.search_feedback", {"requirementRef": "ats:9"})["feedback"] == []


def test_feedback_is_embedded_by_the_local_model_only():
    router = Router(default_routes("http://localhost:11434", "llama3.1:8b"),
                    env={"AGENTS_LLM_PLAN_MEMORY_EMBED": "groq"})  # fmt: skip
    with pytest.raises(PolicyViolation):
        router.embed("memory.embed", ["x"], "nomic-embed-text")
    assert [
        r.name for r in Router(default_routes("http://localhost:11434", "m")).plan_for("memory.embed")
    ] == ["local"]


class LiveBackend(MemoryBackend):
    """Approvals and runs come from the run repository, as in MongoDB."""

    def __init__(self, repo, **kw):
        super().__init__(**kw)
        self.repo = repo

    def approval(self, approval_id):
        return next((a for a in self.repo.approvals if a["_id"] == approval_id), None)

    def run(self, run_id):
        return self.repo.get(run_id)


class DirectTools:
    """The tool server without the transport: scopes are checked like the MCP server does."""

    def __init__(self, b, agent=""):
        self.b, self.agent = b, agent

    def for_agent(self, agent, run_id=""):
        return DirectTools(self.b, agent)

    def call(self, name, arguments):
        tool = catalogue.BY_NAME[name]
        assert catalogue.allowed(self.agent, tool), (self.agent, name)
        try:
            return catalogue.call(self.b, name, arguments)
        except ToolError as exc:
            raise ToolCallFailed(exc.code, exc.message) from None


def test_a_rejection_at_the_gate_is_remembered_and_shown_in_the_next_similar_runs_trace(tmp_path):
    repo, saver = MemoryRunRepo(), sqlite_checkpointer(str(tmp_path / "r.sqlite"))
    b = backend()
    live = LiveBackend(repo, requirements=b.requirements, candidates=b.candidates)
    workers = {
        **default_workers(DirectTools(live)),
        "quality": lambda s: {"qualified": 5, "summary": "5 qualify"},
    }
    first = create_run({"externalRef": "ats:7", **CLOUD}, repo, "rec-1")
    assert execute_run(first, repo, workers, saver)["status"] == "awaiting_approval"
    sourcing = [
        e
        for e in repo.events(first["_id"])
        if e["type"] == "observation" and e["data"]["agent"] == "sourcing"
    ]
    assert "no past feedback for Software Architecture roles yet" in sourcing[0]["data"]["summary"]
    decisions = [
        {"item": "ats:3", "decision": "reject", "reason": REASON},
        {"item": "ats:4", "decision": "approve"},
    ]
    done = resume_run(first["_id"], decisions, "rec-1", repo, saver, workers)
    assert done["status"] == "completed"
    assert [e["data"] for e in repo.events(first["_id"]) if e["type"] == "memory_saved"] == [
        {"saved": 1, "failed": 0}
    ]

    second = create_run({"externalRef": "ats:8", **CLOUD, "title": "Cloud Architect (AWS)"}, repo, "rec-2")
    execute_run(second, repo, workers, saver)
    (memory,) = [e["data"] for e in repo.events(second["_id"]) if e["type"] == "memory"]
    assert memory["agent"] == "sourcing" and memory["roleFamily"] == "Software Architecture"
    assert memory["notes"][0]["text"].startswith("No hands-on EKS") and "Asha" not in str(memory)
