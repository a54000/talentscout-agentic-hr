"""Lists show only what the signed-in user may see. Run by smoke_test.sh from the app folder.

Usage: python tests/read_scoping_check.py <base_url> <admin_password>

A recruiter sees submissions, interviews, approvals, emails and alerts only for their own
candidates, and reports and filters only for their own work. The team list never carries
the stored Gemini key, and phone numbers only go to admins. Synthetic data only.
"""
import os
import secrets
import sqlite3
import sys

import requests

BASE, PASSWORD = sys.argv[1], sys.argv[2]
DATABASE_URL = os.getenv("DATABASE_URL", "")
TAG = secrets.token_hex(3)


def db():
    if DATABASE_URL:
        import psycopg2
        return psycopg2.connect(DATABASE_URL)
    return sqlite3.connect("ats.db")


def run(query, params=(), fetch=False):
    conn = db()
    cur = conn.cursor()
    cur.execute(query.replace("?", "%s") if DATABASE_URL else query, params)
    row = cur.fetchone() if fetch else None
    conn.commit()
    conn.close()
    return row


def login(username, password):
    s = requests.Session()
    res = s.post(f"{BASE}/login", data={"username": username, "password": password}, allow_redirects=False, timeout=10)
    assert res.status_code == 302, f"login {username}: {res.status_code}"
    return s


def add_user(admin, role, name):
    username, password = f"smoke-{name}-{TAG}", f"smoke-pw-{TAG}"
    email = f"{username}@example.com"
    res = admin.post(f"{BASE}/api/users", timeout=10, json={
        "username": username, "password": password, "role": role,
        "name": f"Smoke {name} {TAG}", "email": email})
    assert res.status_code == 200, f"add {role}: {res.status_code} {res.text[:200]}"
    run("UPDATE team_members SET phone=? WHERE email=?", ("+910000000000", email))
    return login(username, password), email


def get(s, path):
    res = s.get(f"{BASE}{path}", timeout=10)
    assert res.status_code == 200, f"{path}: {res.status_code} {res.text[:200]}"
    return res.json()


def main():
    admin = login("admin", PASSWORD)
    owner, owner_email = add_user(admin, "Recruiter", "scope-owner")
    other, other_email = add_user(admin, "Recruiter", "scope-other")

    cand_email = f"smoke-scope-{TAG}@example.com"
    run("INSERT INTO candidates (candidate_name, email_addr, phone, role_name, recruiter_email, recruiter_name, "
        "current_location, tags) VALUES (?,?,?,?,?,?,?,?)",
        (f"Smoke Scope {TAG}", cand_email, "+910000000001", f"Smoke Scope Role {TAG}", owner_email,
         "Smoke Owner", f"Smoke Town {TAG}", f"smoke-tag-{TAG}"))
    cid = run("SELECT id FROM candidates WHERE email_addr=?", (cand_email,), fetch=True)[0]
    run("INSERT INTO requirements (title, client_name, description, status, location) VALUES (?,?,?,?,?)",
        (f"Smoke Scope Analyst {TAG}", f"Smoke Scope Client {TAG}", "Synthetic JD.", "Open", "Pune"))
    rid = run("SELECT id FROM requirements WHERE title=?", (f"Smoke Scope Analyst {TAG}",), fetch=True)[0]
    run("INSERT INTO requirement_submissions (candidate_id, requirement_id, submitted_by) VALUES (?,?,?)",
        (cid, rid, owner_email))
    run("INSERT INTO interviews (candidate_id, interviewer_name) VALUES (?,?)", (cid, "Smoke Interviewer"))
    run("INSERT INTO approvals (candidate_id, requestor_name) VALUES (?,?)", (cid, "Smoke Requestor"))
    run("INSERT INTO email_log (candidate_id, recipient, subject) VALUES (?,?,?)", (cid, cand_email, f"Smoke {TAG}"))
    run("INSERT INTO alerts (alert_type, message, candidate_id, recruiter_email) VALUES (?,?,?,?)",
        ("smoke", f"Smoke alert {TAG}", cid, owner_email))
    aid = run("SELECT id FROM alerts WHERE message=?", (f"Smoke alert {TAG}",), fetch=True)[0]

    def candidate_rows(s, path):
        return [r for r in get(s, path) if r.get("candidate_id") == cid]

    lists = ("/api/submissions", "/api/interviews", "/api/approvals", "/api/email_log", "/api/alerts")
    for path in lists:
        assert candidate_rows(other, path) == [], f"another recruiter saw the candidate in {path}"
        assert len(candidate_rows(owner, path)) == 1, f"the candidate's recruiter did not see it in {path}"
        assert len(candidate_rows(admin, path)) == 1, f"admin did not see the candidate in {path}"

    # Marking alerts read touches only the user's own alerts
    assert other.post(f"{BASE}/api/alerts/read", timeout=10).status_code == 200
    assert other.post(f"{BASE}/api/alerts/{aid}/read", timeout=10).status_code == 200
    assert candidate_rows(admin, "/api/alerts")[0]["is_read"] == 0, "another recruiter marked the alert read"
    assert owner.post(f"{BASE}/api/alerts/read", timeout=10).status_code == 200
    assert candidate_rows(admin, "/api/alerts")[0]["is_read"] == 1, "the recruiter could not mark their alert read"

    # Reports and filter lists
    def emails(rows):
        return {str(r.get("recruiter_email") or r.get("email") or "").lower() for r in rows}

    assert owner_email not in emails(get(other, "/api/reporting/recruiter_performance?days=3")), \
        "another recruiter saw the recruiter's performance"
    assert owner_email in emails(get(owner, "/api/reporting/recruiter_performance?days=3")), \
        "the recruiter did not see their own performance"
    assert owner_email in emails(get(admin, "/api/reporting/recruiter_performance?days=3")), "admin lost the report"
    assert sum(r["total"] for r in get(other, "/api/reporting/daily_trend?days=3")) == 0, \
        "another recruiter saw others' daily totals"
    assert sum(r["total"] for r in get(owner, "/api/reporting/daily_trend?days=3")) >= 1, \
        "the recruiter did not see their own daily totals"
    pending = emails(get(other, "/api/reporting/no_submission_today"))
    assert pending <= {other_email}, "a recruiter saw who else has not submitted"
    assert other_email in emails(get(admin, "/api/reporting/no_submission_today")), "admin lost the pending report"
    filters = get(other, "/api/filters")
    assert owner_email not in emails(filters["senders"]), "filters listed another recruiter's email"
    assert f"Smoke Town {TAG}" not in filters["locations"], "filters listed another recruiter's candidate location"
    assert f"smoke-tag-{TAG}" not in filters["tags"], "filters listed another recruiter's tags"
    assert f"Smoke Town {TAG}" in get(owner, "/api/filters")["locations"], "the recruiter lost their own filter values"

    # Team list
    for row in get(other, "/api/team"):
        assert "gemini_api_key_enc" not in row and "phone" not in row, "a recruiter got team phones or stored keys"
    admin_team = get(admin, "/api/team")
    assert all("gemini_api_key_enc" not in r for r in admin_team), "the stored Gemini key left the server"
    assert any(r.get("email") == owner_email and r.get("phone") for r in admin_team), "admin lost team phone numbers"
    print("read scoping check passed (submissions, interviews, approvals, emails, alerts, reports, filters, team)")


if __name__ == "__main__":
    main()
