#!/usr/bin/env python3
"""Test the staging mask (TS-EA-18) on synthetic data: build an empty ATS schema in a scratch
database, add made-up people with names, e-mails and phones in structured and free-text columns,
run ops/staging/mask.sql, then check that none of them is left anywhere and that joins still work.

Usage (CI, or the Mac with the ATS venv):
  ADMIN_DATABASE_URL=postgresql://user:pw@host:5432/postgres python ops/staging/mask_check.py

Only synthetic values are used; the scratch database is dropped at the end.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import psycopg2

ROOT = Path(__file__).resolve().parents[2]
SCRATCH = "hrguru_mask_check"
PEOPLE = [  # made-up people; the second is a duplicate of the first (same e-mail and phone)
    ("Zorbina Testwala", "zorbina.testwala@example.com", "98765 43210"),
    ("Z. Testwala", "zorbina.testwala@example.com", "9876543210"),
    ("Quillon Fakeman", "q.fakeman@mailinator.test", "+91 91234 56789"),
]
RECRUITER = ("Rexa Sampleby", "rexa.sampleby@hrguru.test", "9988776655")
SECRETS = ["smtp-pass-not-real", "gemini-key-not-real", "reset-token-not-real"]


def url_for(db: str) -> str:
    u = urlsplit(os.environ["ADMIN_DATABASE_URL"])
    return urlunsplit(u._replace(path=f"/{db}"))


def admin(sql: str) -> None:
    conn = psycopg2.connect(os.environ["ADMIN_DATABASE_URL"])
    conn.autocommit = True
    conn.cursor().execute(sql)
    conn.close()


def seed(cur) -> None:
    name, email, phone = RECRUITER
    cur.execute("INSERT INTO team_members (name, email, phone, role, gemini_api_key_enc) VALUES (%s,%s,%s,'sourcer',%s)",
                (name, email, phone, SECRETS[1]))  # fmt: skip
    cur.execute("INSERT INTO app_users (username, password, email, is_admin) VALUES ('rexa', 'pbkdf2:x', %s, 0)",
                (email,))  # fmt: skip
    for i, (n, e, p) in enumerate(PEOPLE, 1):
        cur.execute(
            """INSERT INTO candidates (candidate_name, email_addr, phone, recruiter_name, recruiter_email,
                 "current_role", key_skills, remarks, cv_summary, cv_filename, cv_url, created_at)
               VALUES (%s,%s,%s,%s,%s,'Cloud Architect','AWS, Terraform',%s,%s,%s,%s,'2026-12-04 10:00:00')""",
            (n, e, p, name, email, f"Called {n.split()[-1]} on {p}; mail {e}",
             f"{n} is a cloud architect. Contact: {e}", f"{n.replace(' ', '_')}_CV.pdf",
             f"https://files.example.test/{n.replace(' ', '_')}.pdf"),
        )  # fmt: skip
    cur.execute("SELECT id FROM candidates ORDER BY id LIMIT 1")
    cid = cur.fetchone()[0]
    cur.execute("INSERT INTO requirement_submissions (candidate_id, requirement_id, submitted_by, notes) "
                "VALUES (%s, 1, 'rexa', %s)", (cid, f"Spoke on {PEOPLE[0][2]}, write to {PEOPLE[0][1]}"))  # fmt: skip
    cur.execute("INSERT INTO email_log (recipient, body) VALUES (%s, %s)", (PEOPLE[0][1], f"Dear {PEOPLE[0][0]}"))
    cur.execute(
        "INSERT INTO password_reset_tokens (user_id, token, expires_at) VALUES (1, %s, %s)", (SECRETS[2], "2099-01-01")
    )
    cur.execute("INSERT INTO app_settings (key, value) VALUES ('smtp_password', %s), ('report_hour', '9')",
                (SECRETS[0],))  # fmt: skip


ALL_TEXT = """
SELECT string_agg(query_to_xml(format('SELECT %I AS v FROM %I WHERE %I IS NOT NULL',
                                      column_name, table_name, column_name), false, false, '')::text, E'\\n')
FROM information_schema.columns
WHERE table_schema = 'public' AND data_type IN ('text', 'character varying')
"""


def all_text(cur) -> str:
    """Every text value in the database, collected server-side (one fixed query)."""
    cur.execute(ALL_TEXT)
    return cur.fetchone()[0] or ""


def run_mask(conn) -> str:
    """Run mask.sql (its psql-only lines removed) and return the server notices."""
    script = "\n".join(
        line for line in (ROOT / "ops/staging/mask.sql").read_text().splitlines() if not line.startswith("\\")
    )
    conn.autocommit = True  # the script has its own BEGIN/COMMIT
    conn.cursor().execute(script)
    return "".join(conn.notices)


def main() -> int:
    admin("DROP DATABASE IF EXISTS " + SCRATCH)  # a constant, not input
    admin("CREATE DATABASE " + SCRATCH)
    try:
        env = {**os.environ, "DATABASE_URL": url_for(SCRATCH), "SECRET_KEY": "mask-check-only",
               "PYTHON": sys.executable}  # fmt: skip
        env.pop("ADMIN_PASSWORD", None)
        subprocess.run([str(ROOT / "apps/ats/scripts/bootstrap_empty_postgres.sh")], env=env, check=True,
                       stdout=subprocess.DEVNULL)  # fmt: skip
        conn = psycopg2.connect(url_for(SCRATCH))
        cur = conn.cursor()
        seed(cur)
        conn.commit()
        try:
            notices = run_mask(conn)
        except psycopg2.Error as exc:
            print(f"FAIL: mask.sql did not pass its own check: {exc.pgerror or exc}")
            return 1
        if "mask check passed" not in notices:
            print("FAIL: mask.sql did not report its check")
            return 1
        text = all_text(cur).lower()
        problems = []
        for n, e, p in [*PEOPLE, RECRUITER]:
            words = [w for w in re.findall(r"[a-z]+", n.lower()) if len(w) >= 3]
            for value in [e.lower(), re.sub(r"\D", "", p)[-10:], *words]:
                if value in text or value in re.sub(r"\D", "", text):
                    problems.append(f"left (synthetic): {value!r}")
        problems += [f"left: a secret ({s[:5]}...)" for s in SECRETS if s in text]
        cur.execute("SELECT email_addr, phone FROM candidates ORDER BY id")
        rows = cur.fetchall()
        if rows[0] != rows[1]:
            problems.append("a duplicate's e-mail and phone no longer match after masking")
        cur.execute(
            "SELECT c.recruiter_name = t.name, c.recruiter_email = t.email FROM candidates c, team_members t LIMIT 1"
        )
        if cur.fetchone() != (True, True):
            problems.append("candidates.recruiter_* no longer joins to team_members")
        cur.execute("SELECT created_at, key_skills, cv_filename FROM candidates ORDER BY id LIMIT 1")
        created, skills, cv = cur.fetchone()
        if (created, skills) != ("2026-12-04 10:00:00", "AWS, Terraform") or not re.fullmatch(
            r"staging-cv-\d+\.pdf", cv
        ):
            problems.append("non-personal fields changed or the CV reference was not replaced")
        cur.execute("SELECT count(*) FROM app_settings WHERE key = 'report_hour'")
        if cur.fetchone()[0] != 1:
            problems.append("a harmless setting was deleted")
        conn.close()
        if problems:
            print("FAIL:\n  " + "\n  ".join(sorted(set(problems))))
            return 1
        print(f"Staging mask check passed ({len(PEOPLE) + 1} synthetic people, every text column scanned)")
        return 0
    finally:
        os.environ.get("KEEP") or admin("DROP DATABASE IF EXISTS " + SCRATCH + " WITH (FORCE)")


if __name__ == "__main__":
    sys.exit(main())
