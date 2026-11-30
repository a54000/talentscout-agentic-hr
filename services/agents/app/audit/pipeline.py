"""Automatic submission audit after each connector sync (TS-E7-04; FR-AUD-1, FR-AUD-7; KPI-7).

Every connector cycle (5 minutes) audits up to `limit` submissions (candidates with a
`requirementRef`) that are new or changed. A submission version is audited once: its audit key is
a hash of the audit version, the submission's `sourceHash`, its CV (`cvParse` file and status) and
its requirement (`sourceHash` and constraints version). A change to any of them audits again and
appends a new version; the old versions stay as history.

- Results go to TalentScout's `submission_audits` collection, with a short `auditState` on the
  candidate. Nothing is ever written to the ATS (FR-AUD-7): the connector reads the ATS through
  a SELECT-only role and this step only touches MongoDB.
- `pending` (CV not parsed yet) is not saved: the submission is tried again next cycle.
- Counts only in the log; no candidate data.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, date, datetime
from typing import Any

from app.audit.checks import AUDIT_VERSION, AuditConfig, audit_submission


def config_from_env() -> AuditConfig:
    """PO defaults (2026-11-30) unless set: review below 60; CVs lost before 2026-11-27."""
    defaults = AuditConfig()
    lost = os.getenv("AUDIT_CV_LOST_BEFORE")
    return AuditConfig(
        review_below=int(os.getenv("AUDIT_REVIEW_BELOW", str(defaults.review_below))),
        cv_lost_before=date.fromisoformat(lost) if lost else defaults.cv_lost_before,
    )


def audit_key(sub: dict[str, Any], req: dict[str, Any]) -> str:
    cv = sub.get("cvParse") or {}
    parts = [AUDIT_VERSION, sub.get("sourceHash"), cv.get("fileSha256"), cv.get("status"),
             req.get("sourceHash"), req.get("constraintsVersion")]  # fmt: skip
    return hashlib.sha256(json.dumps(parts, default=str).encode()).hexdigest()[:32]


def audit_submissions(
    store: Any, limit: int, as_of: date | None = None, cfg: AuditConfig | None = None
) -> dict:
    as_of = as_of or datetime.now(UTC).date()
    cfg = cfg or config_from_env()
    counts = {"submissions": 0, "audited": 0, "unchanged": 0, "pending": 0, "no_requirement": 0}
    statuses: dict[str, int] = {}
    requirements: dict[str, dict[str, Any] | None] = {}
    todo = []
    for sub in store.submissions_for_audit():
        counts["submissions"] += 1
        ref = sub["requirementRef"]
        if ref not in requirements:
            requirements[ref] = store.requirement(ref)
        req = requirements[ref]
        if req is None:  # the connector syncs requirements first; a gap is reported, not guessed
            counts["no_requirement"] += 1
            continue
        key = audit_key(sub, req)
        if (sub.get("auditState") or {}).get("key") == key:
            counts["unchanged"] += 1
            continue
        todo.append((sub, req, key))
    for sub, req, key in todo[:limit]:
        result = audit_submission(sub, req, as_of, cfg)
        if result["status"] == "pending":
            counts["pending"] += 1
            continue
        now = datetime.now(UTC)
        store.save_audit(sub["atsId"], {**result, "auditKey": key, "auditedAt": now},
                         {"key": key, "status": result["status"], "score": result.get("score"),
                          "toReview": result.get("toReview"), "at": now})  # fmt: skip
        counts["audited"] += 1
        statuses[result["status"]] = statuses.get(result["status"], 0) + 1
    counts["remaining"] = max(0, len(todo) - limit)
    return {**counts, "statuses": statuses}
