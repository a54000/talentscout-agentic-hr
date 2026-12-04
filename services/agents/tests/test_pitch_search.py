"""TS-E9-01 (FR-PIT-1/2): a pitch brief searches the ATS pool with the funnel shown, ranks equal fits by
trust (recent confirmed verification, clean audit), and escalates with options instead of padding.
On the synthetic UC-001 set (TS-E2-01); no real candidate data."""

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from app.mcp import catalogue
from app.pitch.search import PitchBrief, rank, search_pitch, trust
from app.synthetic.funnel import UC001
from tests.test_sourcing_agent import CountingTools, uc001  # noqa: F401  (fixture)

NOW = datetime(2026, 12, 1, tzinfo=UTC)
BRIEF = {
    "client": "fintech",
    "title": UC001["title"],
    "skills": UC001["mandatory"],
    "minExperienceYears": UC001["min_years"],
    "maxExperienceYears": UC001["max_years"],
    "locations": [UC001["location"]],
    "budgetMaxLpa": UC001["budget_lpa"],
    "noticeMaxDays": UC001["notice_days"],
    "count": 2,
}


@pytest.fixture
def b(uc001):  # noqa: F811
    backend = uc001[0]
    backend.messages.clear()
    saved = {r: dict(c.get("auditState") or {}) for r, c in backend.candidates.items()}
    yield backend
    backend.messages.clear()
    for r, s in saved.items():
        backend.candidates[r]["auditState"] = s


def test_results_come_from_the_pool_within_the_brief_with_the_funnel(b, uc001):  # noqa: F811
    _, groups, _ = uc001
    out = search_pitch(b, PitchBrief(**BRIEF), NOW)
    assert out["pitchId"].startswith("pitch_") and out["status"] == "ready"
    assert out["qualified"] == len(out["candidates"]) == 2
    assert list(out["funnel"]) == ["pool", "experience", "skills", "budget", "notice", "location"]
    assert out["funnel"]["pool"] == 500
    for c in out["candidates"]:
        assert c["candidateRef"] in b.candidates
        assert not groups[c["candidateRef"]].startswith(("fails_budget", "fails_experience"))
        assert set(c) == {"candidateRef", "score", "fitBand", "trust", "matchedBy"}  # refs, never PII


def test_with_equal_fit_a_recent_confirmed_verification_and_a_clean_audit_rank_first(b):
    first = search_pitch(b, PitchBrief(**{**BRIEF, "count": 10}), NOW)
    same = [c for c in first["candidates"] if c["fitBand"] == first["candidates"][0]["fitBand"]]
    assert len(same) >= 2
    last = same[-1]["candidateRef"]
    b.messages["vm_1"] = {"submissionRef": last, "outcome": "confirmed", "sentAt": NOW - timedelta(days=10)}
    b.candidates[last]["auditState"] = {"status": "clean"}
    again = search_pitch(b, PitchBrief(**{**BRIEF, "count": 10}), NOW)
    assert again["candidates"][0]["candidateRef"] == last
    assert again["candidates"][0]["trust"] == {"verified": True, "cleanAudit": True, "score": 3}


def test_an_old_or_unconfirmed_verification_does_not_count():
    old = {"verification": "confirmed", "verifiedAt": NOW - timedelta(days=400), "auditStatus": "flagged"}
    assert trust(old, NOW)["score"] == 0
    assert trust({"verification": "details_mismatch", "verifiedAt": NOW}, NOW)["score"] == 0
    naive = {"verification": "confirmed", "verifiedAt": (NOW - timedelta(days=1)).replace(tzinfo=None)}
    assert trust(naive, NOW)["verified"] is True


def test_trust_never_lifts_a_weaker_fit():
    results = [
        {"candidateRef": "a", "score": 1.0},
        {"candidateRef": "b", "score": 0.4},  # a lower relevance band
        {"candidateRef": "c", "score": 0.95, "unknown": ["notice"]},  # a limit it could not be checked on
    ]
    signals = {
        r: {"verification": "confirmed", "verifiedAt": NOW, "auditStatus": "clean"} for r in ("b", "c")
    }
    assert [r["candidateRef"] for r in rank(results, signals, NOW)] == ["a", "b", "c"]


def test_a_brief_the_pool_cannot_fill_escalates_with_options_and_is_never_padded(b):
    brief = PitchBrief(**{**BRIEF, "noticeMaxDays": 0, "budgetMaxLpa": 5, "count": 40})
    out = search_pitch(b, brief, NOW)
    assert out["status"] == "escalated" and out["qualified"] < 40 == out["count"]
    assert len(out["candidates"]) == out["qualified"]
    for c in out["candidates"]:  # whoever is shown is within the brief
        ctc = b.candidates[c["candidateRef"]]["expectedCtcLpa"]
        assert ctc is None or ctc <= 5
    esc = out["escalation"]
    assert esc["bottleneck"] in out["funnel"] and esc["options"] and "only" in esc["reason"]
    # strategies were added one at a time, never a limit relaxed
    assert [len(s["strategies"]) for s in out["steps"]] == list(range(len(out["steps"])))


def test_the_brief_is_validated_and_carries_no_candidate_data():
    with pytest.raises(ValidationError):
        PitchBrief(**{**BRIEF, "count": 0})
    with pytest.raises(ValidationError):
        PitchBrief(**{**BRIEF, "candidateName": "x"})
    with pytest.raises(ValidationError):
        PitchBrief(**{**BRIEF, "skills": []})
    assert PitchBrief(**BRIEF).pitch_id() == PitchBrief(**BRIEF).pitch_id()


def test_the_tool_is_reachable_by_the_sourcing_agent_only_through_mcp(b):
    tool = catalogue.BY_NAME["pitch.search"]
    assert catalogue.allowed("sourcing", tool)
    out = CountingTools(b).for_agent("sourcing").call("pitch.search", BRIEF)
    assert out["status"] == "ready" and out["candidates"]


def test_the_api_runs_the_tool_and_maps_a_bad_brief_to_422(b, monkeypatch):
    from fastapi.testclient import TestClient

    from app import main
    from app.config import get_settings
    from tests.test_runs_api import TOKEN

    monkeypatch.setenv("AGENTS_SERVICE_TOKEN", TOKEN)
    get_settings.cache_clear()
    monkeypatch.setattr(main, "get_tools", lambda: CountingTools(b))
    c, h = TestClient(main.app), {"X-Service-Token": TOKEN}
    try:
        assert c.post("/v1/pitches/search", json=BRIEF).status_code == 401
        r = c.post("/v1/pitches/search", json=BRIEF, headers=h)
        assert r.status_code == 200 and r.json()["status"] == "ready"
        assert c.post("/v1/pitches/search", json={**BRIEF, "count": 0}, headers=h).status_code == 422
    finally:
        get_settings.cache_clear()
