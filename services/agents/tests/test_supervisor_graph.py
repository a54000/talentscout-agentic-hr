"""TS-E3-01: supervisor graph and run state (FR-AGT-1, FR-AGT-2, FR-AGT-4a)."""

import importlib.util
from pathlib import Path

from langgraph.checkpoint.memory import InMemorySaver

from app.agents.supervisor.graph import WORKERS, build_graph, route_next
from app.agents.supervisor.runs import MemoryRunRepo, start_run
from app.agents.supervisor.state import MAX_REPLANS, FrozenConstraints

UC001 = {
    "externalRef": "ats:7",
    "constraints": {
        "minExperienceYears": 12,
        "maxExperienceYears": 18,
        "locations": ["Gurgaon"],
        "workMode": None,
        "budgetMaxLpa": 45,
        "noticeMaxDays": 30,
        "mandatorySkills": [
            "AWS",
            "Terraform",
            "Kubernetes",
            "Networking",
            "Security",
            "Cloud Migration",
            "Disaster Recovery",
        ],
    },
}


def finds(n):
    def worker(state):
        return {"qualified": n, "summary": f"{n} qualify"}

    return worker


def test_starting_a_run_stores_a_plan_with_steps_and_success_criteria():
    repo = MemoryRunRepo()
    run = start_run(UC001, repo, started_by="u1", workers={"quality": finds(5)})
    stored = repo.runs[run["_id"]]
    assert run["_id"].startswith("run_") and stored["threadId"] == f"thread_{run['_id']}"
    assert [s["agent"] for s in stored["plan"]] == ["requirement", "sourcing", "screening", "quality"]
    assert all(s["goal"] and s["success_criterion"] for s in stored["plan"])
    assert "at least 5 candidates" in stored["plan"][1]["success_criterion"]
    assert "Kubernetes" in stored["plan"][2]["goal"]
    assert stored["status"] == "awaiting_approval"  # objective met -> approval (gate itself: TS-E3-06)
    assert [o["agent"] for o in stored["observations"]] == ["requirement", "sourcing", "screening", "quality"]


def test_nodes_and_conditional_edges_match_the_lld():
    g = build_graph().get_graph()
    assert set(g.nodes) == {
        "__start__",
        "__end__",
        "supervisor",
        *WORKERS,
        "replan",
        "escalate",
        "approval",
        "stop",
    }
    edges = {(e.source, e.target, e.conditional) for e in g.edges}
    from_supervisor = {t for s, t, c in edges if s == "supervisor" and c}
    assert from_supervisor == {*WORKERS, "replan", "escalate", "approval", "stop"}  # all chosen by route_next
    assert {(w, "supervisor", False) for w in WORKERS} <= edges  # every worker reports back
    assert {
        ("replan", "supervisor", False),
        ("escalate", "approval", False),
        ("approval", "__end__", False),
        ("stop", "__end__", False),  # TS-E5-04: a hard limit ends the run, no approval
        ("__start__", "supervisor", False),
    } <= edges


def test_route_next_continues_replans_escalates_or_asks_for_approval():
    plan = [{"agent": a} for a in WORKERS]
    assert route_next({"plan": plan, "step_index": 1}) == "sourcing"
    assert route_next({"plan": plan, "step_index": 4, "qualified": 5, "target_shortlist": 5}) == "approval"
    assert (
        route_next({"plan": plan, "step_index": 4, "qualified": 2, "target_shortlist": 5, "replans": 0})
        == "replan"
    )
    done = {"plan": plan, "step_index": 4, "qualified": 2, "target_shortlist": 5, "replans": MAX_REPLANS}
    assert route_next(done) == "escalate"
    assert route_next({"plan": plan, "step_index": 1, "escalation": "x"}) == "escalate"
    assert route_next({"plan": plan, "step_index": 1, "iterations": 12}) == "stop"  # FR-AGT-5


def test_an_unmet_objective_replans_at_most_three_times_then_escalates():
    # 4 steps + 3 replans x 3 steps = 13 agent steps: more than the default limit of 12 (FR-AGT-5),
    # so this test of the replan logic raises the limit (the default is tested in test_run_limits.py).
    run = start_run(UC001, MemoryRunRepo(), started_by="u1", workers={"quality": finds(2)},
                    limits={"maxIterations": 20})  # fmt: skip
    assert (run["status"], run["replans"]) == ("awaiting_approval", MAX_REPLANS)  # an escalation waits too
    assert run["escalation"] == "objective not met after 3 replans"
    assert run["pendingApproval"]["kind"] == "escalation"
    assert run["iterations"] == 4 + 3 * 3  # the first pass, then sourcing to quality again per replan


def test_a_worker_that_changes_the_mandatory_constraints_is_stopped():
    def relaxes(state):  # e.g. a worker "helpfully" raising the budget (BR-2)
        return {"constraints": {**state["constraints"], "budget_max_lpa": 60}}

    run = start_run(UC001, MemoryRunRepo(), started_by="u1", workers={"sourcing": relaxes})
    assert run["status"] == "awaiting_approval" and run["pendingApproval"]["kind"] == "escalation"
    assert run["escalation"] == "sourcing tried to change the mandatory constraints"
    assert run["constraints"]["budget_max_lpa"] == 45
    assert FrozenConstraints.from_requirement(UC001).model_config["frozen"]


def test_the_run_is_checkpointed_under_its_thread_id():
    saver = InMemorySaver()
    run = start_run(
        UC001, MemoryRunRepo(), started_by="u1", workers={"quality": finds(5)}, checkpointer=saver
    )
    graph = build_graph({"quality": finds(5)}, saver)
    snapshot = graph.get_state({"configurable": {"thread_id": run["threadId"]}})
    assert snapshot.values["run_id"] == run["_id"] and snapshot.next == ("approval",)  # paused at the gate


def test_the_graph_doc_is_generated_from_the_code():
    path = Path(__file__).resolve().parents[1] / "scripts" / "draw_supervisor_graph.py"
    spec = importlib.util.spec_from_file_location("draw", path)
    draw = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(draw)
    assert draw.DOC.read_text() == draw.render(), "run scripts/draw_supervisor_graph.py and commit the doc"


def test_langchain_cloud_tracing_is_off():
    import os

    import app.agents.supervisor.graph  # noqa: F401

    assert os.environ["LANGSMITH_TRACING"] == "false" and os.environ["LANGCHAIN_TRACING_V2"] == "false"
