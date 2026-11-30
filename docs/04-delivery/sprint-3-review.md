# Sprint 3 review: single-agent completion and data

| | |
|---|---|
| **Planned dates** | 2027-01-18 → 2027-01-29 |
| **Actual** | Finished 2026-11-30, about 8 weeks ahead of plan |
| **Goal** | Met. Deploys of the live ATS are safe and repeatable; the Requirement agent is measured on golden JDs and has clarification questions and an audit trail; ATS CVs are parsed, masked and embedded locally; the synthetic data for UC-002 and UC-001 exists. |
| **Points** | 30 of 30 delivered (28 planned + 2 carry-over); no carry-over into Sprint 4 |

## Delivered

| Story | Jira | Pts | PR | What it gives us |
|---|---|---|---|---|
| TS-EA-17 One-command ATS deploy with backup, health check and rollback | TS-97 | 5 | #41 | `ops/deploy/deploy_ats.sh <commit>`: backup → switch → health and smoke checks → automatic rollback; every deploy logged |
| TS-E1-07 Golden JD dataset and test | TS-33 | 3 | #42 | Recall/precision baseline on 10 JDs; CI fails on a recall drop of more than 10 points |
| TS-E1-06 Audit events v0 | TS-32 | 2 | #43, #44 | Every model call and outcome recorded; MongoDB itself refuses edits and deletes |
| TS-E1-05 Clarification questions UI | TS-31 | 3 | #46 | Recruiters answer or dismiss the agent's questions; answers feed the next analysis |
| TS-E2-01 Synthetic candidates, UC-001 funnel and audit scenarios | TS-35 | 5 | #47 | 2,000 deterministic candidates; funnel 500 → 80 → 25 → 12 → 2; 55 labelled audit submissions |
| TS-E2-07 Resume parsing of ATS CVs | TS-36 | 3 | #49, #52 | `cvParse` on every candidate with a CV: fields, masked sections, or a clear reason why not |
| TS-E2-03 Vector and text indexes as code | TS-38 | 2 | #50 | `vector_index` and `text_index` created by `mongo-setup`, idempotent, tested on atlas-local |
| TS-E2-02 Chunking, masking and embedding | TS-37 | 5 | #51 | Masked CV chunks with local `nomic-embed-text` vectors; cloud routes refused for embeddings |
| TS-E0-05 Local stack (carry-over) | TS-22 | 2 | #54 | `docker compose up -d --build --wait web` + `ops/dev/stack_check.sh`; real compose start-up in CI |

Also done: multi-arch (arm64) ATS images so the Mac runs them natively (#45); BR-13 "every submission must have a CV" agreed and written into the BRD, FRD and Sprint 4 stories (#53); TS-E1-09 added for open-question reminders (Sprint 5, #48).

## Measured

| What | Result |
|---|---|
| Requirement agent on the 10 golden JDs (llama3.1:8b on the Mac) | 10/10 valid, recall 100%, precision 98.6% |
| Agent service tests | 98 (all pass in CI, incl. atlas-local search and append-only audit) |
| CI checks per PR | 19, incl. CodeQL, Semgrep, gitleaks, Trivy, dependency audit and the new local-stack job |
| Connector on the live ATS | 9,989 candidates and 1,686 requirements synced; 1,091 CV references checked |

## What we learned

1. **Real data tells the truth that tests do not.** The live connector reported every CV as missing. The cause was ours (CVs are stored in subfolders, found through `cv_url`), fixed in #52. After the fix the real picture is clear: **1,081 of 1,091 CV files were lost with the EC2 host; 9 are on the Mac** (R-13). This shaped BR-13.
2. **CI caught a build problem the Mac hid.** The CI runner's Docker engine dropped folder permissions with `COPY --chmod=a=rX`; Docker Desktop did not. The new local-stack job found it on its first run. All images now set modes with an explicit `chmod`.
3. **Two guesses, then a diagnostic.** The first fix for that problem was a guess and did not work; a one-step diagnostic in CI found the cause in one run. Next time: diagnose first.
4. **Plan the data, not just the code.** Embedding works, but with 9 CVs on the live system the audit will mostly see `invalid_no_cv` until recruiters attach CVs. The audit's quality is therefore measured on the synthetic set (55 labelled submissions), not on live data.

## Open items for the PO

| Item | Where |
|---|---|
| Any copy of the old EC2 `uploads` folder (EBS snapshot, AMI, AWS Backup)? If found, restore with runbook C | R-13 |
| On the Mac: `git pull`, `docker compose up -d --build --wait web`, `ops/dev/stack_check.sh` (expect `Stack OK`) | Runbook O |
| Re-create your TalentScout login on the new MongoDB | Runbook K |
| WhatsApp reports (TS-EA-14) and the recruiter baseline (TS-E0-08) | Runbook I |
| Review 10 of the labelled audit scenarios ("would a lead flag this?") | `services/agents/tests/data`, TS-E2-01 |
