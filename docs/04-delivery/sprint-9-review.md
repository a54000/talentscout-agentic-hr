# Sprint 9 review: trust, evaluation gates, resilience and client pitches (UC-004)

| | |
|---|---|
| **Planned dates** | 2027-04-12 → 2027-04-23 |
| **Actual** | Finished 2026-12-04, about 18 weeks ahead of plan |
| **Goal** | Met. <br>• Every run's audit trail is hash-chained and checkable. <br>• One CI job gates prompt and agent changes on golden, hallucination and fairness evaluations. <br>• Model calls move to the next provider on 429/503 or a refused key, and PII stays local. <br>• Screening runs in parallel (3.8x at the default width). <br>• A business development lead can search the pool for a pitch, build an anonymised pack, and export it only after approval and a leak test. Drive planning gets counts. |
| **Points** | 29 of 29 committed |

## Delivered

| Story | Jira | Pts | PR | What it gives us |
|---|---|---|---|---|
| TS-E5-07 Tamper-evident audit trail | TS-59 | 3 | #122 | Each run event is chained by SHA-256 to the one before it. `GET /v1/runs/{id}/integrity` names the first broken link and checks that every graph step has its event |
| TS-E5-08 Evaluation gate in CI | TS-60 | 5 | #123 | One CI job replays recorded outputs: golden sets (requirement, audit, must-have, retrieval), the injection corpus, hallucination (an invented claim never survives grounding) and fairness (a 6-identity name swap gives identical prompts and outcomes) |
| TS-E6-01 Multi-provider fallback | TS-62 | 5 | #124 | Cooldowns in our router: 429/503 waits for `Retry-After`, a refused key is skipped for 10 minutes, an empty answer moves on, and the local model is never cooled. ADR-0010: LiteLLM evaluated and not added |
| TS-E6-02 Parallel screening fan-out | TS-63 | 3 | #125 | A bounded thread pool (default 4, at most 8), one tool session per candidate. 19.2 s → 5.1 s for 20 candidates with a 1 s stand-in model |
| TS-E9-04 Anonymisation leak test | TS-94 | 2 | #126 | Built before the packs. It scans for each pack candidate's name, email, phone, employer, CV file and record ref, and for any email, phone, link or photo. A hit blocks the export and is audited, with kinds and counts only |
| TS-E9-01 Pitch brief and trust-ranked search | TS-91 | 3 | #127 | The sourcing search for a pitch brief. Ranked by fit, then trust (a confirmed verification in the last 180 days, a clean audit), then relevance. A brief the pool cannot fill escalates with options |
| TS-E9-02 Anonymised pitch pack | TS-92 | 5 | #128 | Role, years, skills with CV evidence, notice and CTC bands, and city. Export needs an approval of exactly that content, runs the leak test again and is logged |
| TS-E9-03 Hiring-drive pool summary | TS-93 | 3 | #129 | Counts of available candidates by skill, experience band, location and notice band; no candidate listed |

## Measured

| What | Result |
|---|---|
| Pitch search (UC-001, 500 synthetic profiles) | Asking for 2: ready, 2 qualify. Asking for 10: all three strategies tried, still 2, so it escalates with notice as the bottleneck and options for the lead. Never padded |
| Pitch pack (50 synthetic profiles) | Built in 0.6 s. All 393 skills listed carry a CV quote; 0 leak-test hits; no role emptied |
| Leak test speed | 200-profile pack: 46 s with one regex per source, 2.9 s with the token n-gram index |
| Drive summary (UC-001; AWS, Terraform, Kubernetes; Gurgaon; 8+ years; notice up to 60 days) | 500 in the pool → 94 within the limits → 88 available. AWS 77, Terraform 76, Kubernetes 68; 59 with all three. Notice: immediate 25, up to 15 days 21, up to 30 days 19, up to 60 days 23 |
| Tests | Agents 453 (+9 needing MongoDB or the Mac; the MongoDB ones run in CI), web 29. 15 checks on every PR |

### Screening fan-out (TS-E6-02, NFR-5)

20 synthetic UC-001 candidates whose CVs miss some mandatory skills, so the model is asked about those skills. Source: `services/agents/scripts/screening_benchmark.py --simulate 1.0`, using a stand-in model that takes 1 s a call.

| Concurrency | Seconds | Speed-up | Model calls | Peak in flight |
|---|---|---|---|---|
| 1 (sequential) | 19.2 | 1.0x | 19 | 1 |
| 2 | 10.1 | 1.9x | 19 | 2 |
| **4 (default)** | **5.1** | **3.8x** | 19 | 4 |
| 8 (maximum) | 3.1 | 6.2x | 19 | 8 |

- **Bounded.** The number of model calls in flight never went above the setting (`AGENTS_SCREENING_CONCURRENCY`, default 4, capped at 8).
- **Same result.** The verdicts were identical at every width.
- **CPU fix.** Without a model, screening was CPU-bound in the ATS skill extractor (about 3 ms a call, called for every CV line and every skill), and threads gave little. Caching the extractor per text (`app/tools/parsers.py`) removed that cost.
- **Pending: real model on the Mac.** Ollama runs only `OLLAMA_NUM_PARALLEL` requests at once and queues the rest, so the real speed-up depends on that setting and on memory (llama3.1:8b on a 16 GB M2). To measure it:

  ```bash
  .venv/bin/python scripts/screening_benchmark.py --widths 1 2 4
  ```

## What we learned

1. **Pin what you don't import directly.** opentelemetry-api 1.46.0, pulled in without a pin, broke FastAPI's telemetry and failed CI on an unrelated PR. It is now pinned to 1.45.3 with a comment.
2. **Index identifiers once instead of matching each one.** A regex per source record made the leak test take 46 s on 200 profiles. A token n-gram index built once takes 2.9 s, matches only whole words ("Ram" does not match "Program"), and is easier to reason about.
3. **The leak test knows only the current employer.** CV job-history lines name past employers that the scan cannot know. Pack evidence therefore never uses a line with a year or "Present": a rule at build time, with the scan as the safety net.
4. **Approve the content, not the object.** An approval holds the SHA-256 of the pack's profiles, so a pack edited after approval cannot be exported on the old approval.
5. **Check test results before pushing.** Twice, a push followed a failing or unchecked run (a `;` in a chained command, then a test edited after `ruff check`). CI caught both; local checks now finish before any push.

## Open items for the PO

| Item | Where |
|---|---|
| **Langfuse smoke test on the Mac**: `cd services/agents && set -a && . ../../.env && set +a && .venv/bin/python scripts/trace_smoke.py` | LLD §8a |
| **Cloud key and fallback test**: add a Groq or Google AI Studio key with `ops/dev/env_add.sh`, then `.venv/bin/python scripts/llm_fallback_smoke.py --fail groq` | ADR-0010 |
| **Verification golden set**: `.venv/bin/python scripts/eval_verification.py --record --write-baseline` (the gate skips it until recorded) | `docs/05-quality/evaluation-gate.md` |
| **Screening on the real model**: set `OLLAMA_NUM_PARALLEL`, then `.venv/bin/python scripts/screening_benchmark.py --widths 1 2 4` | Above |
| Still open: the verification mailbox, the classifier baseline, DPDP sign-off, logins, the recruiter baseline (TS-E0-08) | Sprint 7 review |
| On the Mac: `git pull`, then `docker compose up -d --build` | Runbook |
