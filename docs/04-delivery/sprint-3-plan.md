# Sprint 3 plan: single-agent completion and data

| | |
|---|---|
| **Planned dates** | 2027-01-18 → 2027-01-29 (we are about 7 weeks ahead: work can start now; see "Calendar") |
| **Goal** | Deploys of the live ATS are safe and repeatable; the Requirement agent is measured on golden JDs with clarification questions and an audit trail; ATS CVs are parsed, masked and embedded locally; the synthetic dataset for UC-002 audit and UC-001 exists. |
| **Points** | 28 planned (Sprint 2 delivered 28) + 2 carry-over |
| **Why this sprint matters** | Sprint 4 builds the **submission audit (UC-002)**, the top priority. The audit needs: parsed CV facts (TS-E2-07), CV chunks with local embeddings as evidence (TS-E2-02, E2-03), labelled audit scenarios to test against (TS-E2-01), an audit trail of every model call (TS-E1-06), and a safe way to ship ATS changes (TS-EA-17). |

## Stories, in order

| # | Story | Jira | Pts | Depends on | Why this position |
|---|---|---|---|---|---|
| 1 | TS-EA-17 One-command ATS deploy with backup, health check and rollback | TS-97 | 5 | TS-EA-16 (done) | Protects the live ATS before anything else ships to it |
| 2 | TS-E1-07 Golden JD dataset and test | TS-33 | 3 | TS-E1-04 (done) | Locks in today's 100% recall as a baseline before more prompt work |
| 3 | TS-E1-06 Audit events v0 | TS-32 | 2 | — | Every later agent writes audit events; build the store once |
| 4 | TS-E1-05 Clarification questions UI | TS-31 | 3 | TS-E1-01 (done) | Small, finishes the Requirement agent feature for recruiters |
| 5 | TS-E2-01 Synthetic candidate generator incl. UC-001 and audit scenario sets | TS-35 | 5 | — | Test data for E2-07/E2-02 and for the Sprint 4 audit |
| 6 | TS-E2-07 Resume parsing of ATS CVs | TS-36 | 3 | connector (done), `resume.parse` (done) | Structured CV facts for the audit |
| 7 | TS-E2-03 Vector and text indexes as code | TS-38 | 2 | — | Needed before embeddings are written |
| 8 | TS-E2-02 Chunking, masking and embedding pipeline | TS-37 | 5 | E2-07, E2-03 | The evidence base for "must-have skill X: where in the CV?" |
| carry-over | TS-E0-05 Docker Compose local stack (finish) | TS-22 | 2 | — | `docker compose up` of the whole TalentScout stack with health checks; mostly done |

If the sprint runs tight, **TS-E1-05** (UI) is the first to slip to Sprint 4; nothing in Sprint 4 depends on it.

## How each story will be built

**1. TS-EA-17 `ops/deploy/deploy_ats.sh <commit>`**
- Steps: run `ops/backup/backup_ats.sh` (stop if it fails) → record the current image (`ATS_IMAGE`) → `use_ghcr_image.sh <commit>` → wait for `/healthz` → smoke checks (login page, `/api/candidates` with a session, worker alive) → on any failure, switch back to the recorded image and verify it.
- Every deploy appends one line to `~/HRGuruBackups/deploys.log`: time, commit, result, backup file, rollback yes/no.
- Database changes: the ATS changes its schema at start-up (`ALTER TABLE … ADD COLUMN IF NOT EXISTS`). Those are additive, so rolling back the image is safe; the script refuses to deploy if the backup failed (AC 3).
- Tested here against a local registry with a deliberately broken image, as for TS-EA-16.

**2. TS-E1-07 golden JD gate**
- The 10 golden JDs exist (TS-E1-04). Add: a committed **baseline** (`tests/data/requirement_eval_baseline.json`: recall and precision per JD from the 2026-11-29 run), precision in the eval report, and `--check` that **exits non-zero if recall drops more than 10 points** (AC 2).
- CI has no model, so CI runs the eval on **recorded model replies** (the real llama3.1:8b answers, saved once on the Mac). That checks the agent's code (parser merge, splitting, evidence check). The real-model check runs on the Mac before any prompt change.
- Fix the 3 extras from the eval: `Warehouse Operations` (alias match too loose), `Mm`, `Switching` (keep "X and Y" phrases whole when they are one skill).

**3. TS-E1-06 audit events**
- `audit_events` collection (LLD section 2), written by the agent service for every model call (route, model, tokens, latency, prompt version, never prompt text) and observation (status, attempts, removed skills).
- Append-only enforced by MongoDB, not by code: enable authentication on the local MongoDB and give the services a user with `insert` and `find` but no `update`/`remove` on `audit_events`. A test proves the update is denied (AC 2).
- This changes the local stack (MongoDB with a password): connector, API and agents get a connection string with credentials from `.env`.

**4. TS-E1-05 clarification questions**
- Detail page: answer or dismiss each question; answers stored on the requirement with `version + 1` and shown to the next analysis run; dismissed questions hidden and recorded.

**5. TS-E2-01 synthetic data**
- Deterministic generator (seeded) writing **into a development ATS database only**: it refuses to run unless the database name ends in `_dev` and has fewer than 100 candidates.
- **Audit scenario set first** (what Sprint 4 needs): submissions with entered-vs-CV mismatches (experience, CTC, notice, location), cross-recruiter duplicates and incomplete rows, each with the expected audit result as a label.
- Then the UC-001 set: 500 resumes reproducing the funnel 500 → 80 → 25 → 12 → 2, with serving-notice and alternative-title candidates. CVs as `.docx`/PDF files, so the whole path (upload → connector → parse → chunk) is exercised.
- Check: no protected attributes (gender, age, religion, caste, marital status, photo) in searchable fields.

**6. TS-E2-07 resume parsing**
- A parse step after each connector sync: for every candidate with a new or changed CV file, `resume.parse` (with the contact-detail scrub) → `candidates.parsed` + `parserVersion`. Runs only on the Mac (real CVs, local code, no model).
- CVs the parser cannot read (scanned PDFs, empty text) are flagged `parseStatus: needs_review`, never dropped (AC 2).
- **Known gap:** CV files uploaded before the EC2 loss were not recovered, so many older candidates have no CV file; they are reported as `cv.available: false`, not as errors.

**7–8. TS-E2-03 indexes and TS-E2-02 chunk, mask, embed**
- `services/agents/app/search/indexes.py`: creates `vector_index` (768 dims, cosine, filter `candidateRef`) and `text_index` on `resume_chunks`; idempotent.
- Chunks by CV section (summary, experience, skills, projects, education); emails, phones, links and the candidate's name masked before storing (the same scrub as `resume.parse`, plus a test that none survive).
- Embeddings with `nomic-embed-text` on Ollama, local only; the router gets an `embed` task that refuses any cloud route. Re-embedding only when the chunk text or the model changes.

## Risks

| Risk | Mitigation |
|---|---|
| Rollback tested only with a fake broken image | Also run one real deploy + forced rollback on the Mac at a quiet time (owner action) |
| MongoDB authentication change breaks the connector or API | One PR with all connection strings; runbook step; the connector's health check shows a failed sync within 15 minutes |
| Embedding ~10,000 CVs takes long on the M2 next to the live ATS | Only candidates with a CV file; batch at night; resumable (idempotent per chunk) |
| Older candidates have no CV file | Reported, not failed; the audit falls back to recruiter-entered fields for them |
| Synthetic data leaking into the live ATS | Generator refuses any database not named `*_dev` and any with ≥ 100 candidates |

## What is needed from you (PO) during Sprint 3

1. Pull the embedding model once: `ollama pull nomic-embed-text` (about 270 MB).
2. After TS-EA-17: one real deploy and one forced rollback on the Mac at a quiet time.
3. After TS-E1-06: add the MongoDB passwords to `.env` (runbook step) and restart the TalentScout services.
4. After TS-E2-01: review 10 of the labelled audit scenarios ("would a lead flag this?").
5. Still open from Sprint 1: WhatsApp reports (TS-EA-14, runbook I), recruiter baseline (TS-E0-08), and your TalentScout login (runbook K).

## Calendar

Sprint 2 finished on 2026-11-29, about 7 weeks before its planned end (2027-01-15). Recommendation: **start Sprint 3 now and keep the planned dates unchanged**, using the lead as buffer for the recruiter pilot (Sprint 10) and for live-ATS issues. The sprint plan and Jira keep their dates; stories are marked done as they finish.

## Definition of Done (as before)
Merged through a PR with CI green; tests for the new logic including the failure case; no new high or critical alerts; no real candidate data in git, logs or test data; docs updated; acceptance criteria demonstrated. For changes to the live ATS, the PO confirms on the Mac.
