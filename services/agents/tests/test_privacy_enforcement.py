"""TS-E5-02 (NFR-2, NFR-3, BR-4): no candidate email, phone or name reaches a cloud model.

One sweep runs every model call site with a recording network and checks every request that leaves
for a cloud host; the rules that make it hold are tested next to it. Synthetic data only.
"""

import ast
import json
from datetime import date
from pathlib import Path

import httpx
import pytest

from app.agents.requirement.agent import analyse
from app.audit.detail import detail_accuracy
from app.audit.musthave import must_have
from app.connector.mapping import candidate_doc
from app.ingest.chunks import embed_cvs
from app.ingest.cv import mask, sections
from app.llm.router import (
    CANDIDATE_TASKS,
    DEFAULT_PLANS,
    LOCAL_HOSTS,
    LLMRequest,
    PolicyViolation,
    Router,
    default_routes,
    mask_for_cloud,
)
from app.synthetic.generate import Generator

APP = Path(__file__).resolve().parents[1] / "app"
ENV = {"GROQ_API_KEY": "test-groq", "GEMINI_API_KEY": "test-gemini"}


class Net:
    """Answers like Ollama (local) and an OpenAI-compatible API (cloud); records every request."""

    def __init__(self):
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        body = json.loads(request.content)
        if request.url.path.endswith("/api/embed"):
            return httpx.Response(200, json={"embeddings": [[0.0] * 768 for _ in body["input"]]})
        reply = json.dumps(
            {
                "skills": [],
                "must_have": [{"name": "Java", "evidence": "Java"}],
                "seniority": "senior",
                "confidence": 0.9,
                "role_title": "Developer",
            }
        )
        if request.url.path.endswith("/api/chat"):
            return httpx.Response(200, json={"message": {"content": reply}})
        return httpx.Response(200, json={"choices": [{"message": {"content": reply}}], "usage": {}})

    def cloud_text(self) -> str:
        return " ".join(r.content.decode() for r in self.requests if r.url.host not in LOCAL_HOSTS)


def router(net, plans=None):
    client = httpx.Client(transport=httpx.MockTransport(net))
    return Router(
        default_routes("http://127.0.0.1:11434", "llama3.1:8b"), plans=plans, client=client, env=ENV
    )


@pytest.fixture(scope="module")
def store():
    """The synthetic candidate store: everyone's name, email and phone."""
    gen = Generator(42, date(2026, 11, 30)).run()
    rows = [r for r in gen.rows if r["cvText"]][:40]
    return rows


def test_no_candidate_email_phone_or_name_in_any_cloud_bound_request(store):
    net = Net()
    r = router(net)
    # 1. Requirement agent (the one cloud task): a JD that quotes a candidate's contacts gets them masked.
    victim = store[0]
    jd = (
        f"Senior Java Developer, Pune. Must have Java and Spring Boot. Referred by a former employee; "
        f"send CVs to {victim['email_addr']} or call {victim['phone']}."
    )
    analyse(jd, r, ats_title="Java Developer")
    # 2. Audit checks on candidate CVs (local only by task family and plan).
    for i, row in enumerate(store[:10]):
        sub = candidate_doc({**row, "id": i + 1, "requirement_id": 7}, f"h{i}")
        secs = [
            {"name": s["name"], "text": mask(s["text"], (row["candidate_name"],))}
            for s in sections(row["cvText"])
        ]
        detail_accuracy(sub, secs, r)
        must_have({"constraints": {"mandatorySkills": ["Java", "Kafka", "Golang"]}}, secs, r)
    # 3. Embeddings of CV chunks (local only).
    from app.connector.store import MemoryStore

    st = MemoryStore()
    for i, row in enumerate(store[10:15]):
        doc = candidate_doc({**row, "id": 100 + i, "requirement_id": 7}, f"e{i}")
        doc["cvParse"] = {
            "status": "parsed",
            "fileSha256": f"e{i}",
            "ingestVersion": "x",
            "sections": [{"name": "experience", "text": "Built services in Java."}],
        }
        st.docs["candidates"][100 + i] = doc
    embed_cvs(st, r, "nomic-embed-text", limit=10)

    hosts = {req.url.host for req in net.requests}
    assert {"api.groq.com", "127.0.0.1"} <= hosts  # both kinds of route were exercised (exact host names)
    cloud = net.cloud_text()
    for row in store:
        for secret in (row["email_addr"], row["phone"], row["candidate_name"]):
            assert secret not in cloud, "candidate data in a cloud-bound request"
    assert "[email]" in cloud and "[phone]" in cloud  # the JD's contacts were masked, not dropped silently


@pytest.mark.parametrize(
    "task", ["audit.extract", "audit.evidence", "cv.embed", "reply.classify", "audit.future"]
)
def test_a_candidate_task_labelled_pii_false_is_refused_before_any_call(task):
    net = Net()
    with pytest.raises(PolicyViolation, match="pii=True"):
        router(net).complete(LLMRequest(task=task, pii=False, messages=[{"role": "user", "content": "x"}]))
    assert net.requests == []


def test_every_candidate_task_family_is_planned_local_only():
    for task, plan in DEFAULT_PLANS.items():
        if task.startswith(CANDIDATE_TASKS):
            assert plan == ["local"], task


def test_every_model_call_in_the_code_states_its_privacy_label_explicitly():
    """A new model call cannot rely on a default: pii=True or pii=False must be written at the call."""
    calls = []
    for path in APP.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "LLMRequest":
                kw = {k.arg: k.value for k in node.keywords}
                assert "pii" in kw and isinstance(kw["pii"], ast.Constant), f"{path.name}:{node.lineno}"
                calls.append((path.relative_to(APP).as_posix(), kw["pii"].value))
    assert ("agents/requirement/agent.py", False) in calls
    assert all(pii for file, pii in calls if file.startswith(("audit/", "ingest/")))


def test_masking_keeps_dates_amounts_and_versions():
    text, n = mask_for_cloud(
        "Start 2026-11-30, budget 4500000, 12-18 years, v2.1.0; HR: hr@client.example, +91 98765 43210."
    )
    assert n == 2 and "2026-11-30" in text and "4500000" in text and "[email]" in text and "[phone]" in text
