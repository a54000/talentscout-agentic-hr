"""TS-E4-04: a side-effecting tool call runs once per idempotency key, so a resumed run that
repeats a step cannot finalise a shortlist (or save feedback) twice."""

import dataclasses

import anyio
import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from app.mcp import catalogue
from app.mcp.server import MemoryBackend, build_server
from tests.test_approval_gate import APPROVALS, APPROVED, RUN, RUNS

ARGS = {
    "approvalId": APPROVED,
    "runId": RUN,
    "candidateRefs": ["ats:1"],
    "idempotencyKey": f"{RUN}:13:finalise:1",
}


@pytest.fixture
def executions(monkeypatch):
    """Stands in for the real shortlist.finalise (built with the sourcing stories); counts runs."""
    count = []

    def finalise(backend, args):
        count.append(args.idempotencyKey)
        return {"finalised": len(args.candidateRefs)}

    tool = dataclasses.replace(catalogue.BY_NAME["shortlist.finalise"], handler=finalise)
    monkeypatch.setitem(catalogue.BY_NAME, "shortlist.finalise", tool)
    return count


def calls(backend, *argsets):
    async def go():
        server = build_server(backend, None, caller=lambda: {"agent": "supervisor", "runId": RUN})
        async with create_connected_server_and_client_session(server) as c:
            return [(await c.call_tool(name, args)).structuredContent for name, args in argsets]

    return anyio.run(go)


def test_the_same_key_runs_once_and_returns_the_first_result(executions):
    backend = MemoryBackend(approvals=APPROVALS, runs=RUNS)
    first, again = calls(backend, ("shortlist.finalise", ARGS), ("shortlist.finalise", ARGS))
    assert first == {"finalised": 1}
    assert again == {"finalised": 1, "replayed": True}
    assert executions == [ARGS["idempotencyKey"]]  # the side effect happened once


def test_a_new_key_is_a_new_call_and_a_key_cannot_be_reused_for_another_tool(executions):
    backend = MemoryBackend(approvals=APPROVALS, runs=RUNS)
    second = {**ARGS, "idempotencyKey": f"{RUN}:13:finalise:2"}
    feedback = {
        "approvalId": APPROVED,
        "requirementRef": "ats:7",
        "candidateRef": "ats:3",
        "text": "Notice 90 days",
        "idempotencyKey": ARGS["idempotencyKey"],
    }
    out = calls(
        backend,
        ("shortlist.finalise", ARGS),
        ("shortlist.finalise", second),
        ("memory.save_feedback", feedback),
    )
    assert len(executions) == 2
    assert out[2]["error"]["code"] == "idempotency_conflict"


def test_side_effecting_tools_require_a_key():
    schema = catalogue.BY_NAME["shortlist.finalise"].input_schema()
    assert "idempotencyKey" in schema["required"]
    assert "idempotencyKey" in catalogue.BY_NAME["memory.save_feedback"].input_schema()["required"]


MONGO_URI = __import__("os").getenv("AGENTS_TEST_MONGO_ROOT_URI")


@pytest.mark.skipif(not MONGO_URI, reason="needs MongoDB (AGENTS_TEST_MONGO_ROOT_URI)")
def test_mongo_records_a_key_once_even_when_two_calls_race():
    import uuid

    from pymongo import MongoClient

    from app.mcp.server import MongoBackend

    client = MongoClient(MONGO_URI, tz_aware=True)
    name = f"ts_idem_{uuid.uuid4().hex[:8]}"
    try:
        backend = MongoBackend(client[name])
        assert backend.done_call("k-00000001") is None
        assert backend.record_call("k-00000001", "shortlist.finalise", {"finalised": 1}) == {"finalised": 1}
        # The loser of a race (it ran before seeing the record) gets the winner's result back.
        assert backend.record_call("k-00000001", "shortlist.finalise", {"finalised": 99}) == {
            "finalised": 1,
            "replayed": True,
        }
        assert backend.done_call("k-00000001")["tool"] == "shortlist.finalise"
    finally:
        client.drop_database(name)
