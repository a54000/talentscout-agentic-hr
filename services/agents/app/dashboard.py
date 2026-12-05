"""Agent execution dashboard (TS-E6-03; FR-DASH-1, FR-DASH-2, KPI-1..6).

Counts, ids and timings only: no candidate text, no names.

**Per run** (`run_row`): status, replans, duration, tokens, model routes (calls and tokens per
route), notional cost, evidence (skill claims and how many hold), and links to the run's timeline,
its integrity check (TS-E5-07) and its trace.

**Per period** (`summary`), over runs created in the period:

- *Completion rate*: runs that reached the shortlist (`completed`) out of runs that ended. A run
  waiting at the gate or still running has not ended and is left out.
- *Acceptance rate*: candidates a recruiter approved out of all shortlist decisions in the period.
- *Evidence accuracy* (KPI-2): skill claims that hold, with a quote found in the CV, out of all
  claims made in screening (the CV's own lines and the model's "met").
- *Escalations*: runs that ended `escalated`, or waited at the gate as an escalation.
- *Guardrail blocks*: `guardrail_block` audit events in the period, by reason.
- *Pitch exports*: exports and blocked packs (TS-E9-02/04).
- *Notional cost*: what the tokens would cost at list price (`NOTIONAL_PRICES`, USD per million
  tokens; `AGENTS_NOTIONAL_PRICES` overrides as JSON). The local model costs nothing; cloud routes run
  on free tiers today, so this is what scale would cost, not a bill.
"""

from __future__ import annotations

import json
import os
from collections import Counter
from datetime import datetime
from typing import Any

# USD per million tokens {route: [input, output]}: list prices of the models the routes use.
NOTIONAL_PRICES: dict[str, tuple[float, float]] = {
    "local": (0.0, 0.0),  # Ollama on the Mac
    "groq": (0.59, 0.79),  # llama-3.3-70b-versatile (on-demand list price)
    "gemini": (0.30, 2.50),  # gemini-2.5-flash, paid tier
}
ENDED = ("completed", "escalated", "failed", "stopped_limit")


def prices() -> dict[str, tuple[float, float]]:
    raw = os.getenv("AGENTS_NOTIONAL_PRICES")
    if not raw:
        return NOTIONAL_PRICES
    try:
        extra = {str(k): (float(v[0]), float(v[1])) for k, v in json.loads(raw).items()}
    except (ValueError, TypeError, IndexError, AttributeError):
        return NOTIONAL_PRICES
    return {**NOTIONAL_PRICES, **extra}


def notional_cost(
    usage: dict[str, dict[str, int]], table: dict[str, tuple[float, float]] | None = None
) -> float:
    table = table or prices()
    total = 0.0
    for route, u in (usage or {}).items():
        p_in, p_out = table.get(route, (0.0, 0.0))
        total += (u.get("tokensIn", 0) * p_in + u.get("tokensOut", 0) * p_out) / 1_000_000
    return round(total, 6)


def _seconds(run: dict[str, Any]) -> float | None:
    start, end = run.get("createdAt"), run.get("endedAt")
    if isinstance(start, datetime) and isinstance(end, datetime):
        return round((end - start).total_seconds(), 1)
    return None


def _escalated(run: dict[str, Any]) -> bool:
    pending = run.get("pendingApproval") or {}
    return run.get("status") == "escalated" or pending.get("kind") == "escalation"


def run_row(run: dict[str, Any], trace_base: str | None = None) -> dict[str, Any]:
    usage = run.get("usage") or {}
    rid = run["_id"]
    return {
        "runId": rid,
        "requirementRef": run.get("requirementRef"),
        "status": run.get("status"),
        "replans": run.get("replans", 0),
        "iterations": run.get("iterations", 0),
        "createdAt": run.get("createdAt"),
        "endedAt": run.get("endedAt"),
        "durationSeconds": _seconds(run),
        "tokens": run.get("tokens", 0),
        "routes": {r: u.get("calls", 0) for r, u in usage.items()},
        "usage": usage,
        "notionalCostUsd": notional_cost(usage),
        "evidence": run.get("evidence") or {"claims": 0, "supported": 0},
        "escalated": _escalated(run),
        "links": {
            "timeline": f"/v1/runs/{rid}/events",
            "integrity": f"/v1/runs/{rid}/integrity",
            "trace": f"{trace_base.rstrip('/')}/trace/{rid}" if trace_base else None,
        },
    }


def _rate(num: int, den: int) -> float | None:
    return round(num / den, 4) if den else None


def summary(runs: list[dict[str, Any]], approvals: list[dict[str, Any]], guardrail_reasons: list[str],
            pitch: dict[str, int] | None = None) -> dict[str, Any]:  # fmt: skip
    """FR-DASH-2. `approvals`: shortlist approvals in the period; `guardrail_reasons`: the `reason` of
    each guardrail_block audit event in the period."""
    status = Counter(str(r.get("status")) for r in runs)
    ended = sum(status[s] for s in ENDED)
    decisions = [d for a in approvals if a.get("kind") == "shortlist" for d in a.get("decisions") or []]
    approved = sum(1 for d in decisions if d.get("decision") == "approve")
    claims = sum((r.get("evidence") or {}).get("claims", 0) for r in runs)
    supported = sum((r.get("evidence") or {}).get("supported", 0) for r in runs)
    usage: dict[str, dict[str, int]] = {}
    for r in runs:
        for route, u in (r.get("usage") or {}).items():
            t = usage.setdefault(route, {"calls": 0, "tokensIn": 0, "tokensOut": 0})
            for k in t:
                t[k] += int(u.get(k) or 0)
    durations = sorted(d for d in (_seconds(r) for r in runs if r.get("status") in ENDED) if d is not None)
    return {
        "runs": len(runs),
        "byStatus": dict(status),
        "completionRate": _rate(status["completed"], ended),
        "acceptanceRate": _rate(approved, len(decisions)),
        "decisions": {"approved": approved, "rejected": len(decisions) - approved},
        "evidenceAccuracy": _rate(supported, claims),
        "evidence": {"claims": claims, "supported": supported},
        "escalations": sum(1 for r in runs if _escalated(r)),
        "guardrailBlocks": len(guardrail_reasons),
        "guardrailBlocksByReason": dict(Counter(guardrail_reasons)),
        "replans": sum(int(r.get("replans") or 0) for r in runs),
        "tokens": sum(int(r.get("tokens") or 0) for r in runs),
        "usage": usage,
        "notionalCostUsd": notional_cost(usage),
        "medianDurationSeconds": durations[len(durations) // 2] if durations else None,
        "pitch": pitch or {"exports": 0, "blocked": 0},
    }


class MongoDashboardStore:
    """Reads only: runs and approvals (app database), audit events (audit database), pitch exports."""

    def __init__(self, db: Any, audit_db: Any) -> None:
        self.db, self.audit_db = db, audit_db

    def runs(self, start: datetime, end: datetime, limit: int = 2000) -> list[dict[str, Any]]:
        q = {"createdAt": {"$gte": start, "$lt": end}}
        fields = {"constraints": 0, "observations": 0, "plan": 0, "partialResult": 0, "escalationDetail": 0}
        return list(self.db["runs"].find(q, fields).sort("createdAt", -1).limit(limit))

    def approvals(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
        q = {"kind": "shortlist", "createdAt": {"$gte": start, "$lt": end}}
        return list(self.db["approvals"].find(q, {"kind": 1, "decisions.decision": 1}))

    def guardrail_reasons(self, start: datetime, end: datetime) -> list[str]:
        q = {"type": "guardrail_block", "ts": {"$gte": start, "$lt": end}}
        return [str((e.get("data") or {}).get("reason") or "other")
                for e in self.audit_db["audit_events"].find(q, {"data.reason": 1})]  # fmt: skip

    def pitch(self, start: datetime, end: datetime) -> dict[str, int]:
        exports = self.db["pitch_exports"].count_documents({"exportedAt": {"$gte": start, "$lt": end}})
        blocked = self.db["pitch_packs"].count_documents(
            {"status": "blocked", "createdAt": {"$gte": start, "$lt": end}}
        )
        return {"exports": exports, "blocked": blocked}


class MemoryDashboardStore:
    def __init__(self, runs=None, approvals=None, audit_events=None, exports=None, packs=None) -> None:
        self._runs, self._approvals = list(runs or []), list(approvals or [])
        self._events, self._exports = list(audit_events or []), list(exports or [])
        self._packs = list(packs or [])

    def runs(self, start: datetime, end: datetime, limit: int = 2000) -> list[dict[str, Any]]:
        found = [r for r in self._runs if start <= r["createdAt"] < end]
        return sorted(found, key=lambda r: r["createdAt"], reverse=True)[:limit]

    def approvals(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
        return [a for a in self._approvals if a.get("kind") == "shortlist" and start <= a["createdAt"] < end]

    def guardrail_reasons(self, start: datetime, end: datetime) -> list[str]:
        return [str((e.get("data") or {}).get("reason") or "other") for e in self._events
                if e.get("type") == "guardrail_block" and start <= e["ts"] < end]  # fmt: skip

    def pitch(self, start: datetime, end: datetime) -> dict[str, int]:
        return {"exports": sum(1 for e in self._exports if start <= e["exportedAt"] < end),
                "blocked": sum(1 for p in self._packs if p.get("status") == "blocked"
                               and start <= p["createdAt"] < end)}  # fmt: skip
