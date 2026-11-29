"""Create the TalentScout MongoDB role and user (TS-E1-06). Idempotent; run as the root user.

  python -m app.db.setup        # compose runs it as the one-shot `mongo-setup` service

Environment:
  AGENTS_MONGO_ROOT_URI   root connection string (from MONGO_ROOT_PASSWORD in .env)
  MONGO_APP_PASSWORD      password for the `talentscout_app` user the services connect with

The app role can read and write the `talentscout` database, but on `talentscout_audit.audit_events`
it may only insert and read: updates, deletes and drops are refused by MongoDB itself, so the audit
trail is append-only whatever the application code does.

It also creates the Atlas Search indexes on `resume_chunks` (TS-E2-03, app/search/indexes.py).
"""

from __future__ import annotations

import os
import sys

from pymongo import ASCENDING, MongoClient
from pymongo.errors import OperationFailure

APP_DB = "talentscout"
AUDIT_DB = "talentscout_audit"
AUDIT_COLLECTION = "audit_events"
ROLE = USER = "talentscout_app"


def app_privileges() -> list[dict]:
    audit = {"db": AUDIT_DB, "collection": AUDIT_COLLECTION}
    return [
        {"resource": audit, "actions": ["find", "insert", "createIndex", "listIndexes", "createCollection"]},
        {"resource": {"db": AUDIT_DB, "collection": ""}, "actions": ["listCollections"]},
    ]


def ensure(client: MongoClient, app_password: str) -> list[str]:
    admin, done = client.admin, []
    roles = [{"role": "readWrite", "db": APP_DB}]
    try:
        admin.command("createRole", ROLE, privileges=app_privileges(), roles=roles)
        done.append("role created")
    except OperationFailure as exc:
        if exc.code != 51002:  # RoleAlreadyExists
            raise
        admin.command("updateRole", ROLE, privileges=app_privileges(), roles=roles)
        done.append("role updated")
    try:
        admin.command("createUser", USER, pwd=app_password, roles=[{"role": ROLE, "db": "admin"}])
        done.append("user created")
    except OperationFailure as exc:
        if exc.code != 51003:  # UserAlreadyExists
            raise
        admin.command("updateUser", USER, pwd=app_password, roles=[{"role": ROLE, "db": "admin"}])
        done.append("user updated")
    events = client[AUDIT_DB][AUDIT_COLLECTION]
    events.create_index([("runId", ASCENDING), ("ts", ASCENDING)])
    events.create_index([("ts", ASCENDING)])
    return done


def main() -> int:
    uri, password = os.getenv("AGENTS_MONGO_ROOT_URI", ""), os.getenv("MONGO_APP_PASSWORD", "")
    if not uri or len(password) < 16:
        print("Set MONGO_ROOT_PASSWORD and MONGO_APP_PASSWORD (16+ characters) in .env", file=sys.stderr)
        return 2
    client = MongoClient(uri, serverSelectionTimeoutMS=30000)
    print("mongo-setup:", ", ".join(ensure(client, password)))
    # TS-E2-03: the search indexes on resume_chunks, so every environment has the same ones.
    from app.search.indexes import ensure as ensure_indexes

    done = ensure_indexes(client[APP_DB])
    print("search indexes:", ", ".join(f"{n} {a}" for n, a in done.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
