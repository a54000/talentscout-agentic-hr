"""Who may download a stored CV or JD. Run by smoke_test.sh from the app folder.

Usage: python tests/file_access_check.py <base_url> <admin_password>

A file under /uploads (or a Google Drive file behind /api/drive_file) opens only for an admin,
for the user who uploaded it, and for users who can see the candidate or requirement it
belongs to. Signed-out visitors are sent to the login page. Synthetic data only.
"""
import os
import secrets
import sqlite3
import sys

import requests
from werkzeug.utils import secure_filename

BASE, PASSWORD = sys.argv[1], sys.argv[2]
DATABASE_URL = os.getenv("DATABASE_URL", "")
TAG = secrets.token_hex(3)


def db():
    if DATABASE_URL:
        import psycopg2
        return psycopg2.connect(DATABASE_URL)
    return sqlite3.connect("ats.db")


def run(query, params):
    conn = db()
    cur = conn.cursor()
    cur.execute(query.replace("?", "%s") if DATABASE_URL else query, params)
    conn.commit()
    conn.close()


def save_file(rel_path, body):
    path = os.path.join("uploads", *rel_path.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(body)
    return f"/uploads/{rel_path}"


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
    return login(username, password), email


def status(s, url):
    return s.get(f"{BASE}{url}", allow_redirects=False, timeout=10).status_code


def main():
    admin = login("admin", PASSWORD)
    owner, owner_email = add_user(admin, "Recruiter", "cv-owner")
    other, other_email = add_user(admin, "Recruiter", "cv-other")
    viewer, _ = add_user(admin, "Client Viewer", "cv-viewer")

    # A CV that belongs to the owner's candidate (uploaded by someone else, e.g. a bulk upload)
    cv_body = f"synthetic cv {TAG}".encode()
    cv_url = save_file(f"recruiters/bulk-uploader/candidates/bulk/b{TAG}/b{TAG}_cv.pdf", cv_body)
    run("INSERT INTO candidates (candidate_name, email_addr, role_name, recruiter_email, recruiter_name, cv_url, cv_filename) "
        "VALUES (?,?,?,?,?,?,?)",
        (f"Smoke File {TAG}", f"smoke-file-{TAG}@example.com", "Smoke Analyst", owner_email, "Smoke Owner",
         cv_url, "cv.pdf"))
    # A JD on a requirement, and a file the other recruiter uploaded that nothing links to yet
    jd_url = save_file(f"recruiters/bulk-uploader/requirements/single/r{TAG}/jd.pdf", b"synthetic jd")
    run("INSERT INTO requirements (title, client_name, description, status, location, jd_url) VALUES (?,?,?,?,?,?)",
        (f"Smoke File Analyst {TAG}", f"Smoke File Client {TAG}", "Synthetic JD.", "Open", "Pune", jd_url))
    own_url = save_file(f"recruiters/{secure_filename(other_email)}/candidates/single/unassigned/{TAG}.pdf", b"own")
    drive_url = f"/api/drive_file/smoke-not-linked-{TAG}"

    anon = requests.Session()
    for url in (cv_url, jd_url, own_url):
        res = anon.get(f"{BASE}{url}", allow_redirects=False, timeout=10)
        assert res.status_code in (301, 302, 401), f"a signed-out visitor got {res.status_code} for a stored file"
    assert status(anon, drive_url) == 401, "a signed-out visitor reached the Drive download"

    res = owner.get(f"{BASE}{cv_url}", timeout=10)
    assert res.status_code == 200 and res.content == cv_body, f"the candidate's recruiter got {res.status_code} for the CV"
    assert status(admin, cv_url) == 200, "admin could not open the CV"
    assert status(other, cv_url) == 404, "another recruiter could open the CV"
    assert status(viewer, cv_url) == 404, "a client viewer could open a CV of a candidate they cannot see"
    assert status(other, f"/uploads/recruiters/bulk-uploader/candidates/bulk/b{TAG}/../b{TAG}/b{TAG}_cv.pdf") == 404, \
        "a path with .. got around the check"

    assert status(other, jd_url) == 200, "a recruiter could not open a requirement's JD"
    assert status(viewer, jd_url) == 404, "a client viewer could open another client's JD"

    assert status(other, own_url) == 200, "a recruiter could not open a file they uploaded"
    assert status(owner, own_url) == 404, "a recruiter could open another recruiter's unlinked upload"

    assert status(other, drive_url) == 404, "a recruiter reached a Drive file no visible record links to"
    print("file access check passed (CVs, JDs, own uploads, Drive files)")


if __name__ == "__main__":
    main()
