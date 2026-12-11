"""A new requirement is found by the add-candidate requirement search at once. Run by smoke_test.sh.

Usage: python tests/requirement_search_check.py <base_url> <admin_password>

The search keeps each user's list of active requirements in memory. It used to keep it for
5 minutes even after a requirement was added, in every server process, so a requirement added
just now could not be picked for a candidate. This warms the cache in every process (several
searches), adds a requirement straight in the database, as another process would, and checks
that each following search finds it.
"""
import os
import secrets
import sqlite3
import sys

import requests

BASE, PASSWORD = sys.argv[1], sys.argv[2]
DATABASE_URL = os.getenv("DATABASE_URL", "")
TAG = secrets.token_hex(3)
TITLE = f"Smoke Search Engineer {TAG}"
SEARCHES = 12   # enough to reach every gunicorn worker in the smoke test (3)


def db():
    if DATABASE_URL:
        import psycopg2
        return psycopg2.connect(DATABASE_URL)
    return sqlite3.connect("ats.db")


def search(session, q):
    res = session.get(f"{BASE}/api/requirements/search", params={"q": q, "limit": "50"}, timeout=10)
    assert res.status_code == 200, f"search returned {res.status_code}"
    return [r.get("title") for r in res.json()]


def main():
    session = requests.Session()
    res = session.post(f"{BASE}/login", data={"username": "admin", "password": PASSWORD}, allow_redirects=False, timeout=10)
    assert res.status_code == 302, f"login returned {res.status_code}"
    for _ in range(SEARCHES):
        assert TITLE not in search(session, "smoke search"), "found before it was added"
    conn = db()
    cur = conn.cursor()
    query = "INSERT INTO requirements (title, client_name, description, status) VALUES (?,?,?,?)"
    cur.execute(query.replace("?", "%s") if DATABASE_URL else query,
                (TITLE, "Smoke Client", "Synthetic JD for the smoke test.", "New"))
    conn.commit()
    conn.close()
    for i in range(SEARCHES):
        assert TITLE in search(session, "smoke search"), f"search {i + 1} did not find the new requirement"
    print("requirement search check passed (a new requirement is found at once)")


if __name__ == "__main__":
    main()
