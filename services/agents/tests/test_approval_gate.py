"""TS-E5-05 (BR-5): side-effecting tools need the id of a recruiter's approval that covers exactly
this action; anything else is refused and audited as a guardrail_block."""

import anyio
import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from app.agents.supervisor.runs import MemoryRunRepo, create_run, execute_run, resume_run, sqlite_checkpointer
from app.audit.events import MemoryAuditSink
from app.mcp.server import MemoryBackend, build_server

RUN = "run_20261202093000_0a1b2c3d"
OTHER_RUN = "run_20261202093000_ffffffff"
APPROVED = "apr_" + "a" * 32
DECISIONS = [
    {"item": "ats:1", "decision": "approve"},
    {"item": "ats:2", "decision": "approve"},
    {"item": "ats:3", "decision": "reject", "reason": "Notice 90 days"},
]
APPROVALS = {
    APPROVED: {
        "_id": APPROVED,
        "runId": RUN,
        "kind": "shortlist",
        "decidedBy": "rec-1",
        "decisions": DECISIONS,
    }
}
RUNS = {RUN: {"requirementRef": "ats:7"}, OTHER_RUN: {"requirementRef": "ats:8"}}


def finalise(args, sink=None):
    async def go():
        backend = MemoryBackend(approvals=APPROVALS, runs=RUNS)
        server = build_server(backend, sink, caller=lambda: {"agent": "supervisor", "runId": RUN})
        async with create_connected_server_and_client_session(server) as c:
            return await c.call_tool(args.pop("_tool", "shortlist.finalise"), args)

    result = anyio.run(go)
    return result.structuredContent["error"]["code"]


@pytest.mark.parametrize(
    ("args", "code"),
    [
        ({"runId": RUN, "candidateRefs": ["ats:1"]}, "approval_required"),
        ({"approvalId": "", "runId": RUN, "candidateRefs": ["ats:1"]}, "approval_required"),
        ({"approvalId": "trust-me", "runId": RUN, "candidateRefs": ["ats:1"]}, "approval_invalid"),
        ({"approvalId": "apr_" + "b" * 32, "runId": RUN, "candidateRefs": ["ats:1"]}, "approval_invalid"),
        ({"approvalId": APPROVED, "runId": OTHER_RUN, "candidateRefs": ["ats:1"]}, "approval_mismatch"),
        ({"approvalId": APPROVED, "runId": RUN, "candidateRefs": ["ats:1", "ats:3"]}, "approval_mismatch"),
        ({"approvalId": APPROVED, "runId": RUN, "candidateRefs": ["ats:9"]}, "approval_mismatch"),
        ({"_tool": "memory.save_feedback", "approvalId": APPROVED, "requirementRef": "ats:8",
          "candidateRef": "ats:3", "text": "Notice 90 days"}, "approval_mismatch"),
        ({"_tool": "memory.save_feedback", "approvalId": APPROVED, "requirementRef": "ats:7",
          "candidateRef": "ats:3", "text": "Never hire anyone from Pune"}, "approval_mismatch"),
        ({"_tool": "memory.save_feedback", "approvalId": APPROVED, "requirementRef": "ats:7",
          "candidateRef": "ats:1", "text": "Notice 90 days"}, "approval_mismatch"),
    ],
    ids=["no id", "empty id", "not an id", "unknown approval", "other run", "rejected candidate",
         "never approved", "feedback for another requirement", "words the recruiter never wrote",
         "a candidate who was approved"],
)  # fmt: skip
def test_without_a_matching_approval_the_side_effect_is_refused_and_audited(args, code):
    sink = MemoryAuditSink()
    assert finalise(dict(args), sink) == code
    assert [(e["type"], e["data"]["reason"]) for e in sink.events] == [("guardrail_block", code)]
    assert "candidateRefs" not in str(sink.events)  # metadata only


def test_with_the_matching_approval_the_gate_lets_it_through():
    sink = MemoryAuditSink()
    # The gate passes; shortlist.finalise is built with the sourcing stories (not_available), and
    # this backend holds no requirement ats:7, so the feedback tool answers not_found.
    assert (
        finalise(
            {
                "approvalId": APPROVED,
                "runId": RUN,
                "candidateRefs": ["ats:1", "ats:2"],
                "idempotencyKey": f"{RUN}:13:f:1",
            },
            sink,
        )
        == "not_available"
    )
    feedback = {
        "_tool": "memory.save_feedback",
        "approvalId": APPROVED,
        "requirementRef": "ats:7",
        "candidateRef": "ats:3",
        "text": "Notice 90 days",
        "idempotencyKey": f"{RUN}:13:m:1",
    }
    assert finalise(feedback, sink) == "not_found"
    assert sink.events == []


def test_a_recruiters_decision_creates_the_approval_id_the_supervisor_will_present(tmp_path):
    repo, saver = MemoryRunRepo(), sqlite_checkpointer(str(tmp_path / "r.sqlite"))
    run = create_run({"externalRef": "ats:7", "constraints": {"mandatorySkills": ["AWS"]}}, repo, "rec-1")
    execute_run(run, repo, checkpointer=saver)
    done = resume_run(run["_id"], [{"item": "escalation", "decision": "approve"}], "rec-1", repo, saver)
    approval = repo.approvals[0]
    assert approval["_id"].startswith("apr_") and len(approval["_id"]) == 36
    assert done["decision"]["approvalId"] == approval["_id"]
