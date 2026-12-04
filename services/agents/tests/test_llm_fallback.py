"""TS-E6-01 (NFR-3, NFR-4, ADR-0010): a rate-limited or broken provider hands over to the next, then
to Ollama; a provider that asked us to wait is skipped until then; and pii=True never reaches a cloud
provider, whatever the plan, the override or the provider state."""

import itertools

import httpx
import pytest

from app.llm.router import (
    CANDIDATE_TASKS,
    DEFAULT_PLANS,
    KEY_COOLDOWN_S,
    MAX_COOLDOWN_S,
    LLMRequest,
    PolicyViolation,
    default_routes,
)
from tests.test_llm_router import ENV, MSG, FakeServers, make_router

GROQ, GEMINI, LOCAL = "api.groq.com", "generativelanguage.googleapis.com", "127.0.0.1"
REQ = LLMRequest(task="requirement.analyse", pii=False, messages=MSG)


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def router(servers, **kw):
    r = make_router(servers, **kw)
    r.clock = Clock()
    return r


def test_429_from_a_goes_to_b_then_to_ollama():
    servers = FakeServers(**{GROQ: 429})
    r = router(servers)
    assert r.complete(REQ).route == "gemini"
    assert servers.hosts() == [GROQ, GEMINI]
    servers.behaviour[GEMINI] = 429
    out = r.complete(REQ)
    assert out.route == "local" and out.attempts[0].startswith("groq: cooling down")
    assert servers.hosts()[2:] == [GEMINI, LOCAL]  # groq was not asked again


def test_a_cooled_provider_is_tried_again_after_retry_after():
    calls = {"n": 0}

    def groq_then_ok(request):
        if request.url.host == GROQ and calls["n"] == 0:
            calls["n"] += 1
            return httpx.Response(429, headers={"Retry-After": "12"}, json={})
        return FakeServers()(request)

    r = router(groq_then_ok)
    assert r.complete(REQ).route == "gemini" and r.cooling() == {"groq": 12.0}
    r.clock.t += 11
    assert r.complete(REQ).route == "gemini"
    r.clock.t += 2
    assert r.complete(REQ).route == "groq" and r.cooling() == {}


def test_a_long_or_odd_retry_after_is_capped():
    for header, expect in (("86400", MAX_COOLDOWN_S), ("Wed, 21 Oct 2026 07:28:00 GMT", 30.0)):

        def limited(request, header=header):
            if request.url.host == GROQ:
                return httpx.Response(429, headers={"Retry-After": header}, json={})
            return FakeServers()(request)

        r = router(limited)
        r.complete(REQ)
        assert r.cooling()["groq"] == expect


def test_a_refused_key_or_a_bad_reply_moves_on_but_a_bad_request_still_raises():
    servers = FakeServers(**{GROQ: 401})
    r = router(servers)
    out = r.complete(REQ)
    assert out.route == "gemini" and out.attempts == ["groq: HTTP 401 (key refused)"]
    assert r.cooling()["groq"] == KEY_COOLDOWN_S

    def blocked(request):
        if request.url.host == GROQ:
            return httpx.Response(200, json={"choices": [{"message": {"content": None}}]})
        return FakeServers()(request)

    out = router(blocked).complete(REQ)
    assert out.route == "gemini" and out.attempts == ["groq: bad response (ValueError)"]
    with pytest.raises(httpx.HTTPStatusError):
        router(FakeServers(**{GROQ: 400})).complete(REQ)


def test_the_local_model_is_never_cooled_down():
    servers = FakeServers(**{LOCAL: 503})
    r = router(servers, env={})
    with pytest.raises(Exception, match="no route answered"):
        r.complete(REQ)
    assert r.cooling() == {}
    servers.behaviour[LOCAL] = 200
    assert r.complete(REQ).route == "local"


TASKS = sorted({*DEFAULT_PLANS, "default", "requirement.clarify", *(f"{p}any" for p in CANDIDATE_TASKS)})
PLANS = (["groq"], ["gemini", "local"], ["local", "groq"], ["groq", "gemini"], ["local"])
STATES = ({}, {GROQ: 429}, {LOCAL: "down"}, {GROQ: 429, GEMINI: 429}, {GROQ: 401, LOCAL: 503})


@pytest.mark.parametrize("task", TASKS)
def test_pii_never_reaches_a_cloud_provider(task):
    """Every task x plan x env override x provider state: a pii=True call either goes to the local
    model or is refused. The transport sees no cloud host."""
    for plan, state, override in itertools.product(PLANS, STATES, (None, "groq,gemini")):
        servers = FakeServers(**state)
        env = dict(ENV)
        if override:
            env["AGENTS_LLM_PLAN_" + task.upper().replace(".", "_")] = override
        r = router(servers, plans={**DEFAULT_PLANS, task: plan}, env=env)
        try:
            r.complete(LLMRequest(task=task, pii=True, messages=MSG))
        except PolicyViolation:
            pass
        except Exception as exc:  # the local model failing is fine; reaching the cloud is not
            assert "no route answered" in str(exc)
        assert set(servers.hosts()) <= {LOCAL}, (task, plan, state, override)


def test_the_default_plans_put_free_cloud_first_and_ollama_last():
    r = router(FakeServers())
    assert [x.name for x in r.resolve(REQ)] == ["groq", "gemini", "local"]
    assert set(default_routes("http://127.0.0.1:11434", "m")) == {"local", "groq", "gemini"}
