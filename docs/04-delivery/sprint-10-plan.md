# Sprint 10 plan: dashboard, staging, performance and the pilot

| | |
|---|---|
| **Planned dates** | 2027-04-26 → 2027-05-07 (about 18 weeks ahead: work can start now; dates unchanged) |
| **Goal** | HR Guru can see what the agents did and what it cost (execution dashboard). Releases are tested on a masked staging copy of the ATS before they reach live. Performance and resilience are measured against NFR-5. Recruiters run a 2-week pilot, and its report compares the results with the baseline. |
| **Points** | 22 planned: 17 committed, plus the A2A agent (5) as a stretch. Sprint 9 delivered 29 |
| **Why this sprint matters** | It is the last planned sprint. The pilot is where the MVP is judged, so the dashboard, staging and resilience work come first, and the pilot starts as soon as the demo deployment is up. |

## Stories, in order

| # | Story | Jira | Pts | Notes |
|---|---|---|---|---|
| 1 | TS-EA-18 Staging copy of the ATS | TS-98 | 3 | A `staging` compose profile (ATS, worker, database) on its own port, with no tunnel. A restore script loads last night's backup with names, emails and phones masked. The deploy script targets staging first |
| 2 | TS-E6-03 Agent execution dashboard | TS-64 | 5 | Per run: status, replans, duration, tokens, model routes, notional cost. Per period: completion and acceptance rates, evidence accuracy, escalations, guardrail blocks. Each run links to its timeline, integrity check (TS-E5-07) and trace. Pitch exports and blocks (TS-E9-02/04) included |
| 3 | TS-E6-07 Performance and resilience | TS-67 | 3 | k6 against the agents API and search on **synthetic data only**, never the live ATS. Drills: kill the agent process mid-run, take a provider down; the run must resume from its checkpoint |
| 4 | TS-E6-05 Demo deployment | TS-66 | 3 | CD on merge to main with demo secrets; health checks must pass |
| 5 | TS-E6-06 Recruiter pilot and report | TS-68 | 3 | **You and the recruiters.** 2 weeks of use; I prepare the report template and the metrics from the dashboard, and you supply the baseline (TS-E0-08) and the recruiters' notes |
| 6 | TS-E6-04 A2A Talent Intelligence agent | TS-65 | 5 | **Stretch.** A salary-benchmark agent behind an agent card; when it is down, the run continues and logs a warning |

## How the main stories will be built

- **Staging (TS-EA-18):** the restore and masking run on the Mac. I write and test the script on synthetic backups only; I never see the restored data. Masking happens before the staging database accepts connections.
- **Dashboard (TS-E6-03):** read-only views over `runs`, `run_events`, `approvals`, `pitch_exports` and the audit events, aggregated in the agents service. Counts and ids only; no candidate text on the dashboard.
- **Performance (TS-E6-07):** the 50k synthetic profiles from Sprint 8 on the local atlas container. Targets from NFR-5; any gap is reported with its cause rather than hidden.

## Risks and decisions

| Risk or decision | Mitigation |
|---|---|
| A real backup holds candidate PII | The restore runs only on the Mac, masks before anyone connects, and the script is tested on synthetic dumps. Nothing from it reaches git, logs or a cloud model |
| Load tests hitting the live ATS | k6 targets only local or staging hosts; the script refuses the live host name |
| The pilot needs the baseline that is still open (TS-E0-08) | Without it, the report states the gap and compares only within the pilot (week 1 against week 2) |
| Stretch story crowds out the pilot | TS-E6-04 starts only after stories 1–4 are merged |

## What is needed from you (PO) before or during Sprint 10

1. The open Mac items from the Sprint 9 review (Langfuse smoke test, cloud key and fallback test, verification golden set, screening benchmark).
2. For staging: where last night's backup lives on the Mac, and a free port for the staging ATS.
3. For the demo: the demo host and its secrets, added with `ops/dev/env_add.sh` (never in chat).
4. For the pilot: the recruiters taking part, the start date, and the baseline (TS-E0-08).
5. Still open: the verification mailbox, the classifier baseline, DPDP sign-off, logins.
