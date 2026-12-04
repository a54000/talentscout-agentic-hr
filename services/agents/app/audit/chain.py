"""Tamper-evident run trail and completeness check (TS-E5-07; FR-OBS-1, KPI-6).

**Hash chain.** Every run event (`run_events`, written by `EventLog`) carries
`hash = sha256(prevHash + canonical(event))`, where `prevHash` is the previous event's hash in the
same run (`GENESIS` for the first) and `canonical` is the event's sorted-key JSON without the hash
fields. The run document keeps the head (`eventHash`) and the count (`eventSeq`). Changing,
deleting or inserting an event in the database breaks the chain at that event, and dropping the
newest events no longer matches the head: `verify` reports where. Timestamps are stored at
millisecond precision, the precision MongoDB keeps, so a stored event hashes the same when read.

**Completeness.** Every step the graph took must have its event: each agent step (the run's
`iterations`) a `tool_call` and an `observation`, each replan a `replan`, an escalation an
`escalation`, a decision a `decision`, a hard-limit stop a `limit`, and a finished run a `status`.
`traceability` is found / expected (KPI-6 target: 100%).

Events written before TS-E5-07 have no hash: such a run is reported as `unchained`, not broken.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

GENESIS = "0" * 64
HASH_FIELDS = ("hash", "prevHash", "_id")
# a run in one of these has written its `status` event
STOPPED = ("completed", "stopped_limit", "failed", "paused", "awaiting_approval")


def now_ms() -> datetime:
    t = datetime.now(UTC)
    return t.replace(microsecond=t.microsecond // 1000 * 1000)


def _plain(value: Any) -> Any:
    if isinstance(value, datetime):
        value = value if value.tzinfo else value.replace(tzinfo=UTC)
        return value.astimezone(UTC).isoformat(timespec="milliseconds")
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(v) for v in value]
    return value


def canonical(event: dict[str, Any]) -> str:
    body = {k: v for k, v in event.items() if k not in HASH_FIELDS}
    return json.dumps(_plain(body), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def event_hash(prev: str, event: dict[str, Any]) -> str:
    return hashlib.sha256((prev + canonical(event)).encode()).hexdigest()


def seal(event: dict[str, Any], prev: str | None) -> dict[str, Any]:
    prev = prev or GENESIS
    return {**event, "prevHash": prev, "hash": event_hash(prev, event)}


def verify(run: dict[str, Any], events: list[dict[str, Any]]) -> dict[str, Any]:
    """{ok, events, head, brokenAt, reason}; ok None when the run predates the chain."""
    events = sorted(events, key=lambda e: e.get("seq", 0))
    if events and not any("hash" in e for e in events):
        return {"ok": None, "events": len(events), "brokenAt": None, "reason": "unchained (before TS-E5-07)"}
    prev = GENESIS
    for i, e in enumerate(events, 1):
        if e.get("seq") != i:
            return _broken(len(events), i, f"event {i} is missing (found {e.get('seq')} next)")
        if e.get("prevHash") != prev:
            why = "previous hash does not match: an event before it was changed, removed or inserted"
            return _broken(len(events), i, why)
        if e.get("hash") != event_hash(prev, e):
            return _broken(len(events), i, "event content does not match its hash: it was changed")
        prev = e["hash"]
    if run.get("eventHash") and run["eventHash"] != prev:
        return _broken(len(events), len(events) + 1, "the newest events are missing (head hash differs)")
    if int(run.get("eventSeq") or 0) != len(events):
        return _broken(len(events), len(events) + 1, f"the run recorded {run.get('eventSeq')} events")
    return {"ok": True, "events": len(events), "head": prev, "brokenAt": None, "reason": None}


def _broken(n: int, at: Any, reason: str) -> dict[str, Any]:
    return {"ok": False, "events": n, "brokenAt": at, "reason": reason}


def completeness(run: dict[str, Any], events: list[dict[str, Any]]) -> dict[str, Any]:
    """Every graph step the run took has its event (KPI-6)."""
    by_type: dict[str, list[dict[str, Any]]] = {}
    for e in events:
        by_type.setdefault(e.get("type", ""), []).append(e)
    steps = int(run.get("iterations") or 0)
    expected = {
        "tool_call": steps,
        "observation": steps,
        "replan": int(run.get("replans") or 0),
        "escalation": 1 if run.get("escalation") else 0,
        "decision": 1 if run.get("decision") else 0,
        "limit": 1 if run.get("status") == "stopped_limit" else 0,
        "plan": 1 if run.get("plan") else 0,
        "awaiting_approval": 1 if run.get("status") == "awaiting_approval" or run.get("decision") else 0,
        "status": 1 if run.get("status") in STOPPED else 0,
    }
    found = {k: min(len(by_type.get(k, [])), n) for k, n in expected.items()}
    missing = {k: n - found[k] for k, n in expected.items() if found[k] < n}
    iterations = {e.get("data", {}).get("iteration") for e in by_type.get("tool_call", [])}
    lost_steps = sorted(i for i in range(1, steps + 1) if i not in iterations) if steps else []
    total, ok = sum(expected.values()), sum(found.values())
    return {"ok": not missing and not lost_steps, "expected": total, "found": ok, "missing": missing,
            "stepsWithoutEvent": lost_steps,
            "traceability": round(ok / total, 4) if total else 1.0}  # fmt: skip
