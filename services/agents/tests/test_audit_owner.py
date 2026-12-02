"""TS-E7-09: a submission counts against its sourcer, not the uploader (PO decision 2026-12-02)."""

from datetime import date

from app.audit.owner import owner_of
from app.audit.pipeline import audit_submissions
from app.connector.store import MemoryStore
from app.connector.sync import sync_once
from tests.test_connector_mapping import ROW, FakeSource

AS_OF = date(2026, 11, 30)
ADMIN = {"recruiter_name": "Admin", "recruiter_email": "admin@example.com"}


def rows(team=True, sourcer=12):
    tables = {
        "requirements": {7: {"id": 7, "title": "Java Developer", "created_at": "2026-11-01 09:00:00"}},
        "candidates": {
            # Bulk-uploaded by the admin account, sourced by team member 12.
            1: {**ROW, **ADMIN, "id": 1, "requirement_id": 7, "sourcer_id": sourcer, "cv_filename": None,
                "cv_url": None, "created_at": "2026-12-01 10:00:00"},
            # No sourcer recorded: falls back to the uploader.
            2: {**ROW, **ADMIN, "id": 2, "requirement_id": 7, "sourcer_id": None, "cv_filename": None,
                "cv_url": None, "created_at": "2026-12-01 11:00:00"},
        },
    }  # fmt: skip
    if team:
        tables["team_members"] = {
            12: {"id": 12, "name": "Asha (synthetic)", "role": "Recruiter"},
            13: {"id": 13, "name": "Ravi (synthetic)", "role": "Recruiter"},
        }
    return tables


def test_owner_is_the_sourcer_else_the_uploader():
    team = {12: "Asha (synthetic)"}
    got = owner_of({"submittedBy": {"sourcerId": 12, "recruiterEmail": "admin@example.com"}}, team)
    want = {"attributedTo": "sourcer", "sourcerId": 12, "ownerKey": "tm:12", "ownerName": "Asha (synthetic)"}
    assert got == want
    assert owner_of({"submittedBy": {"sourcerId": 99}}, team)["ownerName"] == "Team member 99"
    up = owner_of(
        {"submittedBy": {"sourcerId": None, "recruiterEmail": "Admin@Example.com", "recruiterName": "Admin"}},
        team,
    )
    assert up == {
        "attributedTo": "uploader",
        "sourcerId": None,
        "ownerKey": "email:admin@example.com",
        "ownerName": "Admin",
    }


def test_audits_count_against_the_sourcer_and_the_team_is_synced():
    store = MemoryStore()
    stats = sync_once(FakeSource(rows()), store)
    assert stats["ok"] and stats["team_members"]["created"] == 2
    member = dict(store.docs["team_members"][12])
    member.pop("sourceHash")
    assert member == {"externalRef": "ats:12", "source": "ats", "atsId": 12, "name": "Asha (synthetic)",
                      "role": "Recruiter"}  # fmt: skip
    audit_submissions(store, limit=10, as_of=AS_OF)
    by = {a["submissionRef"]: a for a in store.audits}
    assert (by["ats:1"]["ownerKey"], by["ats:1"]["attributedTo"], by["ats:1"]["ownerName"]) == (
        "tm:12",
        "sourcer",
        "Asha (synthetic)",
    )
    assert (by["ats:2"]["ownerKey"], by["ats:2"]["attributedTo"]) == ("email:admin@example.com", "uploader")
    assert store.docs["candidates"][1]["auditState"]["owner"] == "tm:12"


def test_without_the_team_grant_the_sync_still_works_and_names_fall_back_to_ids():
    store = MemoryStore()
    stats = sync_once(FakeSource(rows(team=False)), store)
    assert stats["ok"] and "skipped" in stats["team_members"]
    audit_submissions(store, limit=10, as_of=AS_OF)
    assert {a["submissionRef"]: a["ownerName"] for a in store.audits}["ats:1"] == "Team member 12"


def test_existing_audits_are_reattributed_in_place_without_a_new_version():
    store = MemoryStore()
    src = FakeSource(rows(team=False))
    sync_once(src, store)
    audit_submissions(store, limit=10, as_of=AS_OF)
    # An audit saved before TS-E7-09: no owner fields, counted against the uploader.
    for a in store.audits:
        for k in ("attributedTo", "sourcerId", "ownerKey", "ownerName"):
            a.pop(k)
        a["recruiterEmail"] = "admin@example.com"
    for d in store.docs["candidates"].values():
        d["auditState"].pop("owner"), d["auditState"].pop("ownerName")
    # The PO applies the grant: the team syncs, the next cycle re-attributes.
    src.rows["team_members"] = rows()["team_members"]
    sync_once(src, store)
    out = audit_submissions(store, limit=10, as_of=AS_OF)
    assert out["reattributed"] == 2 and out["audited"] == 0
    assert [a["version"] for a in store.audits] == [1, 1]
    by = {a["submissionRef"]: a for a in store.audits}
    assert by["ats:1"]["ownerKey"] == "tm:12" and by["ats:1"]["ownerName"] == "Asha (synthetic)"
    # The sourcer changes in the ATS: the row changed, so a new version, counted against the new sourcer.
    src.rows["candidates"][1] = {**src.rows["candidates"][1], "sourcer_id": 13}
    sync_once(src, store)
    audit_submissions(store, limit=10, as_of=AS_OF)
    latest = max((a for a in store.audits if a["submissionRef"] == "ats:1"), key=lambda a: a["version"])
    assert (latest["version"], latest["ownerKey"], latest["ownerName"]) == (2, "tm:13", "Ravi (synthetic)")
