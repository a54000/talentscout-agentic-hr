# Sprint 9 plan: trust, evaluation gates, resilience and client pitches (UC-004)

| | |
|---|---|
| **Planned dates** | 2027-04-12 → 2027-04-23 (about 17 weeks ahead: work can start now; dates unchanged) |
| **Goal** | The audit trail is provably complete and tamper-evident. Every agent and prompt change is gated by golden, hallucination and fairness evaluations. Model calls survive a provider outage, and screening runs in parallel. A recruiter can pitch an anonymised, trust-ranked pool to a client without any identity leaking. |
| **Points** | 29 committed. Sprint 8 delivered 30 |
| **Why this sprint matters** | Before the pilot (Sprint 10), HR Guru needs to trust what the agents did (audit), know a change didn't make them worse (evaluation gate), and keep working when a free provider says no (fallback). UC-004 is the first use that faces clients. |

## Stories, in order

| # | Story | Jira | Pts | Notes |
|---|---|---|---|---|
| 1 | TS-E5-07 Tamper-evident audit trail | TS-59 | 3 | A hash chain per run over the audit events, a verification endpoint, and a completeness check: every graph step has its audit event |
| 2 | TS-E5-08 Evaluation gate in CI | TS-60 | 5 | One CI job runs the golden, hallucination and fairness (name-swap) evaluations on synthetic data when prompts or agents change. It brings together the gates that already exist (audit, retrieval, verification, injection) |
| 3 | TS-E6-01 Multi-provider fallback | TS-62 | 5 | A 429 from provider A goes to B, then to Ollama, and `pii=true` never reaches a cloud provider. **Decision to make in the story**: our router already does ordered fallback, so LiteLLM is added only if it brings something the router lacks (recorded in an ADR either way) |
| 4 | TS-E6-02 Parallel screening fan-out | TS-63 | 3 | Bounded concurrency for 20 candidates; time against sequential recorded in the review |
| 5 | TS-E9-04 Anonymisation leak test | TS-94 | 2 | Built first (the test before the feature): a scan for names, emails and phones from the source records that blocks the export |
| 6 | TS-E9-01 Pitch brief and trust-ranked search | TS-91 | 3 | Reuses the hybrid search and funnel. When fit is equal, a recent confirmed verification and a clean audit rank first. A brief the pool cannot fill escalates instead of padding |
| 7 | TS-E9-02 Anonymised pitch pack | TS-92 | 5 | Role, years, skills with evidence, notice band, CTC band and location. No name, phone, email, employer or photo. Export needs approval and is logged |
| 8 | TS-E9-03 Hiring-drive pool summary | TS-93 | 3 | Available counts by skill, experience band, location and notice |

## How the main stories will be built

- **Audit chain (TS-E5-07):** each event stores the hash of the one before it in the same run, and the endpoint walks the chain. Events stay metadata only.
- **Evaluation gate (TS-E5-08):** recorded model outputs replayed in CI, the same pattern as the audit, retrieval and verification sets. A name-swap set checks that changing a candidate's name (gender, region, religion signals) does not change the score.
- **Pitch packs (TS-E9-*):** profiles are built from fields that are already anonymised (bands, not values). The leak test runs on every pack, and a pack that fails is never exported (BR-12).

## Risks and decisions

| Risk or decision | Mitigation |
|---|---|
| Fairness evaluation needs a model run to mean anything | Name-swap outputs are recorded on the Mac like the other sets. CI replays them, and the rules that decide are already deterministic |
| Free-tier providers rate-limit during a demo | Fallback chain ends at the local model; the PII rule keeps sensitive calls local whatever happens |
| A pitch pack leaks an identity through a rare skill or employer combination | No employer at all; skills only with evidence; the leak test also checks quasi-identifiers named in FR-PIT-6 |

## What is needed from you (PO) before or during Sprint 9

1. The two Mac items from the Sprint 8 review: retrieval vectors and the Langfuse smoke test.
2. A cloud model key (Groq or Google AI Studio) for TS-E6-01's fallback test, via `ops/dev/env_add.sh`.
3. Still open: the verification mailbox, the classifier baseline, DPDP sign-off, logins, the recruiter baseline (TS-E0-08).
