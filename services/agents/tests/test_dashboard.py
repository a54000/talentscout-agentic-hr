"""TS-E6-03 (FR-DASH-1/2): the agent execution dashboard. Synthetic runs, counts and ids only."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app import main
from app.config import get_settings
from app.dashboard import MemoryDashboardStore, notional_cost, prices, run_row, summary
from tests.test_screening_parallel import found, screen  # noqa: F401 - found is a fixture
from tests.test_sourcing_agent import uc001  # noqa: F401 - used by found

TOKEN = "dash-test-token"  # noqa: S105 - a test value
T0 = datetime(2026, 11, 20, 9, 0, tzinfo=UTC)


def run(i, status, minutes=3, **kw):
    return {
        "_id": f"run_{i}", "requirementRef": f"ats:{9000 + i}", "status": status,
        "createdAt": T0 + timedelta(hours=i), "endedAt": T0 + timedelta(hours=i, minutes=minutes),
        "replans": kw.get("replans", 0), "iterations": 4, "tokens": kw.get("tokens", 1000),
        "usage": kw.get("usage", {"local": {"calls": 4, "tokensIn": 800, "tokensOut": 200}}),
        "evidence": kw.get("evidence", {"claims": 10, "supported": 9}),
        **({"pendingApproval": kw["pending"]} if "pending" in kw else {}),
    }  # fmt: skip


RUNS = [
    run(
        1, "completed", replans=1, usage={"groq": {"calls": 2, "tokensIn": 1_000_000, "tokensOut": 1_000_000}}
    ),
    run(2, "completed"),
    run(3, "escalated", evidence={"claims": 5, "supported": 2}),
    run(4, "failed", minutes=1),
    run(5, "awaiting_approval", pending={"kind": "escalation"}),
    run(6, "running"),
]
APPROVALS = [
    {"kind": "shortlist", "createdAt": T0 + timedelta(hours=2),
     "decisions": [{"decision": "approve"}, {"decision": "approve"}, {"decision": "reject"}]},
    {"kind": "shortlist", "createdAt": T0 + timedelta(hours=3), "decisions": [{"decision": "approve"}]},
    {"kind": "pitch_pack", "createdAt": T0, "decisions": [{"decision": "reject"}]},  # not a shortlist
]  # fmt: skip
EVENTS = [
    {"type": "guardrail_block", "ts": T0 + timedelta(hours=1), "data": {"reason": "prompt_injection"}},
    {"type": "guardrail_block", "ts": T0 + timedelta(hours=2), "data": {"reason": "prompt_injection"}},
    {"type": "guardrail_block", "ts": T0 + timedelta(hours=3), "data": {"reason": "pii_to_cloud"}},
    {"type": "model_call", "ts": T0, "data": {}},
    {"type": "guardrail_block", "ts": T0 - timedelta(days=30), "data": {"reason": "old"}},  # outside
]


def store():
    return MemoryDashboardStore(
        RUNS, APPROVALS, EVENTS,
        exports=[{"exportedAt": T0 + timedelta(hours=1)}],
        packs=[{"status": "blocked", "createdAt": T0}, {"status": "approved", "createdAt": T0}],
    )  # fmt: skip


def test_each_run_shows_status_replans_duration_tokens_routes_cost_and_links():
    row = run_row(RUNS[0], "https://langfuse.example.test/")
    assert row["status"] == "completed" and row["replans"] == 1 and row["durationSeconds"] == 180.0
    assert row["tokens"] == 1000 and row["routes"] == {"groq": 2}
    assert row["notionalCostUsd"] == pytest.approx(0.59 + 0.79)
    assert row["links"] == {
        "timeline": "/v1/runs/run_1/events",
        "integrity": "/v1/runs/run_1/integrity",
        "trace": "https://langfuse.example.test/trace/run_1",
    }
    assert run_row(RUNS[1])["notionalCostUsd"] == 0.0  # the local model costs nothing
    assert run_row(RUNS[1])["links"]["trace"] is None  # no tracing configured
    assert run_row(RUNS[4])["escalated"] is True  # waiting at the gate as an escalation


def test_a_run_without_end_or_usage_still_has_a_row():
    row = run_row({"_id": "run_x", "status": "running", "createdAt": T0})
    assert row["durationSeconds"] is None and row["notionalCostUsd"] == 0.0 and row["routes"] == {}
    assert row["evidence"] == {"claims": 0, "supported": 0}


def test_period_kpis():
    s = store()
    start, end = T0 - timedelta(days=1), T0 + timedelta(days=1)
    out = summary(s.runs(start, end), s.approvals(start, end), s.guardrail_reasons(start, end),
                  s.pitch(start, end))  # fmt: skip
    assert out["runs"] == 6
    assert out["completionRate"] == 0.5  # 2 completed of 4 ended; waiting and running are left out
    assert out["acceptanceRate"] == 0.75 and out["decisions"] == {"approved": 3, "rejected": 1}
    assert out["evidence"] == {"claims": 55, "supported": 47}
    assert out["evidenceAccuracy"] == round(47 / 55, 4)
    assert out["escalations"] == 2  # ended escalated, or waiting at the gate as an escalation
    assert out["guardrailBlocks"] == 3
    assert out["guardrailBlocksByReason"] == {"prompt_injection": 2, "pii_to_cloud": 1}
    assert out["replans"] == 1 and out["tokens"] == 6000
    assert out["usage"]["local"] == {"calls": 20, "tokensIn": 4000, "tokensOut": 1000}
    assert out["notionalCostUsd"] == pytest.approx(1.38)
    assert out["medianDurationSeconds"] == 180.0
    assert out["pitch"] == {"exports": 1, "blocked": 1}


def test_an_empty_period_has_no_rates_rather_than_zero():
    out = summary([], [], [])
    assert out["runs"] == 0 and out["completionRate"] is None and out["acceptanceRate"] is None
    assert out["evidenceAccuracy"] is None and out["medianDurationSeconds"] is None


def test_prices_can_be_overridden_and_a_bad_override_is_ignored(monkeypatch):
    usage = {"groq": {"tokensIn": 1_000_000, "tokensOut": 0}, "other": {"tokensIn": 5, "tokensOut": 5}}
    monkeypatch.setenv("AGENTS_NOTIONAL_PRICES", '{"groq": [1.0, 2.0]}')
    assert notional_cost(usage) == 1.0
    monkeypatch.setenv("AGENTS_NOTIONAL_PRICES", "not json")
    assert prices()["groq"] == (0.59, 0.79) and notional_cost(usage) == 0.59


def test_screening_records_routes_tokens_and_evidence_for_the_run(found):  # noqa: F811
    b, out = found
    res, model, *_ = screen(b, out, 4)
    assert res["usage"] == {"local": {"calls": model.calls, "tokensIn": 10 * model.calls,
                                      "tokensOut": 5 * model.calls}}  # fmt: skip
    ev = res["evidence"]
    assert ev["claims"] >= ev["supported"] > 0  # some claims hold; none counted twice


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("AGENTS_SERVICE_TOKEN", TOKEN)
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    get_settings.cache_clear()
    monkeypatch.setattr(main, "get_dashboard_store", store)
    yield TestClient(main.app)
    get_settings.cache_clear()


H = {"X-Service-Token": TOKEN}


def test_dashboard_endpoints(client, monkeypatch):
    q = "?from=2026-11-19&to=2026-11-21"
    runs = client.get("/v1/dashboard/runs" + q, headers=H)
    assert runs.status_code == 200
    items = runs.json()["items"]
    assert [r["runId"] for r in items] == [f"run_{i}" for i in range(6, 0, -1)]  # newest first
    assert all(r["links"]["trace"] is None for r in items)
    assert client.get("/v1/dashboard/runs" + q + "&limit=2", headers=H).json()["items"][0]["runId"] == "run_6"
    s = client.get("/v1/dashboard/summary" + q, headers=H).json()
    assert s["runs"] == 6 and s["guardrailBlocks"] == 3 and s["completionRate"] == 0.5
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-test")
    monkeypatch.setenv("LANGFUSE_HOST", "https://lf.example.test")
    first = client.get("/v1/dashboard/runs" + q, headers=H).json()["items"][0]
    assert first["links"]["trace"] == "https://lf.example.test/trace/run_6"


def test_dashboard_refuses_bad_periods_and_missing_token(client):
    assert client.get("/v1/dashboard/summary").status_code in (401, 403)
    for q in ("?from=yesterday", "?from=2026-11-21&to=2026-11-19", "?from=2024-01-01&to=2026-01-01"):
        assert client.get("/v1/dashboard/summary" + q, headers=H).status_code == 422, q
    assert client.get("/v1/dashboard/runs?limit=501", headers=H).status_code == 422
    # default period: the last 14 days (these synthetic runs are older, so nothing is listed)
    assert client.get("/v1/dashboard/runs", headers=H).json()["items"] == []
