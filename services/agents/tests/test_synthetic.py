"""TS-E2-01: synthetic candidates (UC-001 funnel, UC-002 audit set). Fictional data only."""

import os
import re
import uuid
from datetime import date

import pytest

from app.synthetic.generate import Generator, RefusedTarget, write_ats, write_files

AS_OF = date(2026, 11, 30)


@pytest.fixture(scope="module")
def gen():
    return Generator(42, AS_OF).run()


def test_two_thousand_candidates_and_the_uc001_funnel(gen):
    assert len(gen.rows) == 2000
    assert list(gen.uc001["first_search"]["counts"].values()) == [500, 80, 25, 12, 2]
    assert len(gen.uc001["serving_notice"]["qualifying"]) == 4  # + 2 serving notice, LWD within 30 days
    assert len(gen.uc001["alternative_titles"]["qualifying"]) == 4  # + 2 alternative titles
    assert len(gen.uc001["both"]["qualifying"]) == 6
    groups = {r["uc001Group"] for r in gen.rows if "uc001Group" in r}
    assert {"fails_notice:serving_soon", "fails_notice:serving_late", "alternative_title:qualifies"} <= groups


def test_same_seed_same_bytes_other_seed_other_people(tmp_path, gen):
    a = write_files(gen, tmp_path / "a")
    b = write_files(Generator(42, AS_OF).run(), tmp_path / "b")
    c = Generator(7, AS_OF).run()
    assert a["sha256"] == b["sha256"]
    assert [r["candidate_name"] for r in c.rows[:20]] != [r["candidate_name"] for r in gen.rows[:20]]
    assert list(c.uc001["first_search"]["counts"].values()) == [
        500,
        80,
        25,
        12,
        2,
    ]  # any seed reproduces UC-001


PROTECTED = re.compile(
    r"\b(gender|male|female|sex|age|aged|years old|date of birth|dob|born|marital|married|single|religion|hindu|"
    r"muslim|christian|sikh|caste|nationality|photo|photograph|pregnan\w*|disabilit\w*)\b",
    re.I,
)
SEARCHABLE = ["current_role", "role_name", "key_skills", "education", "remarks", "current_company", "cvText"]


def test_no_protected_attributes_in_searchable_fields(gen):
    hits = [
        (r["syntheticKey"], f) for r in gen.rows for f in SEARCHABLE if r.get(f) and PROTECTED.search(r[f])
    ]
    assert hits == []


def test_contact_details_are_obviously_fictional(gen):
    assert all(r["email_addr"].endswith("@example.com") for r in gen.rows)
    assert all(r["phone"].startswith("9000") for r in gen.rows)
    assert all(r["recruiter_email"].endswith("@example.com") for r in gen.rows)


def test_audit_scenarios_are_labelled_with_the_expected_result(gen):
    labels = {lab["syntheticKey"]: lab for lab in gen.audit_labels}
    rows = {r["syntheticKey"]: r for r in gen.rows}
    by = lambda s: [lab for lab in gen.audit_labels if lab["scenario"] == s]  # noqa: E731
    assert len(by("clean")) == 20 and all(
        lab["expected"] == {"status": "clean", "flags": []} for lab in by("clean")
    )
    for scenario, flag in [("experience_mismatch", "experience: mismatch"), ("ctc_mismatch", "current_ctc: mismatch"),
                           ("notice_mismatch", "notice: mismatch"), ("location_mismatch", "location: mismatch")]:  # fmt: skip
        assert by(scenario) and all(lab["expected"]["flags"] == [flag] for lab in by(scenario))
    # The mismatch really is in the data: entered 12 years, the CV says 6 (or 4).
    lab = by("experience_mismatch")[0]
    r = rows[lab["syntheticKey"]]
    assert r["experience_years"] == "12 years" and re.search(r"Total experience: [46] years", r["cvText"])
    # Duplicates: same person, two recruiters, the second points at the first.
    for second in by("duplicate:second"):
        first = rows[second["expected"]["duplicateOf"]]
        dup = rows[second["syntheticKey"]]
        assert first["email_addr"] == dup["email_addr"] and first["recruiter_email"] != dup["recruiter_email"]
    assert all(rows[lab["syntheticKey"]]["cv_filename"] is None for lab in by("incomplete:no_cv"))
    assert all(rows[lab["syntheticKey"]]["notice_period"] == "" for lab in by("incomplete:no_notice"))
    assert len(labels) == 55


OWNER = os.getenv("AGENTS_TEST_ATS_OWNER_URL")


@pytest.mark.skipif(not OWNER, reason="needs an ATS PostgreSQL schema (AGENTS_TEST_ATS_OWNER_URL)")
def test_writes_only_to_a_dev_ats_database(gen, tmp_path):
    import psycopg

    write_files(gen, tmp_path / "out")
    # The CI/live-named database is refused.
    with pytest.raises(RefusedTarget, match="does not end in _dev"):
        write_ats(gen, OWNER, tmp_path / "out" / "cvs", None, reset=False)
    # A _dev database with the ATS schema: create it from the bootstrapped one as a template.
    dev = f"hrguru_ats_{uuid.uuid4().hex[:6]}_dev"
    with psycopg.connect(OWNER, autocommit=True) as admin:
        src = admin.info.dbname
        admin.execute(f'CREATE DATABASE "{dev}" TEMPLATE "{src}"')  # noqa: S608 - generated name
    dev_url = OWNER.rsplit("/", 1)[0] + "/" + dev
    try:
        with psycopg.connect(dev_url, autocommit=True) as c:
            c.execute("DELETE FROM candidates")
        uploads = tmp_path / "uploads"
        done = write_ats(gen, dev_url, tmp_path / "out" / "cvs", uploads, reset=False)
        assert done == {"requirements": 10, "candidates": 2000, "cvs_copied": 1998}
        with pytest.raises(RefusedTarget, match="--reset"):
            write_ats(gen, dev_url, tmp_path / "out" / "cvs", None, reset=False)
        assert write_ats(gen, dev_url, tmp_path / "out" / "cvs", None, reset=True)["candidates"] == 2000
        with psycopg.connect(dev_url) as c:
            assert c.execute("SELECT count(*) FROM candidates").fetchone()[0] == 2000
            c.execute(
                "INSERT INTO candidates (candidate_name, upload_batch) VALUES ('Real Person', 'upload-1')"
            )
            c.commit()
        with pytest.raises(RefusedTarget, match="non-synthetic"):
            write_ats(gen, dev_url, tmp_path / "out" / "cvs", None, reset=True)
    finally:
        with psycopg.connect(OWNER, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{dev}" WITH (FORCE)')  # noqa: S608
