# Performance and resilience (TS-E6-07, NFR-4, NFR-5)

Measured on synthetic data only: the UC-001 set (500 fictional candidates) plus 49,500 synthetic filler profiles, 50,000 in all, on the local atlas container. The live ATS was never touched.

**How to run it again**

- `services/agents/scripts/drill_resilience.py --uri <local atlas> [--pool 49500] [--load 100]` runs the drills and the agents-side load check. It refuses any MongoDB that is not on this machine.
- CI runs the drills on every PR, on the 500-profile set and without load.
- `ops/perf/run_k6.sh` runs the product API load test with k6 on the Mac. It refuses any host that is not this machine. See [k6 on the Mac](#k6-on-the-mac).

## Results (2026-12-05, cloud container, 50,000 profiles)

### Resilience drills (NFR-4): all passed

The drills run the real services as separate processes: the agents service, the MCP tool server, and a stand-in for the local model.

| Drill | What happened | Result |
|---|---|---|
| **Agents process killed mid-run** (SIGKILL after the first step finished) | The process was restarted in 0.9 s. The run resumed **from its checkpoint**, and no finished step was redone. It reached the gate 10.7 s after the kill. The event chain is intact (35 events, TS-E5-07) | Pass |
| **MCP tool server down during a run** | The run **paused** with its checkpoint. Once the server was back, the retry finished it, 12.4 s after the outage. Chain intact | Pass |
| **Local model down for a whole run** | Search fell back to keyword search and said so in the run's observations. The run still reached the gate. Chain intact | Pass |

**Found and fixed by the drills**

1. **A run could execute twice after a restart.** When the agents service starts, it resumes interrupted runs in a background thread. That thread also picked up a run started on the new process while it was still looking. The run then ran twice, and its event log hit duplicate keys. Recovery now resumes only runs created before the process started (`recover_runs(started_before=…)`, with a test).
2. **Screening with the model down dropped every candidate.** Each candidate was marked "could not be screened" and the run went on with nobody qualified. Screening now raises `ModelUnavailable` and the run **pauses**, the same as for a tool server outage. A retry screens them once the model is back (`tests/test_resilience.py`).

**Cloud model outages.** Cloud models never receive candidate data, so a run's steps use only the local model. The fallback from Groq to Gemini to local, for requirement analysis, is covered by `tests/test_llm_fallback.py`. A live check with real keys is still open on the Mac (Sprint 9 review).

### Load (NFR-5)

100 requests per row.

| Endpoint | Concurrency | p50 | p95 | Target p95 | Met |
|---|---|---|---|---|---|
| `GET /health` | 8 | 8 ms | 16 ms | 300 ms | yes |
| `GET /v1/runs?status=awaiting_approval` | 8 | 14 ms | 22 ms | 300 ms | yes |
| `GET /v1/dashboard/summary` | 8 | 84 ms | 105 ms | 300 ms | yes |
| `POST /v1/pitches/search`, 50k profiles | 1 (one recruiter) | 770 ms | 901 ms | 1 s | yes |
| `POST /v1/pitches/search`, 50k profiles | 8 at once | 5.9 s | **6.8 s** | 1 s | **no: gap** |

Sprint 8 also measured the core hybrid search alone on 50k profiles (`scripts/bench_search.py`): p95 244 ms with typical filters and 475 ms with loose ones.

**The gap: pitch search under concurrent load.** One pitch search on 50k profiles takes about 0.75 s. Each search does three things:

- It loads the filter fields of the whole pool (0.12 s).
- It checks every profile against the brief in Python.
- It runs the vector and keyword searches without a pre-filter, because a loose brief leaves most of the pool eligible.

All of this runs in the MCP tool server, which is one Python process. Eight searches at once therefore queue behind each other: 8 × 0.75 s ≈ 6 s.

For the pilot (a few recruiters, pitch search used now and then), one search at a time meets the target. Options if more is needed, in order of effort:

1. Run the MCP tool server with several worker processes. It holds no state between calls.
2. Cache the pool's filter fields for a short time (they change only when the ATS sync runs).
3. Move the eligibility filter into MongoDB, so Python sees only eligible profiles.

**Not measured here**

- Query embedding by the real local model: about 20–60 ms on the Mac (reported by the model-call events). The stand-in answers at once.
- A full run with the real model: the run p95 ≤ 5 min target. It depends on the Mac's model speed, so it comes from the screening benchmark (`scripts/screening_benchmark.py`), which is still open on the Mac.

## k6 on the Mac

The product API's non-AI endpoints, through the local stack:

- `/health`
- `/requirements`
- `/runs?status=awaiting_approval`
- `/audits/queue`
- `/metrics/agents`

The test runs 8 virtual users for 60 s. The thresholds are p95 < 300 ms and fewer than 1% errors.

1. Install k6: `brew install k6`.
2. Use a synthetic user on the local stack and add its password with `ops/dev/env_add.sh K6_PASSWORD`. Set `K6_EMAIL` if it is not `lead@example.com`.
3. Raise the API's rate limit for this run only: `API_RATE_LIMIT_PER_MINUTE=100000 docker compose up -d api`. The default is 120 requests a minute per client; `run_k6.sh` checks it first.
4. Run `ops/perf/run_k6.sh`. The summary goes to `ops/perf/results/` (git-ignored, timings only).
5. Restart the API without the variable: `docker compose up -d api`.
