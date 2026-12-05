"""Resilience drills and a load check on synthetic data (TS-E6-07, NFR-4, NFR-5).

  python scripts/drill_resilience.py --uri "$AGENTS_TEST_MONGO_ROOT_URI" [--report out.json] [--load 200]

Starts the real services on this machine as separate processes: the MCP tool server, the agents
service and a stand-in for the local model (Ollama API, made-up answers, adjustable delay). Their
data is the synthetic UC-001 set (500 fictional candidates, TS-E2-01), seeded into a throw-away
database `ts_drill_<random>` on a local MongoDB with Atlas Search (the atlas container). Then:

1. **Agent killed mid-run.** A UC-001 run starts; once its first step has finished, the agents
   process is killed (SIGKILL) and started again. The run must continue from its checkpoint, not
   redo the finished step, and reach the gate with an intact event chain (TS-E5-07).
2. **Tool server down mid-run.** The MCP server is killed during a run. The run must pause with its
   checkpoint; once the server is back, a retry finishes it.
3. **Local model down.** The model refuses every call for a whole run. Search must fall back to
   keyword search and say so; the run must still reach the gate. (Screening that needs the model
   pauses instead: tests/test_resilience.py. Cloud routes never see candidate data, and their
   fallback is tested in tests/test_llm_fallback.py.)
4. **Load** (optional, `--load N`): N requests per endpoint, 8 at a time, against the non-AI
   endpoints and search; p50/p95/max per endpoint, compared with NFR-5.

Refuses any MongoDB that is not on this machine, and never touches the live ATS. Prints counts,
ids and timings only. The database is dropped at the end.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import secrets
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from pymongo import MongoClient  # noqa: E402

from app.connector.mapping import candidate_doc  # noqa: E402
from app.ingest.cv import mask, sections  # noqa: E402
from app.search import indexes as ix  # noqa: E402
from app.synthetic.funnel import UC001  # noqa: E402
from app.synthetic.generate import Generator  # noqa: E402

AS_OF = date(2026, 12, 1)
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
DIMS = 768
MCP_PORT = 8100  # fixed in app.mcp.server
REQ_REF = "ats:9001"
CONSTRAINTS = {
    "budgetMaxLpa": UC001["budget_lpa"],
    "noticeMaxDays": UC001["notice_days"],
    "locations": [UC001["location"]],
    "minExperienceYears": UC001["min_years"],
    "maxExperienceYears": UC001["max_years"],
    "mandatorySkills": UC001["mandatory"],
}
AT_GATE = ("awaiting_approval", "completed", "escalated")


# ---------------------------------------------------------------- stand-in for the local model
class Model:
    """Ollama's API with made-up answers. `down` makes every call fail with 503."""

    def __init__(self, delay_s: float = 0.0) -> None:
        self.delay_s, self.down, self.calls = delay_s, False, 0


def vector(text: str) -> list[float]:
    """Deterministic, unit length: the same text always gets the same vector."""
    seed = hashlib.sha256(text.encode()).digest()
    raw = [((seed[i % 32] * (i + 1)) % 251) / 125.0 - 1.0 for i in range(DIMS)]
    norm = math.sqrt(sum(x * x for x in raw)) or 1.0
    return [x / norm for x in raw]


def model_server(model: Model) -> tuple[ThreadingHTTPServer, int]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            pass

        def reply(self, status: int, body: dict[str, Any]) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802 - http.server API
            if self.path == "/api/tags":
                return self.reply(
                    200, {"models": [{"name": "llama3.1:8b"}, {"name": "nomic-embed-text:latest"}]}
                )
            return self.reply(404, {})

        def do_POST(self) -> None:  # noqa: N802
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            model.calls += 1
            if model.down:
                return self.reply(503, {"error": "drill: model down"})
            time.sleep(model.delay_s)
            if self.path == "/api/embed":
                texts = body.get("input") or []
                texts = [texts] if isinstance(texts, str) else texts
                return self.reply(200, {"embeddings": [vector(t) for t in texts], "prompt_eval_count": 8})
            if self.path == "/api/chat":
                return self.reply(
                    200,
                    {
                        "message": {"content": json.dumps({"skills": []})},
                        "prompt_eval_count": 400,
                        "eval_count": 20,
                    },
                )
            return self.reply(404, {})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]


# ---------------------------------------------------------------- synthetic data
def seed(db, pool: int = 0) -> int:
    """UC-001 (500 profiles), plus `pool` filler profiles like bench_search's (for the search load)."""
    rows = [r for r in Generator(42, AS_OF).run().rows if "uc001Group" in r]
    db.requirements.insert_one({"externalRef": REQ_REF, "title": UC001["title"], "constraints": CONSTRAINTS})
    docs, chunks = [], []
    for i, r in enumerate(rows, 1):
        doc = {**candidate_doc({**r, "id": i}, "x"), "pii": {"name": r["candidate_name"]}}
        doc["cvParse"] = {
            "status": "parsed",
            "sections": [
                {"name": s["name"], "text": mask(s["text"], (r["candidate_name"],))}
                for s in sections(r["cvText"])
            ],
        }
        docs.append(doc)
        body = mask("\n".join(r["cvText"].splitlines()[2:]), (r["candidate_name"],))
        exp, _, skills = body.partition("Skills:")
        for name, text in (("experience", exp), ("skills", "Skills:" + skills)):
            chunks.append(
                {
                    "candidateRef": doc["externalRef"],
                    "section": name,
                    "text": text,
                    "embedding": vector(text),
                    "embeddingModel": "nomic-embed-text",
                }
            )
    db.candidates.insert_many(docs)
    db.resume_chunks.insert_many(chunks)
    total = len(chunks)
    if pool:
        import random

        from bench_search import seed as filler

        rng = random.Random(7)  # noqa: S311 - synthetic data, not security
        filler(db.client[db.name + "_pool"], pool, 2, rng)  # bench_search's refs are ats:1..N: kept apart
        moved = 0
        for coll in ("candidates", "resume_chunks"):
            batch = []
            for d in db.client[db.name + "_pool"][coll].find({}, {"_id": 0}):
                ref = d.get("externalRef") or d.get("candidateRef")
                ref = "ats:" + str(100_000 + int(ref.split(":")[1]))
                d["externalRef" if coll == "candidates" else "candidateRef"] = ref
                batch.append(d)
                if len(batch) >= 5000:
                    db[coll].insert_many(batch)
                    moved += len(batch) if coll == "resume_chunks" else 0
                    batch = []
            if batch:
                db[coll].insert_many(batch)
                moved += len(batch) if coll == "resume_chunks" else 0
        db.client.drop_database(db.name + "_pool")
        total += moved
    db.candidates.create_index("externalRef", unique=True)
    ix.ensure(db, wait=True)
    deadline = time.monotonic() + 300 + pool // 20
    while time.monotonic() < deadline:
        n = (
            next(
                iter(
                    db.resume_chunks.aggregate(
                        [
                            {
                                "$searchMeta": {
                                    "index": "text_index",
                                    "exists": {"path": "text"},
                                    "count": {"type": "total"},
                                }
                            }
                        ]
                    )
                ),
                {},
            )
            .get("count", {})
            .get("total", 0)
        )
        if n >= total:
            return len(docs) + pool
        time.sleep(3)
    raise SystemExit("search indexes did not catch up in time")


# ---------------------------------------------------------------- processes
def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Stack:
    def __init__(self, env: dict[str, str], port: int, logs: Path) -> None:
        self.env, self.port, self.logs = env, port, logs
        self.agents: subprocess.Popen | None = None
        self.mcp: subprocess.Popen | None = None
        self.url = f"http://127.0.0.1:{port}"
        self.http = httpx.Client(
            base_url=self.url, headers={"X-Service-Token": env["AGENTS_SERVICE_TOKEN"]}, timeout=30
        )

    def _spawn(self, args: list[str], log: str) -> subprocess.Popen:
        out = (self.logs / log).open("ab")
        return subprocess.Popen(args, cwd=ROOT, env=self.env, stdout=out, stderr=subprocess.STDOUT)  # noqa: S603

    def start_mcp(self) -> None:
        self.mcp = self._spawn([sys.executable, "-m", "app.mcp.server", "--http"], "mcp.log")
        wait_until(lambda: get_ok(f"http://127.0.0.1:{MCP_PORT}/healthz"), 60, "the MCP server did not start")

    def start_agents(self) -> None:
        self.agents = self._spawn(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(self.port),
                "--log-level",
                "warning",
            ],
            "agents.log",
        )
        wait_until(lambda: get_ok(f"{self.url}/health"), 60, "the agents service did not start")

    @staticmethod
    def kill(proc: subprocess.Popen | None) -> None:
        if proc and proc.poll() is None:
            proc.send_signal(signal.SIGKILL)
            proc.wait(10)

    def stop(self) -> None:
        for p in (self.agents, self.mcp):
            if p and p.poll() is None:
                p.terminate()
                try:
                    p.wait(10)
                except subprocess.TimeoutExpired:
                    p.kill()

    # the run API
    def start_run(self) -> str:
        r = self.http.post(
            "/v1/runs", json={"requirementRef": REQ_REF, "constraints": CONSTRAINTS, "startedBy": "drill"}
        )
        r.raise_for_status()
        return r.json()["runId"]

    def run(self, run_id: str) -> dict[str, Any]:
        return self.http.get(f"/v1/runs/{run_id}").json()

    def events_direct(self, run_id: str) -> list[dict[str, Any]]:
        """Read from the database while the agents process is down."""
        db = MongoClient(self.env["AGENTS_MONGODB_URI"])[self.env["AGENTS_APP_DB"]]
        return [
            {"seq": e["seq"], "type": e["type"], "data": e.get("data") or {}}
            for e in db.run_events.find({"runId": run_id}).sort("seq", 1)
        ]

    def status_direct(self, run_id: str) -> str:
        db = MongoClient(self.env["AGENTS_MONGODB_URI"])[self.env["AGENTS_APP_DB"]]
        return str((db.runs.find_one({"_id": run_id}, {"status": 1}) or {}).get("status"))

    def events_after_pause(self, run_id: str) -> bool:
        """True once the retried run has written anything after its pause."""
        events = self.events(run_id)
        pauses = [e["seq"] for e in events if e["type"] == "status" and e["data"].get("status") == "paused"]
        return bool(pauses) and events[-1]["seq"] > pauses[-1]

    def events(self, run_id: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        while True:
            page = self.http.get(
                f"/v1/runs/{run_id}/events", params={"after": out[-1]["seq"] if out else 0}
            ).json()
            if not page.get("items"):
                return out
            out.extend(page["items"])


def get_ok(url: str) -> bool:
    try:
        return httpx.get(url, timeout=2).status_code == 200
    except httpx.HTTPError:
        return False


def wait_until(check, timeout_s: float, message: str, every: float = 0.25):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            value = check()
        except httpx.HTTPError:
            value = None
        if value:
            return value
        time.sleep(every)
    raise TimeoutError(message)


def observations(events: list[dict[str, Any]], agent: str) -> list[dict[str, Any]]:
    return [e["data"] for e in events if e["type"] == "observation" and e["data"].get("agent") == agent]


def finished(stack: Stack, run_id: str, timeout_s: float = 300) -> dict[str, Any]:
    return wait_until(
        lambda: (r := stack.run(run_id))["status"] in (*AT_GATE, "failed", "paused") and r,
        timeout_s,
        f"run {run_id} did not end",
    )


def integrity(stack: Stack, run_id: str) -> dict[str, Any]:
    out = stack.http.get(f"/v1/runs/{run_id}/integrity").json()
    return {
        "chain": out["chain"]["ok"],
        "events": out["chain"]["events"],
        "complete": out["completeness"]["ok"],
    }


# ---------------------------------------------------------------- drills
def drill_kill_agents(stack: Stack) -> dict[str, Any]:
    run_id = stack.start_run()
    wait_until(lambda: observations(stack.events(run_id), "sourcing"), 120, "no step finished")
    killed_at = time.monotonic()
    stack.kill(stack.agents)
    before = stack.events_direct(run_id)
    status_at_kill = stack.status_direct(run_id)
    stack.start_agents()
    restart_s = time.monotonic() - killed_at
    run = finished(stack, run_id)
    recovered_s = time.monotonic() - killed_at
    events = stack.events(run_id)
    resumed = [e["data"] for e in events if e["type"] == "status" and e["data"].get("status") == "resumed"]
    req_done = len(observations(before, "requirement"))
    check = integrity(stack, run_id)
    ok = (
        status_at_kill == "running"
        and run["status"] in AT_GATE
        and bool(resumed)
        and resumed[0].get("fromCheckpoint") is True
        and len(observations(events, "requirement")) == req_done
        and check["chain"]
        and check["complete"]
    )
    return {
        "drill": "agents process killed mid-run",
        "runId": run_id,
        "passed": ok,
        "statusAtKill": status_at_kill,
        "status": run["status"],
        "eventsBeforeKill": len(before),
        "resumedFromCheckpoint": bool(resumed and resumed[0].get("fromCheckpoint")),
        "finishedStepsRedone": len(observations(events, "requirement")) - req_done,
        "restartSeconds": round(restart_s, 1),
        "recoveredSeconds": round(recovered_s, 1),
        "integrity": check,
    }


def drill_kill_tools(stack: Stack) -> dict[str, Any]:
    stack.kill(stack.mcp)  # down before the run reaches its first tool call
    run_id = stack.start_run()
    paused = finished(stack, run_id, 120)
    down_at = time.monotonic()
    stack.start_mcp()
    r = stack.http.post(f"/v1/runs/{run_id}/retry")
    if r.status_code == 202:
        wait_until(
            lambda: stack.run(run_id)["status"] != "paused" or stack.events_after_pause(run_id),
            60,
            "the retry did not start",
        )
    run = finished(stack, run_id) if r.status_code == 202 else stack.run(run_id)
    check = integrity(stack, run_id)
    ok = paused["status"] == "paused" and r.status_code == 202 and run["status"] in AT_GATE and check["chain"]
    return {
        "drill": "MCP tool server down during a run",
        "runId": run_id,
        "passed": ok,
        "pausedStatus": paused["status"],
        "retry": r.status_code,
        "status": run["status"],
        "recoveredSeconds": round(time.monotonic() - down_at, 1),
        "integrity": check,
    }


def drill_model_down(stack: Stack, model: Model) -> dict[str, Any]:
    model.down = True
    try:
        run_id = stack.start_run()
        run = finished(stack, run_id)
    finally:
        model.down = False
    events = stack.events(run_id)
    sourcing = observations(events, "sourcing")
    degraded = any("keyword" in json.dumps(o).lower() or o.get("vectorDown") for o in sourcing)
    check = integrity(stack, run_id)
    ok = run["status"] in AT_GATE and bool(sourcing) and check["chain"]
    return {
        "drill": "local model down for a whole run",
        "runId": run_id,
        "passed": ok,
        "status": run["status"],
        "keywordFallbackReported": degraded,
        "integrity": check,
    }


# ---------------------------------------------------------------- load
def load(stack: Stack, n: int, profiles: int, width: int = 8) -> list[dict[str, Any]]:
    """Non-AI endpoints at `width` at a time; search one at a time (one recruiter) and at `width`."""
    brief = {"client": "a fintech client", "title": UC001["title"], "skills": UC001["mandatory"], "count": 5}
    targets = [
        ("GET /health", "non-AI", 0.3, lambda c: c.get("/health")),
        (
            "GET /v1/runs?status=awaiting_approval",
            "non-AI",
            0.3,
            lambda c: c.get("/v1/runs?status=awaiting_approval"),
        ),
        ("GET /v1/dashboard/summary", "non-AI", 0.3, lambda c: c.get("/v1/dashboard/summary")),
    ]
    search = (f"POST /v1/pitches/search ({profiles} profiles)", "search", 1.0,
              lambda c: c.post("/v1/pitches/search", json=brief))  # fmt: skip
    runs = [(*t, width) for t in targets] + [(*search, 1), (*search, width)]
    out = []
    for name, kind, target, call, width in runs:

        def one(_: int, call=call) -> tuple[float, int]:
            started = time.monotonic()
            status = call(stack.http).status_code
            return time.monotonic() - started, status

        call(stack.http)  # warm up
        with ThreadPoolExecutor(width) as pool:
            res = list(pool.map(one, range(n)))
        times = sorted(t for t, _ in res)
        p95 = times[max(0, math.ceil(len(times) * 0.95) - 1)]
        out.append(
            {
                "endpoint": name,
                "kind": kind,
                "requests": n,
                "concurrency": width,
                "errors": sum(1 for _, s in res if s >= 400),
                "p50Ms": round(statistics.median(times) * 1000),
                "p95Ms": round(p95 * 1000),
                "maxMs": round(times[-1] * 1000),
                "targetP95Ms": int(target * 1000),
                "met": p95 <= target,
            }
        )
    return out


# ---------------------------------------------------------------- main
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--uri", required=True, help="a MongoDB with Atlas Search on this machine (the atlas container)"
    )
    ap.add_argument("--report", type=Path, help="write the results here as JSON")
    ap.add_argument("--load", type=int, default=0, help="requests per endpoint for the load check (0 = skip)")
    ap.add_argument(
        "--pool", type=int, default=0, help="extra synthetic profiles for the search load (49500 → 50k)"
    )
    ap.add_argument(
        "--model-delay", type=float, default=1.5, help="seconds per model call (the local model is slow)"
    )
    a = ap.parse_args()
    host = urlsplit(a.uri).hostname or ""
    if host not in LOCAL_HOSTS:
        print(
            f"REFUSED: the drill runs only against a MongoDB on this machine, not {host!r}", file=sys.stderr
        )
        return 2
    name = f"ts_drill_{secrets.token_hex(4)}"
    client = MongoClient(a.uri, serverSelectionTimeoutMS=20000)
    model = Model(a.model_delay)
    server, model_port = model_server(model)
    work = Path(tempfile.mkdtemp(prefix="ts_drill_"))
    env = {
        **os.environ,
        "AGENTS_MONGODB_URI": a.uri,
        "AGENTS_APP_DB": name,
        "AGENTS_AUDIT_DB": f"{name}_audit",
        "AGENTS_CHECKPOINT_DB": str(work / "runs.sqlite"),
        "AGENTS_OLLAMA_URL": f"http://127.0.0.1:{model_port}",
        "AGENTS_MCP_URL": f"http://127.0.0.1:{MCP_PORT}/mcp",
        "AGENTS_SERVICE_TOKEN": secrets.token_hex(16),
        "AGENTS_ENV": "drill",
        "PYTHONUNBUFFERED": "1",
    }
    for k in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "GROQ_API_KEY", "GEMINI_API_KEY"):
        env.pop(k, None)  # nothing leaves this machine
    stack = Stack(env, free_port(), work)
    results: dict[str, Any] = {"database": name, "drills": [], "load": []}
    try:
        t = time.monotonic()
        results["profiles"] = seed(client[name], a.pool)
        print(f"Seeded {results['profiles']} synthetic profiles in {time.monotonic() - t:.0f}s", flush=True)
        stack.start_mcp()
        stack.start_agents()
        for drill in (
            lambda: drill_kill_agents(stack),
            lambda: drill_kill_tools(stack),
            lambda: drill_model_down(stack, model),
        ):
            try:
                r = drill()
            except Exception as exc:  # noqa: BLE001 - a drill that cannot finish is a failed drill
                r = {"drill": "?", "passed": False, "error": f"{type(exc).__name__}: {exc}"}
            results["drills"].append(r)
            print(("PASS " if r["passed"] else "FAIL ") + json.dumps(r), flush=True)
        if a.load:
            model.delay_s = (
                0.0  # query embedding (the local model) is measured separately, as in bench_search
            )
            results["load"] = load(stack, a.load, results["profiles"])
            for r in results["load"]:
                print(("MET  " if r["met"] else "GAP  ") + json.dumps(r), flush=True)
    finally:
        stack.stop()
        server.shutdown()
        client.drop_database(name)
        client.drop_database(f"{name}_audit")
        client.drop_database(f"{name}_pool")
        client.close()
    results["passed"] = bool(results["drills"]) and all(r["passed"] for r in results["drills"])
    if not results["passed"]:  # synthetic data only, so the service logs can be shown
        for log in ("agents.log", "mcp.log"):
            lines = (work / log).read_text(errors="replace").splitlines() if (work / log).exists() else []
            print(f"--- last lines of {log} ---\n" + "\n".join(lines[-40:]), file=sys.stderr)
    if a.report:
        a.report.write_text(json.dumps(results, indent=2) + "\n")
    return 0 if results["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
