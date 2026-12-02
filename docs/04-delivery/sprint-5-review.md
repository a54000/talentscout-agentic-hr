# Sprint 5 review: audit quality, approval gate and live runs

| | |
|---|---|
| **Planned dates** | 2027-02-15 → 2027-02-26 |
| **Actual** | Finished 2026-12-02, about 11 weeks ahead of plan |
| **Goal** | Met for the remaining scope. Audit evidence is re-checked before a lead sees it, the model's must-have judgement is measured on hard cases, no candidate data can reach a cloud model, runs pause at a real approval gate and can be watched live. The WhatsApp relay and opt-out registry (TS-E8-01, TS-E8-02) were removed from scope by the PO on 2026-12-02. |
| **Points** | 21 of 21 after the scope change (29 planned, 8 removed) |

## Delivered

| Story | Jira | Pts | PR | What it gives us |
|---|---|---|---|---|
| TS-E7-07 Must-have golden cases: skills in other words or absent | TS-100 | 2 | #70, #71 | 144 labelled skill cases with real `llama3.1:8b` replies; showed a model-only `not_met` is right only 71% of the time, so it now becomes "not found, please check" instead of counting against a recruiter |
| TS-E5-02 PII masking and local-only routing | TS-54 | 3 | #74 | Every candidate task is forced local (or refused); cloud prompts are masked; a code scan fails CI if any model call does not declare whether it carries PII |
| TS-E3-04 Quality agent evidence verification | TS-45 | 5 | #75 | Every quote behind a `met` or `mismatch` is re-checked against the CV before a lead sees it; unsupported evidence is removed |
| TS-E3-06 Human approval gate | TS-47 | 6 | #76 | Runs pause at `interrupt()` waiting for a recruiter; checkpoints on a volume survive restarts; approvals stored with who and when; leads get 403 |
| TS-E1-09 Open-question reminders | TS-99 | 2 | #77 | "N open questions" badge, filter, and a lead panel for questions open more than 2 working days. Its 4th criterion became TS-E1-10 (Sprint 6) |
| TS-E3-05 Live run view over SSE | TS-46 | 3 | #81 | "Start sourcing run" opens a page that shows plan, agent steps, results and replans as they happen; a dropped connection replays exactly what was missed |

Also:
- **I-04, the tunnel outage (Cloudflare 1033) on 2026-12-01:** a secret had been glued onto the tunnel token line in `.env`. It was fixed the same day. `ops/dev/env_add.sh` and a `.env` check in `stack_check.sh` now prevent a repeat (#73). The PO confirmed the stray line is gone (2026-12-02).
- **Security fixes:**
  - `cross-spawn` advisory in our dependencies (#72);
  - a second, new critical `cross-spawn` advisory inside the npm bundled with the Node base image. npm is now removed from the runtime images (in #76).
  - CodeQL findings (NoSQL injection in decisions, a URL check in a test) fixed before merge.
- **Scope changes (PO, 2026-12-02):**
  - TS-E8-01 removed. #78 was built and closed unmerged; its branch is kept.
  - TS-E8-02 removed.
  - TS-E1-09's 4th criterion split into TS-E1-10.

## Measured

| What | Result |
|---|---|
| Must-have golden cases (144 skill cases, `llama3.1:8b`) | False `met` on absent skills **0%**. "Not found" flags right **71%** of the time (so they ask a lead rather than count). Skills in other words recognised **0%** today; **76%** with the looser quote rule, with false `met` still 0% (option 2, approved for Sprint 6) |
| Audit evaluation (55 labelled submissions) | Still **100%** status accuracy with the Quality agent in the loop |
| Privacy | 0 unmasked contact details in any cloud-bound prompt across all agent tasks (CI test); every model call declares `pii` |
| Tests | Agents 166 (+8 skipped locally that need MongoDB, run in CI), API 57 (+9 MongoDB), web 17. 14 checks on every PR, 19 with image builds |

## What we learned

1. **Ask "is this needed?" before building an integration.** TS-E8-01 was built and tested before the PO confirmed WhatsApp is not used. Confirming the channel first would have saved about half a day. From now on, any story that touches an external channel gets a one-line PO check before it starts.
2. **Base images carry their own vulnerabilities.** The second `cross-spawn` advisory was in npm inside the Node image, not in our code. Runtime images now keep only what runs, and the image scan stays a blocking check.
3. **Measure the model's "no" as well as its "yes".** The model almost never claimed a skill falsely, but its "not in the CV" was wrong 29% of the time. Counting that against recruiters would have been unfair, and only the labelled cases showed it.
4. **Generated files conflict between parallel PRs.** The backlog pages are generated, so a conflict is solved by regenerating, never by hand-merging. This happened three times this sprint without harm.
5. **Small shell habits cause outages.** `echo >> .env` on a file without a final newline took the public site down (I-04). A tool and a check now cover it.

## Decisions taken at the review (PO, 2026-12-02)

| Decision | Follow-up |
|---|---|
| Skills the CV describes in other words count as **"met (inferred)"** (option 2) | TS-E7-08 (TS-103), Sprint 6 |
| Submissions count against the **sourcer**, not the uploader (about 4,487 records sit under the admin account) | TS-E7-09 (TS-104), Sprint 6 |
| Stray `.env` line 46 removed | I-04 closed |
| TS-E8-01 and TS-E8-02 not required | Removed from scope |

## Open items for the PO

| Item | Where |
|---|---|
| **UC-003 verification (Sprint 7) assumed WhatsApp plus email and an opt-out registry.** With both removed, which channel, if any, should verification use? Email only, or postpone UC-003? | Decide before Sprint 7 planning |
| Pull `main` and rebuild (API, agents and web changed), then try "Start sourcing run" on a requirement with constraints | Runbook M |
| Look at the first real audit flags since 2026-12-01 and tell us what is wrong or confusing | Review queue |
| Logins for leads and recruiters (needs ATS team member ids and client names) | Runbook K |
| Recruiter baseline numbers (TS-E0-08) | `docs/00-discovery/baseline-measurement-plan.md` |
