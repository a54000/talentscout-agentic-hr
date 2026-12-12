"""Candidate particulars: the fixed ones and those a requirement lists. Run by smoke_test.sh.

Usage: python tests/particulars_check.py <base_url> <admin_password>

Synthetic data only. Checks that:
  - a requirement can be edited (status, particulars) while a near-identical one exists, and a
    title change onto a duplicate is still refused;
  - a requirement saves its list of extra particulars (cleaned: trimmed, no blanks or repeats);
  - a candidate added to it saves the fixed particulars and the requirement's ones;
  - the candidate record returns them, with the requirement's list for the edit form;
  - an edit changes them, and empty values are dropped;
  - the CSV export has a column for each fixed particular and one for the others.
"""
import csv
import io
import json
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


def insert_requirement(title):
    conn = db()
    cur = conn.cursor()
    query = "INSERT INTO requirements (title, client_name, description, status, location) VALUES (?,?,?,?,?)"
    cur.execute(query.replace("?", "%s") if DATABASE_URL else query,
                (title, "Smoke Client", "Synthetic JD for the smoke test.", "Open", "Pune"))
    conn.commit()
    cur.execute("SELECT MAX(id) FROM requirements")
    rid = cur.fetchone()[0]
    conn.close()
    return rid


def main():
    s = requests.Session()
    res = s.post(f"{BASE}/login", data={"username": "admin", "password": PASSWORD}, allow_redirects=False, timeout=10)
    assert res.status_code == 302, f"login returned {res.status_code}"

    member_email = f"smoke.recruiter.{TAG}@example.com"
    res = s.post(f"{BASE}/api/team", json={"name": f"Smoke Recruiter {TAG}", "email": member_email, "role": "Recruiter"}, timeout=10)
    assert res.status_code == 200, f"add team member: {res.status_code}"
    sourcer_id = next(m["id"] for m in s.get(f"{BASE}/api/team", timeout=10).json() if m.get("email") == member_email)

    # A near-identical requirement already exists: editing one without changing its title, client
    # or JD must still work (it used to be refused as "similar requirement already exists").
    insert_requirement(f"Smoke Key Account Manager {TAG}")
    rid = insert_requirement(f"Smoke Key Account Manager {TAG}")
    res = s.patch(f"{BASE}/api/requirements/{rid}", timeout=10,
                  json={"extra_fields_spec": [" Builder Connections ", "", "Field Visits per Month", "builder connections"]})
    assert res.status_code == 200, f"requirement edit returned {res.status_code}: {res.text[:200]}"
    res = s.patch(f"{BASE}/api/requirements/{rid}", json={"status": "In Progress"}, timeout=10)
    assert res.status_code == 200, f"status edit returned {res.status_code}: {res.text[:200]}"
    res = s.patch(f"{BASE}/api/requirements/{rid}", timeout=10,
                  json={"description": "Synthetic JD for the smoke test.", "has_jd_text": True})
    assert res.status_code == 409, f"a JD edit that makes it a duplicate was not refused ({res.status_code})"
    spec = json.loads(s.get(f"{BASE}/api/requirements/{rid}", timeout=10).json()["extra_fields_spec"])
    assert spec == ["Builder Connections", "Field Visits per Month"], f"requirement particulars: {spec}"

    fixed = {
        "current_company_since": "Sep 2023",
        "relevant_experience": "3 years",
        "education": "B.Tech, Example Institute, 2021",
        "education_score": "8.5 CGPA",
        "open_to_relocate": "Pune, Mumbai",
        "notice_negotiable": "30 days",
    }
    candidate = {
        "candidate_name": f"Smoke Particulars {TAG}",
        "email_addr": f"smoke.particulars.{TAG}@example.com",
        "phone": "9" + str(int(TAG, 16) % 10**9).zfill(9),
        "current_company": "Example Paints",
        "current_role": "Territory Sales Manager",
        "experience_years": "3",
        "key_skills": "Waterproofing, Construction Chemicals",
        "notice_period": "90 days",
        "current_salary": "7 LPA",
        "expected_salary": "Open",
        "current_location": "Kolkata",
        "preferred_location": "Pune",
        "requirement_id": rid,
        "sourcer_id": sourcer_id,
        "cv_filename": f"smoke-{TAG}.pdf",
        **fixed,
        "extra_fields": {"Builder Connections": "35+", "Field Visits per Month": "40", "Blank": "  "},
    }
    res = s.post(f"{BASE}/api/candidate", json=candidate, timeout=20)
    assert res.status_code == 200 and res.json().get("ok"), f"add candidate: {res.status_code} {res.text[:300]}"
    cid = res.json()["id"]

    c = s.get(f"{BASE}/api/candidate/{cid}", timeout=10).json()
    for key, value in fixed.items():
        assert c.get(key) == value, f"{key}: {c.get(key)!r}"
    assert json.loads(c["extra_fields"]) == {"Builder Connections": "35+", "Field Visits per Month": "40"}, c["extra_fields"]
    assert json.loads(c["requirement_extra_fields_spec"]) == spec, "the edit form needs the requirement's list"

    res = s.patch(f"{BASE}/api/candidate/{cid}", timeout=10,
                  json={"notice_negotiable": "45 days", "extra_fields": {"Builder Connections": "40+", "Field Visits per Month": ""}})
    assert res.status_code == 200, f"edit candidate: {res.status_code} {res.text[:200]}"
    c = s.get(f"{BASE}/api/candidate/{cid}", timeout=10).json()
    assert c["notice_negotiable"] == "45 days" and c["education_score"] == "8.5 CGPA", "edit changed the wrong fields"
    assert json.loads(c["extra_fields"]) == {"Builder Connections": "40+"}, c["extra_fields"]

    res = s.get(f"{BASE}/api/candidates/export", params={"ids": str(cid), "format": "csv"}, timeout=20)
    assert res.status_code == 200, f"export returned {res.status_code}"
    rows = list(csv.DictReader(io.StringIO(res.text)))
    assert len(rows) == 1, f"export rows: {len(rows)}"
    row = rows[0]
    assert row["CGPA / Marks"] == "8.5 CGPA" and row["Notice Negotiable To"] == "45 days", row
    assert row["Other Particulars"] == "Builder Connections: 40+", row["Other Particulars"]
    print("particulars check passed (requirement list, add, edit, export; edits beside a similar requirement)")


if __name__ == "__main__":
    main()
