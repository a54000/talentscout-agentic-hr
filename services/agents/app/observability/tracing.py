"""Langfuse tracing and prompt versions (TS-E5-03, FR-OBS-2; HLD: Langfuse Cloud Hobby).

What is traced:
  - one trace per run (the run id; an audit or analysis run uses its audit run id);
  - a span per graph node (supervisor, requirement, sourcing, ..., replan, escalate, approval) with
    its duration and the counts it reported (`runs._stream`);
  - a span per tool call: tool, agent, step, ok or the error code (`workers.CountedTools`);
  - a generation per model call: task, model, route, tokens, latency and the **prompt version**
    (`Audit.event("model_call")` already carries it); guardrail blocks and observations as events.

Langfuse Cloud is a processor outside HR Guru, so nothing personal leaves: `scrub` keeps numbers,
booleans and an allowlist of short labels (agent, tool, route, model, stage, strategy, error code,
prompt version, candidate refs such as "ats:12"). Any other string is dropped, whatever it holds.
Prompts, CV text, JD text, replies, names, emails and summaries are never sent.

Tracing is best effort: it never fails or slows a run (the audit trail is the fail-closed record,
FR-OBS-1). It is on only when `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` are set and
`AGENTS_TRACING` is not `off`. Events are sent in batches to the public ingestion API
(`POST {LANGFUSE_HOST}/api/public/ingestion`) with plain httpx: no SDK, no extra dependency.
"""

from __future__ import annotations

import atexit
import contextvars
import logging
import os
import re
import threading
import time
import uuid
from datetime import UTC, datetime
from typing import Any

log = logging.getLogger(__name__)

SAFE_STRINGS = frozenset({
    "agent", "tool", "node", "task", "route", "model", "promptVersion", "status", "kind",
    "source", "action", "stage", "bottleneck", "bottleneckName", "code", "errorCode", "mode", "check",
    "requirementRef", "roleFamily", "parserVersion", "outcome",
})  # fmt: skip
SAFE_LISTS = frozenset({"strategies", "strategiesTried", "rules", "found", "removed", "addedFromParser",
                        "skippedRoutes"})  # fmt: skip
SAFE_DICTS = frozenset({"funnel", "counts", "limits", "remembered"})
LABEL = re.compile(r"^[A-Za-z0-9 _.:@/+#()\-]{1,80}$")
PERSONAL = re.compile(r"@[A-Za-z][\w-]*\.[A-Za-z]{2,}|\d{7,}")  # an email or a phone-length number


def _label(value: Any) -> str | None:
    if not isinstance(value, str) or not LABEL.match(value) or PERSONAL.search(value):
        return None
    return value


def scrub(data: Any, key: str = "") -> Any:
    """Only numbers, booleans and allowlisted labels survive; everything else is dropped."""
    if isinstance(data, bool) or data is None or isinstance(data, int | float):
        return data
    if isinstance(data, dict):
        out = {}
        for k, v in data.items():
            if isinstance(v, dict) and k not in SAFE_DICTS and key not in SAFE_DICTS:
                continue
            if isinstance(v, list) and k not in SAFE_LISTS:
                continue
            if isinstance(v, str) and k not in SAFE_STRINGS:
                continue
            clean = scrub(v, k)
            if clean is not None or v is None:
                out[k] = clean
        return out
    if isinstance(data, list):
        items = [scrub(v, key) for v in data[:50]]
        return [v for v in items if v is not None]
    if isinstance(data, str) and (key in SAFE_STRINGS or key in SAFE_LISTS or key in SAFE_DICTS):
        return _label(data)
    return None


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, UTC).isoformat()


class Tracer:
    """Collects Langfuse ingestion events; `send` is a no-op here (see LangfuseTracer)."""

    flush_every_s = 5.0
    flush_at = 50

    def __init__(self) -> None:
        self.batch: list[dict[str, Any]] = []
        self.sent: list[dict[str, Any]] = []
        self.traces: set[str] = set()
        self._lock = threading.Lock()
        self._last = time.monotonic()

    def _add(self, type_: str, body: dict[str, Any]) -> str:
        body = {"id": body.get("id") or uuid.uuid4().hex, **body}
        with self._lock:
            self.batch.append({"id": uuid.uuid4().hex, "type": type_, "timestamp": _now(), "body": body})
            due = len(self.batch) >= self.flush_at or time.monotonic() - self._last > self.flush_every_s
        if due:
            self.flush()
        return body["id"]

    def trace(self, trace_id: str, name: str, metadata: dict[str, Any] | None = None) -> None:
        if trace_id in self.traces:
            return
        self.traces.add(trace_id)
        self._add("trace-create", {"id": trace_id, "name": name, "metadata": scrub(metadata or {})})

    def span(self, trace_id: str, name: str, start: float, end: float, metadata: dict[str, Any] | None = None,
             level: str = "DEFAULT") -> str:  # fmt: skip
        self.trace(trace_id, "run")
        body = {
            "traceId": trace_id,
            "name": name,
            "startTime": _iso(start),
            "endTime": _iso(end),
            "metadata": scrub(metadata or {}),
            "level": level,
        }
        return self._add("span-create", body)

    def generation(self, trace_id: str, data: dict[str, Any]) -> str:
        """From an audit `model_call` event: the prompt version is the generation's `version`."""
        self.trace(trace_id, "run")
        end = time.time()
        start = end - float(data.get("latencyS") or 0)
        return self._add("generation-create", {
            "traceId": trace_id, "name": _label(data.get("task")) or "model_call",
            "startTime": _iso(start), "endTime": _iso(end), "model": _label(data.get("model")),
            "version": _label(data.get("promptVersion")),
            "usage": {"input": int(data.get("tokensIn") or 0), "output": int(data.get("tokensOut") or 0),
                      "unit": "TOKENS"},
            "metadata": scrub({k: v for k, v in data.items() if k not in ("tokensIn", "tokensOut")}),
        })  # fmt: skip

    def event(self, trace_id: str, name: str, metadata: dict[str, Any] | None = None,
              level: str = "DEFAULT") -> str:  # fmt: skip
        self.trace(trace_id, "run")
        return self._add("event-create", {"traceId": trace_id, "name": name, "startTime": _now(),
                                          "metadata": scrub(metadata or {}), "level": level})  # fmt: skip

    def flush(self) -> None:
        with self._lock:
            batch, self.batch, self._last = self.batch, [], time.monotonic()
        if batch:
            try:
                self.send(batch)
            except Exception as exc:  # never fails a run; names and codes only in the log
                log.warning("langfuse: batch of %d not sent (%s)", len(batch), type(exc).__name__)

    def send(self, batch: list[dict[str, Any]]) -> None:
        self.sent.extend(batch)


class NoopTracer(Tracer):
    def _add(self, type_: str, body: dict[str, Any]) -> str:
        return ""


class LangfuseTracer(Tracer):
    def __init__(self, host: str, public_key: str, secret_key: str, client: Any = None) -> None:
        super().__init__()
        import httpx

        self.url = host.rstrip("/") + "/api/public/ingestion"
        self.client = client or httpx.Client(timeout=5.0)
        self.auth = (public_key, secret_key)

    def send(self, batch: list[dict[str, Any]]) -> None:
        r = self.client.post(self.url, json={"batch": batch}, auth=self.auth)
        if r.status_code >= 300:
            log.warning("langfuse: ingestion returned %d for %d events", r.status_code, len(batch))


_tracer: Tracer | None = None
_lock = threading.Lock()
CURRENT: contextvars.ContextVar[str | None] = contextvars.ContextVar("trace_id", default=None)


def get_tracer() -> Tracer:
    global _tracer
    with _lock:
        if _tracer is None:
            public, secret = os.getenv("LANGFUSE_PUBLIC_KEY", ""), os.getenv("LANGFUSE_SECRET_KEY", "")
            if public and secret and os.getenv("AGENTS_TRACING", "on").lower() != "off":
                host = os.getenv("LANGFUSE_HOST") or "https://cloud.langfuse.com"
                _tracer = LangfuseTracer(host, public, secret)
                atexit.register(_tracer.flush)
                log.info("langfuse tracing on (%s)", host)
            else:
                _tracer = NoopTracer()
        return _tracer


def set_tracer(tracer: Tracer | None) -> None:
    """Tests: install a collecting tracer (or None to read the environment again)."""
    global _tracer
    with _lock:
        _tracer = tracer


def from_audit(run_id: str, event_type: str, data: dict[str, Any]) -> None:
    """Called by `Audit.event` for every audit event; best effort."""
    try:
        tracer = get_tracer()
        if event_type == "model_call":
            tracer.generation(run_id, data)
        elif event_type == "guardrail_block":
            tracer.event(run_id, "guardrail_block", data, level="WARNING")
        else:
            tracer.event(run_id, event_type, data)
    except Exception as exc:
        log.warning("langfuse: audit event not traced (%s)", type(exc).__name__)
