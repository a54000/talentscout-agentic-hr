"""TS-E9-02 (FR-PIT-3/4): an anonymised pitch pack holds role, years, skills with evidence, notice band,
CTC band and location, and no name, phone, email, employer or photo; an export needs an approval of
exactly that content and is logged. Synthetic UC-001 data only (TS-E2-01)."""

from datetime import date

import pytest

from app.audit.events import Audit, MemoryAuditSink
from app.connector.mapping import candidate_doc
from app.ingest.cv import mask
from app.pitch import leak
from app.pitch.pack import (
    MemoryPitchStore,
    PackError,
    approve_pack,
    build_pack,
    ctc_band,
    export_pack,
    notice_band,
)
from app.synthetic.generate import Generator

FIELDS = {"profileId", "role", "years", "skills", "noticeBand", "ctcBand", "location"}


@pytest.fixture(scope="module")
def pool():
    rows = [r for r in Generator(42, date(2026, 12, 1)).run().rows if "uc001Group" in r][:40]
    candidates, chunks = {}, []
    for i, r in enumerate(rows, 1):
        doc = candidate_doc({**r, "id": i}, "x")
        doc["pii"] = {"name": r["candidate_name"], "email": r["email_addr"], "phone": r["phone"]}
        candidates[doc["externalRef"]] = doc
        body = mask("\n".join(r["cvText"].splitlines()[2:]), (r["candidate_name"],))
        chunks.append({"candidateRef": doc["externalRef"], "section": "experience", "text": body})
    return candidates, chunks, rows


@pytest.fixture
def store(pool):
    return MemoryPitchStore(pool[0], pool[1])


def make(store, n=10):
    refs = list(store.candidates)[:n]
    return build_pack(
        store, refs, "AWS Cloud Architects for a fintech", "bd:lead1", ["AWS", "Terraform"]
    ), refs


def test_each_profile_has_only_the_allowed_fields_and_no_identifier(store, pool):
    pack, refs = make(store, 40)
    assert pack["status"] == "draft" and "candidateRefs" not in pack
    assert [p["profileId"] for p in pack["profiles"]] == [f"P{i:02d}" for i in range(1, 41)]
    for p in pack["profiles"]:
        assert set(p) == FIELDS
        assert p["role"] and isinstance(p["years"], int) and p["location"]
        has = [s["skill"] for s in p["skills"] if s["skill"] in ("AWS", "Terraform")]
        assert [s["skill"] for s in p["skills"]][: len(has)] == has  # the brief's skills first
        assert any(s["evidence"] for s in p["skills"])
        assert p["noticeBand"] and p["ctcBand"].endswith(("LPA", "not stated"))
    assert leak.scan({"title": pack["title"], "profiles": pack["profiles"]}, store.sources(refs)) == []
    text = str(pack).lower()
    for r in pool[2]:
        for value in (
            r["candidate_name"],
            r["email_addr"],
            r["phone"],
            r["current_company"],
            r["cv_filename"],
        ):
            assert value.lower() not in text


def test_evidence_never_comes_from_a_job_history_line(store):
    pack, _ = make(store)
    for p in pack["profiles"]:
        for s in p["skills"]:
            assert not s["evidence"] or not any(y in s["evidence"] for y in ("201", "202", "Present"))


def test_a_title_naming_the_employer_is_emptied(store):
    ref = next(iter(store.candidates))
    c = store.candidates[ref]
    saved = c["currentTitle"]
    c["currentTitle"] = f"Architect at {c['currentCompany']}"
    try:
        pack = build_pack(store, [ref], "x pack", "bd:lead1")
        assert pack["profiles"][0]["role"] is None
    finally:
        c["currentTitle"] = saved


def test_bands_not_exact_values():
    assert notice_band({"noticeDays": 0}) == "immediate"
    assert notice_band({"noticeDays": 45}) == "up to 60 days"
    assert notice_band({"noticeDays": 120}) == "over 90 days"
    assert notice_band({"servingNotice": True, "noticeDays": 30}) == "serving notice"
    assert notice_band({}) == "not stated"
    assert ctc_band({"expectedCtcLpa": 38.0}) == "35-40 LPA"
    assert ctc_band({"currentCtcLpa": 72}) == "70-80 LPA"
    assert ctc_band({}) == "not stated"


def test_an_export_needs_the_approval_and_is_logged(store):
    pack, _ = make(store)
    with pytest.raises(PackError) as err:
        export_pack(store, pack["packId"], None, "bd:lead1")
    assert err.value.code == "approval_required"
    approved = approve_pack(store, pack["packId"], "bd:head")
    assert approved["status"] == "approved"
    sink = MemoryAuditSink()
    out = export_pack(
        store, pack["packId"], approved["approvalId"], "bd:lead1", Audit(sink, "run_x", "user:x")
    )
    assert out["profiles"] == pack["profiles"] and out["exportId"].startswith("px_")
    assert store.exports[-1]["approvalId"] == approved["approvalId"] and store.exports[-1]["profiles"] == 10
    assert store.pack(pack["packId"])["status"] == "exported"
    (event,) = sink.events
    assert event["data"]["kind"] == "pitch_export" and "profiles" in event["data"]
    assert "AWS" not in str(event)  # ids and counts only, never content


def test_an_approval_for_another_pack_or_changed_content_is_refused(store):
    a, _ = make(store, 3)
    b, _ = make(store, 4)
    apr_a = approve_pack(store, a["packId"], "bd:head")["approvalId"]
    with pytest.raises(PackError) as err:
        export_pack(store, b["packId"], apr_a, "bd:lead1")
    assert err.value.code == "approval_mismatch"
    store.pack(a["packId"])["profiles"][0]["location"] = "Elsewhere"
    with pytest.raises(PackError) as err:
        export_pack(store, a["packId"], apr_a, "bd:lead1")
    assert err.value.code == "changed"
    with pytest.raises(PackError) as err:
        approve_pack(store, a["packId"], "bd:head")
    assert err.value.code == "not_draft"


def test_a_leak_found_at_export_blocks_it_and_is_audited(store):
    pack, refs = make(store, 3)
    apr = approve_pack(store, pack["packId"], "bd:head")["approvalId"]
    store.candidates[refs[0]]["location"] = store.candidates[refs[0]]["location"]  # unchanged source
    name = store.candidates[refs[1]]["pii"]["name"]
    stored = store.pack(pack["packId"])
    stored["title"] = f"Pack incl. {name}"  # the title is not part of the approved hash: still scanned
    sink = MemoryAuditSink()
    with pytest.raises(leak.ExportBlocked):
        export_pack(store, pack["packId"], apr, "bd:lead1", Audit(sink, "run_x", "user:x"))
    assert store.pack(pack["packId"])["status"] == "blocked" and not store.exports
    assert sink.events[0]["type"] == "guardrail_block" and name not in str(sink.events)


def test_an_erased_candidate_is_never_exported(pool):
    store = MemoryPitchStore(dict(pool[0]), pool[1])
    pack, refs = make(store, 3)
    apr = approve_pack(store, pack["packId"], "bd:head")["approvalId"]
    del store.candidates[refs[2]]
    with pytest.raises(PackError) as err:
        export_pack(store, pack["packId"], apr, "bd:lead1")
    assert err.value.code == "source_missing"


def test_the_mongo_store_round_trip(pool):
    import os
    import uuid

    uri = os.getenv("AGENTS_TEST_MONGODB_URI")
    if not uri:
        pytest.skip("AGENTS_TEST_MONGODB_URI not set")
    from pymongo import MongoClient

    from app.pitch.pack import MongoPitchStore

    client, name = MongoClient(uri, tz_aware=True), f"ts_pitch_{uuid.uuid4().hex[:8]}"
    try:
        db = client[name]
        db["candidates"].insert_many([dict(c) for c in list(pool[0].values())[:3]])
        db["resume_chunks"].insert_many([dict(c) for c in pool[1][:3]])
        store = MongoPitchStore(db)
        refs = list(pool[0])[:3]
        pack = build_pack(store, refs, "Cloud pack", "bd:lead1", ["AWS"])
        apr = approve_pack(store, pack["packId"], "bd:head")["approvalId"]
        out = export_pack(store, pack["packId"], apr, "bd:lead1")
        assert (
            len(out["profiles"]) == 3 and db["pitch_exports"].count_documents({"packId": pack["packId"]}) == 1
        )
        assert db["pitch_packs"].find_one({"_id": pack["packId"]})["status"] == "exported"
    finally:
        client.drop_database(name)


def test_the_api_builds_approves_and_exports(store, monkeypatch):
    from fastapi.testclient import TestClient

    from app import main
    from app.config import get_settings
    from tests.test_runs_api import TOKEN

    monkeypatch.setenv("AGENTS_SERVICE_TOKEN", TOKEN)
    get_settings.cache_clear()
    sink = MemoryAuditSink()
    monkeypatch.setattr(main, "get_pitch_store", lambda: store)
    monkeypatch.setattr(main, "get_audit_sink", lambda: sink)
    c, h = TestClient(main.app), {"X-Service-Token": TOKEN}
    refs = list(store.candidates)[:3]
    try:
        body = {"title": "Cloud pack", "candidateRefs": refs, "createdBy": "bd:lead1"}
        assert c.post("/v1/pitches/packs", json=body).status_code == 401
        r = c.post("/v1/pitches/packs", json=body, headers=h)
        assert r.status_code == 201 and "candidateRefs" not in r.json()
        pid = r.json()["packId"]
        assert c.get(f"/v1/pitches/packs/{pid}", headers=h).json()["status"] == "draft"
        r = c.post(f"/v1/pitches/packs/{pid}/export", json={"by": "bd:lead1"}, headers=h)
        assert r.status_code == 409 and r.json()["detail"] == "approval_required"
        apr = c.post(f"/v1/pitches/packs/{pid}/approve", json={"by": "bd:head"}, headers=h).json()[
            "approvalId"
        ]
        r = c.post(f"/v1/pitches/packs/{pid}/export", json={"by": "bd:lead1", "approvalId": apr}, headers=h)
        assert r.status_code == 200 and len(r.json()["profiles"]) == 3
        assert c.get("/v1/pitches/packs/pk_missing", headers=h).status_code == 404
        bad = {**body, "candidateRefs": ["ats:999999"]}
        assert c.post("/v1/pitches/packs", json=bad, headers=h).status_code == 422
    finally:
        get_settings.cache_clear()
