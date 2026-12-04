# ADR-0004: Zero-cost model routing with PII-aware policy

- **Status:** Accepted
- **Date:** 2026-11-27

## Context
- Cash budget is $0 (D-01).
- Claude Pro and ChatGPT Plus subscriptions do not include API access, so they are used for **development** only (Claude Code, Codex), not at runtime.
- Free cloud tiers have rate limits and may use inputs to improve the provider's products.
- Hardware: MacBook M2, 16 GB unified memory.

## Decision
- All model calls go through a router (a thin in-house router from Sprint 1; ADR-0010 keeps it and does not add LiteLLM).
- Every request carries `task` and `pii` tags.
- `pii=true` → **local Ollama only** (8B-class instruct model, Q4 quantised, about 5–6 GB RAM; `llama3.1:8b` since 2026-11-29). The router raises an error if a cloud route is selected. This is a release-blocking unit test.
- `pii=false` → free cloud tiers in priority order (configurable), then Ollama as the last fallback.
- Embeddings are always local (`nomic-embed-text`, 768-dim).
- Ollama runs natively on macOS, not in Docker, to use the Metal GPU.

## Consequences
- (+) $0 cash. PII stays on HR Guru hardware. The routing policy itself is a showcase feature.
- (−) Local 8B models are weaker at complex reasoning. Mitigation: keep PII-bearing tasks narrow (extraction, evidence checks); planning works on masked summaries.
- (−) 16 GB RAM is shared with Docker. Mitigation: run one LLM at a time, set `OLLAMA_MAX_LOADED_MODELS=1`, and cap Docker at 6 GB.
- The model choice is confirmed by spike TS-E0-06 (quality and tokens/sec on golden JDs).

## Addendum 2026-11-29: local model chosen (TS-E0-06)
- **Default local model: `llama3.1:8b`** (Q4, 5.0 GB). On 5 synthetic JDs with the live ATS running in Docker: 100% valid JSON, **100% must-have recall**, 93% precision, 100% experience and location, 5.6 s per JD, fully on the M2 GPU with 24% memory free.
- **Fallback: `gemma3:4b`** (2.3 GB, 4.0 s per JD, 96% recall) if memory gets tight.
- **Dropped: `qwen3:8b`.** Its thinking mode made answers slow (35–66 s) and one JD timed out after 10 minutes.
- Set by `AGENTS_LOCAL_MODEL`; no code change to switch. Details: [spike results](../../04-delivery/spikes/TS-E0-06-local-model-selection.md).
