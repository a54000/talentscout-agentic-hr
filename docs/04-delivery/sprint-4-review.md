# Sprint 4 review: submission quality audit (UC-002)

| | |
|---|---|
| **Planned dates** | 2027-02-01 → 2027-02-12 |
| **Actual** | Finished 2026-11-30, about 9 weeks ahead of plan |
| **Goal** | Met. Every new ATS submission is audited after each 5-minute sync (target: within 1 hour) with must-have evidence, detail accuracy, constraint fit, duplicates and completeness (BR-13), scored, with a lead review queue and recruiter scorecards. Nothing is written to the ATS. |
| **Points** | 29 of 29 planned, plus TS-E7-06 (3) pulled forward from Sprint 5: **32** |

## Delivered

| Story | Jira | Pts | PR | What it gives us |
|---|---|---|---|---|
| BR-13 "every submission needs a CV" (PO rule) | — | — | #53, #67 | No CV = `invalid_no_cv`; submissions before the go-live date (2026-12-01) are history: audited, not queued or scored, listed once for clean-up |
| TS-E7-02 Constraint fit, completeness and quality score | TS-78 | 3 | #58 | Rules-only checks; score 0–100 with configurable weights; every deduction names its check |
| TS-E7-04 Audit records and automatic audit on sync | TS-80 | 3 | #59 | Each submission version audited once after each sync; history kept; ATS tables proven unchanged |
| TS-E7-01 Detail accuracy: recruiter entries vs CV | TS-77 | 5 | #60 | Local model reads CV facts with quotes; rules compare them with the entries |
| TS-E3-03 Must-have evidence per mandatory skill | TS-44 | 5 | #61, #66 | One verdict per skill with a CV quote, never `met` without evidence; CV lines first, model for the rest |
| TS-E7-03 Duplicates across recruiters | TS-79 | 3 | #62 | Same email or phone within a requirement; possible duplicates by name, company and CV |
| TS-E7-05 Lead review queue and recruiter scorecards | TS-81 | 5 | #63 | Queue with evidence and accept/override with a reason; weekly and monthly scorecards; clean-up report |
| TS-E3-01 Supervisor graph and run state | TS-42 | 5 | #68 | LangGraph skeleton for UC-001: stored plan, frozen constraints, routing, replan limit; diagram generated from code |
| TS-E7-06 Golden audit evaluation (from Sprint 5) | TS-82 | 3 | #64, #66 | The whole audit on 55 labelled submissions; real `llama3.1:8b` replies recorded on the Mac; CI gate |

Also: the build guide updated through PR #64 (#65); MongoDB fixed hostname (#57) and search-service start-up race (#56) found by the new local-stack job; runbook K works in zsh.

## Measured

| What | Result |
|---|---|
| Audit on 55 labelled submissions, `llama3.1:8b` | Run 1: status accuracy **80%**: every recruiter-vs-CV mismatch, duplicate and missing field found (100% precision and recall), but the model marked 7% of listed skills `not_met` and 35% `unknown`. After the CV-lines-first fix (#66), replayed: **100%**, must-have met 100%, false `not_met` 0% |
| Live audit on the Mac (2026-11-30) | 9,985 submissions audited; 2 have a parsed CV (both fully audited, 1 clean); 1,090 CVs lost with EC2 and 8,898 never attached, all before the go-live date |
| Tests | Agents 138, API 46 (+2 MongoDB), web 11; 14 checks on every PR, 19 with image builds |

## What we learned

1. **Measure the model before people rely on it.** The audit looked right in every unit test; one real run on labelled data showed the model unreliable at a task plain matching does better. The fix took an hour; finding it in the review queue would have cost recruiters' trust.
2. **Look at the real numbers early.** 8,898 historical submissions without a CV would have buried every real flag. A 20-minute look at the counts led to the go-live date rule.
3. **Record once, replay forever.** Recording the model's replies on the Mac let us fix the code and re-score in seconds, without another 30-minute run, and made the result a CI gate.
4. **A shell that isn't bash.** The runbook's `read -p` failed in the Mac's zsh; commands for the PO are now checked for zsh.

## Open items for the PO

| Item | Where |
|---|---|
| Confirm the re-audit finished: `audited: 0`, `unchanged: 9985` in the connector log; queue nearly empty until 2026-12-01 | Runbook M6 |
| From 2026-12-01: look at the first real flags in the Review queue and tell us what is wrong or confusing | Review queue |
| Logins for leads and recruiters who should see the queue (an admin creates them; needs ATS team member ids and client names) | Runbook K |
| Recruiter baseline numbers, so the pilot can show the change (TS-E0-08) | `docs/00-discovery/baseline-measurement-plan.md` |
| Free-tier accounts and keys when wanted (TS-E0-07); nothing is blocked without them | Backlog owner actions |

Decided 2026-11-30: WhatsApp reports on hold (not in use); the EC2 CV files are lost (R-13 closed).
