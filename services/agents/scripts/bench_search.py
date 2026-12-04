"""Latency of hybrid search on a synthetic pool (TS-E2-04 acceptance: 50k profiles, p95 < 1 s locally).

  python scripts/bench_search.py --uri "$AGENTS_TEST_ATLAS_URI" [--profiles 50000] [--chunks 2] [--queries 50]

Builds a throw-away database `ts_bench_<random>` on an atlas-local MongoDB with synthetic
candidates and CV chunks (random 768-dim vectors, text from a skill vocabulary), creates the two
search indexes, waits until they are queryable, runs searches through `app.search.hybrid.search`
with the real Mongo store, prints p50/p95/max per mode, and drops the database.

Synthetic data only, in its own database: never point it at the live ATS or at TalentScout's
`talentscout` database. Query embedding (the local model, ~20-60 ms on the Mac) is not included:
it is reported separately by the agents' model-call events.
"""

from __future__ import annotations

import argparse
import random
import statistics
import sys
import time
import uuid
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pymongo import MongoClient  # noqa: E402

from app.search import indexes as ix  # noqa: E402
from app.search.hybrid import MongoSearchStore, search  # noqa: E402

DIMS = 768
SKILLS = (
    "AWS EKS Terraform Kubernetes Python Java Spring React Angular Node SQL Kafka Spark Airflow "
    "Azure GCP Docker Jenkins Ansible Linux Go Rust Scala Hadoop Snowflake dbt Tableau Excel "
    "Payroll Recruitment Sales Selenium Cypress Jira Agile Microservices GraphQL Redis"
).split()
CITIES = ("Gurgaon", "Noida", "Delhi", "Bengaluru", "Pune", "Hyderabad", "Chennai", "Mumbai")
QUERIES = ("EKS Terraform AWS architect", "Java Spring microservices", "Spark Airflow data pipelines",
           "React Node GraphQL", "Selenium Cypress automation", "Kafka Redis Go")  # fmt: skip


def vec(rng: random.Random) -> list[float]:
    return [rng.uniform(-1, 1) for _ in range(DIMS)]


def seed(db, profiles: int, chunks: int, rng: random.Random) -> None:
    batch_c, batch_k = [], []
    for i in range(1, profiles + 1):
        batch_c.append({"externalRef": f"ats:{i}", "expectedCtcLpa": rng.choice([None, *range(5, 80)]),
                        "noticeDays": rng.choice([None, 0, 15, 30, 45, 60, 90]), "servingNotice": False,
                        "location": rng.choice(CITIES), "preferredLocations": [],
                        "totalExperienceYears": rng.choice([None, *range(0, 25)])})  # fmt: skip
        for n in range(chunks):
            text = " ".join(rng.sample(SKILLS, 8))
            batch_k.append({"candidateRef": f"ats:{i}", "section": "experience" if n else "skills",
                            "text": f"Worked with {text}", "embedding": vec(rng),
                            "embeddingModel": "nomic-embed-text"})  # fmt: skip
        if len(batch_k) >= 2000:
            db.candidates.insert_many(batch_c)
            db.resume_chunks.insert_many(batch_k)
            batch_c, batch_k = [], []
    if batch_c:
        db.candidates.insert_many(batch_c)
        db.resume_chunks.insert_many(batch_k)
    db.candidates.create_index("externalRef", unique=True)


def wait_indexed(db, expected: int, timeout_s: int = 1800) -> None:
    """Until both indexes see every chunk (atlas-local indexes asynchronously)."""
    started = time.monotonic()
    while time.monotonic() - started < timeout_s:
        n = next(iter(db.resume_chunks.aggregate([
            {"$searchMeta": {"index": "text_index", "exists": {"path": "text"}, "count": {"type": "total"}}}
        ])), {}).get("count", {}).get("total", 0)  # fmt: skip
        if n >= expected:
            return
        print(f"  indexed {n}/{expected} ...", flush=True)
        time.sleep(10)
    raise SystemExit("indexing did not finish in time")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--uri", required=True)
    ap.add_argument("--profiles", type=int, default=50_000)
    ap.add_argument("--chunks", type=int, default=2)
    ap.add_argument("--queries", type=int, default=50)
    ap.add_argument("--keep", action="store_true", help="do not drop the database (re-run with --db)")
    ap.add_argument("--db", default="")
    a = ap.parse_args()
    name = a.db or f"ts_bench_{uuid.uuid4().hex[:8]}"
    if not name.startswith("ts_bench_"):
        raise SystemExit("refusing: the benchmark only writes to databases named ts_bench_*")
    client = MongoClient(a.uri, serverSelectionTimeoutMS=30000)
    db, rng = client[name], random.Random(7)  # noqa: S311 - synthetic data, not security
    try:
        if not a.db:
            t = time.monotonic()
            print(f"seeding {a.profiles} profiles x {a.chunks} chunks into {name} ...", flush=True)
            seed(db, a.profiles, a.chunks, rng)
            print(f"  seeded in {time.monotonic() - t:.0f} s; creating indexes ...", flush=True)
            ix.ensure(db, wait=True)
            wait_indexed(db, a.profiles * a.chunks)
        store = MongoSearchStore(db, "nomic-embed-text")
        req = {"constraints": {"budgetMaxLpa": 45, "noticeMaxDays": 30, "locations": ["Gurgaon", "Noida"],
                               "minExperienceYears": 8, "maxExperienceYears": 18}}  # fmt: skip
        loose = {"constraints": {"budgetMaxLpa": 70}}  # most of the pool eligible: no pre-filter path
        for label, requirement in (("typical filters", req), ("loose filters", loose)):
            for mode in ("hybrid", "keyword", "vector"):
                times, eligible = [], 0
                for q in range(a.queries):
                    query = QUERIES[q % len(QUERIES)]
                    started = time.monotonic()
                    out = search(store, lambda texts: [vec(rng) for _ in texts], requirement, query, 20, mode,
                                 date(2026, 12, 4))  # fmt: skip
                    times.append(time.monotonic() - started)
                    eligible = out["counts"]["eligible"]
                times.sort()
                p95 = times[max(0, int(len(times) * 0.95) - 1)]
                p50 = statistics.median(times)
                print(
                    f"{label:16} {mode:8} eligible={eligible:6} p50={p50 * 1000:6.0f} ms "
                    f"p95={p95 * 1000:6.0f} ms max={times[-1] * 1000:6.0f} ms",
                    flush=True,
                )
    finally:
        if not a.keep:
            client.drop_database(name)
        client.close()


if __name__ == "__main__":
    main()
