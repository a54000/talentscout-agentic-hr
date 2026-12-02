"""TS-E4-01: the MCP server lists the LLD catalogue with JSON Schemas; invalid arguments get a
structured error and nothing is written. Exercised through a real MCP client session (in memory)."""

import json

import anyio
import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from app.mcp.catalogue import BY_NAME, CATALOGUE
from app.mcp.server import MemoryBackend, build_server

LLD_TOOLS = {
    "jd.parse",
    "resume.parse",
    "requirement.get",
    "candidates.search_hybrid",
    "candidates.funnel",
    "candidates.get",
    "candidates.get_resume_chunks",
    "evidence.verify",
    "memory.search_feedback",
    "memory.save_feedback",
    "policy.check",
    "shortlist.finalise",
}
REQ = {
    "externalRef": "ats:7",
    "title": "Cloud Architect",
    "client": "Fictional Bank",
    "jdText": "JD text",
    "constraints": {
        "budgetMaxLpa": 45,
        "noticeMaxDays": 30,
        "locations": ["Gurgaon"],
        "mandatorySkills": ["AWS"],
    },
    "analysis": {"must_have": [{"name": "AWS"}]},
}
CAND = {
    "externalRef": "ats:1",
    "requirementRef": "ats:7",
    "status": "Submitted",
    "currentTitle": "Cloud Architect",
    "expectedCtcLpa": 40,
    "noticeDays": 30,
    "location": "Gurgaon",
    "pii": {"name": "Synthetic Person", "email": "s@example.com", "phone": "9000000000"},
    "cvParse": {
        "sections": [
            {"name": "experience", "text": "Designed AWS landing zones with Terraform."},
            {"name": "skills", "text": "AWS, Terraform"},
        ]
    },
}


@pytest.fixture(autouse=True)
def every_scope(monkeypatch):
    """These tests exercise the whole catalogue; per-agent scopes are tested in test_mcp_scopes.py."""
    from app.mcp.catalogue import AGENT_SCOPES

    monkeypatch.setitem(AGENT_SCOPES, "test-all", frozenset(t.scope for t in CATALOGUE))


def everything():
    return {"agent": "test-all"}


def run(fn):
    async def go():
        backend = MemoryBackend({"ats:7": REQ}, {"ats:1": CAND})
        async with create_connected_server_and_client_session(
            build_server(backend, caller=everything)
        ) as client:
            return await fn(client)

    return anyio.run(go)


def payload(result):
    return result.structuredContent


def test_lists_the_lld_catalogue_with_json_schemas_and_scopes():
    tools = run(lambda c: c.list_tools()).tools
    assert {t.name for t in tools} == LLD_TOOLS == {t.name for t in CATALOGUE}
    for t in tools:
        assert t.inputSchema["type"] == "object" and t.inputSchema.get("additionalProperties") is False
        assert t.meta["talentscout/scope"] == BY_NAME[t.name].scope
    by = {t.name: t for t in tools}
    assert by["shortlist.finalise"].annotations.readOnlyHint is False
    assert "approvalId" in by["shortlist.finalise"].inputSchema["required"]
    assert by["candidates.get"].annotations.readOnlyHint is True


def test_read_tools_answer_and_never_return_contact_details():
    async def calls(c):
        return [
            await c.call_tool("requirement.get", {"requirementRef": "ats:7"}),
            await c.call_tool("candidates.get", {"candidateRef": "ats:1"}),
            await c.call_tool(
                "candidates.get_resume_chunks", {"candidateRef": "ats:1", "sections": ["experience"]}
            ),
            await c.call_tool("candidates.funnel", {"requirementRef": "ats:7"}),
            await c.call_tool(
                "evidence.verify",
                {
                    "candidateRef": "ats:1",
                    "claims": [
                        {"quote": "Designed AWS landing zones"},
                        {"quote": "Ran Kubernetes for 40 services"},
                    ],
                },
            ),
            await c.call_tool("policy.check", {"requirementRef": "ats:7", "candidateRef": "ats:1"}),
            await c.call_tool(
                "jd.parse", {"jdText": "Cloud Architect, 12+ years. Mandatory: AWS, Terraform, Kubernetes."}
            ),
        ]

    req, cand, chunks, funnel, evidence, policy, jd = run(calls)
    assert not any(r.isError for r in (req, cand, chunks, funnel, evidence, policy, jd))
    assert payload(req)["mustHave"] == ["AWS"] and "jdText" not in payload(req)
    assert payload(cand)["currentTitle"] == "Cloud Architect"
    assert payload(chunks)["sections"] == [
        {"name": "experience", "text": "Designed AWS landing zones with Terraform."}
    ]
    assert payload(funnel)["byStatus"] == {"Submitted": 1}
    assert [r["inCv"] for r in payload(evidence)["results"]] == [True, False]
    assert payload(policy)["allWithin"] is True
    assert "AWS" in payload(jd)["mustHave"]
    every = json.dumps([payload(r) for r in (req, cand, chunks, funnel, evidence, policy)])
    for secret in ("Synthetic Person", "s@example.com", "9000000000"):
        assert secret not in every


@pytest.mark.parametrize(
    ("name", "args", "field"),
    [
        ("candidates.get", {"candidateRef": "1; drop"}, "candidateRef"),
        ("candidates.get", {"candidateRef": "ats:1", "extra": 1}, "extra"),
        ("requirement.get", {}, "requirementRef"),
        (
            "shortlist.finalise",
            {"runId": "run_20261202093000_0a1b2c3d", "candidateRefs": ["ats:1"]},
            "approvalId",
        ),
        ("jd.parse", {"jdText": "x" * 20_001}, "jdText"),
    ],
)
def test_invalid_arguments_get_a_structured_error_naming_the_field(name, args, field):
    result = run(lambda c: c.call_tool(name, args))
    assert result.isError
    err = payload(result)["error"]
    assert err["code"] == "invalid_arguments"
    assert field in [f["field"] for f in err["fields"]]
    assert "drop" not in json.dumps(err) and "x" * 50 not in json.dumps(err)  # values are never echoed


def test_unknown_tools_missing_records_and_unbuilt_tools_are_clear_errors():
    async def calls(c):
        return [
            await c.call_tool("candidates.delete", {}),
            await c.call_tool("candidates.get", {"candidateRef": "ats:99"}),
            await c.call_tool(
                "shortlist.finalise",
                {"approvalId": "a1", "runId": "run_20261202093000_0a1b2c3d", "candidateRefs": ["ats:1"]},
            ),
        ]

    unknown, missing, unbuilt = run(calls)
    assert [payload(r)["error"]["code"] for r in (unknown, missing, unbuilt)] == [
        "unknown_tool",
        "not_found",
        "not_available",
    ]


def test_nothing_is_written_on_an_error():
    backend = MemoryBackend({"ats:7": dict(REQ)}, {"ats:1": json.loads(json.dumps(CAND))})
    before = json.dumps([backend.requirements, backend.candidates], sort_keys=True)

    async def go():
        async with create_connected_server_and_client_session(build_server(backend, caller=everything)) as c:
            await c.call_tool("memory.save_feedback", {"requirementRef": "ats:7", "text": "x"})
            await c.call_tool("shortlist.finalise", {"approvalId": "", "runId": "bad", "candidateRefs": []})

    anyio.run(go)
    assert json.dumps([backend.requirements, backend.candidates], sort_keys=True) == before
