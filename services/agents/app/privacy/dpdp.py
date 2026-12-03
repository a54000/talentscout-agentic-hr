"""DPDP Act 2023 duties in TalentScout (TS-E5-10, NFR-2): erasure on request and retention.

TalentScout keeps a *copy* of ATS candidates plus what it derives (CV sections, chunks with their
embeddings, audits, lead decisions, memory). The ATS is the system of record (ADR-0007): deleting
there is the ATS's own procedure (docs/01-business/dpdp-pack.md). Here:

- `erase(store, ref, reason, by)` deletes every TalentScout copy of one candidate and records an
  **erasure** (who, when, why, counts; never the person's data). The connector then refuses to
  copy that candidate again from the ATS, so an erasure cannot be undone by the next sync.
- `purge_expired(store, now)`: a candidate whose `retentionUntil` has passed (default 12 months
  after their last ATS activity, AGENTS_RETENTION_DAYS) is erased with reason `retention`. New
  activity in the ATS (a changed row) lets them in again; an erasure on request never does.
- Every erasure is an `erasure` audit event (counts only).
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from typing import Any

RETENTION_DAYS = 365  # NFR-2: default 12 months, configurable


def retention_days() -> int:
    return max(1, int(os.getenv("AGENTS_RETENTION_DAYS", str(RETENTION_DAYS))))


def retention_until(doc: dict[str, Any], days: int | None = None) -> datetime | None:
    """12 months (by default) after the candidate's last activity in the ATS."""
    raw = doc.get("atsUpdatedAt") or doc.get("atsCreatedAt")
    if not raw:
        return None
    try:
        last = datetime.fromisoformat(str(raw).replace(" ", "T"))
    except ValueError:
        return None
    if last.tzinfo is None:
        last = last.replace(tzinfo=UTC)
    return last + timedelta(days=days or retention_days())


def may_import(erasure: dict[str, Any] | None, source_hash: str) -> bool:
    """May the connector copy this ATS row? Not after an erasure on request; after a retention
    purge, only once the ATS row has changed (new activity, new purpose)."""
    if erasure is None:
        return True
    return erasure.get("reason") == "retention" and erasure.get("sourceHash") != source_hash


def erase(store: Any, ref: str, reason: str, by: str, audit_sink: Any = None,
          source_hash: str | None = None) -> dict[str, Any]:  # fmt: skip
    """Delete every TalentScout copy of candidate `ref` and record the erasure."""
    if reason not in ("request", "retention"):
        raise ValueError("reason must be request or retention")
    counts = store.erase_candidate(ref)
    record = {"_id": ref, "reason": reason, "by": by, "at": datetime.now(UTC), "counts": counts,
              "sourceHash": source_hash}  # fmt: skip
    store.save_erasure(record)
    if audit_sink is not None:
        audit_sink.write({"runId": f"erasure:{ref}", "ts": record["at"], "actor": by, "type": "erasure",
                          "data": {"reason": reason, **counts}})  # fmt: skip
    return record


def purge_expired(store: Any, now: datetime | None = None, audit_sink: Any = None, limit: int = 500) -> int:
    """Erase candidates past their retention date (reason `retention`). Returns how many."""
    now = now or datetime.now(UTC)
    expired = store.expired_candidates(now, limit)
    for doc in expired:
        erase(store, doc["externalRef"], "retention", "system:retention", audit_sink, doc.get("sourceHash"))
    return len(expired)
