"""Synthetic candidates for development, tests and demos (TS-E2-01). Fictional people only.

  python -m app.synthetic.generate --seed 42 --out /tmp/synthetic
  python -m app.synthetic.generate --seed 42 --out /tmp/synthetic \\
      --ats-db postgresql://...@.../hrguru_ats_dev --uploads /path/to/dev/uploads [--reset]

Produces 2,000 candidates in the ATS `candidates` row format, each with a CV (.docx):
- UC-001 set (500): the "AWS Cloud Architect" funnel 500 -> 80 -> 25 -> 12 -> 2 on the first search,
  plus candidates that only a replan finds (serving notice, alternative titles). Checked on every run.
- UC-002 audit set (55): clean submissions, recruiter-entered vs CV mismatches (experience, CTC,
  notice, location), the same person submitted by two recruiters, incomplete rows. Each is labelled
  with the expected audit result (labels/audit.json).
- General pool (1,445) for the other golden-JD roles.

Deterministic: the same seed and --as-of give byte-identical files. Emails are @example.com, phones
start with 9000, companies are invented; no gender, age, date of birth, marital status, religion,
caste, nationality or photo anywhere. Writing to an ATS database is allowed only for a database
whose name ends in _dev and that holds nothing but earlier synthetic data.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import random
import shutil
import sys
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from app.connector.mapping import candidate_doc
from app.synthetic.funnel import ALTERNATIVE_TITLES, UC001, funnel

GOLDEN = Path(__file__).resolve().parents[2] / "tests" / "data" / "golden_jds.json"
BATCH_PREFIX = "synthetic-"
FIRST = ["Aarav", "Ishaan", "Kabir", "Ananya", "Diya", "Saanvi", "Meera", "Riya", "Arjun", "Rohan", "Kavya",
         "Nisha", "Tanvi", "Neel", "Advik", "Ira", "Vihaan", "Myra", "Reyansh", "Anika", "Dhruv", "Aisha",
         "Krish", "Zoya", "Ved", "Siya", "Aryan", "Navya", "Yash", "Pari"]  # fmt: skip
LAST = ["Testwala", "Dummyraj", "Sampleton", "Fakeman", "Mockkar", "Demosingh", "Trialdas", "Placeholdr",
        "Fictiva", "Synthkar", "Proxyram", "Stubbal"]  # fmt: skip
COMPANIES = ["Example Tech", "Sample Cloud Ltd", "Demo Systems", "Placeholder Infra", "Mock Analytics",
             "Fictional Bank", "Synthetic Software", "Stubworks", "Pretend Payments", "Imaginary Logistics"]  # fmt: skip
NCR = ["Gurgaon", "Noida", "Delhi"]
OTHER_TITLES = ["Cloud Engineer", "DevOps Engineer", "Network Engineer", "Site Reliability Engineer",
                "Systems Administrator", "Infrastructure Engineer"]  # fmt: skip
PRIMARY = ["Cloud Architect", "AWS Cloud Architect", "Cloud Solutions Architect"]
EXTRA_CLOUD = ["Python", "Docker", "Azure", "Ansible", "Linux", "CI/CD", "Prometheus", "Bash"]
STATUSES = ["New", "Submitted", "Shortlisted", "Interview", "Rejected"]
REQUIREMENTS: dict[str, dict[str, Any]] = {
    "REQ-UC001": {"jd": "JD-1", "budget": 45, "notice": 30, "location": "Gurgaon", "years": (12, 18)},
    "REQ-JAVA": {"jd": "JD-2", "budget": 30, "notice": 60, "location": "Pune", "years": (5, 8)},
    "REQ-DATA": {"jd": "JD-3", "budget": 28, "notice": 30, "location": "Bengaluru", "years": (4, 7)},
}


@dataclass
class Person:
    key: str
    name: str
    email: str
    phone: str
    city: str


@dataclass
class Generated:
    rows: list[dict[str, Any]] = field(default_factory=list)  # ATS candidates rows (+ syntheticKey, cvText)
    requirements: dict[str, dict[str, Any]] = field(default_factory=dict)
    audit_labels: list[dict[str, Any]] = field(default_factory=list)
    uc001: dict[str, Any] = field(default_factory=dict)


class Generator:
    def __init__(self, seed: int, as_of: date) -> None:
        self.rng = random.Random(seed)
        self.seed, self.as_of = seed, as_of
        self.n = 0
        self.out = Generated()
        self.golden = {j["id"]: j for j in json.loads(GOLDEN.read_text())}
        self.recruiters = [
            (f"Recruiter {i:02d}", f"recruiter{i:02d}@example.com", 1000 + i) for i in range(1, 13)
        ]

    # --- building blocks ----------------------------------------------------------------------
    def person(self, city: str) -> Person:
        self.n += 1
        first, last = self.rng.choice(FIRST), self.rng.choice(LAST)
        return Person(f"SYN-{self.n:05d}", f"{first} {last}", f"{first}.{last}.{self.n}@example.com".lower(),
                      f"9000{self.n:06d}", city)  # fmt: skip

    def month(self, months_ago: int) -> str:
        d = date(self.as_of.year, self.as_of.month, 1)
        for _ in range(months_ago):
            d = (d - timedelta(days=1)).replace(day=1)
        return d.strftime("%b %Y")

    def history(self, years: float, title: str) -> list[tuple[str, str, str, str]]:
        """Roles covering exactly `years`, newest first: (title, company, start, end)."""
        total = round(years * 12)
        parts = self.rng.randint(1, 3) if total >= 36 else 1
        cuts = sorted(self.rng.sample(range(12, total - 11), parts - 1)) if parts > 1 and total > 36 else []
        bounds = [0, *cuts, total]
        companies = self.rng.sample(COMPANIES, len(bounds) - 1)
        roles = []
        for i in range(len(bounds) - 1):
            start, end = bounds[i + 1], bounds[i]  # months ago
            t = (
                title
                if i == 0
                else self.rng.choice(["Senior " + title.split()[-1], "Engineer", "Consultant"])
            )
            roles.append(
                (
                    t,
                    companies[i],
                    self.month(start - 1 if start else 0),
                    "Present" if end == 0 else self.month(end),
                )
            )
        return roles

    def cv(self, p: Person, title: str, years: float, roles, skills: list[str], extra: list[str]) -> str:
        lines = [p.name, f"{title} | {p.city} | {p.email} | +91 {p.phone}",
                 f"Summary: {title} with {years:g} years of experience.", *extra, "Experience"]  # fmt: skip
        for t, company, start, end in roles:
            lines.append(f"{t}, {company}, {start} - {end}")
            lines.append(f"- Worked with {', '.join(self.rng.sample(skills, min(3, len(skills))))}.")
        lines += [f"Skills: {', '.join(skills)}", "Education: B.Tech, Computer Science"]
        return "\n".join(lines)

    def row(self, p: Person, *, title: str, company: str, years_entered: str, skills: list[str],
            notice: str, ctc: float, expected: float, location: str, cv_text: str | None,
            requirement: str | None, recruiter=None, status: str = "New", missing: str = "",
            role_name: str = "") -> dict[str, Any]:  # fmt: skip
        rec = recruiter or self.rng.choice(self.recruiters)
        created = datetime.combine(self.as_of, datetime.min.time()) - timedelta(
            days=self.rng.randint(0, 180), minutes=self.rng.randint(0, 600)
        )
        r = {
            "syntheticKey": p.key, "requirementKey": requirement,
            "candidate_name": p.name, "email_addr": p.email, "phone": p.phone,
            "current_company": company, "current_role": title, "experience_years": years_entered,
            "key_skills": ", ".join(skills), "notice_period": notice,
            "current_salary": f"{ctc:g} LPA" if ctc else "", "expected_salary": f"{expected:g} LPA" if expected else "",
            "current_location": location, "preferred_location": location,
            "education": "B.Tech", "role_name": role_name or title, "status": status,
            "recruiter_name": rec[0], "recruiter_email": rec[1], "sourcer_id": rec[2],
            "upload_batch": f"{BATCH_PREFIX}{self.seed}", "tags": f"syn:{p.key}",
            "missing_info": missing, "remarks": "",
            "cv_filename": f"syn_{p.key.lower()}.docx" if cv_text else None,
            "created_at": created.strftime("%Y-%m-%d %H:%M:%S"),
            "cvText": cv_text,
        }  # fmt: skip
        self.out.rows.append(r)
        return r

    def notice_text(self, kind: str) -> str:
        if kind == "serving_soon":
            return f"Serving notice, LWD {(self.as_of + timedelta(days=self.rng.choice([10, 20]))).strftime('%d %b')}"
        if kind == "serving_late":
            return f"Serving notice, LWD {(self.as_of + timedelta(days=45)).strftime('%d %b')}"
        return {"short": self.rng.choice(["15 days", "30 days", "Immediate"]),
                "long": self.rng.choice(["60 days", "90 days"])}[kind]  # fmt: skip

    # --- UC-001 --------------------------------------------------------------------------------
    def uc001_candidate(self, group: str, *, title: str, years: float, skills: list[str], expected: float,
                        notice: str) -> None:  # fmt: skip
        p = self.person(self.rng.choice(NCR))
        roles = self.history(years, title)
        all_skills = skills + self.rng.sample(EXTRA_CLOUD, 3)
        cv = self.cv(p, title, years, roles, all_skills, [f"Total experience: {years:g} years"])
        r = self.row(p, title=title, company=roles[0][1], years_entered=f"{years:g} years", skills=all_skills,
                     notice=notice, ctc=round(expected * 0.8, 1), expected=expected, location=p.city,
                     cv_text=cv, requirement=None, role_name="Cloud Architecture")  # fmt: skip
        r["uc001Group"] = group

    def uc001(self) -> None:
        must, rng = list(UC001["mandatory"]), self.rng
        in_range = lambda: rng.choice(range(12, 19))  # noqa: E731
        for _ in range(2):
            self.uc001_candidate("qualifies", title=rng.choice(PRIMARY), years=in_range(), skills=must,
                                 expected=rng.choice([38, 42, 45]), notice=self.notice_text("short"))  # fmt: skip
        for kind in ["serving_soon", "serving_soon", "serving_late"] + ["long"] * 7:
            self.uc001_candidate(f"fails_notice:{kind}", title=rng.choice(PRIMARY), years=in_range(), skills=must,
                                 expected=rng.choice([36, 40, 44]), notice=self.notice_text(kind))  # fmt: skip
        for _ in range(13):
            self.uc001_candidate("fails_budget", title=rng.choice(PRIMARY), years=in_range(), skills=must,
                                 expected=rng.choice([50, 55, 60, 70]),
                                 notice=self.notice_text(rng.choice(["short", "long"])))  # fmt: skip
        for _ in range(55):
            drop = set(rng.sample(must, rng.randint(1, 3)))
            self.uc001_candidate("fails_skills", title=rng.choice(PRIMARY), years=in_range(),
                                 skills=[m for m in must if m not in drop], expected=rng.choice([35, 45, 55]),
                                 notice=self.notice_text(rng.choice(["short", "long"])))  # fmt: skip
        # 420 that the first search drops at "relevant experience": wrong experience or another title.
        for _ in range(150):
            years = rng.choice([*range(5, 12), *range(19, 26)])
            self.uc001_candidate("fails_experience", title=rng.choice(PRIMARY), years=years, skills=must,
                                 expected=rng.choice([30, 40, 60]), notice=self.notice_text("short"))  # fmt: skip
        alt_titles = [t.title().replace("Aws", "AWS").replace(" - ", " – ") for t in ALTERNATIVE_TITLES]
        for i in range(2):
            self.uc001_candidate("alternative_title:qualifies", title=alt_titles[i], years=in_range(), skills=must,
                                 expected=40, notice=self.notice_text("short"))  # fmt: skip
        for i in range(3):
            self.uc001_candidate("alternative_title:fails_notice", title=alt_titles[i], years=in_range(),
                                 skills=must, expected=40, notice="90 days")  # fmt: skip
        for _ in range(265):
            years = rng.choice(range(3, 25))
            skills = rng.sample(must, rng.randint(2, 7))
            self.uc001_candidate("other_title", title=rng.choice(OTHER_TITLES), years=years, skills=skills,
                                 expected=rng.choice([20, 30, 45, 60]),
                                 notice=self.notice_text(rng.choice(["short", "long"])))  # fmt: skip

    # --- UC-002 audit set ----------------------------------------------------------------------
    def audit_submission(self, req_key: str, scenario: str, *, recruiter=None, person: Person | None = None,
                         flags: list[str] | None = None, status: str = "flagged", duplicate_of: str | None = None,
                         cv_years=None, entered_years=None, cv_ctc=None, entered_ctc=None, cv_notice=None,
                         entered_notice=None, cv_city=None, entered_city=None, no_cv=False,
                         missing: str = "") -> Person:  # fmt: skip
        spec = REQUIREMENTS[req_key]
        jd = self.golden[spec["jd"]]
        lo, hi = spec["years"]
        years = cv_years if cv_years is not None else self.rng.choice(range(lo, hi + 1))
        if person:  # the same person, submitted again: same name, email and phone, its own submission key
            self.n += 1
            p = Person(f"SYN-{self.n:05d}", person.name, person.email, person.phone, person.city)
        else:
            p = self.person(cv_city or spec["location"])
        ctc = cv_ctc if cv_ctc is not None else self.rng.choice(range(14, spec["budget"] - 4))
        notice_days = cv_notice if cv_notice is not None else self.rng.choice([15, 30])
        skills = list(jd["must"]) + self.rng.sample(EXTRA_CLOUD, 2)
        roles = self.history(years, jd["title"])
        extra = [f"Total experience: {years:g} years", f"Current CTC: {ctc:g} LPA",
                 f"Notice period: {notice_days} days", f"Location: {cv_city or spec['location']}"]  # fmt: skip
        cv = None if no_cv else self.cv(p, jd["title"], years, roles, skills, extra)
        r = self.row(p, title=jd["title"], company=roles[0][1],
                     years_entered="" if entered_years == "" else f"{entered_years if entered_years is not None else years:g} years",
                     skills=skills, notice="" if entered_notice == "" else f"{entered_notice if entered_notice is not None else notice_days} days",
                     ctc=entered_ctc if entered_ctc is not None else ctc, expected=min(spec["budget"], ctc + 4),
                     location=entered_city or spec["location"], cv_text=cv, requirement=req_key,
                     recruiter=recruiter, status="Submitted", missing=missing, role_name=jd["title"])  # fmt: skip
        label = {"syntheticKey": r["syntheticKey"], "requirementKey": req_key, "scenario": scenario,
                 "expected": {"status": status, "flags": flags or []}}  # fmt: skip
        if duplicate_of:
            label["expected"]["duplicateOf"] = duplicate_of
        self.out.audit_labels.append(label)
        return p

    def audit(self) -> None:
        rng = self.rng
        for req in ("REQ-JAVA", "REQ-DATA"):
            for _ in range(10):
                self.audit_submission(req, "clean", status="clean")
        for _ in range(6):
            req = rng.choice(["REQ-JAVA", "REQ-DATA"])
            self.audit_submission(req, "experience_mismatch", cv_years=6 if req == "REQ-JAVA" else 4,
                                  entered_years=12, flags=["experience: mismatch"])  # fmt: skip
        for _ in range(5):
            self.audit_submission(
                "REQ-JAVA", "ctc_mismatch", cv_ctc=18, entered_ctc=26, flags=["current_ctc: mismatch"]
            )
        for _ in range(5):
            self.audit_submission("REQ-DATA", "notice_mismatch", cv_notice=90, entered_notice=30,
                                  flags=["notice: mismatch"])  # fmt: skip
        for _ in range(5):
            self.audit_submission("REQ-JAVA", "location_mismatch", cv_city="Bengaluru", entered_city="Pune",
                                  flags=["location: mismatch"])  # fmt: skip
        for i in range(4):
            req = "REQ-JAVA" if i % 2 else "REQ-DATA"
            r1, r2 = rng.sample(self.recruiters, 2)
            first = self.audit_submission(req, "duplicate:first", recruiter=r1, status="clean")
            first_row = self.out.rows[-1]
            self.audit_submission(req, "duplicate:second", recruiter=r2, person=first,
                                  flags=["duplicate"], duplicate_of=first.key)  # fmt: skip
            # "second" means submitted later: one day after the first (the audit keeps the earliest).
            later = datetime.strptime(first_row["created_at"], "%Y-%m-%d %H:%M:%S") + timedelta(days=1)
            self.out.rows[-1]["created_at"] = later.strftime("%Y-%m-%d %H:%M:%S")
        for scenario, kw in [("incomplete:no_cv", {"no_cv": True, "missing": "CV"}),
                             ("incomplete:no_notice", {"entered_notice": "", "missing": "notice_period"}),
                             ("incomplete:no_experience", {"entered_years": "", "missing": "experience_years"})]:  # fmt: skip
            for _ in range(2):  # BR-13: no CV file is invalid, not just incomplete
                status = "invalid_no_cv" if kw.get("no_cv") else "incomplete"
                self.audit_submission(
                    "REQ-JAVA", scenario, status=status, flags=[f"missing: {kw['missing']}"], **kw
                )

    # --- general pool --------------------------------------------------------------------------
    def general(self, count: int) -> None:
        jds = [j for k, j in sorted(self.golden.items()) if k not in ("JD-1",)]
        for i in range(count):
            jd = jds[i % len(jds)]
            p = self.person(jd["location"])
            years = self.rng.choice(range(1, 20))
            skills = self.rng.sample(jd["must"], self.rng.randint(2, len(jd["must"]))) + self.rng.sample(
                EXTRA_CLOUD, 2
            )
            roles = self.history(years, jd["title"])
            cv = self.cv(p, jd["title"], years, roles, skills, [f"Total experience: {years:g} years"])
            ctc = self.rng.choice(range(6, 40))
            self.row(p, title=jd["title"], company=roles[0][1], years_entered=f"{years:g} years", skills=skills,
                     notice=self.notice_text(self.rng.choice(["short", "long"])), ctc=ctc, expected=ctc + 5,
                     location=jd["location"], cv_text=cv, requirement=f"REQ-{jd['id']}",
                     status=self.rng.choice(STATUSES), role_name=jd["title"])  # fmt: skip

    def run(self) -> Generated:
        self.uc001()
        self.audit()
        self.general(2000 - len(self.out.rows))
        self.out.requirements = self.requirements()
        self.out.uc001 = self.check_uc001()
        return self.out

    def requirements(self) -> dict[str, dict[str, Any]]:
        reqs = {}
        for key, spec in REQUIREMENTS.items():
            jd = self.golden[spec["jd"]]
            reqs[key] = {"title": jd["title"], "client_name": "Fictional client", "description": jd["text"],
                         "constraints": {k: v for k, v in spec.items() if k != "jd"}}  # fmt: skip
        for jd_id, jd in sorted(self.golden.items()):
            if jd_id not in ("JD-1", "JD-2", "JD-3"):
                reqs[f"REQ-{jd_id}"] = {
                    "title": jd["title"],
                    "client_name": "Fictional client",
                    "description": jd["text"],
                }
        reqs["REQ-UC001"]["client_name"] = UC001["client"]
        return reqs

    def check_uc001(self) -> dict[str, Any]:
        """Run the funnel on what the connector would produce and fail loudly if it is not UC-001."""
        rows = [r for r in self.out.rows if "uc001Group" in r]
        docs = []
        for i, r in enumerate(rows, 1):
            d = candidate_doc({**r, "id": i}, "x")
            d["externalRef"] = r["syntheticKey"]
            docs.append(d)
        result = {}
        for name, strategies in [("first_search", set()), ("serving_notice", {"serving_notice"}),
                                 ("alternative_titles", {"alternative_titles"}),
                                 ("both", {"serving_notice", "alternative_titles"})]:  # fmt: skip
            result[name] = funnel(docs, self.as_of, strategies)
        expected = {
            "first_search": [500, 80, 25, 12, 2],
            "serving_notice": 4,
            "alternative_titles": 4,
            "both": 6,
        }
        got_first = list(result["first_search"]["counts"].values())
        if got_first != expected["first_search"] or any(
            len(result[k]["qualifying"]) != expected[k]
            for k in ("serving_notice", "alternative_titles", "both")
        ):
            raise AssertionError(
                f"UC-001 funnel not reproduced: {got_first}, {[len(result[k]['qualifying']) for k in result]}"
            )
        return result


# --- output ------------------------------------------------------------------------------------
def docx_bytes(text: str) -> bytes:
    """A minimal .docx, deterministic (fixed timestamps) so the same seed gives identical bytes."""
    body = "".join(
        f'<w:p><w:r><w:t xml:space="preserve">{escape(line)}</w:t></w:r></w:p>' for line in text.splitlines()
    )
    parts = {
        "[Content_Types].xml": '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>',
        "word/document.xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body}</w:body></w:document>",
    }  # fmt: skip
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, content in parts.items():
            z.writestr(zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0)), content)
    return buf.getvalue()


def write_files(gen: Generated, out: Path) -> dict[str, str]:
    (out / "cvs").mkdir(parents=True, exist_ok=True)
    (out / "labels").mkdir(exist_ok=True)
    with (out / "candidates.jsonl").open("w") as f:
        for r in gen.rows:
            f.write(json.dumps({k: v for k, v in r.items() if k != "cvText"}, sort_keys=True) + "\n")
            if r["cvText"]:
                (out / "cvs" / r["cv_filename"]).write_bytes(docx_bytes(r["cvText"]))
    (out / "requirements.json").write_text(json.dumps(gen.requirements, indent=1, sort_keys=True) + "\n")
    (out / "labels" / "audit.json").write_text(json.dumps(gen.audit_labels, indent=1) + "\n")
    (out / "labels" / "uc001.json").write_text(json.dumps(gen.uc001, indent=1) + "\n")
    digest = hashlib.sha256()
    for path in sorted(out.rglob("*")):
        if path.is_file():
            digest.update(path.relative_to(out).as_posix().encode() + path.read_bytes())
    return {"files": str(sum(1 for _ in out.rglob("*") if _.is_file())), "sha256": digest.hexdigest()[:16]}


ATS_COLUMNS = ["candidate_name", "email_addr", "phone", "current_company", "current_role", "experience_years",
               "key_skills", "notice_period", "current_salary", "expected_salary", "current_location",
               "preferred_location", "education", "role_name", "status", "recruiter_name", "recruiter_email",
               "sourcer_id", "upload_batch", "tags", "missing_info", "remarks", "cv_filename", "created_at"]  # fmt: skip


class RefusedTarget(RuntimeError):
    pass


def write_ats(gen: Generated, dsn: str, cv_dir: Path, uploads: Path | None, reset: bool) -> dict[str, int]:
    """Insert into a development ATS database. Refuses anything that could be the live ATS."""
    import psycopg
    from psycopg import sql

    with psycopg.connect(dsn) as conn:
        db = conn.info.dbname
        if not db.endswith("_dev"):
            raise RefusedTarget(
                f"database {db!r} does not end in _dev: synthetic data never goes to the live ATS"
            )
        other = conn.execute(
            "SELECT count(*) FROM candidates WHERE upload_batch IS NULL OR upload_batch NOT LIKE %s",
            (BATCH_PREFIX + "%",),
        ).fetchone()[0]
        if other:
            raise RefusedTarget(
                f"{db} holds {other} non-synthetic candidates: refusing to mix in synthetic data"
            )
        existing = conn.execute(
            "SELECT count(*) FROM candidates WHERE upload_batch LIKE %s", (BATCH_PREFIX + "%",)
        ).fetchone()[0]
        if existing and not reset:
            raise RefusedTarget(
                f"{db} already has {existing} synthetic candidates; use --reset to replace them"
            )
        if reset:
            conn.execute("DELETE FROM candidates WHERE upload_batch LIKE %s", (BATCH_PREFIX + "%",))
            conn.execute("DELETE FROM requirements WHERE created_by = 'synthetic'")
        req_ids = {}
        for key, r in gen.requirements.items():
            req_ids[key] = conn.execute(
                "INSERT INTO requirements (requisition_id, title, description, client_name, status, created_by)"
                " VALUES (%s, %s, %s, %s, 'Open', 'synthetic') RETURNING id",
                (key, r["title"], r["description"], r["client_name"]),
            ).fetchone()[0]
        cols = sql.SQL(", ").join(sql.Identifier(c) for c in [*ATS_COLUMNS, "requirement_id"])
        marks = sql.SQL(", ").join(sql.Placeholder() for _ in range(len(ATS_COLUMNS) + 1))
        insert = sql.SQL("INSERT INTO candidates ({c}) VALUES ({m})").format(c=cols, m=marks)
        with conn.cursor() as cur:
            cur.executemany(
                insert, [[r[c] for c in ATS_COLUMNS] + [req_ids.get(r["requirementKey"])] for r in gen.rows]
            )
    copied = 0
    if uploads:
        uploads.mkdir(parents=True, exist_ok=True)
        for f in cv_dir.glob("syn_*.docx"):
            shutil.copyfile(f, uploads / f.name)
            copied += 1
    return {"requirements": len(req_ids), "candidates": len(gen.rows), "cvs_copied": copied}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument(
        "--as-of", default="2026-11-30", help="the 'today' used for dates (keeps output stable)"
    )
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--ats-db", help="development ATS PostgreSQL URL (database name must end in _dev)")
    parser.add_argument("--uploads", type=Path, help="the development ATS uploads folder, for the CV files")
    parser.add_argument("--reset", action="store_true", help="replace earlier synthetic data in --ats-db")
    args = parser.parse_args(argv)
    gen = Generator(args.seed, date.fromisoformat(args.as_of)).run()
    summary = write_files(gen, args.out)
    first = gen.uc001["first_search"]["counts"]
    print(f"Generated {len(gen.rows)} candidates, {len(gen.audit_labels)} labelled audit submissions, "
          f"{summary['files']} files (sha256 {summary['sha256']})")  # fmt: skip
    print(f"UC-001 first search: {' -> '.join(str(v) for v in first.values())}; "
          f"replan serving notice {len(gen.uc001['serving_notice']['qualifying'])}, "
          f"alternative titles {len(gen.uc001['alternative_titles']['qualifying'])}, "
          f"both {len(gen.uc001['both']['qualifying'])}")  # fmt: skip
    if args.ats_db:
        try:
            done = write_ats(gen, args.ats_db, args.out / "cvs", args.uploads, args.reset)
        except RefusedTarget as exc:
            print(f"REFUSED: {exc}", file=sys.stderr)
            return 2
        print(f"Wrote to the development ATS: {done}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
