"""Audit events v0 (TS-E1-06, LLD section 2): every agent model call and observation, append-only.

Events carry metadata only: task, route, model, tokens, latency, status, counts. Never prompt,
JD, CV or reply text. Writing is fail-closed: if the audit log cannot be written, the agent run
fails, because an unrecorded decision is not allowed (FR-OBS-1).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, Protocol


class AuditUnavailable(RuntimeError):
    pass


class AuditSink(Protocol):
    def write(self, event: dict[str, Any]) -> None: ...


def new_run_id() -> str:
    return f"run_{datetime.now(UTC):%Y%m%d%H%M%S}_{uuid.uuid4().hex[:8]}"


class Audit:
    """Writes the events of one run."""

    def __init__(self, sink: AuditSink, run_id: str, actor: str) -> None:
        self.sink, self.run_id, self.actor = sink, run_id, actor

    def event(self, event_type: str, /, **data: Any) -> None:
        """event_type: model_call | observation | error | guardrail_block (LLD section 2; TS-E5-01)."""
        try:
            self.sink.write(
                {
                    "runId": self.run_id,
                    "ts": datetime.now(UTC),
                    "actor": self.actor,
                    "type": event_type,
                    "data": data,
                }
            )
        except Exception as exc:  # fail closed
            raise AuditUnavailable(f"audit log not writable: {type(exc).__name__}") from None
        from app.observability.tracing import from_audit  # TS-E5-03: metadata only, best effort

        from_audit(self.run_id, event_type, data)


class MemoryAuditSink:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def write(self, event: dict[str, Any]) -> None:
        self.events.append(event)


class MongoAuditSink:
    def __init__(self, uri: str, db: str = "talentscout_audit") -> None:
        from pymongo import MongoClient

        self._client = MongoClient(uri, serverSelectionTimeoutMS=5000, tz_aware=True)
        self.collection = self._client[db]["audit_events"]

    def write(self, event: dict[str, Any]) -> None:
        self.collection.insert_one(dict(event))
