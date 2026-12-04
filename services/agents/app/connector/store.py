"""Write side of the ATS connector: TalentScout's MongoDB (ADR-0003, ADR-0007).

`MemoryStore` has the same interface and is used by the tests.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Protocol

COLLECTION = {"candidates": "candidates", "requirements": "requirements", "team_members": "team_members"}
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
    def submissions_for_audit(self) -> list[dict[str, Any]]: ...
    def requirement(self, ref: str) -> dict[str, Any] | None: ...
    def save_audit(self, ats_id: int, record: dict[str, Any], state: dict[str, Any]) -> None: ...
    def team_names(self) -> dict[int, str]: ...
    # TS-E5-10 (DPDP): erasure and retention
    def erase_candidate(self, ref: str) -> dict[str, int]: ...
    def save_erasure(self, record: dict[str, Any]) -> None: ...
    def erasures(self) -> dict[str, dict[str, Any]]: ...
    def expired_candidates(self, now: datetime, limit: int) -> list[dict[str, Any]]: ...

    def set_owner(self, ats_id: int, submission_ref: str, owner: dict[str, Any]) -> None: ...
    def cv_sections(self, ats_id: int) -> list[dict[str, Any]]: ...
    def submission_contacts(self) -> list[dict[str, Any]]: ...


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
        audits = self.db["submission_audits"]  # TS-E7-04: one document per audited submission version
        audits.create_index([("submissionRef", ASCENDING), ("version", ASCENDING)], unique=True)
        audits.create_index([("requirementRef", ASCENDING), ("status", ASCENDING)])
        audits.create_index([("recruiterEmail", ASCENDING), ("auditedAt", ASCENDING)])
        memory = self.db["feedback_memory"]  # TS-E4-05: read by role family; erased by candidate
        memory.create_index([("roleFamily", ASCENDING), ("createdAt", ASCENDING)])
        memory.create_index([("candidateRef", ASCENDING)])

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
            self.db["submission_audits"].delete_many({"submissionRef": {"$in": refs}})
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

    # --- submission audits (TS-E7-04) ---
    _AUDIT_FIELDS = ["atsId", "externalRef", "requirementRef", "sourceHash", "atsCreatedAt", "submittedBy",
                     "currentTitle", "totalExperienceYears", "noticeDays", "servingNotice", "lastWorkingDay",
                     "expectedCtcLpa", "currentCtcLpa", "location", "preferredLocations", "cv",
                     "cvParse.status", "cvParse.reason", "cvParse.fileSha256", "auditState"]  # fmt: skip

    def submissions_for_audit(self) -> list[dict[str, Any]]:
        """Submissions (candidates linked to a requirement), without contact details or CV text."""
        projection = {f: 1 for f in self._AUDIT_FIELDS} | {"_id": 0}
        query = {"source": "ats", "requirementRef": {"$type": "string"}}
        return list(self.db["candidates"].find(query, projection))

    def requirement(self, ref: str) -> dict[str, Any] | None:
        projection = {"_id": 0, "externalRef": 1, "sourceHash": 1, "constraints": 1, "constraintsVersion": 1,
                      "analysis.constraints": 1, "analysis.must_have": 1, "openQuestionList": 1}  # fmt: skip
        return self.db["requirements"].find_one({"externalRef": {"$eq": ref}}, projection)

    def submission_contacts(self) -> list[dict[str, Any]]:
        """For duplicate detection only (TS-E7-03): hashed in memory, never stored or logged."""
        projection = {"_id": 0, "atsId": 1, "externalRef": 1, "requirementRef": 1, "atsCreatedAt": 1,
                      "currentCompany": 1, "pii.email": 1, "pii.phone": 1, "pii.name": 1}  # fmt: skip
        return list(
            self.db["candidates"].find({"source": "ats", "requirementRef": {"$type": "string"}}, projection)
        )

    def cv_sections(self, ats_id: int) -> list[dict[str, Any]]:
        """Masked CV sections (TS-E2-07); the raw CV text is never stored."""
        doc = self.db["candidates"].find_one({"atsId": {"$eq": ats_id}}, {"_id": 0, "cvParse.sections": 1})
        return ((doc or {}).get("cvParse") or {}).get("sections") or []

    def save_audit(self, ats_id: int, record: dict[str, Any], state: dict[str, Any]) -> None:
        audits = self.db["submission_audits"]
        last = audits.find_one({"submissionRef": {"$eq": record["submissionRef"]}}, {"version": 1},
                               sort=[("version", -1)])  # fmt: skip
        audits.insert_one({**record, "version": (last or {}).get("version", 0) + 1})
        # auditState is TalentScout-owned: the connector's $set of synced fields never overwrites it.
        self.db["candidates"].update_one({"atsId": {"$eq": ats_id}}, {"$set": {"auditState": state}})

    def team_names(self) -> dict[int, str]:
        return {
            d["atsId"]: d.get("name", "")
            for d in self.db["team_members"].find({}, {"_id": 0, "atsId": 1, "name": 1})
        }

    # Every collection that holds a copy of, or something derived from, one candidate (TS-E5-10).
    ERASE = (("candidates", "externalRef"), ("resume_chunks", "candidateRef"),
             ("submission_audits", "submissionRef"), ("audit_decisions", "submissionRef"),
             ("feedback_memory", "candidateRef"), ("verification_messages", "submissionRef"),
             ("verification_replies", "submissionRef"),
             ("pitch_packs", "candidateRefs"))  # fmt: skip  # TS-E9-02: a pack naming the candidate

    def erase_candidate(self, ref: str) -> dict[str, int]:
        return {
            coll: self.db[coll].delete_many({field: {"$eq": ref}}).deleted_count for coll, field in self.ERASE
        }

    def save_erasure(self, record: dict[str, Any]) -> None:
        self.db["erasures"].replace_one({"_id": record["_id"]}, record, upsert=True)

    def erasures(self) -> dict[str, dict[str, Any]]:
        return {d["_id"]: d for d in self.db["erasures"].find({}, {"reason": 1, "sourceHash": 1})}

    def expired_candidates(self, now: datetime, limit: int) -> list[dict[str, Any]]:
        query = {"source": "ats", "retentionUntil": {"$lt": now}}
        return list(
            self.db["candidates"].find(query, {"_id": 0, "externalRef": 1, "sourceHash": 1}).limit(limit)
        )

    def set_owner(self, ats_id: int, submission_ref: str, owner: dict[str, Any]) -> None:
        """TS-E7-09: re-attribute every audit version of a submission in place (no new version: the
        audit result is unchanged, only who it counts against)."""
        self.db["submission_audits"].update_many({"submissionRef": {"$eq": submission_ref}}, {"$set": owner})
        state = {"auditState.owner": owner["ownerKey"], "auditState.ownerName": owner["ownerName"]}
        self.db["candidates"].update_one({"atsId": {"$eq": ats_id}}, {"$set": state})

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
        self.audits: list[dict[str, Any]] = []
        self.erased: dict[str, dict[str, Any]] = {}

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
                self.audits = [a for a in self.audits if a["submissionRef"] != f"ats:{i}"]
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

    def submissions_for_audit(self) -> list[dict[str, Any]]:
        return [dict(d) for d in self.docs["candidates"].values() if d.get("requirementRef")]

    def requirement(self, ref: str) -> dict[str, Any] | None:
        return next(
            (dict(d) for d in self.docs["requirements"].values() if d.get("externalRef") == ref), None
        )

    def save_audit(self, ats_id: int, record: dict[str, Any], state: dict[str, Any]) -> None:
        version = 1 + sum(1 for a in self.audits if a["submissionRef"] == record["submissionRef"])
        self.audits.append({**record, "version": version})
        self.docs["candidates"][ats_id]["auditState"] = state

    def team_names(self) -> dict[int, str]:
        return {i: d.get("name", "") for i, d in self.docs["team_members"].items()}

    def erase_candidate(self, ref: str) -> dict[str, int]:
        ats_id = int(ref.split(":")[1])
        counts = {"candidates": int(self.docs["candidates"].pop(ats_id, None) is not None),
                  "resume_chunks": len(self.chunks.pop(ref, {}) or {}),
                  "submission_audits": sum(1 for a in self.audits if a["submissionRef"] == ref)}  # fmt: skip
        self.audits = [a for a in self.audits if a["submissionRef"] != ref]
        return counts

    def save_erasure(self, record: dict[str, Any]) -> None:
        self.erased[record["_id"]] = dict(record)

    def erasures(self) -> dict[str, dict[str, Any]]:
        return dict(self.erased)

    def expired_candidates(self, now: datetime, limit: int) -> list[dict[str, Any]]:
        out = [
            d
            for d in self.docs["candidates"].values()
            if d.get("retentionUntil") and d["retentionUntil"] < now
        ]
        return [{"externalRef": d["externalRef"], "sourceHash": d.get("sourceHash")} for d in out[:limit]]

    def set_owner(self, ats_id: int, submission_ref: str, owner: dict[str, Any]) -> None:
        for a in self.audits:
            if a["submissionRef"] == submission_ref:
                a.update(owner)
        state = self.docs["candidates"][ats_id].setdefault("auditState", {})
        state.update(owner=owner["ownerKey"], ownerName=owner["ownerName"])

    def cv_sections(self, ats_id: int) -> list[dict[str, Any]]:
        return ((self.docs["candidates"].get(ats_id) or {}).get("cvParse") or {}).get("sections") or []

    def submission_contacts(self) -> list[dict[str, Any]]:
        return [dict(d) for d in self.docs["candidates"].values() if d.get("requirementRef")]
