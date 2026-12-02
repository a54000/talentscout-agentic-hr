"""Must-have golden cases (TS-E7-07, FR-AUD-10, BR-7): the model's part of the must-have check.

The audit evaluation (TS-E7-06) only has CVs that name every skill, which the check now settles from
the CV text alone. Here each synthetic CV has, per mandatory skill, one of three cases:

  named   the skill (or a known alias) is written out            correct: met
  other   described in other words, e.g. "container orchestration" for Kubernetes
                                                                 acceptable: met with a quote, or unknown
          (a met here is shown as "met (inferred)", TS-E7-08)
  absent  not in the CV at all                                   acceptable: not_met or unknown
                                                                 (met is a FALSE claim)

Every case is checked when it is built: named skills must be found in the CV by `find_in_cv`, the
others must not (so they really go to the model). Synthetic text only; replies hold no personal data.
"""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any

from app.audit.musthave import find_in_cv, must_have
from app.ingest.cv import sections

DATA = Path(__file__).resolve().parents[2] / "tests" / "data"
BASELINE_PATH = DATA / "musthave_eval_baseline.json"
RECORDING_PATH = DATA / "musthave_eval_replies.json"
SEED = 7
CVS_PER_REQUIREMENT = 8
MAX_DROP = 0.10

REQUIREMENTS = {
    "JD-1": (
        "Cloud Engineer",
        ["AWS", "Terraform", "Kubernetes", "Networking", "Security", "Cloud Migration", "Disaster Recovery"],
    ),
    "JD-2": ("Backend Developer", ["Java", "Spring Boot", "Microservices", "REST", "PostgreSQL", "Kafka"]),
    "JD-3": ("Data Engineer", ["Python", "SQL", "Spark", "Airflow", "Snowflake"]),
}

# Checked in tests: none of these names its skill, or any other skill, by name or known alias.
OTHER_WORDS = {
    "AWS": "Ran production workloads on Amazon's public cloud: EC2, S3 buckets and Lambda",
    "Terraform": "Wrote infrastructure as code in HCL modules with remote state and plan/apply pipelines",
    "Kubernetes": "Operated container orchestration clusters: pods, deployments and Helm charts",
    "Networking": "Designed IP addressing, firewall rules and site-to-site VPN links between data centres",
    "Security": "Hardened access with least-privilege policies, key rotation and audit logging",
    "Cloud Migration": "Moved 120 on-premise applications to the cloud in three waves with no data loss",
    "Disaster Recovery": "Ran business continuity drills with cross-region replicas and recovery runbooks",
    "Java": "Built backend services on the JVM with Hibernate, JUnit and Maven",
    "Spring Boot": "Created auto-configured web services with starters, actuators and embedded Tomcat",
    "Microservices": "Split a monolith into small independently deployable services with their own databases",
    "REST": "Designed resource-oriented HTTP APIs with JSON payloads, status codes and versioned endpoints",
    "PostgreSQL": "Tuned a relational open-source database: query plans, indexes and replication",
    "Kafka": "Built event streaming with topics, partitions, consumer groups and exactly-once producers",
    "Python": "Wrote data pipelines in pandas and pytest-tested scripts",
    "SQL": "Wrote complex queries with joins, window functions and CTEs for reporting",
    "Spark": "Processed terabytes with distributed dataframes on Databricks clusters",
    "Airflow": "Scheduled pipelines as DAGs with operators, sensors and retries",
    "Snowflake": "Loaded a cloud data warehouse with virtual warehouses, time travel and zero-copy cloning",
}
FILLER = [
    "Mentored two junior engineers and ran weekly design reviews.",
    "Wrote runbooks and on-call handover notes for the team.",
]
ACCEPT = {"named": {"met"}, "other": {"met", "unknown"}, "absent": {"not_met", "unknown"}}


def cases() -> list[dict[str, Any]]:
    """Deterministic CVs with a label per mandatory skill; each case verified on the way."""
    rng = random.Random(SEED)  # noqa: S311 - deterministic synthetic test data, not security
    out = []
    for jd, (title, skills) in REQUIREMENTS.items():
        for n in range(CVS_PER_REQUIREMENT):
            kinds = {s: ("named", "other", "absent")[(i + n) % 3] for i, s in enumerate(skills)}
            named = [s for s in skills if kinds[s] == "named"]
            other = [s for s in skills if kinds[s] == "other"]
            years = rng.randint(4, 15)
            bullets = [f"- {OTHER_WORDS[s]}." for s in other] + [
                f"- Delivered features using {s}." for s in named
            ]
            rng.shuffle(bullets)
            lines = [
                "[name]",
                f"{title} | [email] | [phone]",
                f"Summary: {title} with {years} years of experience in product teams.",
                "Experience",
                f"{title}, Example Systems, Jan 2020 - Present",
                *bullets,
                f"- {FILLER[n % 2]}",
                f"Skills: {', '.join(named)}" if named else "Skills: Communication, Agile delivery",
                "Education: B.Tech, Computer Science",
            ]
            secs = sections("\n".join(lines))
            for s, kind in kinds.items():  # the case must test what its label says
                found = find_in_cv(secs, s) is not None
                if found != (kind == "named"):
                    raise ValueError(f"{jd}-{n}: {s} labelled {kind} but find_in_cv says {found}")
            out.append(
                {"id": f"{jd}-cv{n + 1}", "jd": jd, "skills": skills, "kinds": kinds, "sections": secs}
            )
    return out


def run(router: Any, only: list[str] | None = None) -> list[dict[str, Any]]:
    results = []
    for case in cases():
        if only and case["id"] not in only and case["jd"] not in only:
            continue
        router.current = case["id"]
        req = {"constraints": {"mandatorySkills": case["skills"]}}
        verdicts = {v["skill"]: v for v in must_have(req, case["sections"], router)["skills"]}
        for skill, kind in case["kinds"].items():
            v = verdicts[skill]
            results.append(
                {
                    "case": case["id"],
                    "skill": skill,
                    "kind": kind,
                    "verdict": v["verdict"],
                    "notFound": bool(v.get("notFound")),
                    "source": v.get("source"),
                    "ok": v["verdict"] in ACCEPT[kind],
                }
            )
    return results


def summary(results: list[dict[str, Any]]) -> dict[str, Any]:
    by: dict[str, dict[str, int]] = {}
    for r in results:
        k = by.setdefault(
            r["kind"], {"met": 0, "unknown": 0, "not_met": 0, "notFound": 0, "ok": 0, "total": 0}
        )
        k[r["verdict"]] += 1
        k["notFound"] += r.get("notFound", False)
        k["ok"] += r["ok"]
        k["total"] += 1
    rate = lambda n, d: round(n / d, 4) if d else 0.0  # noqa: E731
    absent, other = by.get("absent", {}), by.get("other", {})
    return {
        "pairs": len(results),
        "accuracy": rate(sum(r["ok"] for r in results), len(results)),
        "perKind": {k: {**v, "accuracy": rate(v["ok"], v["total"])} for k, v in sorted(by.items())},
        "falseMetRate": rate(absent.get("met", 0), absent.get("total", 0)),  # BR-7: the worst error
        "otherMetRate": rate(other.get("met", 0), other.get("total", 0)),
        "otherUnknownRate": rate(other.get("unknown", 0), other.get("total", 0)),
        # "Not found, please check" flags sent to the lead: right on absent skills, wrong on other words.
        "notFoundPrecision": rate(
            absent.get("notFound", 0), absent.get("notFound", 0) + other.get("notFound", 0)
        ),
    }


def compare(results: list[dict[str, Any]], baseline: dict[str, Any]) -> list[str]:
    now, fails = summary(results), []
    if now["falseMetRate"] > baseline["falseMetRate"] + 1e-9:
        fails.append(
            f"false 'met' on absent skills {now['falseMetRate']:.0%}, baseline {baseline['falseMetRate']:.0%}"
        )
    if now["accuracy"] < baseline["accuracy"] - MAX_DROP - 1e-9:
        fails.append(f"accuracy {now['accuracy']:.0%}, baseline {baseline['accuracy']:.0%}")
    # TS-E7-08: skills in other words recognised as "met (inferred)" must not quietly fall away.
    if now["otherMetRate"] < baseline.get("otherMetRate", 0) - MAX_DROP - 1e-9:
        fails.append(f"other-words met {now['otherMetRate']:.0%}, baseline {baseline['otherMetRate']:.0%}")
    for kind, base in baseline["perKind"].items():
        cur = now["perKind"].get(kind, {"accuracy": 0.0})["accuracy"]
        if cur < base["accuracy"] - MAX_DROP - 1e-9:
            fails.append(f"{kind} accuracy {cur:.0%}, baseline {base['accuracy']:.0%}")
    return fails


def load_recording() -> dict[str, Any]:
    return json.loads(RECORDING_PATH.read_text())
