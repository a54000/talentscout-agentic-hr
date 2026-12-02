from app.connector.mapping import (
    candidate_doc,
    parse_ctc_lpa,
    parse_experience_years,
    parse_notice,
    requirement_doc,
    split_list,
)
from app.connector.store import MemoryStore
from app.connector.sync import MassDeleteRefused, cv_available, sync_once, sync_table


def test_experience_values_recruiters_type():
    assert parse_experience_years("12") == 12.0
    assert parse_experience_years("5.5 years") == 5.5
    assert parse_experience_years("5 yrs 6 months") == 5.5
    assert parse_experience_years("8-10 Years") == 8.0
    assert parse_experience_years("Fresher") == 0.0
    assert parse_experience_years("") is None
    assert parse_experience_years("NA") is None
    assert parse_experience_years("1999") is None


def test_notice_values_recruiters_type():
    assert parse_notice("30 days")["noticeDays"] == 30
    assert parse_notice("2 Months")["noticeDays"] == 60
    assert parse_notice("Immediate joiner")["noticeDays"] == 0
    assert parse_notice("90")["noticeDays"] == 90
    serving = parse_notice("Serving notice, LWD 15 Dec")
    assert serving["servingNotice"] is True and serving["lastWorkingDay"] == "--12-15"
    assert parse_notice("ask")["noticeDays"] is None


def test_ctc_values_recruiters_type():
    assert parse_ctc_lpa("12 LPA") == 12.0
    assert parse_ctc_lpa("12.5 lakhs") == 12.5
    assert parse_ctc_lpa("₹12,00,000") == 12.0
    assert parse_ctc_lpa("1.2 Cr") == 120.0
    assert parse_ctc_lpa("950000") == 9.5
    assert parse_ctc_lpa("negotiable") is None


def test_skill_lists_keep_ci_cd_and_dedupe():
    assert split_list("AWS, Terraform; CI/CD | aws\nKubernetes") == [
        "AWS",
        "Terraform",
        "CI/CD",
        "Kubernetes",
    ]


ROW = {
    "id": 42,
    "candidate_name": "Aarav Testwala",
    "email_addr": "Aarav@Example.com",
    "phone": "9000000101",
    "current_role": "Cloud Architect",
    "current_company": "Example Tech",
    "experience_years": "14 years",
    "key_skills": "AWS, Terraform",
    "notice_period": "30 days",
    "current_salary": "38 LPA",
    "expected_salary": "who knows",
    "current_location": "Gurgaon",
    "requirement_id": 7,
    "recruiter_email": "R1@Example.com",
    "cv_filename": "cv_42.pdf",
    "status": "Submitted",
    "remarks": "call after 6",
}


def test_candidate_doc_keeps_pii_apart_and_flags_unreadable_values():
    doc = candidate_doc(ROW, "h1")
    assert doc["externalRef"] == "ats:42" and doc["requirementRef"] == "ats:7"
    assert doc["totalExperienceYears"] == 14.0 and doc["noticeDays"] == 30 and doc["currentCtcLpa"] == 38.0
    assert doc["expectedCtcLpa"] is None and "expected_salary unreadable" in doc["dataIssues"]
    assert doc["pii"] == {
        "name": "Aarav Testwala",
        "email": "aarav@example.com",
        "phone": "9000000101",
        "remarks": "call after 6",
        "feedback": "",
    }
    outside_pii = {k: v for k, v in doc.items() if k != "pii"}
    for secret in ("Aarav", "9000000101", "call after 6"):
        assert secret not in repr(outside_pii)


def test_requirement_doc():
    doc = requirement_doc(
        {
            "id": 7,
            "title": "AWS Cloud Architect",
            "client_name": "Fictional Bank",
            "description": "JD text",
            "status": "Open",
        },
        "h",
    )
    assert doc["externalRef"] == "ats:7" and doc["client"] == "Fictional Bank" and doc["jdText"] == "JD text"


class FakeSource:
    def __init__(self, rows):
        self.rows = rows  # table -> {id: row}

    def fingerprints(self, table):
        if table not in self.rows:  # like the real role before a table is granted
            raise RuntimeError(f"ATS table {table!r} is missing or not readable by this role")
        return {i: str(sorted(r.items())) for i, r in self.rows[table].items()}

    def fetch(self, table, ids):
        for i in ids:
            yield {**self.rows[table][i], "_hash": str(sorted(self.rows[table][i].items()))}

    def missing_columns(self, table):
        return []


def test_sync_creates_updates_and_deletes():
    source = FakeSource(
        {
            "requirements": {7: {"id": 7, "title": "Architect"}},
            "candidates": {1: {**ROW, "id": 1}, 2: {**ROW, "id": 2}},
        }
    )
    store = MemoryStore()
    store.chunks["ats:2"] = {"ats:2:skills:0": {"text": "chunk"}}
    stats = sync_once(source, store)
    assert stats["ok"] and stats["candidates"]["created"] == 2 and stats["requirements"]["created"] == 1

    source.rows["candidates"][1]["status"] = "Shortlisted"
    del source.rows["candidates"][2]
    stats = sync_once(source, store)
    assert stats["candidates"] == {
        "atsRows": 1,
        "created": 0,
        "updated": 1,
        "deleted": 1,
        "missingColumns": [],
    }
    assert store.docs["candidates"][1]["status"] == "Shortlisted"
    assert 2 not in store.docs["candidates"] and "ats:2" not in store.chunks

    assert sync_once(source, store)["candidates"]["updated"] == 0  # nothing changed, nothing written


def test_sync_refuses_to_wipe_talentscout_when_the_ats_looks_empty():
    rows = {i: {**ROW, "id": i} for i in range(1, 41)}
    source = FakeSource({"requirements": {}, "candidates": rows})
    store = MemoryStore()
    sync_once(source, store)
    source.rows["candidates"] = {}
    try:
        sync_table(source, store, "candidates")
        raise AssertionError("expected MassDeleteRefused")
    except MassDeleteRefused:
        pass
    assert len(store.docs["candidates"]) == 40
    assert sync_once(source, store)["ok"] is False


def test_cv_lookup_stays_inside_the_uploads_folder(tmp_path):
    (tmp_path / "cv_42.pdf").write_bytes(b"%PDF")
    assert cv_available({"filename": "cv_42.pdf"}, str(tmp_path)) is True
    assert cv_available({"filename": "../../etc/passwd"}, str(tmp_path)) is False
    assert cv_available({"filename": "missing.pdf"}, str(tmp_path)) is False
    assert cv_available({"filename": "cv_42.pdf"}, None) is None


def test_healthcheck_follows_the_heartbeat(tmp_path):
    import os
    import time

    from app.connector.sync import beat, healthy

    path = str(tmp_path / "ok")
    assert healthy(path) is False  # no successful sync yet
    beat(path)
    assert healthy(path) is True
    old = time.time() - 1000
    os.utime(path, (old, old))
    assert healthy(path) is False  # last good sync more than 15 minutes ago
