"""Anonymised pitch pack: build, approve, export (TS-E9-02; FR-PIT-3, FR-PIT-4, FR-PIT-6, BR-5).

A business development lead picks candidates (usually from `pitch.search`, TS-E9-01) and gets a
**draft pack**. Each profile holds only:

- `role` (the candidate's current title, or the role they were submitted for);
- `years` (whole years of experience);
- `skills`, each with a short `evidence` quote from the masked CV, or none;
- `noticeBand` and `ctcBand` (bands, never exact values);
- `location` (city).

No name, phone, email, employer, CV file, record reference or photo. Profiles are numbered `P01`,
`P02`, ...; the mapping to candidates stays inside TalentScout and is never returned.

**Clean by construction, checked anyway.** Each profile is scanned with the leak test (TS-E9-04,
`app.pitch.leak`) while it is built: an evidence quote with a hit is dropped (the next one is
tried), and any other field with a hit is emptied. The whole pack is scanned again at export.

**Export needs an approval and is logged.** `approve_pack` records an approval (`kind: pitch_pack`)
of exactly this content (its SHA-256). `export_pack` refuses without it, refuses if the content
changed or a candidate was erased since, and re-runs `check_export`: a hit blocks the export and is
audited (`guardrail_block`). A successful export is written to `pitch_exports` (who, when, which
approval, how many profiles, the content hash) and audited as an `observation`; never the content.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import uuid
from datetime import UTC, datetime
from typing import Any

from app.pitch import leak

MAX_SKILLS = 8
EVIDENCE_CHARS = 160
NOTICE_BANDS = ((0, "immediate"), (15, "up to 15 days"), (30, "up to 30 days"), (60, "up to 60 days"),
                (90, "up to 90 days"))  # fmt: skip


# A job-history line ("Architect, Some Company, Jan 2015 - Oct 2018") names an employer, past or
# present; the leak test knows only the current one, so these lines are never used as evidence.
_JOB_LINE = re.compile(r"\b(?:19|20)\d{2}\b|\bpresent\b", re.I)


class PackError(RuntimeError):
    """code: not_found | not_draft | approval_required | approval_mismatch | changed | source_missing"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def notice_band(c: dict[str, Any]) -> str:
    if c.get("servingNotice"):
        return "serving notice"
    days = c.get("noticeDays")
    if days is None:
        return "not stated"
    for limit, band in NOTICE_BANDS:
        if days <= limit:
            return band
    return "over 90 days"


def ctc_band(c: dict[str, Any]) -> str:
    """Expected CTC (else current) in bands of 5 LPA, 10 LPA from 50 LPA up."""
    lpa = c.get("expectedCtcLpa") or c.get("currentCtcLpa")
    if not lpa:
        return "not stated"
    width = 5 if lpa < 50 else 10
    low = int(lpa // width * width)
    return f"{low}-{low + width} LPA"


def _sentences(chunks: list[dict[str, Any]]) -> list[str]:
    out = []
    for ch in chunks:
        for part in re.split(r"(?<=[.;!?])\s+|\n+", str(ch.get("text") or "")):
            part = " ".join(part.split())
            if len(part) >= 12 and not _JOB_LINE.search(part):
                out.append(part)
    return out


def _evidence(skill: str, sentences: list[str], sources: list[dict[str, Any]]) -> str | None:
    """The first CV sentence naming the skill that passes the leak test; trimmed around the skill."""
    pattern = re.compile(rf"(?<![\w+#]){re.escape(skill)}(?![\w+#])", re.I)
    for s in sentences:
        m = pattern.search(s)
        if not m:
            continue
        if len(s) > EVIDENCE_CHARS:
            start = max(0, min(m.start() - EVIDENCE_CHARS // 3, len(s) - EVIDENCE_CHARS))
            s = ("…" if start else "") + s[start : start + EVIDENCE_CHARS].strip() + "…"
        if not leak.scan(s, sources):
            return s
    return None


def anonymise(candidate: dict[str, Any], chunks: list[dict[str, Any]], focus: list[str],
              sources: list[dict[str, Any]], number: int) -> dict[str, Any]:  # fmt: skip
    """One profile. `sources` are the full records of the whole pack (for the leak test only)."""
    wanted = [s.lower() for s in focus]
    rank = {s: i for i, s in enumerate(wanted)}
    skills = sorted(candidate.get("skills") or [], key=lambda s: rank.get(s.lower(), len(rank)))[:MAX_SKILLS]
    sentences = _sentences(chunks)
    years = candidate.get("totalExperienceYears")
    profile: dict[str, Any] = {
        "profileId": f"P{number:02d}",
        "role": candidate.get("currentTitle") or candidate.get("roleName") or None,
        "years": math.floor(years) if isinstance(years, int | float) else None,
        "skills": [{"skill": s, "evidence": _evidence(s, sentences, sources)} for s in skills],
        "noticeBand": notice_band(candidate),
        "ctcBand": ctc_band(candidate),
        "location": candidate.get("location") or None,
    }
    for f in leak.scan(profile, sources):  # e.g. a title naming the employer: emptied, never shown
        if f.path in ("role", "location"):
            profile[f.path] = None
        elif m := re.fullmatch(r"skills\[(\d+)\]\.(skill|evidence)", f.path):
            profile["skills"][int(m.group(1))][m.group(2)] = None
    profile["skills"] = [s for s in profile["skills"] if s["skill"]]
    return profile


def content_hash(profiles: list[dict[str, Any]]) -> str:
    return hashlib.sha256(json.dumps(profiles, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def public(pack: dict[str, Any]) -> dict[str, Any]:
    """The pack as callers see it: never the candidate refs."""
    return {k: v for k, v in pack.items() if k not in ("candidateRefs", "_id")} | {"packId": pack["_id"]}


def build_pack(store: Any, candidate_refs: list[str], title: str, created_by: str,
               skills: list[str] | None = None) -> dict[str, Any]:  # fmt: skip
    refs = list(dict.fromkeys(candidate_refs))
    sources = store.sources(refs)
    by_ref = {s["externalRef"]: s for s in sources}
    missing = [r for r in refs if r not in by_ref]
    if missing:
        raise PackError("source_missing", f"{len(missing)} candidate(s) not found")
    chunks = store.chunks(refs)
    profiles = [
        anonymise(by_ref[r], [c for c in chunks if c.get("candidateRef") == r], skills or [], sources, i)
        for i, r in enumerate(refs, 1)
    ]
    leak.check_export({"title": title, "profiles": profiles}, sources)  # clean by construction
    pack = {
        "_id": f"pk_{uuid.uuid4().hex[:16]}", "title": title, "status": "draft", "createdBy": created_by,
        "createdAt": datetime.now(UTC), "candidateRefs": refs, "profiles": profiles,
        "contentSha256": content_hash(profiles),
    }  # fmt: skip
    store.save_pack(pack)
    return public(pack)


def approve_pack(store: Any, pack_id: str, decided_by: str) -> dict[str, Any]:
    """BR-5: a person approves exactly this content; the approval's id is what export needs."""
    pack = store.pack(pack_id)
    if pack is None:
        raise PackError("not_found", "no such pack")
    if pack["status"] != "draft":
        raise PackError("not_draft", f"pack is {pack['status']}, not a draft")
    approval_id = f"apr_{uuid.uuid4().hex}"
    store.save_approval({
        "_id": approval_id, "kind": "pitch_pack", "packId": pack_id, "runId": None,
        "contentSha256": pack["contentSha256"], "decidedBy": decided_by, "createdAt": datetime.now(UTC),
        "decisions": [{"item": p["profileId"], "decision": "approve"} for p in pack["profiles"]],
    })  # fmt: skip
    fields = {"status": "approved", "approvalId": approval_id, "approvedBy": decided_by,
              "approvedAt": datetime.now(UTC)}  # fmt: skip
    store.update_pack(pack_id, fields)
    return public({**pack, **fields})


def export_pack(store: Any, pack_id: str, approval_id: str | None, exported_by: str,
                audit: Any = None) -> dict[str, Any]:  # fmt: skip
    """The approved pack, after a final leak test; logged. Raises PackError or leak.ExportBlocked."""
    pack = store.pack(pack_id)
    if pack is None:
        raise PackError("not_found", "no such pack")
    if not approval_id:
        raise PackError("approval_required", "an export needs the pack's approval")
    approval = store.approval(approval_id)
    if approval is None or approval.get("kind") != "pitch_pack" or approval.get("packId") != pack_id:
        raise PackError("approval_mismatch", "the approval is not for this pack")
    if approval.get("contentSha256") != content_hash(pack["profiles"]):
        raise PackError("changed", "the pack changed after it was approved")
    sources = store.sources(pack["candidateRefs"])
    if len(sources) != len(pack["candidateRefs"]):  # erased since (FR-ATS-3): never exported
        raise PackError("source_missing", "a candidate in the pack is no longer in the pool")
    body = {"title": pack["title"], "profiles": pack["profiles"]}
    try:
        leak.check_export(body, sources, audit, packId=pack_id)
    except leak.ExportBlocked:
        store.update_pack(pack_id, {"status": "blocked"})
        raise
    record = {
        "_id": f"px_{uuid.uuid4().hex[:16]}", "packId": pack_id, "approvalId": approval_id,
        "exportedBy": exported_by, "exportedAt": datetime.now(UTC), "profiles": len(pack["profiles"]),
        "contentSha256": approval["contentSha256"],
    }  # fmt: skip
    store.save_export(record)
    store.update_pack(pack_id, {"status": "exported", "lastExportId": record["_id"]})
    if audit is not None:  # counts and ids only, never the content
        audit.event("observation", kind="pitch_export", packId=pack_id, exportId=record["_id"],
                    approvalId=approval_id, profiles=len(pack["profiles"]))  # fmt: skip
    return {"exportId": record["_id"], "packId": pack_id, "exportedAt": record["exportedAt"], **body}


class MongoPitchStore:
    def __init__(self, db: Any) -> None:
        self.db = db
        self.db["pitch_exports"].create_index("packId")

    def sources(self, refs: list[str]) -> list[dict[str, Any]]:
        """Full records, `pii` included, for the leak test only: never returned to a caller."""
        return list(self.db["candidates"].find({"externalRef": {"$in": list(refs)}}, {"_id": 0}))

    def chunks(self, refs: list[str]) -> list[dict[str, Any]]:
        fields = {"_id": 0, "candidateRef": 1, "section": 1, "text": 1}
        return list(self.db["resume_chunks"].find({"candidateRef": {"$in": list(refs)}}, fields))

    def save_pack(self, pack: dict[str, Any]) -> None:
        self.db["pitch_packs"].insert_one(dict(pack))

    def pack(self, pack_id: str) -> dict[str, Any] | None:
        return self.db["pitch_packs"].find_one({"_id": {"$eq": pack_id}})

    def update_pack(self, pack_id: str, fields: dict[str, Any]) -> None:
        self.db["pitch_packs"].update_one({"_id": {"$eq": pack_id}}, {"$set": fields})

    def save_approval(self, approval: dict[str, Any]) -> None:
        self.db["approvals"].insert_one(dict(approval))

    def approval(self, approval_id: str) -> dict[str, Any] | None:
        return self.db["approvals"].find_one({"_id": {"$eq": approval_id}})

    def save_export(self, record: dict[str, Any]) -> None:
        self.db["pitch_exports"].insert_one(dict(record))


class MemoryPitchStore:
    def __init__(self, candidates: dict[str, dict[str, Any]], chunks: list[dict[str, Any]]) -> None:
        self.candidates, self._chunks = candidates, chunks
        self.packs: dict[str, dict[str, Any]] = {}
        self.approvals: dict[str, dict[str, Any]] = {}
        self.exports: list[dict[str, Any]] = []

    def sources(self, refs: list[str]) -> list[dict[str, Any]]:
        return [self.candidates[r] for r in refs if r in self.candidates]

    def chunks(self, refs: list[str]) -> list[dict[str, Any]]:
        return [c for c in self._chunks if c.get("candidateRef") in set(refs)]

    def save_pack(self, pack: dict[str, Any]) -> None:
        self.packs[pack["_id"]] = json.loads(json.dumps(pack, default=str)) | {"createdAt": pack["createdAt"]}

    def pack(self, pack_id: str) -> dict[str, Any] | None:
        return self.packs.get(pack_id)

    def update_pack(self, pack_id: str, fields: dict[str, Any]) -> None:
        self.packs[pack_id].update(fields)

    def save_approval(self, approval: dict[str, Any]) -> None:
        self.approvals[approval["_id"]] = dict(approval)

    def approval(self, approval_id: str) -> dict[str, Any] | None:
        return self.approvals.get(approval_id)

    def save_export(self, record: dict[str, Any]) -> None:
        self.exports.append(dict(record))
