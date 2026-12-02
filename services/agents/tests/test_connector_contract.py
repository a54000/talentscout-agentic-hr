"""FR-ATS-4: connector contract test against a bootstrapped ATS PostgreSQL schema.

Runs in CI (ATS job) and locally when these are set; skipped otherwise:
  AGENTS_TEST_ATS_OWNER_URL   owner role, used only to write test rows the way the ATS would
  AGENTS_TEST_ATS_READER_URL  the talentscout_reader role (apps/ats/deploy/sql/talentscout_reader.sql)
  AGENTS_TEST_MONGODB_URI     optional: also run against MongoDB instead of the in-memory store
Synthetic rows only (example.com).
"""

import os
import uuid

import pytest

psycopg = pytest.importorskip("psycopg")

OWNER = os.getenv("AGENTS_TEST_ATS_OWNER_URL")
READER = os.getenv("AGENTS_TEST_ATS_READER_URL")
pytestmark = pytest.mark.skipif(not (OWNER and READER), reason="needs an ATS PostgreSQL schema")


@pytest.fixture
def owner():
    conn = psycopg.connect(OWNER, autocommit=True)
    marker = f"ts-contract-{uuid.uuid4().hex[:8]}"
    yield conn, marker
    conn.execute("DELETE FROM candidates WHERE upload_batch = %s", (marker,))
    conn.execute("DELETE FROM requirements WHERE created_by = %s", (marker,))
    conn.close()


@pytest.fixture
def store():
    uri = os.getenv("AGENTS_TEST_MONGODB_URI")
    if not uri:
        from app.connector.store import MemoryStore

        yield MemoryStore()
        return
    from app.connector.store import MongoStore

    db = f"ts_contract_{uuid.uuid4().hex[:8]}"
    s = MongoStore(uri, db)
    yield s
    s._client.drop_database(db)
    s.close()


def _docs(store, table):
    if hasattr(store, "docs"):
        return store.docs[table]
    return {d["atsId"]: d for d in store.db[table].find({}, {"_id": 0})}


def _insert_candidate(conn, marker, requirement_id, email):
    return conn.execute(
        "INSERT INTO candidates (upload_batch, candidate_name, email_addr, phone,"
        ' "current_role", experience_years, key_skills, notice_period, current_salary, requirement_id,'
        " status) VALUES (%s, 'Test Candidate', %s, '9000000199', 'Cloud Architect', '14 years',"
        " 'AWS, Terraform', '30 days', '38 LPA', %s, 'New') RETURNING id",
        (marker, email, requirement_id),
    ).fetchone()[0]


def test_reader_role_cannot_write(owner):
    conn, marker = owner
    with psycopg.connect(READER, autocommit=True) as reader:
        assert reader.execute("SELECT count(*) FROM candidates").fetchone()[0] >= 0
        for statement in (
            "INSERT INTO candidates (candidate_name) VALUES ('x')",
            "UPDATE candidates SET status = 'x'",
            "DELETE FROM candidates",
            "CREATE TABLE ts_probe (id int)",
        ):
            with pytest.raises(psycopg.Error):
                reader.execute(statement)
        # Even when the session asks for a writable transaction, the grants refuse the write.
        reader.execute("SET default_transaction_read_only = off")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            reader.execute("INSERT INTO candidates (candidate_name) VALUES ('x')")
        for private in ("app_users", "password_reset_tokens", "app_settings"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                reader.execute(f"SELECT 1 FROM {private} LIMIT 1")  # noqa: S608 - constant table names
        # TS-E7-09: the team's id, name and role only; contact details and stored keys stay private.
        reader.execute("SELECT id, name, role FROM team_members LIMIT 1")
        for column in ("email", "phone", "gemini_api_key_enc", "*"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                reader.execute(f"SELECT {column} FROM team_members LIMIT 1")  # noqa: S608 - constant names
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            reader.execute("UPDATE team_members SET name = 'x'")


def test_sync_picks_up_new_changed_and_deleted_rows(owner, store):
    from app.connector.source import AtsSource
    from app.connector.sync import sync_once

    conn, marker = owner
    req_id = conn.execute(
        "INSERT INTO requirements (title, client_name, description, created_by)"
        " VALUES ('AWS Cloud Architect','Fictional Bank','12-18 years, Gurgaon',%s) RETURNING id",
        (marker,),
    ).fetchone()[0]
    a = _insert_candidate(conn, marker, req_id, f"a.{marker}@example.com")
    b = _insert_candidate(conn, marker, req_id, f"b.{marker}@example.com")

    with AtsSource(READER) as source:
        stats = sync_once(source, store)
        assert stats["ok"], stats
        assert source.missing_columns("candidates") == []
        docs = _docs(store, "candidates")
        assert docs[a]["requirementRef"] == f"ats:{req_id}" and docs[a]["totalExperienceYears"] == 14.0
        assert _docs(store, "requirements")[req_id]["client"] == "Fictional Bank"

        # A change the ATS makes WITHOUT bumping updated_at (as when a requirement is deleted).
        conn.execute("UPDATE candidates SET requirement_id = NULL WHERE id = %s", (a,))
        conn.execute("DELETE FROM candidates WHERE id = %s", (b,))
        stats = sync_once(source, store)
        assert stats["ok"], stats
        docs = _docs(store, "candidates")
        assert docs[a]["requirementRef"] is None
        assert b not in docs
        assert stats["candidates"]["deleted"] == 1

        # TalentScout-owned fields (TS-E1-01 constraints) survive when the ATS row changes.
        owned = {"constraints": {"budgetMaxLpa": 45, "mandatory": True}, "status": "analysed"}
        if hasattr(store, "docs"):
            store.docs["requirements"][req_id].update(owned)
        else:
            store.db["requirements"].update_one({"atsId": req_id}, {"$set": owned})
        conn.execute(
            "UPDATE requirements SET title = 'AWS Cloud Architect (Gurgaon)' WHERE id = %s", (req_id,)
        )
        assert sync_once(source, store)["requirements"]["updated"] == 1
        synced = _docs(store, "requirements")[req_id]
        assert synced["title"] == "AWS Cloud Architect (Gurgaon)"
        assert synced["constraints"] == owned["constraints"] and synced["status"] == "analysed"

        # Nothing changed: nothing rewritten.
        stats = sync_once(source, store)
        assert stats["candidates"]["created"] == stats["candidates"]["updated"] == 0


def _table_checksums(conn):
    """md5 over every row of the tables TalentScout reads: any write shows up as a change."""
    out = {}
    for table in ("candidates", "requirements"):
        out[table] = conn.execute(
            f"SELECT count(*), md5(coalesce(string_agg(t::text, '|' ORDER BY t.id), '')) FROM {table} t"  # noqa: S608 - constant names
        ).fetchone()
    return out


def test_sync_and_audit_change_no_row_in_the_ats(owner, store):
    """TS-E7-04 / FR-AUD-7: audits live in TalentScout only."""
    from app.audit.pipeline import audit_submissions
    from app.connector.source import AtsSource
    from app.connector.sync import sync_once

    conn, marker = owner
    req_id = conn.execute(
        "INSERT INTO requirements (title, client_name, description, created_by)"
        " VALUES ('Java Developer','Fictional Bank','5-8 years, Pune',%s) RETURNING id",
        (marker,),
    ).fetchone()[0]
    _insert_candidate(conn, marker, req_id, f"c.{marker}@example.com")  # no CV: invalid_no_cv
    before = _table_checksums(conn)
    with AtsSource(READER) as source:
        assert sync_once(source, store)["ok"]
    out = audit_submissions(store, limit=10_000)
    assert out["audited"] >= 1
    assert _table_checksums(conn) == before
