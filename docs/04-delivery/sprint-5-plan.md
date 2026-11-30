# Sprint 5 plan: audit quality and verification groundwork

| | |
|---|---|
| **Planned dates** | 2027-02-15 → 2027-02-26 (about 9 weeks ahead: work can start now; dates unchanged) |
| **Goal** | Audit flags are evidence-checked and measured, leads approve agent results through a real gate, privacy is enforced end to end, and the WhatsApp relay and opt-out registry are ready for candidate verification (UC-003). |
| **Points** | 29 (27 left after TS-E7-06 moved to Sprint 4, plus the new TS-E7-07); Sprint 4 delivered 32 |
| **Why this sprint matters** | The audit is live from 2026-12-01, so its quality comes first (TS-E7-07, TS-E3-04). Verification (UC-003, Sprints 6–7) contacts candidates, which needs the relay hardened, opt-outs honoured on every channel and an approval gate before anything is sent (ADR-0008, BR-5, BR-10). |

## Stories, in order

| # | Story | Jira | Pts | Depends on | Why this position |
|---|---|---|---|---|---|
| 1 | TS-E7-07 Must-have golden cases: skills in other words or missing | TS-100 | 2 | TS-E7-06 | Measures the model's part of the must-have check before real flags appear |
| 2 | TS-E5-02 PII masking and local-only routing enforcement | TS-54 | 3 | — | One test suite that proves no candidate email, phone or name reaches any cloud-bound prompt, across every agent |
| 3 | TS-E3-04 Quality agent evidence verification | TS-45 | 5 | TS-E3-03 | A second check on every quote before a flag reaches a lead; fabricated quotes removed |
| 4 | TS-E3-06 Human approval gate for shortlist and escalation | TS-47 | 6 | TS-E3-01 | `interrupt()` in the graph, persistent checkpoints, approval records; the same gate later guards verification messages |
| 5 | TS-E1-09 Reminders for open clarification questions | TS-99 | 2 | TS-E1-05 | Small; keeps briefs from staying vague |
| 6 | TS-E8-01 Harden the WhatsApp relay and add inbound messages | TS-83 | 5 | — | Verification needs replies; fixes the relay's CodeQL log-injection alerts |
| 7 | TS-E8-02 Opt-out and contact-consent registry | TS-84 | 3 | TS-E8-01 | STOP on any channel stops every channel (BR-10), before the first message |
| 8 | TS-E3-05 Live run view over SSE | TS-46 | 3 | TS-E3-01 | First slip candidate: useful for UC-001 runs, not needed for the audit or verification |

## How the main stories will be built

- **TS-E7-07:** add labelled synthetic CVs where a mandatory skill appears only in other words ("container orchestration", "IaC with HCL") or is absent; score met / unknown / not_met per skill; the PO records `llama3.1:8b` replies once on the Mac (about 5 minutes); CI replays them.
- **TS-E3-04:** for every `met` and every `mismatch`, re-check that the quote is in the CV text and supports the claim (rules first; the local model only for "does this quote support this skill?"); unsupported evidence is removed and the flag becomes `unknown`. Tested with fabricated quotes.
- **TS-E3-06:** the approval node calls `interrupt()`; runs pause in `awaiting_approval` with a MongoDB checkpointer, so a lead can decide hours later and a restart loses nothing; decisions are stored with user and time; only leads and admins in scope can decide.
- **TS-E8-01 / TS-E8-02:** the relay refuses to start without a token and exposes inbound messages through an authenticated endpoint; an opt-out registry checked before every draft and send; one confirmation per STOP.

## Risks

| Risk | Mitigation |
|---|---|
| The model's must-have accuracy on real CV wording turns out low | TS-E7-07 measures it first; unknown (never met) is the safe default; leads decide |
| The unofficial WhatsApp library gets the number restricted (R-17) | Internal messages only until UC-003; approved batches with caps; email fallback |
| Persistent checkpoints add a new MongoDB collection and load | Small documents; retention per run; covered by the local-stack and MongoDB tests |

## What is needed from you (PO) during Sprint 5

1. After TS-E7-07: one 5-minute recording run on the Mac (command in the PR).
2. From 2026-12-01: review the first real audit flags and tell us what is wrong or confusing.
3. Before TS-E8-01 goes live: confirm which WhatsApp number the relay uses for verification and that internal reports keep working.
4. Still open: logins for leads and recruiters, recruiter baseline (TS-E0-08), free-tier accounts when wanted (TS-E0-07). WhatsApp reports are on hold; the EC2 CV files are accepted as lost.
