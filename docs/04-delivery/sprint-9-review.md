# Sprint 9 review (in progress)

This file is filled in as stories close. The full review (delivered, learned, open items) is written at the end of the sprint.

## Measured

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
