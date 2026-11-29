"""Write side of the ATS connector: TalentScout's MongoDB (ADR-0003, ADR-0007).

`MemoryStore` has the same interface and is used by the tests.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Protocol

COLLECTION = {"candidates": "candidates", "requirements": "requirements"}
# Derived data keyed by the candidate; removed with it (FR-ATS-3). Filled from Sprint 3 (TS-E2-02).
CANDIDATE_DERIVED = ("resume_chunks",)


class Store(Protocol):
    def hashes(self, table: str) -> dict[int, str]: ...
    def upsert(self, table: str, doc: dict[str, Any]) -> None: ...
    def delete(self, table: str, ats_ids: list[int]) -> int: ...
    def save_run(self, stats: dict[str, Any]) -> None: ...
    def candidates_with_cv(self) -> list[dict[str, Any]]: ...
    def save_cv_parse(self, ats_id: int, result: dict[str, Any]) -> None: ...


def _now() -> datetime:
    return datetime.now(UTC)


class MongoStore:
    def __init__(self, uri: str, db: str = "talentscout") -> None:
        from pymongo import ASCENDING, MongoClient

        self._client = MongoClient(uri, serverSelectionTimeoutMS=10000, tz_aware=True)
        self.db = self._client[db]
        for table in COLLECTION.values():
            self.db[table].create_index([("externalRef", ASCENDING)], unique=True)
            self.db[table].create_index([("atsId", ASCENDING)])
        self.db["candidates"].create_index([("requirementRef", ASCENDING), ("status", ASCENDING)])
        self.db["resume_chunks"].create_index([("candidateRef", ASCENDING)])

    def close(self) -> None:
        self._client.close()

    def hashes(self, table: str) -> dict[int, str]:
        cursor = self.db[COLLECTION[table]].find({"source": "ats"}, {"atsId": 1, "sourceHash": 1, "_id": 0})
        return {d["atsId"]: d.get("sourceHash", "") for d in cursor}

    def upsert(self, table: str, doc: dict[str, Any]) -> None:
        now = _now()
        self.db[COLLECTION[table]].update_one(
            {"externalRef": doc["externalRef"]},
            # $set only touches synced fields: TalentScout-owned fields (constraints, analysis,
            # audit results) on the same document survive every sync.
            {"$set": {**doc, "syncedAt": now}, "$setOnInsert": {"createdAt": now}},
            upsert=True,
        )

    def delete(self, table: str, ats_ids: list[int]) -> int:
        if not ats_ids:
            return 0
        refs = [f"ats:{i}" for i in ats_ids]
        if table == "candidates":
            for derived in CANDIDATE_DERIVED:
                self.db[derived].delete_many({"candidateRef": {"$in": refs}})
        return self.db[COLLECTION[table]].delete_many({"externalRef": {"$in": refs}}).deleted_count

    def candidates_with_cv(self) -> list[dict[str, Any]]:
        """Candidates that have a CV reference, with the fields CV parsing needs (TS-E2-07)."""
        fields = ["atsId", "cv", "cvParse.ingestVersion", "cvParse.filename", "cvParse.status",
                  "cvParse.cvAvailable", "pii.name", "currentTitle", "currentCompany", "totalExperienceYears",
                  "skills", "location"]  # fmt: skip
        projection = {f: 1 for f in fields} | {"_id": 0}
        return list(self.db["candidates"].find({"source": "ats", "cv": {"$ne": None}}, projection))

    def save_cv_parse(self, ats_id: int, result: dict[str, Any]) -> None:
        # cvParse is TalentScout-owned: the connector's $set of synced fields never overwrites it.
        self.db["candidates"].update_one({"atsId": {"$eq": ats_id}}, {"$set": {"cvParse": result}})

    def save_run(self, stats: dict[str, Any]) -> None:
        self.db["connector_runs"].insert_one({**stats, "at": _now()})
        self.db["connector_state"].update_one(
            {"_id": "ats"}, {"$set": {"lastRun": stats, "at": _now()}}, upsert=True
        )


class MemoryStore:
    def __init__(self) -> None:
        self.docs: dict[str, dict[int, dict[str, Any]]] = {t: {} for t in COLLECTION}
        self.chunks: dict[str, list[str]] = {}
        self.runs: list[dict[str, Any]] = []

    def hashes(self, table: str) -> dict[int, str]:
        return {i: d["sourceHash"] for i, d in self.docs[table].items()}

    def upsert(self, table: str, doc: dict[str, Any]) -> None:
        self.docs[table].setdefault(doc["atsId"], {}).update(doc)

    def delete(self, table: str, ats_ids: list[int]) -> int:
        removed = 0
        for i in ats_ids:
            removed += self.docs[table].pop(i, None) is not None
            if table == "candidates":
                self.chunks.pop(f"ats:{i}", None)
        return removed

    def save_run(self, stats: dict[str, Any]) -> None:
        self.runs.append(stats)

    def candidates_with_cv(self) -> list[dict[str, Any]]:
        return [dict(d) for d in self.docs["candidates"].values() if d.get("cv")]

    def save_cv_parse(self, ats_id: int, result: dict[str, Any]) -> None:
        self.docs["candidates"][ats_id]["cvParse"] = result
