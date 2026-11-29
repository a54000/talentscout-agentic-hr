"""TS-E1-03 / ADR-0004: personal data never reaches a cloud model. Release-blocking."""

import json

import httpx
import pytest

from app.llm.router import (
    AllRoutesFailed,
    LLMRequest,
    PolicyViolation,
    Route,
    Router,
    default_routes,
)

ENV = {"GROQ_API_KEY": "test-groq", "GEMINI_API_KEY": "test-gemini"}
MSG = [{"role": "user", "content": "Extract skills from: AWS, Terraform"}]


class FakeServers:
    """Records every request and answers per host: an int is an HTTP status, 'down' refuses the connection."""

    def __init__(self, **behaviour):
        self.behaviour = behaviour
        self.calls: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        mode = self.behaviour.get(request.url.host, 200)
        if mode == "down":
            raise httpx.ConnectError("refused", request=request)
        if mode != 200:
            return httpx.Response(mode, json={"error": "x"})
        if request.url.path.endswith("/api/embed"):
            n = len(json.loads(request.content)["input"])
            return httpx.Response(200, json={"embeddings": [[0.1] * 768] * n, "prompt_eval_count": 7})
        if request.url.path.endswith("/api/chat"):
            return httpx.Response(
                200,
                json={"message": {"content": '{"ok": "local"}'}, "prompt_eval_count": 11, "eval_count": 5},
            )
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"ok": "cloud"}'}}],
                "usage": {"prompt_tokens": 9, "completion_tokens": 4},
            },
        )

    def hosts(self):
        return [c.url.host for c in self.calls]


def make_router(servers, plans=None, env=ENV):
    routes = default_routes("http://127.0.0.1:11434", "qwen3:8b")
    return Router(routes, plans=plans, client=httpx.Client(transport=httpx.MockTransport(servers)), env=env)


def test_pii_with_a_cloud_route_in_the_plan_raises_policy_violation():
    servers = FakeServers()
    router = make_router(servers)
    with pytest.raises(PolicyViolation):
        router.complete(LLMRequest(task="requirement.analyse", pii=True, messages=MSG))
    assert servers.calls == []  # nothing was sent anywhere


def test_pii_cannot_be_redirected_to_cloud_by_an_env_override():
    servers = FakeServers()
    router = make_router(servers, env={**ENV, "AGENTS_LLM_PLAN_AUDIT_EVIDENCE": "gemini,local"})
    with pytest.raises(PolicyViolation):
        router.complete(LLMRequest(task="audit.evidence", pii=True, messages=MSG))
    assert servers.calls == []


def test_pii_goes_only_to_the_local_model():
    servers = FakeServers()
    result = make_router(servers).complete(
        LLMRequest(task="audit.evidence", pii=True, messages=MSG, json_output=True)
    )
    assert result.route == "local" and json.loads(result.text) == {"ok": "local"}
    assert servers.hosts() == ["127.0.0.1"]
    body = json.loads(servers.calls[0].content)
    assert body["format"] == "json" and body["model"] == "qwen3:8b"


def test_pii_stays_local_even_when_the_local_model_is_down():
    servers = FakeServers(**{"127.0.0.1": "down"})
    with pytest.raises(AllRoutesFailed):
        make_router(servers).complete(LLMRequest(task="audit.evidence", pii=True, messages=MSG))
    assert servers.hosts() == ["127.0.0.1"]


def test_free_tier_429_falls_back_to_ollama():
    servers = FakeServers(**{"api.groq.com": 429, "generativelanguage.googleapis.com": 429})
    result = make_router(servers).complete(LLMRequest(task="requirement.analyse", pii=False, messages=MSG))
    assert result.route == "local"
    assert servers.hosts() == ["api.groq.com", "generativelanguage.googleapis.com", "127.0.0.1"]
    assert result.attempts == ["groq: HTTP 429", "gemini: HTTP 429"]


def test_non_pii_uses_the_first_cloud_route_and_sends_the_key_only_there():
    servers = FakeServers()
    result = make_router(servers).complete(LLMRequest(task="requirement.analyse", pii=False, messages=MSG))
    assert result.route == "groq" and (result.tokens_in, result.tokens_out) == (9, 4)
    assert servers.calls[0].headers["authorization"] == "Bearer test-groq"


def test_missing_keys_skip_cloud_routes():
    servers = FakeServers()
    result = make_router(servers, env={}).complete(
        LLMRequest(task="requirement.analyse", pii=False, messages=MSG)
    )
    assert result.route == "local" and servers.hosts() == ["127.0.0.1"]
    assert result.attempts == ["groq: no API key", "gemini: no API key"]


def test_a_client_error_is_not_retried_elsewhere():
    servers = FakeServers(**{"api.groq.com": 400})
    with pytest.raises(httpx.HTTPStatusError):
        make_router(servers).complete(LLMRequest(task="requirement.analyse", pii=False, messages=MSG))
    assert servers.hosts() == ["api.groq.com"]


def test_a_local_route_must_point_at_this_machine():
    with pytest.raises(PolicyViolation):
        Route("local", "local", "ollama", "https://api.example.com", "qwen3:8b")
    with pytest.raises(ValueError):
        Route("cloud", "cloud", "openai", "http://localhost:8080", "x", "KEY")


def test_unknown_routes_in_a_plan_are_rejected_at_startup():
    with pytest.raises(ValueError):
        make_router(FakeServers(), plans={"default": ["groq", "mystery"]})


def test_prompt_text_is_never_logged(caplog):
    caplog.set_level("INFO", logger="llm-router")
    secret = [{"role": "user", "content": "Ravi Kumar, 9000000199, ravi@example.com"}]
    make_router(FakeServers()).complete(LLMRequest(task="audit.evidence", pii=True, messages=secret))
    assert "route=local" in caplog.text
    assert "Ravi" not in caplog.text and "9000000199" not in caplog.text


# --- embeddings (TS-E2-02): CV chunks are embedded locally only --------------------------------
def test_embeddings_go_only_to_the_local_model():
    servers = FakeServers()
    out = make_router(servers).embed("cv.embed", ["[name] ran EKS", "Terraform"], "nomic-embed-text")
    assert len(out.vectors) == 2 and len(out.vectors[0]) == 768 and out.route == "local"
    assert servers.hosts() == ["127.0.0.1"]
    assert json.loads(servers.calls[0].content)["model"] == "nomic-embed-text"


def test_embeddings_cannot_be_sent_to_the_cloud_by_a_plan_or_an_env_override():
    servers = FakeServers()
    with pytest.raises(PolicyViolation):
        make_router(servers, plans={"cv.embed": ["groq", "local"]}).embed("cv.embed", ["x"], "m")
    with pytest.raises(PolicyViolation):
        make_router(servers, env={**ENV, "AGENTS_LLM_PLAN_CV_EMBED": "gemini"}).embed("cv.embed", ["x"], "m")
    assert servers.calls == []


def test_embeddings_do_not_fall_back_to_the_cloud_when_ollama_is_down():
    servers = FakeServers(**{"127.0.0.1": "down"})
    with pytest.raises(AllRoutesFailed):
        make_router(servers).embed("cv.embed", ["x"], "nomic-embed-text")
    assert servers.hosts() == ["127.0.0.1"]
