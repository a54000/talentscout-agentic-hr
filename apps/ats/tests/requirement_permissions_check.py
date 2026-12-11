"""Who may delete a requirement or change its screening checks. Run by smoke_test.sh.

Usage: python tests/requirement_permissions_check.py <base_url> <admin_password>

The same rule as editing a requirement: a client viewer may not, and a recruiter mapped to some
clients may only for those clients' requirements. Synthetic data only.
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


def insert_requirement(title, client):
    conn = db()
    cur = conn.cursor()
    query = "INSERT INTO requirements (title, client_name, description, status, location) VALUES (?,?,?,?,?)"
    cur.execute(query.replace("?", "%s") if DATABASE_URL else query,
                (title, client, "Synthetic JD for the smoke test.", "Open", "Pune"))
    conn.commit()
    cur.execute("SELECT MAX(id) FROM requirements")
    rid = cur.fetchone()[0]
    conn.close()
    return rid


def exists(s, rid):
    return s.get(f"{BASE}/api/requirements/{rid}", timeout=10).status_code == 200


def login(username, password):
    s = requests.Session()
    res = s.post(f"{BASE}/login", data={"username": username, "password": password}, allow_redirects=False, timeout=10)
    assert res.status_code == 302, f"login {username}: {res.status_code}"
    return s


def add_user(admin, role):
    username, password = f"smoke-{role.split()[0].lower()}-{TAG}", f"smoke-pw-{TAG}"
    res = admin.post(f"{BASE}/api/users", timeout=10, json={
        "username": username, "password": password, "role": role,
        "name": f"Smoke {role} {TAG}", "email": f"{username}@example.com"})
    assert res.status_code == 200, f"add {role}: {res.status_code} {res.text[:200]}"
    return username, password, res.json()["team_member_id"]


def main():
    admin = login("admin", PASSWORD)
    mapped, other = f"Smoke Mapped {TAG}", f"Smoke Other {TAG}"
    client_id = admin.post(f"{BASE}/api/clients", json={"client_name": mapped}, timeout=10).json()["client"]["id"]
    admin.post(f"{BASE}/api/clients", json={"client_name": other}, timeout=10)

    r_user, r_pw, r_member = add_user(admin, "Recruiter")
    res = admin.put(f"{BASE}/api/team/{r_member}/clients", json={"client_ids": [client_id]}, timeout=10)
    assert res.status_code == 200, f"map recruiter: {res.status_code} {res.text[:200]}"
    v_user, v_pw, _ = add_user(admin, "Client Viewer")

    mine = insert_requirement(f"Smoke Permission Analyst {TAG}", mapped)
    theirs = insert_requirement(f"Smoke Permission Engineer {TAG}", other)
    check_id = admin.post(f"{BASE}/api/requirements/{theirs}/checks", json={"check_name": "Smoke check"}, timeout=10).json()["id"]

    recruiter, viewer = login(r_user, r_pw), login(v_user, v_pw)
    for who, s in (("a client viewer", viewer), ("a recruiter not mapped to the client", recruiter)):
        assert s.delete(f"{BASE}/api/requirements/{theirs}", timeout=10).status_code == 403, f"{who} could delete a requirement"
        assert s.post(f"{BASE}/api/requirements/{theirs}/checks", json={"check_name": "x"}, timeout=10).status_code == 403, \
            f"{who} could add a screening check"
        assert s.delete(f"{BASE}/api/requirements/{theirs}/checks/{check_id}", timeout=10).status_code == 403, \
            f"{who} could delete a screening check"
    assert exists(admin, theirs), "the requirement was deleted anyway"
    checks = admin.get(f"{BASE}/api/requirements/{theirs}/checks", timeout=10).json()
    assert [c["check_name"] for c in checks] == ["Smoke check"], f"checks changed: {checks}"

    # A check id belonging to another requirement cannot be deleted through this one
    admin.delete(f"{BASE}/api/requirements/{mine}/checks/{check_id}", timeout=10)
    assert len(admin.get(f"{BASE}/api/requirements/{theirs}/checks", timeout=10).json()) == 1, "deleted another requirement's check"

    assert recruiter.delete(f"{BASE}/api/requirements/{mine}", timeout=10).status_code == 200, "a mapped recruiter could not delete"
    assert not exists(admin, mine), "the mapped requirement was not deleted"
    assert admin.delete(f"{BASE}/api/requirements/{theirs}", timeout=10).status_code == 200, "admin could not delete"
    print("requirement permissions check passed (delete and screening checks)")


if __name__ == "__main__":
    main()
