"""TS-E7-04: every new or changed submission is audited once, automatically, after a sync."""

from datetime import date

from app.audit.pipeline import audit_submissions, config_from_env
from app.connector.store import MemoryStore
from app.connector.sync import sync_once
from tests.test_connector_mapping import ROW, FakeSource

AS_OF = date(2026, 11, 30)


def source():
    return FakeSource({
        "requirements": {7: {"id": 7, "title": "Java Developer", "created_at": "2026-11-01 09:00:00"}},
        "candidates": {
            1: {**ROW, "id": 1, "requirement_id": 7, "cv_filename": "a.docx",
                "created_at": "2026-11-29 10:00:00"},
            2: {**ROW, "id": 2, "requirement_id": 7, "cv_filename": None, "cv_url": None},  # no CV: BR-13
            3: {**ROW, "id": 3, "requirement_id": None},  # in the pool, not a submission
        },
    })  # fmt: skip


def parsed(store, *ids):
    for i in ids:
        store.docs["candidates"][i]["cvParse"] = {"status": "parsed", "fileSha256": f"f{i}"}


def test_a_new_submission_is_audited_in_the_same_cycle_it_is_synced():
    store, src = MemoryStore(), source()
    sync_once(src, store)
    parsed(store, 1)
    out = audit_submissions(store, limit=100, as_of=AS_OF)
    assert (out["submissions"], out["audited"], out["remaining"]) == (2, 2, 0)
    by = {a["submissionRef"]: a for a in store.audits}
    assert set(by) == {"ats:1", "ats:2"}  # the pool candidate is not a submission
    assert by["ats:2"]["status"] == "invalid_no_cv" and by["ats:2"]["score"] is None
    assert by["ats:1"]["version"] == 1 and by["ats:1"]["auditKey"]
    assert store.docs["candidates"][1]["auditState"]["status"] == by["ats:1"]["status"]
    assert "pii" not in by["ats:1"] and "Test" not in str(by["ats:1"])  # no candidate name in audits


def test_an_unchanged_submission_is_audited_once_and_a_change_appends_a_version():
    store, src = MemoryStore(), source()
    sync_once(src, store)
    parsed(store, 1)
    audit_submissions(store, 100, AS_OF)
    sync_once(src, store)  # synced again, nothing changed
    again = audit_submissions(store, 100, AS_OF)
    assert (again["audited"], again["unchanged"]) == (0, 2) and len(store.audits) == 2

    src.rows["candidates"][1]["expected_salary"] = "60 LPA"  # the recruiter edits the submission
    sync_once(src, store)
    assert audit_submissions(store, 100, AS_OF)["audited"] == 1
    versions = [a["version"] for a in store.audits if a["submissionRef"] == "ats:1"]
    assert versions == [1, 2]  # history kept

    store.docs["requirements"][7].update(constraints={"budgetMaxLpa": 30}, constraintsVersion=2)
    out = audit_submissions(store, 100, AS_OF)  # the lead sets a budget: both are re-audited
    assert out["audited"] == 2
    latest = [a for a in store.audits if a["submissionRef"] == "ats:1"][-1]
    assert latest["checks"]["constraint_fit"]["items"]["ctc"]["result"] == "outside"


def test_a_cv_not_parsed_yet_is_tried_again_next_cycle():
    store = MemoryStore()
    sync_once(source(), store)
    out = audit_submissions(store, 100, AS_OF)
    assert out["pending"] == 1 and "ats:1" not in {a["submissionRef"] for a in store.audits}
    parsed(store, 1)
    assert audit_submissions(store, 100, AS_OF)["audited"] == 1


def test_the_limit_spreads_a_backlog_over_cycles_and_deletes_remove_audits():
    store, src = MemoryStore(), source()
    sync_once(src, store)
    parsed(store, 1)
    first = audit_submissions(store, 1, AS_OF)
    assert (first["audited"], first["remaining"]) == (1, 1)
    assert audit_submissions(store, 1, AS_OF)["audited"] == 1
    del src.rows["candidates"][1]
    sync_once(src, store)
    assert "ats:1" not in {a["submissionRef"] for a in store.audits}


def test_po_defaults_and_overrides(monkeypatch):
    cfg = config_from_env()
    assert (cfg.review_below, cfg.cv_lost_before) == (60, date(2026, 11, 27))
    monkeypatch.setenv("AUDIT_REVIEW_BELOW", "70")
    monkeypatch.setenv("AUDIT_CV_LOST_BEFORE", "2026-06-01")
    cfg = config_from_env()
    assert (cfg.review_below, cfg.cv_lost_before) == (70, date(2026, 6, 1))
