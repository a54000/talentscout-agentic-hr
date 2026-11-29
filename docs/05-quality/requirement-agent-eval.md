# Requirement agent evaluation (TS-E1-04)

Real-model evaluation of the Requirement agent on the 10 golden JDs (`services/agents/tests/data/golden_jds.json`, synthetic), run by the PO on the MacBook M2 16 GB with the live ATS running in Docker. Model `llama3.1:8b` (TS-E0-06), route `local`, command:

```bash
AGENTS_LOCAL_MODEL=llama3.1:8b AGENTS_LLM_PLAN_REQUIREMENT_ANALYSE=local .venv/bin/python scripts/eval_requirement_agent.py
```

## Results (2026-11-29)

| | Run 1 (before PR #39) | Run 2 (with PR #39) |
|---|---|---|
| Schema-valid | 8/10 (JD-4, JD-7 `needs_human` after 3 tries) | **10/10, all on the first try** |
| Mean must-have recall | 65%¹ | **100%** |
| UC-001 recall (target 100%) | 100% | **100%** |
| Extra must-haves | 13 (glued names like "PostgreSQL and Kafka", "IDS, IPS and SIEM") | 3 |
| Seconds per JD | 35–195 | 23–41 |

¹ Partly exact-name scoring (`REST` vs `REST API`); run 2 uses the same matching as the model spike.

**What PR #39 changed:** value slips fixed before validation (seniority synonyms, questions as strings, number strings, work mode), joined skill names split, parser skills added back only when clean, and spike-style scoring in the eval.

**Remaining extras (for TS-E1-07):**
- `Warehouse Operations` (JD-3, from "cloud data warehouse"): an alias match to tighten.
- `Mm` (JD-5, "integration with SD/MM"): real but secondary.
- `Switching` (JD-10): "Cisco routing and switching" split into two; keep such phrases whole.

**Acceptance criteria (TS-E1-04):** output validates for UC-001 and the 9 other golden JDs and lists all 7 UC-001 mandatory skills: met. Repair at most 2 times, then `needs_human`: met (unit tests; run 1 showed it on real failures). Injection JD: behaviour and schema unchanged: met (JD-10 contains an injection; unit tests).
