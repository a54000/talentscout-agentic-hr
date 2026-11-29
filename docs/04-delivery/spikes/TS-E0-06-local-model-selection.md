# Spike TS-E0-06: Local model selection (MacBook M2, 16 GB)

**Question:** which local model is good enough for JD and resume extraction and evidence checking, and fast enough on an M2 with 16 GB?

**Timebox:** 1 day.

| Candidate | Size (Q4) | Why |
|---|---|---|
| `qwen3:8b` | ~5 GB | Strong structured output and tool calling at 8B |
| `llama3.1:8b` | ~5 GB | Widely used baseline |
| `gemma3:4b` (or similar 3–4B) | ~3 GB | Fallback if RAM is tight |

**Method** (automated by [`scripts/model_spike/model_spike.py`](../../../scripts/model_spike/model_spike.py), using the 5 labelled synthetic JDs in [`jds.json`](../../../scripts/model_spike/jds.json)):

1. Install [Ollama](https://ollama.com) on the Mac and start it. **Quit Docker Desktop.** Then run the script, which downloads each model the first time (about 3–5 GB each):

```bash
python3 scripts/model_spike/model_spike.py --runs 2 --label "Docker stopped" --report docs/04-delivery/spikes/TS-E0-06-results.md
```

2. The script records, per model: valid JSON rate, must-have recall and precision against the labels, experience and location accuracy, tokens/sec, seconds per JD, and the model's memory. Also watch **Memory Pressure** in Activity Monitor: it should stay green.
3. Start Docker with the live ATS (`docker compose up -d ats ats-worker ats-db`) and run the best model again, to check there's enough RAM next to the ATS:

```bash
python3 scripts/model_spike/model_spike.py --models <best model> --label "Docker running" --report docs/04-delivery/spikes/TS-E0-06-results.md
```

**Decision rule:** take the model with the highest must-have recall among those with ≥ 95% valid JSON that keep Memory Pressure green with Docker running. On a tie, take the faster one. If none reaches 80% recall, try `qwen3:14b` only if RAM allows; otherwise keep the deterministic parser and revisit.

**Results** (run by the PO on 2026-11-29 on the MacBook M2 16 GB, Ollama 0.40.19, **with Docker and the live ATS running**, 5 synthetic JDs × 1; Memory Pressure 24% free, model fully on the GPU):

| Model | Valid JSON | Must-have recall | Precision | Experience | Location | Tokens/sec | s per JD | Model RAM |
|---|---|---|---|---|---|---|---|---|
| qwen3:8b | 2/2, then **timed out** on JD-3 (> 10 min) | 100% on JD-1, JD-2 | | | | 15–16 | 35, 66 | 5.3 GB |
| **llama3.1:8b** | **100%** | **100%** | 93% | 100% | 100% | 18 | **5.6** | 5.0 GB |
| gemma3:4b | 100% | 96% (missed Snowflake in "Snowflake or BigQuery") | 100% | 100% | 100% | 27 | 4.0 | 2.3 GB |

Observations:
- **qwen3:8b** spends most of its time in its "thinking" mode before answering; time grew per JD until one ran past the 10-minute limit. `think: false` might rescue it, but a configuration we must never forget is a risk.
- **llama3.1:8b** found every mandatory skill in every JD. Its extra skills (precision 93%) are handled downstream: the Requirement agent keeps a must-have only if the JD mentions it (TS-E1-04).
- **gemma3:4b** is the fastest and smallest, with one miss on an either/or skill.

**Decision (2026-11-29):** by the decision rule above, **`llama3.1:8b`** is the default local model (`AGENTS_LOCAL_MODEL`). `gemma3:4b` is the fallback if memory gets tight. `qwen3:8b` is dropped. Recorded in ADR-0004. To confirm with the agent (TS-E1-04 eval, 10 golden JDs) and the golden JD set (TS-E1-07); revisit if recall drops below 95% there.
