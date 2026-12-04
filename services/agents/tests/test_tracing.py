"""TS-E5-03 (FR-OBS-2): a Langfuse trace per run with spans per node and tool, PII never sent, and the
prompt version on every model call. Langfuse itself is replaced by a collecting tracer (or a mock
HTTP transport); the keys live only on the Mac."""

import hashlib
import importlib
import json
from pathlib import Path

import httpx
import pytest

from app.audit.events import Audit, MemoryAuditSink
from app.audit.musthave import must_have
from app.llm.router import LLMResult
from app.observability import tracing
from app.observability.tracing import LangfuseTracer, NoopTracer, Tracer, get_tracer, scrub, set_tracer
from tests.test_bottleneck_replan import REQ, as_of, backend, run_uc001  # noqa: F401 - fixtures

LOCK = json.loads((Path(__file__).parent / "data" / "prompt_versions.json").read_text())["prompts"]
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def tracer():
    t = Tracer()
    set_tracer(t)
    yield t
    set_tracer(None)


def sent(t):
    t.flush()
    return t.sent


def test_a_run_has_one_trace_with_a_span_per_node_and_per_tool_call(backend, tracer):  # noqa: F811
    run, _ = run_uc001(backend)
    events = sent(tracer)
    traces = [e for e in events if e["type"] == "trace-create"]
    assert [t["body"]["id"] for t in traces] == [run["_id"]]
    spans = [e["body"] for e in events if e["type"] == "span-create"]
    assert all(s["traceId"] == run["_id"] for s in spans)
    names = [s["name"] for s in spans]
    for node in ("supervisor", "requirement", "sourcing", "screening", "quality", "replan"):
        assert node in names, node
    assert {"tool:requirement.get", "tool:memory.search_feedback", "tool:candidates.search_hybrid"} <= set(
        names
    )
    search = next(s for s in spans if s["name"] == "tool:candidates.search_hybrid")
    assert search["metadata"]["agent"] == "sourcing" and search["metadata"]["ok"] is True
    assert search["metadata"]["funnel"]["pool"] == 500 and search["metadata"]["resultsCount"] > 0
    sourcing = [s for s in spans if s["name"] == "sourcing"]
    assert [s["metadata"]["qualified"] for s in sourcing] == [2, 4, 6]
    replan = next(s for s in spans if s["name"] == "replan")
    assert replan["metadata"]["bottleneck"] == "notice" and replan["metadata"]["strategies"] == [
        "serving_notice"
    ]


def test_no_personal_data_or_document_text_reaches_langfuse(backend, tracer):  # noqa: F811
    run_uc001(backend)
    dump = json.dumps(sent(tracer))
    for doc in backend.candidates.values():
        assert doc["pii"]["name"] not in dump
    for chunk in backend.chunks[:50]:
        assert chunk["text"][:40] not in dump
    assert "@example.com" not in dump and "summary" not in dump and "Must have" not in dump


def test_every_model_call_carries_its_prompt_version_and_never_the_prompt(tracer):
    class Model:
        def complete(self, request):
            return LLMResult(json.dumps({"skills": []}), "local", "llama3.1:8b", 812, 64, 1.5)

    req = {"constraints": {"mandatorySkills": ["Kubernetes"]}}
    cv = [{"name": "experience", "text": "Ran ECS clusters for [company]"}]
    must_have(req, cv, Model(), Audit(MemoryAuditSink(), "run_a1", "agent:audit"))
    (gen,) = [e["body"] for e in sent(tracer) if e["type"] == "generation-create"]
    assert gen["traceId"] == "run_a1" and gen["name"] == "audit.evidence"
    assert gen["version"] == "audit-musthave@1.3.0" and gen["metadata"]["promptVersion"] == gen["version"]
    assert gen["model"] == "llama3.1:8b" and gen["usage"] == {"input": 812, "output": 64, "unit": "TOKENS"}
    assert "ECS" not in json.dumps(gen) and "input" not in gen and "output" not in gen


@pytest.mark.parametrize("path", sorted(LOCK))
def test_a_prompt_change_needs_a_new_version(path):
    entry = LOCK[path]
    digest = hashlib.sha256((ROOT / path).read_bytes()).hexdigest()
    version = importlib.import_module(entry["module"]).PROMPT_VERSION
    assert digest == entry["sha256"] or version != entry["version"], (
        f"{path} changed: bump PROMPT_VERSION in {entry['module']} ({version})"
    )
    assert (digest, version) == (entry["sha256"], entry["version"]), (
        f"update tests/data/prompt_versions.json for {path}: sha256 {digest}, version {version}"
    )


def test_every_prompt_file_is_versioned():
    files = {str(p.relative_to(ROOT)) for p in (ROOT / "app").rglob("prompts/*.md")}
    assert files == set(LOCK)


def test_scrub_keeps_counts_labels_and_refs_only():
    out = scrub({"agent": "sourcing", "qualified": 2, "summary": "sourcing: 2 qualify, Anika ...",
                 "funnel": {"pool": 500, "note": "x"}, "found": ["ats:1", "ats:2"],
                 "text": "Worked at Acme", "status": "anika.placeholdr.6@example.com",
                 "tool": "call 9876543210", "notes": ["No EKS"],
                 "promptVersion": "audit-musthave@1.3.0"})  # fmt: skip
    assert out == {
        "agent": "sourcing",
        "qualified": 2,
        "funnel": {"pool": 500},
        "found": ["ats:1", "ats:2"],
        "promptVersion": "audit-musthave@1.3.0",
    }


def test_langfuse_gets_one_batch_with_basic_auth_and_a_failure_never_raises():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(207 if len(seen) == 1 else 500, json={})

    t = LangfuseTracer(
        "https://lf.example",
        "public-test",
        "secret-test",
        httpx.Client(transport=httpx.MockTransport(handler)),
    )
    t.span("run_1", "sourcing", 1.0, 2.0, {"qualified": 2})
    t.flush()
    req = seen[0]
    assert str(req.url) == "https://lf.example/api/public/ingestion"
    assert req.headers["authorization"].startswith("Basic ")
    body = json.loads(req.content)
    assert [e["type"] for e in body["batch"]] == ["trace-create", "span-create"]
    t.event("run_1", "x")
    t.flush()  # 500: logged, not raised

    def down(request):
        raise httpx.ConnectError("no route")

    t2 = LangfuseTracer("https://lf.example", "a", "b", httpx.Client(transport=httpx.MockTransport(down)))
    t2.event("run_2", "x")
    t2.flush()


def test_tracing_is_off_without_keys_or_when_switched_off(monkeypatch):
    for k in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"):
        monkeypatch.delenv(k, raising=False)
    set_tracer(None)
    assert isinstance(get_tracer(), NoopTracer)
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk")
    monkeypatch.setenv("AGENTS_TRACING", "off")
    set_tracer(None)
    assert isinstance(get_tracer(), NoopTracer)
    monkeypatch.setenv("AGENTS_TRACING", "on")
    set_tracer(None)
    assert isinstance(get_tracer(), LangfuseTracer)
    set_tracer(None)
    assert tracing.CURRENT.get() is None
