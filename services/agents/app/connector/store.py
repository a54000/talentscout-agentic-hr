"""Write side of the ATS connector: TalentScout's MongoDB (ADR-0003, ADR-0007).

`MemoryStore` has the same interface and is used by the tests.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Protocol

COLLECTION = {"candidates": "candidates", "requirements": "requirements"}
# Derived data keyed by the candidate; removed with it (FR-ATS-3). resume_chunks: TS-E2-02.
CANDIDATE_DERIVED = ("resume_chunks",)


class Store(Protocol):
    def hashes(self, table: str) -> dict[int, str]: ...
    def upsert(self, table: str, doc: dict[str, Any]) -> None: ...
    def delete(self, table: str, ats_ids: list[int]) -> int: ...
    def save_run(self, stats: dict[str, Any]) -> None: ...
    def candidates_with_cv(self) -> list[dict[str, Any]]: ...
    def save_cv_parse(self, ats_id: int, result: dict[str, Any]) -> None: ...
    def candidates_for_embedding(self) -> list[dict[str, Any]]: ...
    def candidate_for_embedding(self, ats_id: int) -> dict[str, Any] | None: ...
    def chunk_hashes(self, ref: str) -> dict[str, tuple[str, str]]: ...
    def replace_chunks(
        self, ref: str, upserts: list[dict[str, Any]], keep: set[str] | None = None
    ) -> int: ...
    def save_chunk_state(self, ats_id: int, state: dict[str, Any] | None) -> None: ...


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
        self.db["resume_chunks"].create_index([("chunkKey", ASCENDING)], unique=True)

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
        fields = ["atsId", "cv", "cvParse.ingestVersion", "cvParse.filename", "cvParse.url", "cvParse.status",
                  "cvParse.cvAvailable", "pii.name", "currentTitle", "currentCompany", "totalExperienceYears",
                  "skills", "location"]  # fmt: skip
        projection = {f: 1 for f in fields} | {"_id": 0}
        return list(self.db["candidates"].find({"source": "ats", "cv": {"$ne": None}}, projection))

    def save_cv_parse(self, ats_id: int, result: dict[str, Any]) -> None:
        # cvParse is TalentScout-owned: the connector's $set of synced fields never overwrites it.
        self.db["candidates"].update_one({"atsId": {"$eq": ats_id}}, {"$set": {"cvParse": result}})

    # --- resume chunks (TS-E2-02) ---
    _EMBED_LIGHT = {"_id": 0, "atsId": 1, "externalRef": 1, "cvParse.status": 1, "cvParse.fileSha256": 1,
                    "cvParse.ingestVersion": 1, "chunkState": 1}  # fmt: skip

    def candidates_for_embedding(self) -> list[dict[str, Any]]:
        """Parsed candidates, and any that still have chunks; without section text (cheap)."""
        query = {"source": "ats", "$or": [{"cvParse.status": "parsed"}, {"chunkState": {"$type": "object"}}]}
        return list(self.db["candidates"].find(query, self._EMBED_LIGHT))

    def candidate_for_embedding(self, ats_id: int) -> dict[str, Any] | None:
        projection = {**self._EMBED_LIGHT, "cvParse.sections": 1, "pii.name": 1}
        return self.db["candidates"].find_one({"atsId": {"$eq": ats_id}}, projection)

    def chunk_hashes(self, ref: str) -> dict[str, tuple[str, str]]:
        cursor = self.db["resume_chunks"].find(
            {"candidateRef": {"$eq": ref}}, {"_id": 0, "chunkKey": 1, "textSha256": 1, "embeddingModel": 1}
        )
        return {d["chunkKey"]: (d.get("textSha256", ""), d.get("embeddingModel", "")) for d in cursor}

    def replace_chunks(self, ref: str, upserts: list[dict[str, Any]], keep: set[str] | None = None) -> int:
        from pymongo import ReplaceOne

        coll = self.db["resume_chunks"]
        if upserts:
            coll.bulk_write([ReplaceOne({"chunkKey": c["chunkKey"]}, c, upsert=True) for c in upserts])
        stale: dict[str, Any] = {"candidateRef": {"$eq": ref}}
        if keep:
            stale["chunkKey"] = {"$nin": sorted(keep)}
        return coll.delete_many(stale).deleted_count

    def save_chunk_state(self, ats_id: int, state: dict[str, Any] | None) -> None:
        update = {"$set": {"chunkState": state}} if state else {"$unset": {"chunkState": ""}}
        self.db["candidates"].update_one({"atsId": {"$eq": ats_id}}, update)

    def save_run(self, stats: dict[str, Any]) -> None:
        self.db["connector_runs"].insert_one({**stats, "at": _now()})
        self.db["connector_state"].update_one(
            {"_id": "ats"}, {"$set": {"lastRun": stats, "at": _now()}}, upsert=True
        )


class MemoryStore:
    def __init__(self) -> None:
        self.docs: dict[str, dict[int, dict[str, Any]]] = {t: {} for t in COLLECTION}
        self.chunks: dict[str, dict[str, dict[str, Any]]] = {}  # candidateRef -> chunkKey -> chunk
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

    def candidates_for_embedding(self) -> list[dict[str, Any]]:
        return [dict(d) for d in self.docs["candidates"].values()
                if (d.get("cvParse") or {}).get("status") == "parsed" or d.get("chunkState")]  # fmt: skip

    def candidate_for_embedding(self, ats_id: int) -> dict[str, Any] | None:
        doc = self.docs["candidates"].get(ats_id)
        return dict(doc) if doc else None

    def chunk_hashes(self, ref: str) -> dict[str, tuple[str, str]]:
        return {k: (c["textSha256"], c["embeddingModel"]) for k, c in self.chunks.get(ref, {}).items()}

    def replace_chunks(self, ref: str, upserts: list[dict[str, Any]], keep: set[str] | None = None) -> int:
        mine = self.chunks.setdefault(ref, {})
        for c in upserts:
            mine[c["chunkKey"]] = dict(c)
        stale = [k for k in mine if not keep or k not in keep]
        for k in stale:
            del mine[k]
        return len(stale)

    def save_chunk_state(self, ats_id: int, state: dict[str, Any] | None) -> None:
        doc = self.docs["candidates"][ats_id]
        if state:
            doc["chunkState"] = state
        else:
            doc.pop("chunkState", None)
