"""LLM router v0 (TS-E1-03, ADR-0004): every model call goes through here.

Each request says what it is for (`task`) and whether it carries personal data (`pii`).
- pii=True: only local routes (Ollama on this machine). If the plan for the task names a cloud
  route, the router raises PolicyViolation instead of quietly re-routing: a misconfigured plan
  must fail loudly. This is a release-blocking test (BR-4, NFR-3).
- pii=False: the plan's routes in order (free cloud tiers first), then the local model as the
  last fallback. 429, 5xx, timeouts and connection errors move to the next route (NFR-4).
- Embeddings (`embed`, TS-E2-02) are always local: CV text is personal data even after masking,
  so a plan that names a cloud route for an embedding task is a PolicyViolation.
- TS-E5-02 (NFR-2, NFR-3): tasks in the candidate-data families (CANDIDATE_TASKS) must say pii=True,
  or the router refuses them (a mislabelled call can never reach the cloud); and every message bound
  for a cloud route is masked first: emails and phone numbers become [email] and [phone] (a JD can
  contain "send CVs to ..."). Only the number of masked items is logged.
- TS-E6-01 (NFR-4, ADR-0010): a cloud route that answers 429 or 503 cools down for its
  `Retry-After` (capped at MAX_COOLDOWN_S; COOLDOWN_S when absent) and is skipped until then, so a
  rate-limited free tier is not hit again on every call. A cloud route whose key is refused
  (401/403) or that answers with something that is not a completion moves on to the next route
  too; a refused key cools down for KEY_COOLDOWN_S. A 400 is our bug and still raises. The local
  model is never cooled down: it is the last resort.
Logs carry the task, route, token counts and latency only: never prompt or response text.
"""

from __future__ import annotations

import dataclasses
import logging
import os
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import urlparse

import httpx

log = logging.getLogger("llm-router")

Kind = Literal["local", "cloud"]
# A "local" route must point at this machine (or the Docker host), so a typo in a URL cannot
# turn the local route into a cloud one.
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "host.docker.internal", "ollama"}
RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}
COOLDOWN_STATUS = {429, 503}  # the provider asks us to wait
KEY_REFUSED = {401, 403}  # a cloud key that is wrong, expired or out of quota: try the next provider
COOLDOWN_S, MAX_COOLDOWN_S, KEY_COOLDOWN_S = 30.0, 300.0, 600.0
# Task families that always carry candidate data: local model only, whatever the caller says.
CANDIDATE_TASKS = ("audit.", "cv.", "reply.", "screening.", "verification.")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"(?<!\w)\+?\d[\d\s().-]{7,}\d(?!\d)")


def mask_for_cloud(text: str) -> tuple[str, int]:
    """Emails and phone numbers out of anything bound for a cloud model. Returns (text, count)."""
    text, emails = _EMAIL.subn("[email]", text)
    phones = 0

    def phone(m: re.Match[str]) -> str:  # at least 10 digits: a phone, not a date or an amount
        nonlocal phones
        if sum(c.isdigit() for c in m.group()) < 10:
            return m.group()
        phones += 1
        return "[phone]"

    return _PHONE.sub(phone, text), emails + phones


class PolicyViolation(RuntimeError):
    """A request would send personal data to a cloud model, or a local route is not local."""


class AllRoutesFailed(RuntimeError):
    pass


class ModelUnavailable(RuntimeError):
    """TS-E6-07: a run step needed a model and no route answered. The run pauses (like a tool server
    outage) instead of going on without the step's results; `retry_run` continues it."""


@dataclass(frozen=True)
class Route:
    name: str
    kind: Kind
    api: Literal["ollama", "openai"]  # Ollama /api/chat, or an OpenAI-compatible /chat/completions
    base_url: str
    model: str
    api_key_env: str | None = None  # name of the environment variable, never the key itself
    timeout_s: float = 120.0

    def __post_init__(self) -> None:
        host = (urlparse(self.base_url).hostname or "").lower()
        if self.kind == "local" and host not in LOCAL_HOSTS:
            raise PolicyViolation(f"route {self.name!r} is marked local but points at {host!r}")
        if self.kind == "cloud" and host in LOCAL_HOSTS:
            raise ValueError(f"route {self.name!r} is marked cloud but points at this machine")


@dataclass
class LLMRequest:
    task: str  # e.g. "requirement.analyse", "audit.evidence"
    pii: bool  # True if any part of the prompt holds candidate data
    messages: list[dict[str, str]]  # [{"role": "system"|"user"|"assistant", "content": "..."}]
    json_output: bool = False
    temperature: float = 0.0
    max_tokens: int = 1024


@dataclass
class LLMResult:
    text: str
    route: str
    model: str
    tokens_in: int
    tokens_out: int
    latency_s: float
    attempts: list[str] = field(default_factory=list)  # routes tried, with why they were skipped


@dataclass
class EmbedResult:
    vectors: list[list[float]]
    route: str
    model: str
    tokens_in: int
    latency_s: float


def default_routes(ollama_url: str, local_model: str) -> dict[str, Route]:
    return {
        "local": Route("local", "local", "ollama", ollama_url, local_model, timeout_s=300.0),
        "groq": Route(
            "groq",
            "cloud",
            "openai",
            "https://api.groq.com/openai/v1",
            "llama-3.3-70b-versatile",
            "GROQ_API_KEY",
        ),
        "gemini": Route(
            "gemini",
            "cloud",
            "openai",
            "https://generativelanguage.googleapis.com/v1beta/openai",
            "gemini-2.5-flash",
            "GEMINI_API_KEY",
        ),
    }


# Which routes each task tries, in order. Tasks not listed use "default". The local route is always
# appended as the last fallback for pii=False. Override with AGENTS_LLM_PLAN_<TASK> (dots become
# underscores), for example AGENTS_LLM_PLAN_REQUIREMENT_ANALYSE="local".
DEFAULT_PLANS: dict[str, list[str]] = {
    "default": ["groq", "gemini"],
    "requirement.analyse": ["groq", "gemini"],  # a JD holds no candidate data
    "audit.evidence": ["local"],  # always candidate data
    "audit.extract": ["local"],  # CV facts for the detail-accuracy check (TS-E7-01)
    "reply.classify": ["local"],
    "cv.embed": ["local"],  # CV chunks (TS-E2-02): local only, enforced in Router.embed
    "memory.embed": ["local"],  # recruiter feedback notes (TS-E4-05): local only
}


def _retry_after(response: httpx.Response) -> float:
    try:
        return float(response.headers.get("retry-after", COOLDOWN_S))
    except ValueError:  # an HTTP date: not worth parsing for a free tier
        return COOLDOWN_S


class Router:
    def __init__(
        self,
        routes: dict[str, Route],
        plans: dict[str, list[str]] | None = None,
        client: httpx.Client | None = None,
        env: dict[str, str] | None = None,
    ) -> None:
        self.routes = routes
        self.plans = dict(DEFAULT_PLANS if plans is None else plans)
        self.env = os.environ if env is None else env
        self.client = client or httpx.Client()
        for task, plan in self.plans.items():
            unknown = [r for r in plan if r not in routes]
            if unknown:
                raise ValueError(f"plan {task!r} names unknown routes {unknown}")
        if not any(r.kind == "local" for r in routes.values()):
            raise ValueError("at least one local route is required")
        self._cooling: dict[str, float] = {}  # cloud route -> monotonic time it may be tried again
        self._lock = threading.Lock()
        self.clock = time.monotonic

    def cooling(self) -> dict[str, float]:
        """Cloud routes being skipped, with the seconds left (for health checks and tests)."""
        now = self.clock()
        with self._lock:
            return {n: round(t - now, 1) for n, t in self._cooling.items() if t > now}

    def _cool(self, route: Route, seconds: float, cap: float = MAX_COOLDOWN_S) -> None:
        if route.kind == "local":
            return
        with self._lock:
            self._cooling[route.name] = self.clock() + min(max(seconds, 1.0), cap)

    def plan_for(self, task: str) -> list[Route]:
        override = self.env.get("AGENTS_LLM_PLAN_" + task.upper().replace(".", "_"))
        names = [n.strip() for n in override.split(",") if n.strip()] if override else None
        names = names or self.plans.get(task) or self.plans.get("default", [])
        unknown = [n for n in names if n not in self.routes]
        if unknown:
            raise ValueError(f"plan for {task!r} names unknown routes {unknown}")
        return [self.routes[n] for n in names]

    def resolve(self, request: LLMRequest) -> list[Route]:
        """The routes this request may use, in order. Raises PolicyViolation for PII + cloud."""
        if request.task.startswith(CANDIDATE_TASKS) and not request.pii:
            raise PolicyViolation(
                f"task {request.task!r} carries candidate data and must be sent with pii=True"
            )
        plan = self.plan_for(request.task)
        if request.pii:
            cloud = [r.name for r in plan if r.kind == "cloud"]
            if cloud:
                raise PolicyViolation(
                    f"task {request.task!r} carries personal data but its plan includes cloud routes {cloud}"
                )
            return plan or [r for r in self.routes.values() if r.kind == "local"]
        local = [r for r in self.routes.values() if r.kind == "local" and r not in plan]
        return plan + local

    def complete(self, request: LLMRequest) -> LLMResult:
        attempts: list[str] = []
        cooling = self.cooling()
        for route in self.resolve(request):
            # Second check right before sending: nothing with PII leaves on a cloud route.
            if request.pii and route.kind != "local":
                raise PolicyViolation(f"refusing to send personal data to {route.name!r}")
            if route.name in cooling:
                attempts.append(f"{route.name}: cooling down ({cooling[route.name]:g}s)")
                continue
            key = None
            if route.api_key_env:
                key = self.env.get(route.api_key_env)
                if not key:
                    attempts.append(f"{route.name}: no API key")
                    continue
            started = time.monotonic()
            outgoing = request
            if route.kind != "local":  # TS-E5-02: no email or phone number leaves for the cloud
                masked, n = [], 0
                for m in request.messages:
                    content, k = mask_for_cloud(m.get("content", ""))
                    masked.append({**m, "content": content})
                    n += k
                if n:
                    log.info("llm task=%s route=%s masked=%d", request.task, route.name, n)
                    outgoing = dataclasses.replace(request, messages=masked)  # same pii label and task
            try:
                text, tokens_in, tokens_out = self._call(route, outgoing, key)
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                if status in COOLDOWN_STATUS:
                    self._cool(route, _retry_after(exc.response))
                if status in RETRYABLE_STATUS:
                    attempts.append(f"{route.name}: HTTP {status}")
                    continue
                if status in KEY_REFUSED and route.kind == "cloud":
                    self._cool(route, KEY_COOLDOWN_S, cap=KEY_COOLDOWN_S)
                    attempts.append(f"{route.name}: HTTP {status} (key refused)")
                    continue
                raise
            except httpx.TransportError as exc:  # timeouts, refused connections
                attempts.append(f"{route.name}: {type(exc).__name__}")
                continue
            except (KeyError, IndexError, TypeError, ValueError) as exc:  # 200, but not a completion
                if route.kind != "cloud":
                    raise
                attempts.append(f"{route.name}: bad response ({type(exc).__name__})")
                continue
            result = LLMResult(
                text,
                route.name,
                route.model,
                tokens_in,
                tokens_out,
                round(time.monotonic() - started, 3),
                attempts,
            )
            log.info(
                "llm task=%s pii=%s route=%s model=%s in=%d out=%d s=%.2f skipped=%s",
                request.task,
                request.pii,
                route.name,
                route.model,
                tokens_in,
                tokens_out,
                result.latency_s,
                attempts,
            )
            return result
        raise AllRoutesFailed(f"no route answered task {request.task!r}: {attempts}")

    def embed(self, task: str, texts: list[str], model: str) -> EmbedResult:
        """Embed texts with a local Ollama model. Never a cloud route, whatever the plan says."""
        plan = self.plan_for(task)
        cloud = [r.name for r in plan if r.kind != "local"]
        if cloud:
            raise PolicyViolation(f"embedding task {task!r} may not use cloud routes {cloud}")
        attempts: list[str] = []
        for route in plan or [r for r in self.routes.values() if r.kind == "local"]:
            if route.kind != "local" or route.api != "ollama":  # second check right before sending
                raise PolicyViolation(f"refusing to embed with {route.name!r}")
            started = time.monotonic()
            try:
                res = self.client.post(
                    f"{route.base_url.rstrip('/')}/api/embed",
                    json={"model": model, "input": texts},
                    timeout=route.timeout_s,
                )
                res.raise_for_status()
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code in RETRYABLE_STATUS:
                    attempts.append(f"{route.name}: HTTP {exc.response.status_code}")
                    continue
                raise
            except httpx.TransportError as exc:
                attempts.append(f"{route.name}: {type(exc).__name__}")
                continue
            data = res.json()
            vectors = data.get("embeddings") or []
            if len(vectors) != len(texts):
                raise ValueError(f"{route.name}: {len(vectors)} embeddings for {len(texts)} texts")
            result = EmbedResult(vectors, route.name, model, data.get("prompt_eval_count", 0),
                                 round(time.monotonic() - started, 3))  # fmt: skip
            log.info("embed task=%s route=%s model=%s n=%d in=%d s=%.2f", task, route.name, model,
                     len(texts), result.tokens_in, result.latency_s)  # fmt: skip
            return result
        raise AllRoutesFailed(f"no local route answered embedding task {task!r}: {attempts}")

    def _call(self, route: Route, req: LLMRequest, key: str | None) -> tuple[str, int, int]:
        if route.api == "ollama":
            body: dict = {
                "model": route.model,
                "messages": req.messages,
                "stream": False,
                "options": {"temperature": req.temperature, "num_predict": req.max_tokens},
            }
            if req.json_output:
                body["format"] = "json"
            res = self.client.post(
                f"{route.base_url.rstrip('/')}/api/chat", json=body, timeout=route.timeout_s
            )
            res.raise_for_status()
            data = res.json()
            return data["message"]["content"], data.get("prompt_eval_count", 0), data.get("eval_count", 0)
        body = {
            "model": route.model,
            "messages": req.messages,
            "temperature": req.temperature,
            "max_tokens": req.max_tokens,
        }
        if req.json_output:
            body["response_format"] = {"type": "json_object"}
        res = self.client.post(
            f"{route.base_url.rstrip('/')}/chat/completions",
            json=body,
            headers={"Authorization": f"Bearer {key}"},
            timeout=route.timeout_s,
        )
        res.raise_for_status()
        data = res.json()
        usage = data.get("usage") or {}
        content = data["choices"][0]["message"]["content"]
        if not isinstance(content, str):  # e.g. a safety block: no text came back
            raise ValueError("no text in the completion")
        return (
            content,
            usage.get("prompt_tokens", 0),
            usage.get("completion_tokens", 0),
        )


def router_from_settings() -> Router:
    from app.config import get_settings

    s = get_settings()
    return Router(default_routes(s.ollama_url, s.local_model))
