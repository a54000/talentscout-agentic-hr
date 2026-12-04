"""TS-E9-03 (FR-PIT-5): a drive brief gives counts of available candidates by skill, experience band,
location and notice; never a candidate. On the synthetic UC-001 set (TS-E2-01)."""

from datetime import date

import pytest
from pydantic import ValidationError

from app.mcp import catalogue
from app.pitch.drive import DriveBrief, experience_band, summarise
from app.pitch.pack import notice_band
from app.synthetic.funnel import UC001
from tests.test_sourcing_agent import CountingTools, uc001  # noqa: F401  (fixture)

TODAY = date(2026, 12, 1)
BRIEF = {"title": "Cloud drive", "skills": ["AWS", "Terraform"], "locations": [UC001["location"]],
         "minExperienceYears": 8, "noticeMaxDays": 60}  # fmt: skip


def expected(pool, brief):
    """The counts by hand, from the same rules, to check the summary against."""
    out = []
    for c in pool:
        years, loc = c.get("totalExperienceYears"), c.get("location")
        if years is not None and years < brief.get("minExperienceYears", 0):
            continue
        if c.get("noticeDays") is not None and c["noticeDays"] > brief.get("noticeMaxDays", 999):
            continue
        if c.get("noticeDays") is None and c.get("servingNotice"):
            continue
        if loc and brief.get("locations") and loc.lower() not in {x.lower() for x in brief["locations"]}:
            prefs = {p.lower() for p in c.get("preferredLocations") or []}
            if not prefs & {x.lower() for x in brief["locations"]}:
                continue
        if {s.lower() for s in c.get("skills") or []} & {s.lower() for s in brief["skills"]}:
            out.append(c)
    return out


def test_the_summary_counts_by_skill_experience_location_and_notice(uc001):  # noqa: F811
    b = uc001[0]
    pool = b.pool()
    out = summarise(pool, DriveBrief(**BRIEF), TODAY)
    assert out["funnel"]["pool"] == len(pool) == 500
    assert out["funnel"]["pool"] >= out["funnel"]["withinLimits"] >= out["available"] > 0
    assert set(out["bySkill"]) == {"AWS", "Terraform"}
    assert (
        out["withAllSkills"]
        <= min(out["bySkill"].values())
        <= max(out["bySkill"].values())
        <= out["available"]
    )
    for group in ("byExperience", "byLocation", "byNotice"):
        assert sum(out[group].values()) == out["available"], group
    assert all(k in ("8-12 years", "12-18 years", "18+ years", "not stated") for k in out["byExperience"])
    assert set(out["byNotice"]) <= {
        "immediate",
        "up to 15 days",
        "up to 30 days",
        "up to 60 days",
        "not stated",
    }


def test_the_counts_match_a_count_by_hand(uc001):  # noqa: F811
    pool = uc001[0].pool()
    simple = {"skills": ["AWS", "Kubernetes"], "minExperienceYears": 10, "noticeMaxDays": 30}
    out = summarise(pool, DriveBrief(**simple), TODAY)
    hand = expected(pool, simple)
    assert out["available"] == len(hand)
    k8s = sum(1 for c in hand if "kubernetes" in {s.lower() for s in c["skills"]})
    assert out["bySkill"]["Kubernetes"] == k8s
    bands = {}
    for c in hand:
        bands[notice_band(c)] = bands.get(notice_band(c), 0) + 1
    assert out["byNotice"] == bands  # dict equality: order aside


def test_no_candidate_is_listed(uc001):  # noqa: F811
    out = summarise(uc001[0].pool(), DriveBrief(**BRIEF), TODAY)
    text = str(out)
    assert "ats:" not in text and "@" not in text
    for c in list(uc001[0].candidates.values())[:50]:
        assert c["pii"]["name"] not in text


def test_bands_and_brief_validation():
    assert [experience_band(y) for y in (0, 2, 7.9, 12, 17, 25, None)] == [
        "0-2 years",
        "2-5 years",
        "5-8 years",
        "12-18 years",
        "12-18 years",
        "18+ years",
        "not stated",
    ]
    with pytest.raises(ValidationError):
        DriveBrief(skills=[])
    with pytest.raises(ValidationError):
        DriveBrief(skills=["AWS"], candidateRefs=["ats:1"])


def test_a_drive_without_limits_counts_everyone_with_a_skill(uc001):  # noqa: F811
    pool = uc001[0].pool()
    out = summarise(pool, DriveBrief(skills=["AWS"]), TODAY)
    assert out["funnel"]["withinLimits"] == 500
    assert out["available"] == sum(1 for c in pool if "aws" in {s.lower() for s in c.get("skills") or []})
    assert out["unchecked"] == {}


def test_the_tool_and_the_api(uc001, monkeypatch):  # noqa: F811
    from fastapi.testclient import TestClient

    from app import main
    from app.config import get_settings
    from tests.test_runs_api import TOKEN

    b = uc001[0]
    assert catalogue.allowed("sourcing", catalogue.BY_NAME["pitch.drive_summary"])
    assert CountingTools(b).for_agent("sourcing").call("pitch.drive_summary", BRIEF)["available"] > 0
    monkeypatch.setenv("AGENTS_SERVICE_TOKEN", TOKEN)
    get_settings.cache_clear()
    monkeypatch.setattr(main, "get_tools", lambda: CountingTools(b))
    c, h = TestClient(main.app), {"X-Service-Token": TOKEN}
    try:
        assert c.post("/v1/pitches/drive-summary", json=BRIEF).status_code == 401
        r = c.post("/v1/pitches/drive-summary", json=BRIEF, headers=h)
        assert r.status_code == 200 and r.json()["available"] > 0
        assert c.post("/v1/pitches/drive-summary", json={"skills": []}, headers=h).status_code == 422
    finally:
        get_settings.cache_clear()
