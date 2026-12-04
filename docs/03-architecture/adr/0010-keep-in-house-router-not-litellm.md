# ADR-0010: Keep the in-house model router; do not add LiteLLM

- **Status:** Accepted
- **Date:** 2026-12-04
- **Deciders:** Architect, Tech Lead
- **Story:** TS-E6-01 (Jira TS-62). Amends ADR-0004 ("LiteLLM from Sprint 6").

## Context
ADR-0004 planned to replace the thin Sprint 1 router with LiteLLM in Sprint 6. TS-E6-01 needs the following:

- A 429 from provider A goes to provider B, then to Ollama.
- `pii=true` never reaches a cloud provider.

By Sprint 9 the in-house router (`services/agents/app/llm/router.py`, about 350 lines) already has:

- ordered fallback per task;
- the PII policy (refusal, not re-routing, checked twice);
- the candidate-task families that must be `pii=true`;
- email and phone masking for cloud routes;
- local-only embeddings;
- logs and audit events that never hold prompt text.

The comparison:

| Need | In-house router | LiteLLM |
|---|---|---|
| Ordered fallback on 429/5xx/timeouts | Yes (since TS-E1-03) | Yes |
| Cooldown of a rate-limited provider | Added here: `Retry-After`, capped at 300 s | Yes |
| Refused key or malformed reply moves on | Added here | Yes |
| `pii=true` refused for cloud routes, checked again before sending | Yes; release-blocking tests | No. It has to be built around LiteLLM in our code anyway |
| Masking emails and phones for cloud routes | Yes | No (needs a guardrail plugin or our code) |
| Providers | Ollama and OpenAI-compatible (Groq, Gemini) | 100+ |
| Spend and budget tracking, virtual keys, proxy UI | No | Yes |
| Footprint | httpx only | A large, fast-moving dependency tree. The proxy mode adds another service that holds every provider key |

## Decision
Keep the in-house router, and close the gaps TS-E6-01 found in it:

- **Cooldown.** A cloud route that answers 429 or 503 is skipped for its `Retry-After`: 30 s when the header is absent, never more than 300 s.
- **Refused key.** A 401 or 403 from a cloud route moves on, and the route cools down for 600 s.
- **Not a completion.** A 200 that holds no completion (for example a safety block with no text) moves on.
- **Bad request.** A 400 still raises, because it means our request is wrong.
- **Local model.** Ollama is never cooled down; it is the last resort.

LiteLLM is not added.

## Consequences
- The PII policy stays in one place that we test on every PR (`tests/test_llm_router.py` and `tests/test_llm_fallback.py`). The fallback test covers every task, plan, plan override and provider failure state, and checks that a `pii=true` call never reaches a cloud host.
- No new runtime dependency, and no extra service that holds keys.
- Adding a provider that is not OpenAI-compatible means writing a small adapter in `Router._call`.
- Cooldowns are kept per process. With several workers, each one learns a 429 on its own, which is acceptable at pilot volume.

## Revisit when
- We need more than three providers, or a provider that is not OpenAI-compatible (for example the Anthropic API for a paid tier).
- We need spend or budget tracking per team or key.
- We run several agent workers and must share rate-limit state across them.

In any of these cases, LiteLLM would go *behind* `Router.complete`, so the PII refusal and masking still run first.
