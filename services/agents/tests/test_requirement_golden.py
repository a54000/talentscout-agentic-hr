"""TS-E1-07: golden JD gate for the Requirement agent."""

import json

import pytest

from app.agents.requirement import golden
from app.agents.requirement.golden import JdResult, ReplayRouter, compare, hit, summary
from app.llm.router import LLMRequest


def result(jd, recall, status="analysed"):
    return JdResult(jd, status, 1, recall, 1.0, [], [], 1.0, [])


BASELINE = {"valid": 3, "recall": 1.0, "uc001_recall": 1.0}
UC = next(iter(golden.UC001_IDS))


def test_gate_passes_at_baseline_and_within_ten_points():
    assert compare([result(UC, 1.0), result("JD-2", 1.0), result("JD-3", 1.0)], BASELINE) == []
    assert compare([result(UC, 1.0), result("JD-2", 0.85), result("JD-3", 0.9)], BASELINE) == []  # -8 points


def test_gate_fails_on_a_recall_drop_over_ten_points():
    fails = compare([result(UC, 1.0), result("JD-2", 0.6), result("JD-3", 0.9)], BASELINE)  # -17 points
    assert any("more than 10%" in f for f in fails)


def test_gate_fails_when_fewer_jds_are_valid_or_uc001_drops():
    fails = compare([result(UC, 1.0), result("JD-2", 1.0), result("JD-3", 0.0, "needs_human")], BASELINE)
    assert any("schema-valid" in f for f in fails)
    assert any(
        "UC-001" in f for f in compare([result(UC, 0.86), result("JD-2", 1), result("JD-3", 1)], BASELINE)
    )


def test_spike_style_matching_and_precision():
    assert hit("REST", ["REST API"]) and hit("Airflow", ["Apache Airflow"]) and not hit("Java", ["Kafka"])
    s = summary([JdResult("JD-2", "analysed", 1, 1.0, 0.5, ["Spring"], [], 1.0, [])])
    assert s["precision"] == 0.5 and s["valid"] == 1


def test_replay_returns_recorded_replies_in_order_then_an_invalid_one():
    router = ReplayRouter({"model": "m", "replies": {"JD-1": ["a", "b"]}})
    router.current = "JD-1"
    req = LLMRequest(task="requirement.analyse", pii=False, messages=[])
    assert [router.complete(req).text for _ in range(3)] == ["a", "b", "{}"]


@pytest.mark.skipif(
    not golden.RECORDING_PATH.exists(), reason="record real replies on the Mac first (--record)"
)
def test_recorded_real_model_replies_still_pass_the_gate():
    """The agent's code (parsing, coercion, splitting, evidence check) on the real llama3.1:8b replies."""
    recording = json.loads(golden.RECORDING_PATH.read_text())
    results = golden.run(ReplayRouter(recording))
    baseline = json.loads(golden.BASELINE_PATH.read_text())
    assert compare(results, baseline) == []
