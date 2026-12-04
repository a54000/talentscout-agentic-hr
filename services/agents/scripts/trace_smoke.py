"""Send one synthetic trace to Langfuse and print the HTTP status (TS-E5-03). Run on the Mac:

  cd services/agents && set -a && . ../../.env && set +a && python scripts/trace_smoke.py

Uses LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY and LANGFUSE_HOST from the environment. Prints the
trace id and the status code only, never the keys. Synthetic data: a fake run with counts.
"""

from __future__ import annotations

import os
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx  # noqa: E402

from app.observability.tracing import LangfuseTracer  # noqa: E402


def main() -> None:
    public, secret = os.getenv("LANGFUSE_PUBLIC_KEY", ""), os.getenv("LANGFUSE_SECRET_KEY", "")
    if not (public and secret):
        raise SystemExit("LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY are not set")
    host = os.getenv("LANGFUSE_HOST") or "https://cloud.langfuse.com"
    status: list[int] = []

    class Client(httpx.Client):
        def post(self, *a, **k):  # type: ignore[override]
            r = super().post(*a, **k)
            status.append(r.status_code)
            return r

    run_id = f"run_smoke_{uuid.uuid4().hex[:8]}"
    t = LangfuseTracer(host, public, secret, Client(timeout=10.0))
    t.trace(run_id, "smoke_test", {"requirementRef": "ats:9001", "targetShortlist": 5})
    now = time.time()
    t.span(run_id, "sourcing", now - 0.4, now, {"agent": "sourcing", "qualified": 2,
                                                  "funnel": {"pool": 500, "notice": 2}})  # fmt: skip
    t.generation(run_id, {"task": "audit.evidence", "model": "llama3.1:8b", "route": "local",
                          "promptVersion": "audit-musthave@1.3.0", "tokensIn": 800, "tokensOut": 60,
                          "latencyS": 1.2})  # fmt: skip
    t.flush()
    print(f"trace {run_id}: HTTP {status[0] if status else 'not sent'} (207 or 200 = accepted) at {host}")


if __name__ == "__main__":
    main()
