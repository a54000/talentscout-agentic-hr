"""Who may change what. Run by smoke_test.sh from the app folder.

Usage: python tests/write_permissions_check.py <base_url> <admin_password>

Setup screens (pipelines, jobs, email templates, roles, saved searches, interviews,
approvals, campaigns) are admin-only. Tags and submissions change only for candidates the
user may see. A client viewer is read-only: no bulk import, emails or parsing. Synthetic data.
"""
import os
import secrets
import sqlite3
import sys

import requests

BASE, PASSWORD = sys.argv[1], sys.argv[2]
DATABASE_URL = os.getenv("DATABASE_URL", "")
TAG = secrets.token_hex(3)


def run(query, params=(), fetch=False):
    if DATABASE_URL:
        import psycopg2
        conn = psycopg2.connect(DATABASE_URL)
        query = query.replace("?", "%s")
    else:
        conn = sqlite3.connect("ats.db")
    cur = conn.cursor()
    cur.execute(query, params)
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
    return login(username, password), email, res.json()["team_member_id"]


def code(s, method, path, **kw):
    return s.request(method, f"{BASE}{path}", timeout=15, **kw).status_code


def main():
    admin = login("admin", PASSWORD)
    owner, owner_email, owner_member = add_user(admin, "Recruiter", "write-owner")
    other, _, _ = add_user(admin, "Recruiter", "write-other")
    viewer, _, _ = add_user(admin, "Client Viewer", "write-viewer")

    cand_email = f"smoke-write-{TAG}@example.com"
    run("INSERT INTO candidates (candidate_name, email_addr, role_name, recruiter_email, recruiter_name) VALUES (?,?,?,?,?)",
        (f"Smoke Write {TAG}", cand_email, "Smoke Role", owner_email, "Smoke Owner"))
    cid = run("SELECT id FROM candidates WHERE email_addr=?", (cand_email,), fetch=True)[0]
    run("INSERT INTO requirements (title, client_name, description, status, location) VALUES (?,?,?,?,?)",
        (f"Smoke Write Analyst {TAG}", f"Smoke Write Client {TAG}", "Synthetic JD.", "Open", "Pune"))
    rid = run("SELECT id FROM requirements WHERE title=?", (f"Smoke Write Analyst {TAG}",), fetch=True)[0]

    # Setup screens: admins only
    setup = [("POST", "/api/pipelines", {"role_name": f"Smoke {TAG}", "status_list": ["New"]}),
             ("POST", "/api/jobs", {"title": f"Smoke {TAG}"}),
             ("POST", "/api/email_templates", {"name": f"Smoke {TAG}", "subject": "s", "body": "b"}),
             ("POST", "/api/roles", {"role_name": f"Smoke {TAG}"}),
             ("POST", "/api/hiring_managers", {"name": f"Smoke {TAG}"}),
             ("POST", "/api/automation_rules", {"name": f"Smoke {TAG}"}),
             ("POST", "/api/saved_searches", {"name": f"Smoke {TAG}", "filters": {}}),
             ("POST", "/api/interviews", {"candidate_id": cid}),
             ("POST", "/api/approvals", {"candidate_id": cid}),
             ("POST", "/api/job_details", {"candidate_id": cid}),
             ("POST", "/api/reporting/send_weekly", {}),
             ("POST", "/api/communication/linkedin_campaigns", {})]
    for method, path, body in setup:
        for who, s in (("a recruiter", owner), ("a client viewer", viewer)):
            assert code(s, method, path, json=body) == 403, f"{who} could use {method} {path}"
    assert code(admin, "POST", "/api/saved_searches", json={"name": f"Smoke {TAG}", "filters": {}}) == 200, \
        "admin lost a setup screen"

    # Tags: only on candidates the user may see
    assert code(other, "PATCH", f"/api/candidate/{cid}/tags", json={"tags": "x"}) == 404, "another recruiter tagged the candidate"
    assert code(viewer, "PATCH", f"/api/candidate/{cid}/tags", json={"tags": "x"}) == 403, "a client viewer tagged a candidate"
    assert code(owner, "PATCH", f"/api/candidate/{cid}/tags", json={"tags": "smoke"}) == 200, "the recruiter could not tag"

    # Submissions: only for candidates the user may see
    body = {"candidate_id": cid, "requirement_id": rid, "sourcer_id": owner_member, "notes": "", "checks": []}
    assert code(other, "POST", "/api/submissions", json=body) == 404, "another recruiter submitted the candidate"
    assert code(viewer, "POST", "/api/submissions", json=body) == 403, "a client viewer submitted a candidate"
    res = owner.post(f"{BASE}/api/submissions", json=body, timeout=15)
    assert res.status_code == 200, f"the recruiter could not submit: {res.status_code} {res.text[:200]}"
    sid = res.json()["id"]
    assert code(other, "PATCH", f"/api/submissions/{sid}", json={"status": "Rejected"}) == 404, \
        "another recruiter changed the submission"
    assert code(owner, "PATCH", f"/api/submissions/{sid}", json={"status": "Shortlisted"}) == 200, \
        "the recruiter could not update their submission"
    assert code(admin, "PATCH", "/api/submissions/999999999", json={"status": "x"}) == 404, "a missing submission was 'updated'"

    # Client viewers are read-only
    for method, path, kw in (("POST", "/api/google_sheet/preview", {"json": {}}),
                             ("POST", "/api/send_email", {"json": {}}),
                             ("POST", "/api/parse_jd", {"json": {"text": "x"}}),
                             ("POST", "/api/candidates/daily_report_email", {"json": {}})):
        assert code(viewer, method, path, **kw) == 403, f"a client viewer could use {path}"
    print("write permissions check passed (setup screens, tags, submissions, client viewers)")


if __name__ == "__main__":
    main()
