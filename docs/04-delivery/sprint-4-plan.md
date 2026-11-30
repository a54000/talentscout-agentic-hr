# Sprint 4 plan: submission quality audit (UC-002)

| | |
|---|---|
| **Planned dates** | 2027-02-01 → 2027-02-12 (we are about 8 weeks ahead: work can start now; dates unchanged) |
| **Goal** | Every new ATS submission is audited within 1 hour: must-have evidence, detail accuracy, constraint fit, duplicates and completeness (BR-13), with a quality score, a lead review queue and recruiter scorecards. Nothing is written to the ATS. |
| **Points** | 29 planned (Sprint 3 delivered 30) |
| **Why this sprint matters** | UC-002 is the top priority. Sprint 3 built everything it needs: CV facts (`cvParse`), CV evidence (`resume_chunks` with local embeddings), the labelled audit scenarios, the audit trail and safe ATS deploys. |

## Stories, in order

| # | Story | Jira | Pts | Depends on | Why this position |
|---|---|---|---|---|---|
| 1 | TS-E7-02 Constraint fit, completeness and quality score | TS-78 | 3 | — | Deterministic, no model. Settles the audit record's shape and BR-13 (`invalid_no_cv`) first |
| 2 | TS-E7-04 Audit records and automatic audit on sync | TS-80 | 3 | E7-02 | The pipeline every other check plugs into: new or changed submissions audited once, within 1 hour |
| 3 | TS-E7-01 Detail-accuracy check: entries vs CV | TS-77 | 5 | E7-04, `cvParse` | Local model only (pii=true); `mismatch` always with the CV quote |
| 4 | TS-E3-03 Evidence-based matching per mandatory skill | TS-44 | 5 | `resume_chunks` | The must-have check: 40 of the 100 score points; a verdict needs a quote or it is `unknown` |
| 5 | TS-E7-03 Duplicate detection across recruiters | TS-79 | 3 | E7-04 | Exact match on email/phone; name + company + CV similarity for possible duplicates |
| 6 | TS-E7-05 Lead review queue and recruiter scorecard | TS-81 | 5 | E7-01…03 | Where leads see and decide; scorecards exclude CVs lost with EC2 (BR-13) |
| 7 | TS-E3-01 LangGraph supervisor graph and state | TS-42 | 5 | — | Needed for UC-001 (Sprint 5+); the audit runs as a plain pipeline and does not wait for it |

If the sprint runs tight, **TS-E3-01** slips to Sprint 5 first: the audit does not depend on it.

## How the audit will be built

- **Where it runs:** in the agents service, triggered after each connector cycle for submissions (candidates with a `requirementRef`) that are new or changed since their last audit (`auditVersion` + the submission's `sourceHash` + `cvParse.fileSha256`). Idempotent: the same submission version is audited once (FR-AUD-1).
- **Order of checks:** completeness first. No CV file → `invalid_no_cv`, stop: no score, no model call (BR-13). Then constraint fit (rules), duplicates (rules + similarity), detail accuracy (local model on `cvParse` facts and CV chunks), must-have evidence (vector + text search on `resume_chunks`, then a local-model verdict per skill with a quote).
- **Score:** weights from config (must-have 40, detail 25, constraint 20, duplicates 10, completeness 5); every deduction names its check and evidence (FR-AUD-6). `needs_review` CVs: CV-based checks `unknown`, recruiter action "readable CV needed".
- **Records:** `submission_audits` in TalentScout, linked to ATS ids, append a new version on re-audit; audit events for every model call (TS-E1-06). Nothing is written to the ATS (FR-AUD-7), proved by a test that compares the ATS tables before and after.
- **Privacy:** all CV text stays on the Mac: the router refuses cloud routes for `audit.*` tasks with pii=true (already a release-blocking test).
- **Quality gate:** the 55 labelled synthetic submissions (TS-E2-01) run in CI on recorded model replies, like the golden JD gate; precision and recall per check reported (full gate in TS-E7-06, Sprint 5).

## Risks

| Risk | Mitigation |
|---|---|
| Live data: 1,081 of 1,091 CV files lost with EC2 (R-13) | Those are `invalid_no_cv (file lost)`: listed once, not in scorecards (BR-13). Audit quality measured on synthetic data |
| Local model too slow for a backlog of submissions next to the live ATS | Audit only new or changed submissions; cap per cycle (like the embedding step); deterministic checks need no model |
| False flags hurt trust with recruiters (R-18) | Every flag carries evidence; leads decide (BR-9, BR-11); `not_in_cv` is never a `mismatch` |
| Prompt injection inside a CV | CV text is data, not instructions: fixed prompts, strict JSON schema, evidence quote must exist in the CV (as in the Requirement agent) |

## What is needed from you (PO) during Sprint 4

1. Before TS-E7-05: agree the review threshold (default score < 60) and the go-live date `AUDIT_LIVE_FROM` (2026-12-01; agreed 2026-11-30 after the first live audit showed 8,898 historical submissions that never had a CV; it replaces the earlier `AUDIT_CV_LOST_BEFORE`).
2. After TS-E7-01: review 10 audit results on synthetic data ("would a lead flag this?").
3. Still open: EC2 uploads copy (R-13), TalentScout login (runbook K), WhatsApp reports (runbook I), recruiter baseline (TS-E0-08).
