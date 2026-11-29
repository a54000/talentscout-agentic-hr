"""TS-E1-08: measure the ATS JD and CV parsers on 10 labelled synthetic documents.

  python apps/ats/scripts/parser_eval.py            # prints a markdown table
  python apps/ats/scripts/parser_eval.py --json     # machine-readable
  python apps/ats/scripts/parser_eval.py --check    # CI: fail if a score drops below the ADR-0009 floor

5 JDs come from scripts/model_spike/jds.json (same labels as the model spike); 5 CVs are below.
All names, companies, emails and phones are fictional (example.com, 9000000xxx). Experience
labels count "Present" as November 2026. Runs the deterministic parser only (PARSE_LLM_PROVIDER=deterministic), which is what the live ATS uses.
"""
import argparse
import json
import os
import re
import sys

ATS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(os.path.dirname(ATS))
sys.path.insert(0, ATS)
os.environ["PARSE_LLM_PROVIDER"] = "deterministic"
os.environ.setdefault("MATCH_DEBUG", "0")

import ats_pipeline  # noqa: E402

ats_pipeline.debug_match = lambda *_a, **_k: None  # keep the output to the table

CVS = [
    {"id": "CV-1", "name": "Aarav Testwala", "email": "aarav.testwala@example.com", "phone": "9000000101",
     "years": 14, "role": "Cloud Architect", "company": "Example Tech", "location": "Gurgaon",
     "skills": ["AWS", "Terraform", "Kubernetes", "Python", "Disaster Recovery"],
     "text": """Aarav Testwala
Cloud Architect | Gurgaon | aarav.testwala@example.com | +91 9000000101
Summary: 14 years of experience in infrastructure and cloud, the last 7 on AWS.
Experience
Cloud Architect, Example Tech, Jan 2019 - Present
- Designed AWS landing zones with Terraform; ran EKS (Kubernetes) for 40 services.
- Led disaster recovery drills and cloud migration of 120 VMs.
Senior Systems Engineer, Sample Cloud Ltd, Jun 2012 - Dec 2018
- VMware, Linux, networking, Python automation.
Skills: AWS, Terraform, Kubernetes, Python, Networking, Security, Disaster Recovery
Education: B.Tech, Computer Science"""},
    {"id": "CV-2", "name": "Ananya Sampleton", "email": "ananya.s@example.com", "phone": "9000000102",
     "years": 7, "role": "Senior Software Engineer", "company": "Demo Systems", "location": "Pune",
     "skills": ["Java", "Spring Boot", "Microservices", "Kafka", "PostgreSQL"],
     "text": """ANANYA SAMPLETON
Email: ananya.s@example.com  Phone: 9000000102  Location: Pune
Total experience: 7 years
Senior Software Engineer - Demo Systems (Apr 2022 - Present)
Built payment microservices in Java 17 and Spring Boot; Kafka consumers; PostgreSQL tuning.
Software Engineer - Mock Analytics (Jul 2019 - Mar 2022)
REST APIs, Docker, Redis.
Key skills: Java, Spring Boot, Microservices, Kafka, PostgreSQL, REST, Docker"""},
    {"id": "CV-3", "name": "Kabir Fakeman", "email": "kabir.fakeman@example.com", "phone": "9000000103",
     "years": 5, "role": "Data Engineer", "company": "Mock Analytics", "location": "Bengaluru",
     "skills": ["Python", "SQL", "Apache Spark", "Airflow", "Snowflake"],
     "text": """Kabir Fakeman
Data Engineer
Bengaluru, India
kabir.fakeman@example.com | 9000000103
PROFESSIONAL SUMMARY
Data engineer with 5 years of experience building batch and streaming pipelines.
WORK EXPERIENCE
Data Engineer | Mock Analytics | 2021 - Present
Spark jobs in Python, Airflow DAGs, Snowflake modelling with dbt.
Associate Engineer | Placeholder Infra | 2019 - 2021
SQL reporting, ETL.
TECHNICAL SKILLS
Python, SQL, Apache Spark, Airflow, Snowflake, dbt, Kafka"""},
    {"id": "CV-4", "name": "Meera Demosingh", "email": "meera.d@example.com", "phone": "9000000104",
     "years": 5, "role": "Salesforce Developer", "company": "Sample Cloud Ltd", "location": "Hyderabad",
     "skills": ["Apex", "LWC", "SOQL", "Sales Cloud"],
     "text": """Meera Demosingh - Salesforce Developer
Hyderabad | meera.d@example.com | 9000000104
5 years of Salesforce development experience.
Salesforce Developer, Sample Cloud Ltd, Mar 2022 - Present
Apex triggers and classes, Lightning Web Components (LWC), SOQL, Sales Cloud and Service Cloud.
Junior Developer, Demo Systems, Feb 2021 - Feb 2022
REST integrations, Salesforce admin.
Certifications: Salesforce Platform Developer I
Skills: Apex, LWC, SOQL, Sales Cloud, Service Cloud, Integration"""},
    {"id": "CV-5", "name": "Rohan Mockkar", "email": "rohan.mockkar@example.com", "phone": "9000000105",
     "years": 11, "role": "SAP FICO Consultant", "company": "Placeholder Infra", "location": "Noida",
     "skills": ["SAP FI", "SAP CO", "S/4HANA", "General Ledger"],
     "text": """Rohan Mockkar
SAP FICO Consultant
Noida | rohan.mockkar@example.com | 9000000105
Overall 11 years of experience in SAP FI/CO including two S/4HANA implementations.
SAP FICO Consultant, Placeholder Infra, Aug 2018 - Present
SAP FI, SAP CO, S/4HANA, General Ledger, Asset Accounting, integration with SD/MM.
SAP Consultant, Example Tech, Sep 2015 - Jul 2018
Support and month-end close.
Skills: SAP FI, SAP CO, S/4HANA, General Ledger, Asset Accounting"""},
]


def norm(value):
    return re.sub(r"[^a-z0-9/+#]", "", str(value).lower())


def hit(label, values):
    a = norm(label)
    return any(a and norm(v) and (a in norm(v) or norm(v) in a) for v in values)


def eval_jds():
    rows = []
    for jd in json.load(open(os.path.join(ROOT, "scripts", "model_spike", "jds.json"))):
        p = ats_pipeline.parse_jd(jd["text"])
        must = p.get("must_have_skills") or []
        exp = p.get("experience_required") or {}
        rows.append({
            "id": jd["id"],
            "recall": sum(hit(m, must) for m in jd["must"]) / len(jd["must"]),
            "precision": (sum(any(hit(m, [f]) for m in jd["must"]) for f in must) / len(must)) if must else 0.0,
            "experience_ok": (exp.get("min_years"), exp.get("max_years")) == tuple(float(x) for x in jd["experience"]),
            "location_ok": jd["location"].lower() in str(p.get("location", "")).lower(),
            "title_ok": bool(p.get("role_title")) and hit(jd["title"], [p.get("role_title")]),
            "missed": [m for m in jd["must"] if not hit(m, must)],
        })
    return rows


def eval_cvs():
    rows = []
    for cv in CVS:
        p = ats_pipeline.parse_resume(cv["text"])
        contact = p.get("contact") or {}
        skills = p.get("normalized_skills") or []
        rows.append({
            "id": cv["id"],
            "name_ok": norm(p.get("candidate_name")) == norm(cv["name"]),
            "email_ok": str(contact.get("email", "")).lower() == cv["email"],
            "phone_ok": cv["phone"] in re.sub(r"\D", "", str(contact.get("phone", ""))),
            "experience_ok": abs(float(p.get("total_experience_years") or 0) - cv["years"]) <= 1,
            "role_ok": norm(p.get("current_role")) == norm(cv["role"]),
            "company_ok": hit(cv["company"], [p.get("current_company") or ""]),
            "location_ok": cv["location"].lower() in str(p.get("location", "")).lower(),
            "skill_recall": sum(hit(s, skills) for s in cv["skills"]) / len(cv["skills"]),
            "got": {"name": p.get("candidate_name"), "years": p.get("total_experience_years"),
                    "role": p.get("current_role"), "company": p.get("current_company")},
        })
    return rows


# ADR-0009 baseline (2026-11-28). Raise these when the parser improves; never lower them silently.
FLOORS = {
    "jd": {"recall": 0.74, "precision": 0.93, "experience_ok": 0.8, "location_ok": 1.0},
    "cv": {"name_ok": 0.8, "email_ok": 1.0, "phone_ok": 1.0, "experience_ok": 1.0, "location_ok": 1.0,
           "skill_recall": 1.0},
}


def mean(rows, key):
    return sum(float(r[key]) for r in rows) / len(rows)


def below_floor(jds, cvs):
    fails = []
    for kind, rows in (("jd", jds), ("cv", cvs)):
        for key, floor in FLOORS[kind].items():
            if mean(rows, key) + 1e-9 < floor:
                fails.append(f"{kind} {key}: {mean(rows, key):.0%} < floor {floor:.0%}")
    return fails


def pct(rows, key):
    vals = [float(r[key]) for r in rows]
    return f"{100 * sum(vals) / len(vals):.0f}%"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    jds, cvs = eval_jds(), eval_cvs()
    if args.check:
        fails = below_floor(jds, cvs)
        print("\n".join(fails) if fails else "parser scores at or above the ADR-0009 floor")
        return 1 if fails else 0
    if args.json:
        print(json.dumps({"jds": jds, "cvs": cvs}, indent=1))
        return
    print("JD parser (5 JDs)\n\n| Must-have recall | Precision | Experience | Location | Role title |\n|---|---|---|---|---|")
    print(f"| {pct(jds, 'recall')} | {pct(jds, 'precision')} | {pct(jds, 'experience_ok')} | "
          f"{pct(jds, 'location_ok')} | {pct(jds, 'title_ok')} |")
    for r in jds:
        if r["missed"]:
            print(f"- {r['id']} missed: {', '.join(r['missed'])}")
    print("\nCV parser (5 CVs)\n\n| Name | Email | Phone | Experience ±1y | Current role | Company | Location | Skill recall |"
          "\n|---|---|---|---|---|---|---|---|")
    print(f"| {pct(cvs, 'name_ok')} | {pct(cvs, 'email_ok')} | {pct(cvs, 'phone_ok')} | {pct(cvs, 'experience_ok')} | "
          f"{pct(cvs, 'role_ok')} | {pct(cvs, 'company_ok')} | {pct(cvs, 'location_ok')} | {pct(cvs, 'skill_recall')} |")
    for r in cvs:
        print(f"- {r['id']}: {r['got']}")


if __name__ == "__main__":
    sys.exit(main())
