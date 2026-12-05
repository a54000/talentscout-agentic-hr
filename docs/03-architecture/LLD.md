# Low-Level Design (LLD)

The LLD is written **just in time**. Each sprint's section is completed during that sprint's refinement, before development starts. Sections for later sprints are outlines only.

| Section | Sprint | Status |
|---|---|---|
| 1 Repository and module layout | 0 | Done |
| 2 Data model | 0–2 | Draft |
| 3 API contracts (product tier) | 1 | Draft |
| 4 Agent service contracts and state | 1–3 | Draft |
| 5 Requirement agent (detailed) | 1 | Draft |
| 6 Hybrid search | 2 | As built (TS-E2-04) |
| 7 MCP tool catalogue | 4 | Outline |
| 8 Guardrails | 5 | Outline |
| 9 Error handling and retries | 1–4 | Draft |

## 1. Repository and module layout

```
talentscout-agentic-hr/
├── apps/
│   ├── ats/              HR Guru ATS (Flask + PostgreSQL), live system of record
│   ├── web/              React SPA (Vite, TS)
│   └── api/              Express API / BFF (TS)
├── services/
│   ├── agents/           FastAPI + LangGraph (Python)
│   └── mcp-server/       MCP tool server (TS)       ← Sprint 4
├── packages/
│   └── contracts/        Shared JSON Schemas / Zod  ← Sprint 1
├── data/synthetic/       Generator + fixtures (never real data)
├── evals/                Golden datasets + eval runners ← Sprint 5
├── infra/                docker-compose, litellm config, deploy scripts
└── docs/                 BRD, PRD, FRD, HLD, LLD, ADRs, agile artefacts
```

Layering inside `apps/api`: `routes → services → repositories (MongoDB driver)`; for example `routes/auth.ts → auth/service.ts → auth/repo.ts`. Cross-cutting: `middleware/{auth,rbac,validate,error}`.

Layering inside `services/agents`: `api/ (FastAPI routers) → graph/ (LangGraph nodes and edges) → agents/ (prompt + schema + logic per agent) → tools/ (MCP client) → llm/ (router) → guardrails/`.

## 2. Data model (MongoDB)

### users
```json
{ "_id": "uuid", "email": "string (unique, lowercased)", "passwordHash": "bcrypt",
  "role": "recruiter | delivery_lead | admin", "clientIds": ["ATS client name"],
  "atsTeamMemberId": 12, "tokenVersion": 0, "createdAt": "Date", "disabled": false }
```

### refresh_tokens
```json
{ "_id": "sha256 of the token", "userId": "uuid", "familyId": "uuid", "expiresAt": "Date",
  "usedAt": null, "revokedAt": null }
```
Indexes: `userId`, `familyId`, TTL on `expiresAt` (+1 day).

### requirements
Synced from the ATS by the connector (see the mapping below); TalentScout-owned fields (`status`, `constraints`, `constraintsVersion`, `analysis`, `parser`, `analysisMeta`) are written only by the API and survive every sync (`$set` of synced fields only; tested in the connector contract test). The shape below is the original design; the as-built field list is in `apps/api/src/requirements/types.ts`.
```json
{ "_id": "ObjectId", "clientId": "ObjectId", "ownerId": "ObjectId", "title": "string",
  "jdText": "string", "version": 3,
  "constraints": { "budgetMaxLpa": 45, "noticeMaxDays": 30, "locations": ["Bengaluru"],
                   "workMode": "hybrid", "minExperienceYears": 10 },
  "analysis": { "mustHave": [{"skill":"AWS","evidenceHint":"..."}], "niceToHave": [],
                "seniority": "architect", "ambiguities": [], "questions": [{"id":"q1","text":"...","answer":null}],
                "modelRoute": "ollama/llama3.1:8b", "promptVersion": "req-analyse@1.2.0" },
  "status": "draft | analysed | sourcing | shortlist_ready | escalated | approved | closed",
  "createdAt": "Date", "updatedAt": "Date" }
```
Indexes: `{ownerId:1,status:1}`, `{clientId:1,status:1,updatedAt:-1}`.

### ATS → TalentScout mapping (connector, Sprint 2)

| ATS `candidates` column | TalentScout field | Notes |
|---|---|---|
| `id` | `externalRef` (`ats:<id>`) | Stable key; deletes propagate |
| `current_role`, `current_company` | `currentTitle`, `currentCompany` | |
| `experience_years` (text) | `totalExperienceYears` (number) | Parsed; unparseable values become `null` and are flagged |
| `key_skills` + parsed CV + `candidate_skills` | `skills[]` | Normalised with ATS `skill_aliases.py` |
| `notice_period` (text) | `noticeDays` (number) + `servingNotice` (bool) + `lastWorkingDay` | "Serving notice, LWD 15 Dec" is parsed for UC-001 replanning |
| `current_salary`, `expected_salary` (text) | `currentCtcLpa`, `expectedCtcLpa` | Unit normalisation (LPA, lakhs, ₹) |
| `current_location`, `preferred_location` | `location`, `preferredLocations[]` | |
| `cv_filename` / `cv_url` | resume source → parse → `resume_chunks` | Read-only from the uploads volume |
| `candidate_name`, `email_addr`, `phone` | `pii.*` | Never sent to LLMs or traces |
| `status`, submissions, `candidate_feedback` | feedback signals for memory | Read-only |
| `updated_at` | `atsUpdatedAt` (kept for display) | Not used for change detection: the ATS does not always update it |

**Sync (TS-EA-08, `services/agents/app/connector/`).** Every 5 minutes: read `id` + `md5(ROW(synced columns))` for every ATS row; fetch full rows only for new or changed ids (batches of 500); upsert with `$set` so TalentScout-owned fields survive; delete ids gone from the ATS together with their `resume_chunks`. Requirements sync before candidates. A run that would delete >50% of the copy (and ≥20 records) is refused (`--allow-mass-delete` to confirm). Columns missing in an older ATS schema are skipped and reported as `missingColumns`. Each run is recorded in `connector_runs` (counts only). Measured: 10,000 candidates first sync 7.7 s, 100 changed 0.2 s, no change 0.07 s.

ATS `requirements` (`title`, `description`, `client_name`, JD file) map to TalentScout requirement snapshots. Recruiters still create requirements in the ATS. TalentScout adds constraints and analysis on top.

### candidates (derived from the ATS; synthetic in dev)
```json
{ "_id": "ObjectId", "externalRef": "string", "headline": "string", "currentTitle": "string",
  "totalExperienceYears": 12, "skills": ["AWS","Terraform"], "location": "Pune",
  "noticeDays": 60, "currentCtcLpa": 38, "expectedCtcLpa": 46,
  "source": "ats", "externalRef": "ats:1234", "servingNotice": false, "lastWorkingDay": null, "consent": {"status":"granted","at":"Date"},
  "pii": { "name": "string", "email": "string", "phone": "string" },
  "retentionUntil": "Date", "updatedAt": "Date" }
```
**DPDP (TS-E5-10, `app/privacy/dpdp.py`):** `retentionUntil` = last ATS activity (`atsUpdatedAt`, else `atsCreatedAt`) + `AGENTS_RETENTION_DAYS` (365), set at every sync; each connector cycle erases candidates past it (reason `retention`). An erasure deletes `candidates`, `resume_chunks` (with embeddings), `submission_audits`, `audit_decisions` and `feedback_memory` for that `externalRef`, records `erasures {_id: ref, reason: request|retention, by, at, counts, sourceHash}` and an `erasure` audit event (counts only). The connector does not copy an erased candidate again: never after a request; after a retention purge only when the ATS row changes (new activity). Erasure on request: `POST /api/v1/admin/erasures {candidateId}` (admin, password in the last 10 minutes) → agents `POST /v1/privacy/erasures`; the pack and procedure are in `docs/01-business/dpdp-pack.md`.

`pii` is a separate sub-document. It is **never** projected into search results or LLM context; it is used only for display to authorised users.

### Synthetic data (TS-E2-01, `services/agents/app/synthetic/`)
`python -m app.synthetic.generate --seed N --out DIR [--ats-db URL --uploads DIR --reset]`: 2,000 candidates in the ATS row format with `.docx` CVs, deterministic per seed and `--as-of`.
- **UC-001 set (500):** built in groups so the first search gives 500 → 80 → 25 → 12 → 2 (relevant experience → 7 mandatory skills → budget → notice). Replans: serving notice 4, alternative titles 4, both 6.
- **UC-002 audit set (55):** clean, experience/CTC/notice/location mismatches, duplicates across recruiters, incomplete. Labels with the expected audit result.
- **General pool (1,445).**

The funnel (`funnel.py`) uses the connector's own parsing, and the generator checks it on every run. It writes only to an ATS database named `*_dev` holding no real candidates (tested in CI). There are no protected attributes in searchable fields (tested).

### CV parsing (TS-E2-07, `services/agents/app/ingest/cv.py`)
- **When:** runs in the connector after each successful sync, up to `AGENTS_CONNECTOR_PARSE_LIMIT` (default 200) CVs per cycle.
- **Which CVs:** new ones, ones whose file name changed, or all of them after a parser or ingest version change. A missing file is tried again only once the connector sees it appear.
- **Formats:** `.docx` (XML, with a size guard), `.pdf` (pypdf, BSD licence; at most 20 pages), `.txt`. Anything else is `needs_review: unsupported_format:<ext>`. A PDF with almost no text (scanned) is `needs_review: no_text`; encrypted, broken or oversized files (more than 10 MB) are `needs_review` too, never dropped.
- **Result:** stored on the candidate as `cvParse` (TalentScout-owned, so syncs never overwrite it):
  ```jsonc
  { "status": "parsed | needs_review | not_available", "reason": "...", "filename": "...", "fileSha256": "...",
    "ingestVersion": "cv-ingest@1.0/ats-…", "fields": { /* resume.parse output, LLD 7.1 */ },
    "sections": [{ "name": "header | summary | experience | skills | projects | education | certifications", "text": "masked" }],
    "parsedAt": "Date", "cvAvailable": true }
  ```
- **Finding the file:** the ATS saves CVs in subfolders (`uploads/recruiters/<owner>/candidates/bulk/<batch>/<batch>_<name>`) and records that path in `cv_url`; `cv_filename` is only the original name. The file is looked up by `cv_url` first, then by name in the top folder (older rows); never outside the read-only volume. CVs kept in Google Drive (`/api/drive_file/<id>`) are `not_available` with reason `in_google_drive`.
- **Privacy:** the raw CV text is never stored. Section text is masked (`[email]`, `[phone]`, `[link]`, `[name]`) before saving. Logs record counts and reasons only. No model is involved.

### resume_chunks
```json
{ "_id": "ObjectId", "chunkKey": "ats:1234:experience:0", "candidateRef": "ats:1234",
  "section": "summary | experience | skills | projects | education | certifications",
  "text": "string (PII-masked)", "textSha256": "hex", "embedding": [0.01, "... 768 floats"],
  "embeddingModel": "nomic-embed-text", "chunkVersion": "chunks@1.0", "embeddedAt": "Date" }
```
**Pipeline (TS-E2-02, `services/agents/app/ingest/chunks.py`).** Runs in the connector loop after CV parsing, up to `AGENTS_CONNECTOR_EMBED_LIMIT` candidates per cycle (default 100; 0 = off):
- Input is `cvParse.sections` (already masked). The header (name, contact details) is never chunked.
- Each section is split on line boundaries into chunks of at most 1,200 characters (long lines split on words), then **masked again** with the candidate's name; a chunk that still matches an email, phone or link pattern is dropped, not stored.
- Embedded by `Router.embed("cv.embed", …)` on the local Ollama (`nomic-embed-text`, `search_document:` prefix). `embed` refuses any plan with a cloud route (PolicyViolation) and never falls back to the cloud when Ollama is down. Vectors that are not 768-dim are refused.
- Only new or changed chunks are embedded: an unchanged `textSha256` with the same model keeps its vector; a model change re-embeds everything. Stale chunks are deleted. `chunkState` on the candidate (`version`, `model`, `fileSha256`, `ingestVersion`, `chunks`) decides whether a candidate needs work.
- A CV that is no longer parsed loses its chunks; a candidate deleted by the connector loses them too (FR-ATS-3). Ollama down: nothing stored, retried next cycle, the sync carries on. Logs: `cv-embed {counts}` only.
Atlas indexes (2 of the 3 free-tier slots), defined as code in `services/agents/app/search/indexes.py` (TS-E2-03) and created by the one-shot `mongo-setup` service:
- `vector_index` (`$vectorSearch`): `embedding`, 768 dims, cosine; pre-filters on `candidateRef`, `section` and `embeddingModel` (so a model change never mixes old and new vectors).
- `text_index` (`$search`): `text` with the `lucene.english` analyzer; `candidateRef` and `section` as tokens.

Setup is idempotent: a missing index is created, a changed definition is updated in place (`updateSearchIndex`, no drop), anything else is left alone. Atlas adds defaults to stored definitions, so the comparison checks only the keys we set. CI runs the agents tests on `mongodb-atlas-local:8.0` and proves both indexes answer queries, including a pre-filter by candidate.

### runs
```json
{ "_id": "run_ULID", "requirementId": "ObjectId", "startedBy": "ObjectId",
  "status": "running | awaiting_approval | paused_rate_limited | completed | failed | stopped_limit",
  "plan": [{"step":1,"agent":"sourcing","goal":"...","successCriterion":"..."}],
  "iterations": 4, "tokens": {"in": 41200, "out": 6100}, "notionalCostUsd": 0.11,
  "result": { "shortlist": [{"candidateId":"...","score":82,"verdicts":[]}] },
  "createdAt": "Date", "endedAt": "Date" }
```

### approvals
```json
{ "_id": "apr_<32 hex> (since TS-E5-05; the token side-effecting tools present)", "runId": "string", "kind": "shortlist | escalation", "decidedBy": "user id",
  "decisions": [{"item":"ats:101 | escalation","decision":"approve | reject","reason":"string"}],
  "createdAt": "Date" }
```
Written by the agents service when a recruiter decides at the approval gate (TS-E3-06), before the run resumes.

### run_events (TS-E3-05)
```json
{ "runId": "run_…", "seq": 7, "type": "plan | tool_call | observation | replan | escalation | awaiting_approval | decision | status",
  "at": "Date", "data": {"agent": "sourcing", "step": 2} }
```
Unique index `(runId, seq)`. Appended by the agents service as the graph streams (`EventLog` in `runs.py`); the run's `eventSeq` holds the last number. One writer per run (the start or the resume), so `seq` has no gaps. `data` holds agent names, goals, steps, counts, summaries and the deciding user id, never candidate data. `POST /v1/runs` returns at once (`running`) and runs the graph as a background task; a crash marks the run `failed` with a final `status` event. Runs are checkpointed in SQLite on the `agents-checkpoints` volume (ADR-0002 addendum), so a paused run resumes after any restart.

### audit_events (append-only; no update or delete rights for the app user)
**As built (TS-E1-06):** database `talentscout_audit`, collection `audit_events`, written by the agent service (`app/audit/events.py`). MongoDB runs with authentication. The services connect as `talentscout_app`, whose role (`app/db/setup.py`, run by the one-shot `mongo-setup` service) grants `readWrite` on `talentscout` but only `find`, `insert`, `createIndex` on `talentscout_audit.audit_events`; update, replace, delete and drop return error 13 (tested in CI). Events: `model_call` {task, pii, attempt, route, model, tokensIn, tokensOut, latencyS, skippedRoutes, promptVersion}, `observation` {kind: validation_failed | outcome, …}. Metadata only, never prompt, JD, CV or reply text. Writing is fail-closed: no audit trail, no analysis (503). The requirement stores the `runId` in `analysisMeta`.
```json
{ "_id": "ObjectId", "runId": "string", "ts": "Date", "actor": "agent:sourcing | user:<id> | system",
  "type": "plan | tool_call | model_call | observation | replan | approval | guardrail_block | error",
  "data": {}, "traceId": "string" }
```

### Submission audit (UC-002, Sprint 4; `services/agents/app/audit/checks.py`)

**Who a submission counts against (TS-E7-09, PO decision 2026-12-02; `app/audit/owner.py`).** The **sourcer** (ATS `sourcer_id`, a team member), not the uploader (`recruiter_email`), because bulk uploads often come from the admin account. With no sourcer recorded, the uploader, marked `attributedTo: uploader`. Every audit version carries `attributedTo`, `sourcerId`, `ownerKey` (`tm:<id>` or `email:<uploader>`) and `ownerName`; scorecards group by `ownerKey`. A recruiter with an `atsTeamMemberId` sees what they sourced plus what they uploaded with no sourcer. When the owner changes without the audit changing (first run after TS-E7-09, or a team name change), every version is re-attributed in place, no new version (`reattributed` in the connector log). The connector syncs `team_members` (id, name, role only: a column grant to `talentscout_reader`; no email, phone or keys); without the grant it skips the team and names sourcers "Team member <id>".
A submission is a `candidates` document with a `requirementRef`. Deterministic checks (TS-E7-02, no model):
1. **CV (BR-13):** no CV reference, or `cvParse.status = not_available` → `invalid_no_cv`; nothing else runs, no score. `fileLost: true` when a CV reference exists but the file is gone (lost with EC2). CV not parsed yet → `pending`. `needs_review` → valid, action `readable_cv_needed`. Every result carries `historical` = submitted before `live_from` (`AUDIT_LIVE_FROM`, default 2026-12-01) or with no date: historical submissions are audited but get `toReview: false` and `countsForRecruiter: false` (not in the queue or scorecards); the clean-up report lists the historical ones without a CV.
2. **Completeness:** `experience_years`, `notice_period`, `expected_ctc`, `current_location`, `current_role`; any missing → `incomplete` (still scored).
3. **Constraint fit:** expected CTC vs `budgetMaxLpa`, notice (days, or serving notice by last working day) vs `noticeMaxDays`, location (incl. preferred locations, city aliases; remote roles always fit) vs `locations` → `within` / `outside` / `unknown` (credit 1 / 0 / 0.5). Recruiter-entered constraints win over the JD analysis field by field (BR-2).
4. **Score:** default weights must-have 40, detail accuracy 25, constraint fit 20, duplicates 10, completeness 5, normalised over the checks that have a result; checks not built yet are listed in `pendingChecks`. Each deduction: `{check, points, why}`. Status: `invalid_no_cv` > `incomplete` > `flagged` (any flag or score < `review_below`, default 60) > `clean`.

The result carries `auditVersion` and `cvFileSha256`; TS-E7-04 adds an `auditKey` (a hash of the audit version, the submission's fingerprint, its CV and its requirement), so each submission version is audited once.

**Automatic audit (TS-E7-04, `app/audit/pipeline.py`).** Runs in the connector loop after CV parsing, up to `AGENTS_CONNECTOR_AUDIT_LIMIT` (default 2,000) submissions per 5-minute cycle, so a new submission is audited within one cycle (KPI-7: within 1 hour). `auditKey` = hash(audit version, submission `sourceHash`, `cvParse.fileSha256` and `status`, requirement `sourceHash` and `constraintsVersion`); unchanged key → skipped, changed → a new version in `submission_audits` (`submissionRef` + `version` unique; history kept) and `auditState` on the candidate (TalentScout-owned). `pending` is not saved, so it is retried. Audit records hold refs, checks and the recruiter's email, never contact details or CV text; they are deleted with the candidate. The contract test proves the ATS tables are unchanged by sync + audit (row checksums).

**Detail accuracy (TS-E7-01, `app/audit/detail.py`).** For parsed CVs only, at most `AGENTS_CONNECTOR_AUDIT_LLM_LIMIT` (default 20) per cycle:
- Facts are read from the masked CV sections by the local model (`audit.extract`, pii=true, prompt `audit-extract@1.0.0`), not from `cvParse.fields`, because the parser receives the recruiter's entries as hints.
- Each fact needs a quote found in the CV that contains the value (numbers matched exactly; notice "immediate" = 0, "N months" = 30·N); anything else is dropped.
- Rules compare entered vs CV: experience (tolerance max(1.5 y, 15%)), current CTC (max(1 LPA, 10%)), notice (15 days), location (city aliases), company and role (word overlap ≥ 50%), key skills (each found in the CV text). Results: `consistent` / `mismatch` (with the CV quote) / `not_in_cv` / `not_entered`; credit 1 / 0 / 0.5.
- Ollama down: the rules-only audit is saved once with a rules-only key, no further versions until the model runs; then the full audit is added. Every model call is an audit event (no CV text, quotes or replies).

**Must-have evidence (TS-E3-03, `app/audit/musthave.py`).** Runs with the detail check (same per-cycle model limit, same Ollama-down handling):
- Mandatory skills: the recruiter's `constraints.mandatorySkills` (TS-E1-01) if set, else the Requirement agent's `analysis.must_have`, at most 15. No skills yet → the check is not run (listed in `pendingChecks`).
- First, a CV line that names the skill (aliases included) makes it `met` with that line as the quote (`source: cv_text`, with the section; work lines preferred over the skills list). Only the remaining skills go to one local-model call (`audit.evidence`, pii=true, `audit-musthave@1.1.0`) over the masked CV: `met` + quote, `not_met` or `unknown` (`source: model`). The golden audit run showed why: the model alone marked 7% of listed skills `not_met` and 35% `unknown`.
- `met` is kept only if the quote is in the CV **and** names the skill (ATS aliases via `mentions`, plus `EXTRA_ALIASES`, e.g. EKS → Kubernetes, VPC → Networking, failover → Disaster Recovery). Since `@1.3.0` a quote that is in the CV but describes the skill in other words is "met (inferred)" (below); a quote not in the CV is `unknown` for a human. A skill the CV does not show is never `met` (BR-7). Credit met 1 / unknown 0.5 / not_met 0, weight 40. Since `@1.2.0` (TS-E7-07) a model-only `not_met` becomes `unknown` with `notFound` and the flag `must_have: not found: <skill>` (lead to check), because the model's `not_met` was right only 71% of the time on skills in other words.
- Retrieval: the whole masked CV fits the prompt (≤ 12,000 characters), so `resume_chunks` vector search is not needed here yet; it serves UC-001 candidate search.

**Open client questions (TS-E1-10, `app/audit/open_questions.py`).** The API keeps the requirement's unanswered, undismissed questions as `openQuestionList` `[{id, text}]` (updated on analyse, answer and dismiss). Plain rules on the question text decide which check it makes unclear: budget/CTC, notice, location, or a mandatory skill it names (no model call). A check on that point that would count against the submission (outside, not met, unknown) becomes `unknown` with `why: "open client question: …"` and `openQuestion: <id>`, carries no flag and is left out of the score; a clear pass (within, met from the CV) stands. The open questions are part of the audit key, so answering or dismissing one re-audits.

**Met (inferred) (TS-E7-08, prompt `audit-musthave@1.3.0`).** A model `met` whose quote is in the CV but describes the skill in other words is `met` with `inferred: true` (full credit), shown as "met (inferred)" with the quote. Guards: at least 4 words, nothing instruction-like, one quote per inferred skill. It adds a note `must_have: inferred: <skill>` to `flags` that a lead can override, but notes do not make the status `flagged` or queue the submission. Measured: 73% of other-words skills recognised, false `met` 0% (`docs/05-quality/audit-eval.md`).

**Quality agent (TS-E3-04, `app/audit/quality.py`).** An independent last pass, rules only, after detail accuracy and must-have and before the score: every must-have `met` quote must be in the stored CV and name the skill (an inferred `met`: in the CV only); every detail `mismatch` quote must be in the CV and contain the CV value it claims. Unsupported evidence is removed (`met` → `unknown`, `mismatch` → `not_in_cv`, credits recomputed, the mismatch flag dropped) and the audit gets `quality: unsupported evidence` with the list of problems, so the lead sees that something was removed. Clean results are left untouched. Counted per cycle as `qualityRemoved`; an audit event records the count, never the quotes.

**Duplicates (TS-E7-03, `app/audit/duplicates.py`).** Rules only, every cycle over all submissions:
- Within one requirement, the same email or the same phone (last 10 digits) as an earlier submission → `duplicate`, linked to the earliest (ATS `created_at`, then id) via `duplicateOf`; credit 0, flag `duplicate`.
- Different contacts but the same name and company and masked-CV word-shingle overlap ≥ 0.6 → `possible_duplicate` (credit 0.5, for review).
- The same person submitted to another requirement is listed in `otherRequirements`, not flagged.
- Contact details are hashed in memory for the run (`submission_contacts`); audit records hold only refs. The duplicate outcome is part of `auditKey`, so a submission is re-audited when it becomes or stops being a duplicate (e.g. the original is deleted).

### feedback_memory (long-term memory, TS-E4-05)
`{ _id: fb_<24 hex of approvalId|candidateRef>, roleFamily, text, embedding, requirementRef, candidateRef, sourceApprovalId, createdAt }`, indexes `(roleFamily, createdAt)` and `candidateRef` (erasure).

- **Saved** by the supervisor after the approval gate (`remember` node, after `approval`): one `memory.save_feedback` per rejected candidate with a reason, with the approval id. The tool's approval check (BR-5) requires the approval's run to be on this requirement **and** the approval to hold exactly this rejection (`candidateRef`, `text` equal to the recorded reason), so the agent cannot save words the recruiter did not write. The text is masked (`app.ingest.cv.mask`: contact details and the candidate's name), embedded with the local model (`memory.embed`, local-only plan, `search_document:` prefix) and tagged with the requirement's role family (`app/memory/feedback.py`: the ATS taxonomy on the title, then title + mandatory skills, then a small fallback list, else `Other`). Idempotent: the key is `<run>:<step>:memory.save_feedback:<n>` and the id is derived from approval and candidate. Run event `memory_saved {saved, failed}`.
- **Retrieved** by the Sourcing worker at its first step: `memory.search_feedback {requirementRef}` embeds `search_query: <title>. Must have: <skills>` and ranks the notes of the same role family (all notes for `Other`) by cosine similarity in Python (at most 500, newest first; floor 0.2; top 5). It returns text, role family, requirement and score: never embeddings or candidate refs. The worker records them on its observation and the run log emits `memory {agent, roleFamily, notes}`, which the live run view shows ("1 note from earlier Software Architecture searches: …"). A replan does not search again. Memory is advice: if the tool fails, the plan goes on.
- Python ranking keeps the third free Atlas search-index slot unused; move to `$vectorSearch` with a `roleFamily` filter if the collection grows past a few thousand notes.

LangGraph checkpoints use the official MongoDB checkpointer collections (`checkpoints`, `checkpoint_writes`).

## 3. API contracts (product tier, `/api/v1`)

All requests and responses are JSON. Errors use RFC 9457 problem details: `{type,title,status,detail,instance}`; validation errors add `errors: [{field, message}]` and never echo the submitted values.

**Authentication (TS-E1-02, `apps/api/src/auth/`).**
- Access token: JWT HS256 (`JWT_SECRET`), 15 minutes, claims `sub`, `role`, `ver`, issuer `talentscout-api`, audience `talentscout`. Sent as `Authorization: Bearer`. Every request re-reads the user, so a disabled user or a bumped `tokenVersion` (`ver`) is refused at once, not after 15 minutes.
- Refresh token: 32 random bytes, stored only as a SHA-256 hash in `refresh_tokens` (TTL index), 7 days, cookie `ts_refresh` (`HttpOnly; SameSite=Strict; Path=/api/v1/auth`; `Secure` in production). Each refresh consumes the token atomically and issues a new one in the same family. Presenting a used token means theft: all the user's refresh tokens are revoked and `tokenVersion` is bumped. Cookie routes also refuse a foreign `Origin`.
- Passwords: bcrypt cost 12 (enforced in production), minimum 12 characters. Unknown emails are compared against a dummy hash, so timing does not reveal which emails exist.
- Roles per route with `requireRole(...)`. Data scope (FR-AUTH-3) with `requirementScope(user)`: recruiters see requirements assigned to their ATS team member id, delivery leads their `clientIds` (ATS client names), admins everything.
- **Concurrent refresh:** a refresh token used again within 10 s of its first use gets **409** (retry) instead of revoking every session: two tabs, or React running an effect twice in development, refresh at the same moment. The web client also shares one in-flight refresh. Reuse after 10 s is still treated as theft.
- The first admin is created with `apps/api/dist/cli/create-admin.js` (`ADMIN_EMAIL`, `ADMIN_PASSWORD` from the environment).

| Method | Path | Roles | Purpose |
|---|---|---|---|
| GET | `/health` | public | Liveness |
| POST | `/auth/login` | public (10 tries / 15 min / IP) | `{email,password}` → `{accessToken, expiresIn: 900, user}`; sets the refresh cookie |
| POST | `/auth/refresh` | cookie | Rotates the refresh token; a reused token ends every session of the user |
| POST | `/auth/logout` | cookie | Revokes the session (token family) |
| GET | `/auth/me` | any | Current user |
| GET | `/admin/users` | admin | List users (never password hashes) |
| POST | `/admin/users` | admin | Create user `{email, password (12+), role, clientIds[], atsTeamMemberId}` |
| POST | `/auth/reauth` | any signed-in user (login rate limit) | TS-E5-06 step-up: `{password}` → `{accessToken, expiresIn}` marked as just authenticated (`auth_time`). Wrong password → 403. The refresh token is unchanged and keeps the original password time |
| PATCH | `/admin/users/:id` | admin | Change role, clients, ATS link, password or `disabled`; ends that user's sessions. Every create and change is stored in `admin_actions` `{action, userId, fields, by, at}` (field names only, never a password or hash; TS-E1-11) |
| GET | `/admin/ats-team` | admin | TS-E1-11: ATS team members for the recruiter picker `{members: [{id, name, role}]}` (from the synced `team_members`; no email or phone) |
| GET | `/admin/clients` | admin | TS-E1-11: client names that have requirements, for the delivery-lead picker `{clients}` |
| GET | `/requirements` | all (scoped) | Requirements synced from the ATS: `{items: [{id, title, client, atsStatus, status, candidateCount, hasConstraints}], total, page, pageSize}`; filters `status`, `q` (title or client), `openQuestions=true` (TS-E1-09), `page` (50 per page); each item has `openQuestions` (unanswered, undismissed questions of the current analysis) |
| GET | `/requirements/reminders` | all (scoped; the web shows it to leads and admins) | TS-E1-09: requirements with open questions older than 2 working days (since `openQuestionsSince`, set when the analysis is stored), oldest first: `{before, items: [{id, title, client, openQuestions, openSince}]}`. The count is kept on the requirement (`openQuestions`) and recomputed on analyse and on every answer or dismissal; nothing is blocked by open questions |
| GET | `/requirements/:id` | scoped | Detail by ATS id: JD (read-only), constraints, `parser` (jd.parse), `analysis`, `analysisMeta`, `analysisStale` (JD or constraints changed since). Out of scope = 404 |
| PUT | `/requirements/:id/constraints` | recruiter, delivery_lead, admin (scoped) | Save constraints (FR-REQ-1), all mandatory; bumps `constraintsVersion`. Budget ≤ 0 or notice > 180 → 400 naming the field. Never writes the ATS |
| POST | `/requirements/:id/analyse` | recruiter, delivery_lead, admin (scoped) | Runs the Requirement agent synchronously (agent service, service token, 5-min timeout); stores `status` (`analysed` / `needs_human`), analysis and parser output. 503 if no model is available |
| PATCH | `/requirements/:id/questions/:qid` | recruiter, delivery_lead, admin (scoped) | TS-E1-05: `{action: "answer", answer}` or `{action: "dismiss"}` on a question of the current analysis. An answer increments the requirement `version` and marks the analysis stale; a dismissal is recorded (who, when) and hidden. Answers are kept per analysis run (`clarifications[]`, key `<runId>:<qid>`) and the answered ones are sent to the next analysis (prompt `req-analyse@1.1.0`, inside `<clarifications>` tags, escaped) |
| GET | `/audits/queue?state=open\|decided\|all` | scoped (admin all; delivery_lead their clients' requirements; recruiter their own submissions) | TS-E7-05 / FR-AUD-8: latest audit of each submission with `toReview` (score < threshold, any flag, `invalid_no_cv`), excluding CVs lost with EC2. Open flags first, then lowest score. Joins candidate name, role, requirement title, client |
| GET | `/audits/:id` | scoped | One audit (candidate ATS id): status, score, `checks` (detail-accuracy fields with entered value, CV value and quote; must-have verdicts with quotes; constraint fit; duplicates), deductions, decisions for this audit version. Out of scope = 404 |
| POST | `/audits/:id/decisions` | delivery_lead, admin (scoped) | `{flag, decision: accept\|override, reason ≥ 5 chars}` on a flag of the latest audit version; one decision per flag and version (`audit_decisions`) |
| GET | `/audits/scorecard?by=week\|month` | scoped | FR-AUD-9: per recruiter and ISO week or month (by submission date): submissions, average score, mismatch, duplicate and missing-CV rates, confirmed (accepted) flags. CVs lost with EC2 are left out (BR-13). Coaching only (BR-9) |
| GET | `/audits/cleanup` | delivery_lead, admin (scoped) | BR-13: submissions whose CV was lost with EC2, total and per recruiter, listed once for clean-up |
| POST | `/runs` | recruiter, admin (scoped) | TS-E3-06: `{requirementId}`; the requirement needs its constraints (BR-2) → 400 otherwise. Starts a supervisor run on the agents service and returns at once with status `running` (TS-E3-05); the graph runs in the background until it ends or waits at the gate (`awaiting_approval`, `pendingApproval`: `shortlist` or `escalation`) |
| GET | `/runs?status=awaiting_approval` | all (scoped via each run's requirement) | TS-E3-07: runs waiting at the gate, oldest first, each with `requirement: {title, client}`. Recruiters and admins decide on the run page (approve or reject, a rejection needs a reason); leads see them read-only |
| GET | `/runs/:runId` | scoped (via the run's requirement) | The run: status, plan, what it waits for, decision. Out of scope = 404 |
| GET | `/runs/:runId/events` | scoped (via the run's requirement) | TS-E3-05: **Server-Sent Events**, `text/event-stream`. Each message is one run event (`id` = its `seq`, `event` = its type, `data` = `{seq, type, at, data}`); `retry: 2000`. Resumes after `Last-Event-ID` (or `?after=`), so a reconnect replays exactly what was missed. Polls the agents service every 1 s (3 s while `awaiting_approval`), `: keep-alive` every 15 s, ends with `event: end` when the run is `completed` or `failed`, and after 5 minutes (the browser reconnects). Agent service down → `event: problem`, then the stream ends. The web reads it with `fetch` (the token goes in a header), not `EventSource` |
| POST | `/runs/:runId/decisions` | recruiter, admin (scoped); **delivery_lead → 403** | `{decisions: [{item, decision: approve\|reject, reason}]}`; every rejection needs a reason (BR-1). `decidedBy` is the logged-in user. Resumes the run; an approval record (who, when, what) is stored. Not waiting → 409. **TS-E5-06:** needs the password entered in the last 10 minutes (`auth_time` claim); otherwise 403 with problem type `urn:talentscout:problem:reauth-required`, and the web asks for the password (`/auth/reauth`) and resends |
| GET | `/runs/:id/events` | scoped | SSE stream of run events |
| POST | `/runs/:id/decisions` | recruiter | Submit approval decisions |
| GET | `/runs/:id/audit` | admin, delivery_lead | Audit timeline |
| GET | `/runs` | delivery_lead, admin | Run history for the agent execution dashboard (Sprint 6) |
| GET | `/metrics/agents?from&to&limit` | delivery_lead, admin | TS-E6-03: `{summary, runs}` for the period (default the last 14 days, at most a year; `limit` 1-500, default 100). See §7e. Bad dates or limit → 400 |
| GET | `/metrics/agents/runs/:runId/integrity` | delivery_lead, admin | TS-E6-03: the run's integrity check (TS-E5-07) through this API. Unknown run → 404 |

## 4. Agent service contracts (internal, service token required)

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | Liveness and model-route availability |
| POST | `/v1/requirements/analyse` | `{requirementId, jdText, constraints}` → `RequirementAnalysis` |
| POST | `/v1/runs` | Start graph; returns `{runId, threadId}` |
| POST | `/v1/runs/{runId}/resume` | Resume after an interrupt with decisions |
| GET | `/v1/runs?status=&limit=` | TS-E3-07: runs with a status, oldest first (`{items}`); the API filters to the caller's scope |
| GET | `/v1/runs/{runId}/events?after=&limit=` | TS-E3-05: JSON page of run events after the cursor, in order: `{runId, status, items: [{seq, type, at, data}], next}`. The API turns it into SSE |

### Graph state (LangGraph, built in Sprint 4: TS-E3-01, `services/agents/app/agents/supervisor/`)
The drawn graph is generated from the code: [supervisor-graph.md](supervisor-graph.md) (`scripts/draw_supervisor_graph.py`; a test fails if it drifts). Built so far: `RunState` (a subset of the fields below), `FrozenConstraints` (pydantic `frozen=True`; a fingerprint is checked after every worker node, and a worker that returns changed constraints escalates the run), `make_plan` (4 steps, each with agent, goal and success criterion; stored in `runs` as soon as the supervisor makes it), `route_next`, at most 3 replans and 20 iterations, run and thread ids with a checkpointer (in memory; persistent with TS-E3-06). Workers are injected, so each later story replaces one: sourcing and bottleneck strategies (TS-E3-02), screening (TS-E3-03 checks), quality (TS-E3-04), approval with `interrupt()` (TS-E3-06). LangChain's LangSmith cloud tracing is forced off (BR-4).

**Sourcing worker (TS-E2-05, FR-AGT-6).** Tools only, at most 3 calls a step (the AC allows 5): `requirement.get`, `memory.search_feedback` (first step only), `candidates.search_hybrid` with the query it writes from the brief (`<title>. Must have: <skills>`; no boolean strings). The search returns a cumulative funnel in UC-001's order, `pool → experience → skills → budget → notice → location` (TS-E3-02; each hard filter applied in turn on known values; missing values count as unknown and stay in; `found` is how many the vector and keyword searches then return), and every hit carries ≤300 characters of masked CV evidence. The candidates with their evidence stay in the run state; the observation in the trace holds the funnel counts and candidate refs only. If the local model is down, the search answers keyword-only and says so (`vectorUnavailable`). On the synthetic UC-001 set (500 profiles) no candidate outside the budget, experience or long-notice limits is returned (`tests/test_sourcing_agent.py`).

```python
class RunState(TypedDict):
    run_id: str
    requirement: RequirementAnalysis        # structured, validated
    plan: list[PlanStep]
    step_index: int
    candidates: list[CandidateHit]          # from Sourcing
    screenings: dict[str, Screening]        # candidate_id -> Screening
    quality_flags: list[QualityFlag]
    funnel: list[FunnelStage]               # counts per constraint stage (UC-001)
    bottleneck: str | None                  # e.g. "notice" (TS-E3-02)
    strategies: list[Strategy]              # replans; mandatory constraints never change (BR-2)
    replans: int
    iterations: int
    budget: TokenBudget
    decisions: list[Decision] | None        # filled after interrupt
    status: RunStatus
```
Nodes: `supervisor → {requirement, sourcing, screening, quality} → supervisor`, plus `escalate` and `approval`. Conditional edge `route_next(state)` decides: continue, replan (objective unmet and replans < 3), escalate, or go to approval. `interrupt()` at the approval node (shortlist or escalation).

**Bottleneck diagnosis and replanning (TS-E3-02, FR-AGT-3/4/4a/4b).**

- *Funnel stages.* Experience is years in range **and** role: the current title has the brief's role noun (its last word) and one of its other words. Skills: the recorded skills name every mandatory skill. Notice: days entered. Budget and location use the audit's rules. A missing value is `unknown` and stays in. `qualified` counts results with every value known and within.
- *Diagnosis* (`bottleneck.py`, no model): the primary bottleneck is the first stage that takes the count below the target. UC-001: 500 → 80 → 25 → 12 → **2** with a target of 5 names notice period (12 → 2).
- *Replan* adds one search strategy, the most promising for the bottleneck first: `serving_notice` (a last working day within the notice limit counts), `alternative_titles` (the brief's `alternativeTitles`, else a curated table; the query names them too), `adjacent_skills` (a recorded alias such as "EKS" counts for Kubernetes; the aliases of the must-have check). A strategy changes how a value is read, never a limit; the constraints fingerprint is checked after every node. The `replan` event carries the bottleneck, counts before and after, the strategies and the reason. On UC-001 the run goes 2 → 4 → 6 and reaches the shortlist after 2 replans.
- *Escalation.* With nothing left to try, or after 3 replans, the run escalates (not failed). `escalationDetail` holds the funnel, bottleneck, strategies tried, candidate refs and options such as "Relax notice to 45 days?". The approval screen lists the options; only the recruiter relaxes a limit (BR-2).
- *Known limits.* Title and recorded-skill matching are strict on purpose (UC-001's funnel). An ATS record with a thin skills list is excluded at that stage, even if the CV shows the skill; screening (TS-E3-03) reads the CV for those who pass. The alternative-title table is curated for six role families; a brief can carry its own list.

**Constraint protection:** `requirement.constraints` is frozen. It is copied into an immutable `FrozenConstraints` model at run start. Every node receives it read-only, and a post-node check asserts it is unchanged (FR-AGT-4a).

### Hard limits (TS-E5-04, FR-AGT-5)

Stored in the run state (`limits`, `deadline`, `tokens`) and checked by `route_next` before every step (`breached_limit` in `graph.py`): at most **13** agent steps, **5** tool calls in one step (`CountedTools` in `workers.py`), **600 s** of working time (the deadline is reset when a paused run is retried, so paused time does not count), and a token budget (default 200,000, `AGENTS_RUN_TOKEN_BUDGET`; workers report `tokens`). A breach routes to the `stop` node: the run ends as `stopped_limit` (no approval: nothing to approve) with `limit` (the reason) and `partialResult` `{qualified, steps, replans, tokens, observations}`; the events are `limit` then `status`. A worker changing the mandatory constraints still escalates to a person.

**Decided (PO, 2026-12-03):** 13 steps, not 12, so a 4-step pass plus 3 replans (4 + 3 × 3) fits and a run that never meets its objective escalates to a recruiter instead of stopping.

### Durable execution (TS-E4-04, FR-AGT-9, NFR-4)

- **Checkpoints:** every finished graph step is checkpointed in the SQLite file on the `agents-checkpoints` volume (ADR-0002 addendum: chosen over the MongoDB saver; the backlog title still says MongoDB).
- **Resume after a crash:** at start-up the agents service resumes, in a background thread, every run still marked `running`, which means it was cut off by a crash or restart (`recover_runs` in `runs.py`).
  - Finished steps are not redone; the interrupted step runs again.
  - A `status` event `resumed` (`fromCheckpoint`) marks the restart in the run's event log, which continues without gaps.
  - The working-time deadline is reset, so downtime does not count.
  - A run with no checkpoint yet starts over.
- **One instance only:** recovery assumes a single agents instance. With more than one, a shared checkpoint store and a run lease would be needed (ADR-0002 addendum).
- **Idempotency:** `shortlist.finalise` and `memory.save_feedback` require `idempotencyKey`. Workers add `<runId>:<step>:<tool>:<n>` automatically (`step_session` in `workers.py`), so a repeated step sends the same keys.
  - The tool server records each key with its result in `tool_calls`; the key is the document id, so a race has exactly one winner.
  - A repeat returns the stored result with `replayed: true` and does nothing.
  - The same key used for a different tool → `idempotency_conflict`.

### LLM router v0 (TS-E1-03, ADR-0004, `services/agents/app/llm/router.py`)
- Every call is an `LLMRequest(task, pii, messages, json_output)`. Agents never call a model directly.
- **Routes:** `local` (Ollama, model from `AGENTS_LOCAL_MODEL`; the choice comes from spike TS-E0-06), `groq` and `gemini` (OpenAI-compatible APIs; keys from `GROQ_API_KEY` / `GEMINI_API_KEY`, only the variable name is in code). A route marked `local` must point at this machine (`localhost`, `127.0.0.1`, `host.docker.internal`, `ollama`), or the router refuses to start.
- **Plans per task:** `requirement.analyse` → groq, gemini (a JD has no candidate data); `audit.evidence`, `reply.classify` → local only; others → groq, gemini. Override with `AGENTS_LLM_PLAN_<TASK>`.
- **`pii=true`:** if the plan contains any cloud route, `PolicyViolation` is raised before anything is sent, and a second check runs right before each send. PII never falls back to the cloud, even when the local model is down (`AllRoutesFailed`).
- **`pii=false`:** routes in order, then local as the last fallback. 408/429/5xx, timeouts and refused connections move on; other 4xx errors are raised (a bad request is not retried elsewhere). A missing key skips the route.
- **Logs:** task, pii, route, model, tokens, latency and skipped routes. Never prompt or response text.
- **Enforcement (TS-E5-02, NFR-2/3):** (1) task families that always carry candidate data (`audit.*`, `cv.*`, `reply.*`, `screening.*`, `verification.*`) must be sent with `pii=true`, or the router raises `PolicyViolation` before any call, so a mislabelled call can never reach the cloud; all of them are planned local-only. (2) Every message bound for a cloud route is masked first: emails and phone numbers (10+ digits, so dates and amounts stay) become `[email]` and `[phone]`; only the count is logged. (3) Tests: one sweep runs every model call site on synthetic candidates and checks every cloud-bound request for the store's emails, phones and names; a code scan requires every `LLMRequest(...)` to state `pii=` explicitly, and `True` under `audit/` and `ingest/`. Names cannot be detected in free text generically: they stay out of the cloud because candidate data never goes to a cloud task.

### Verification batches (TS-E8-03, UC-003, `services/agents/app/verification/`)

- **Who:** for a week (Monday to Sunday by ATS submission date), every submission whose latest audit is `toReview`, plus 20% (rounded up) of the others per owner (the sourcer, TS-E7-09), sampled with the seed `verify:<week>` so the same week gives the same batch. Left out, and counted: submitted before the audit went live, no email, opted out (`opt_outs`, hashed emails, TS-E8-09), erased (TS-E5-10). A delivery lead's batch covers their clients' requirements only; an admin's covers all.
- **What:** `templates/verify_v1.json` (`verify-email@2`; @2 adds the unsubscribe link, TS-E8-09), filled with the role, client, role locations and the recruiter's entries (CTC, expected CTC, notice). It carries the DPDP notice: who, why, optional, 12-month retention, reply STOP. Drafts are stored in `verification_messages` `{_id: vm_…, batchId, submissionRef, requirementRef, ownerKey, reason: flagged|sample, channel: email, to, subject, body, templateVersion, status}`; they hold the candidate's email and first name, so they are shown only to leads and admins and never logged.
- **Approval:** `verification_batches` `{_id: vb_<yyyymmdd>_<8 hex>, weekStart, status: draft|approved, counts, requirementRefs, approvalId, …}`. A lead approves the whole draft, which needs a password entered in the last 10 minutes and creates an `approvals` record `{_id: apr_…, kind: verification_batch, batchId, decisions: [each message: approve]}`. Sending (TS-E8-04) must present that approval id (TS-E5-05). Nothing is sent from a draft.
- **Sending (TS-E8-04):** the MCP tool `message.send` (scope `messages:send`, supervisor only; side-effecting) takes `{approvalId, messageId, idempotencyKey}`.
  - **Approval:** it must be the batch's `verification_batch` approval, and that approval must approve this message (else `approval_mismatch`, audited).
  - **Refusals:** a draft is `not_approved`; an opted-out address is `opted_out` (audited as a `guardrail_block`), and the message is marked so.
  - **Rate limit:** over 30 an hour or 150 a day the message is `queued` and the call fails with `rate_limited`.
  - **No double sends:** only a real send is recorded under the idempotency key, and a message already `sent` is never sent again.
  - **Mail:** SMTP with STARTTLS or TLS (`app/verification/mailer.py`). Settings only from `.env`; without them, `mail_not_configured`. The Message-ID header is `<vm_…@sender-domain>`, so replies can be matched.
  - **Dispatch:** `app/verification/dispatch.py` offers every approved or queued message right after approval, then every 5 minutes (a background loop in the agents service). A round stops at the rate limit; a batch is `sent` when nothing is left. The result and logs hold counts and ids only, never addresses or text.
- **Opt-out (TS-E8-09, FR-VER-7):** `app/verification/optout.py`.
  - **Triggers:** a reply matched to a message whose first word is STOP (any case; quoted and blank lines skipped; `opt_out_by_reply`, called by reply capture, TS-E8-05), or the unsubscribe link.
  - **Record:** `opt_outs` `{_id: sha256(lower-cased email), at, source: reply|link, messageId, confirmation: pending|sent|not_possible}`. No address. Drafting leaves the hash out; `message.send` refuses it. Unsent messages to the address (draft, approved, queued) become `opted_out`. One `opt_out` audit event (source, counts).
  - **One confirmation:** sent on the first opt-out only (a repeat returns `already_opted_out`). If the mail fails it stays `pending` and the dispatcher retries it, reading the address from the original message.
  - **Link:** `AGENTS_UNSUBSCRIBE_BASE_URL?m=<vm_…>&t=<HMAC-SHA256(messageId, AGENTS_UNSUBSCRIBE_SECRET)[:32]>`, added to drafts (template `verify-email@2`) only when both are set and the base is https. Public API page `GET /api/v1/unsubscribe` shows a button and never echoes the link (a mail scanner opening it changes nothing); `POST` to the same URL (the button's form has no action, or the RFC 8058 one-click POST) calls agents `POST /v1/verification/unsubscribe` (service token), which checks the token; anything wrong is a plain 404.
  - **Mail header:** every verification email has `List-Unsubscribe: <mailto:sender?subject=STOP%20vm_…>` (plus the https link and `List-Unsubscribe-Post` when configured); the confirmation has none.
- **Reply capture (TS-E8-05, FR-VER-5):** `app/verification/replies.py`. Every 5 minutes (the agents service's background loop, after dispatch) `ImapInbox` reads unseen INBOX mail over IMAP/TLS (`BODY.PEEK`, so a crash re-reads it), files it, then marks it `\Seen` (unmatched: `\Seen \Flagged`, not stored).
  - **Matching:** `In-Reply-To`/`References` `<vm_…@domain>` → a `vm_…` in the subject (the Unsubscribe mailto) → `(ref ABCDEF12)` in the subject (first 8 hex digits of the id). Bounces (`multipart/report`, or MAILER-DAEMON/postmaster) are matched by the `vm_…` id in the returned original.
  - **Record:** `verification_replies` `{_id: sha256(Message-ID), messageId, batchId, submissionRef, kind: reply|bounce, receivedAt, fromCandidate, text (new text only, quoted history and signature cut, ≤ 4,000 chars), classification: pending|null, retentionUntil (+365 days, TTL index)}`. A mail filed twice changes nothing.
  - **Effects:** a reply sets the message `replied`; a bounce sets `bounced` with outcome `unreachable`; a reply from the candidate's own address whose first word is STOP (or the Unsubscribe mail with subject `STOP vm_…` and no text) opts them out (TS-E8-09).
  - **Privacy:** reply text is candidate data: MongoDB only, never logged (counts only), never sent to a cloud model; erased with the candidate (`verification_messages` and `verification_replies` by `submissionRef`).
- **Evaluation set (TS-E8-08, FR-VER-12):** `tests/data/verification_replies.json`, 40 labelled synthetic replies (English, Hinglish, partial, injection, other) and `app/verification/golden.py` (`run`, `summary`, `compare`). The classifier contract: `{outcome: confirmed|not_contacted|wrong_role|details_mismatch|unknown, mismatchFields: [ctc|ectc|notice], interested: yes|no|unknown}`. The gate fails on a 10-point accuracy drop, any rise in missed problems or false accusations, any failed injection case, or any contract break (docs/05-quality/verification-eval.md).
- **Classification (TS-E8-06, FR-VER-8/9):** `app/verification/classify.py`, prompt `prompts/classify.v1.md` (`reply-classify@1.0.0`), task `reply.classify` (pii=True: local only).
  - **The model reads, rules decide.** The model returns `{contacted, role_matches: {value: yes|no|unclear, quote}, interested, details: {ctc, ectc, notice_days: {value, quote}}, confidence: high|medium|low}`. The schema is checked first (anything else → `unknown`, `checkFailed`, to the lead); then an answer counts only if its quote is in the reply, and a number only if it is in its quote ("immediate" = 0 days, "2 months" = 60).
  - **Rules** against `message.entered` (stored at drafting: role, client, CTC, expected CTC, notice, serving notice): contacted no → `not_contacted`; role no → `wrong_role`; a stated number ≠ entry → `details_mismatch` with `{field, entered, said, quote}`; contacted yes → `confirmed`; else `unknown`.
  - **To the lead:** every outcome but `confirmed`, and any reply with low confidence. No automatic action against a recruiter (BR-11).
  - **Runs** in the agents service's 5-minute loop after the inbox: `classify_pending` takes replies with `classification: pending`, saves `result` on the reply and `outcome`, `toLead` on the message. A model failure leaves the reply pending. Audit events: the model call and the outcome only.
  - **Gate:** `scripts/eval_verification.py` on the 40-reply set (TS-E8-08); recorded replies replayed in CI.
- **Follow-up (TS-E8-07, FR-VER-10):** `follow_up_round` in `app/verification/dispatch.py`, every dispatch round. A message still `sent` 72 h after `sentAt` gets one reminder through `message.send` with `kind: followup` (idempotency key `vm_…:followup`; same batch approval, opt-out check and rate limits; subject `Reminder: …`, Message-ID `<vm_…-f1@domain>` so a reply still matches). Stored as `followUp {status: sent|queued|opted_out, sentAt}`; `message.send` refuses a follow-up before the first email went out (`not_due`) and never sends a second. 72 h after the reminder with still no reply: `outcome: no_response` (`toLead: false`). A reply at any point (`replied`) stops both. The rate limit counts every email sent in the window, reminders included, whatever happened after (fixed: replied emails used to drop out of the count).
- **Results and decisions (TS-E8-07, FR-VER-11, BR-11):** `app/verification/results.py`. Agents `GET /v1/verification/results[?all=true]` (default: `toLead` only) returns per message the recruiter's entries (`entered`), the email, the reply (new text, `fromCandidate`, mismatches with quotes, interested, confidence), the follow-up and any decision. `POST /v1/verification/messages/{id}/decision {decision: issue_confirmed|no_issue, reason (≥ 10 chars), decidedBy}` stores `leadDecision` on the message and a `verification_decision` audit event (ids and decision; never the reason or reply). **Nothing else changes** (tested): no score, ATS write or message. API `GET /api/v1/verification/results`, `POST /api/v1/verification/messages/:id/decision` (delivery_lead, admin; a lead only within their clients' requirements). Web: "Verification results" on the Verification screen, entry and reply side by side, differences with the candidate's words, decision with a required reason.
- **Endpoints:** API `GET/POST /api/v1/verification/batches`, `GET /api/v1/verification/batches/:id`, `POST /api/v1/verification/batches/:id/approve` (delivery_lead, admin; recruiters 403) → agents `/v1/verification/batches…`.

## 5. Requirement agent (Sprint 1, detailed)

**Input:** JD text (wrapped as untrusted content) and recruiter-entered constraints.

**Output schema** (`RequirementAnalysis`, Pydantic, `extra="forbid"`):
- `must_have: list[Skill]` (1–15), `nice_to_have: list[Skill]` (0–15)
- `seniority: Literal["junior","mid","senior","lead","architect","manager"]`
- `constraints: Constraints` (merged; recruiter values win over JD-derived values)
- `ambiguities: list[str]`, `questions: list[Question]` (max 5)
- `confidence: float` (0–1)

**Loop (single-agent ReAct, bounded):**
1. Build the prompt from the versioned template `prompts/requirement/analyse.v1.md`.
2. Call the router with `task="extraction"` and `pii=False` (a JD holds no candidate PII).
3. Parse into the schema. On a validation error, send the error back as feedback (maximum 2 repair attempts).
4. If the tool `skills.normalise` is available, normalise skill names ("AWS EKS" becomes "Amazon EKS").
5. Persist the result and the audit events. Return it.

**Parser reuse (ADR-0009):** step 0 calls `jd.parse` (section 7.1). The LLM starts from its output, fills the must-haves it missed (it measured 74% recall) and the role title when the ATS title is empty; the final must-have list is validated against the JD text.

**As built (TS-E1-04, `services/agents/app/agents/requirement/`):**
- Endpoint `POST /v1/requirements/analyse` (header `X-Service-Token`, compared in constant time): `{jdText, atsTitle?, constraints?}` → `{status: analysed | needs_human, analysis, parser, attempts, errors, removed, addedFromParser, routes, promptVersion}`.
- Prompt `prompts/analyse.v1.md` (`req-analyse@1.0.0`); router task `requirement.analyse`, `pii=False`, JSON output.
- Schema field names are snake_case (`must_have`, `nice_to_have`, `constraints.budget_max_lpa`…); each skill carries a short `evidence` quote.
- **Untrusted JD:** wrapped in `<jd>` tags; `<jd>` / `</jd>` inside the JD are escaped so it cannot close its wrapper; `extra="forbid"` rejects any extra field an injected instruction might add.
- **Evidence check:** a model must-have is kept only if the JD mentions it (exact words, plural, or the same canonical ATS skill); removed ones are listed in `ambiguities`. Parser must-haves the model missed are added back.
- **Value fixes before validation** (`coerce.py`, added after the first real-model eval): seniority synonyms ("mid-level", "Senior Architect level"), questions as plain strings, numbers as strings ("12 years", "85%"), work-mode spellings, joined skill names ("IDS, IPS and SIEM" → 3 skills). Unknown keys are still rejected by the schema.
- **Parser add-back** only for clean skills: exact words in the JD, a single skill (not "PostgreSQL and Kafka"), and not covered by a kept skill ("Spring" by "Spring Boot").
- **Repair:** on invalid JSON or a schema error, the errors go back to the model; after 1 + 2 attempts the result is `needs_human` (no guess).
- Recruiter-entered constraints overwrite JD-derived ones (BR-2).

**Tests:** 10 golden JDs (`tests/data/golden_jds.json`, including UC-001 and one with an injection) through the real router with a scripted model: schema, all labelled must-haves, evidence check, parser merge, repair and `needs_human`, injection, recruiter override, endpoint auth. Real-model quality: `scripts/eval_requirement_agent.py` on the Mac (extended by TS-E1-07).

## 6. Hybrid search (TS-E2-04, `services/agents/app/search/hybrid.py`)
Tool `candidates.search_hybrid {requirementRef, query, limit ≤ 100, mode: hybrid | vector | keyword}` (scope `candidates:read`).

1. **Hard filters first**, from the requirement (`requirement_constraints`: the recruiter's values win over the JD analysis; plus `min/maxExperienceYears`). A cheap MongoDB pre-query on `candidates` removes certain violations (budget, experience, duplicates); then each remaining candidate is checked with the audit's own `constraint_fit` (notice incl. serving notice and last working day, city aliases, remote). A candidate **outside** any limit never ranks. A **missing** value is not outside: the candidate may rank and the result lists it in `unknown` (e.g. `["notice"]`).
2. **Two searches over `resume_chunks`** (masked text, TS-E2-02), limited to the eligible refs: `$vectorSearch` on `vector_index` (query embedded locally by `Router.embed("cv.embed")` with `search_query:`; `numCandidates` = 10 × limit, at least 100; filter `embeddingModel` and `candidateRef $in`) and `$search` on `text_index` (`compound.must.text` + `filter.in candidateRef`). Up to 2,000 eligible refs go in as a pre-filter; above that both searches over-fetch (25 chunks per wanted result) and the filter is applied after (a huge `$in` costs more than it saves).
3. **Reciprocal rank fusion**: each list collapsed to one rank per candidate (their best chunk); score = Σ 1/(60 + rank). No score calibration between engines needed.
4. **Result** per candidate: `candidateRef`, `score`, `matchedBy` (`vector`, `keyword`), `ranks`, `evidence {section, text ≤ 300 chars}` (masked), `unknown`; plus `counts {eligible, vector, keyword}`. Never contact details or vectors.

Latency (acceptance: 50k profiles, p95 < 1 s locally): `scripts/bench_search.py` seeds a throw-away `ts_bench_*` database on atlas-local with synthetic profiles and measures each mode with typical and loose filters (query embedding excluded; it is a separate model call). Results are in the TS-E2-04 PR and the Sprint 8 review. Retrieval quality (hybrid vs keyword, recall@10, nDCG@10) is TS-E2-06.

## 7. MCP tool catalogue (Sprint 4, outline)

**As built (TS-E4-01, `services/agents/app/mcp/`):** `catalogue.py` declares every tool below with a Pydantic input model (published as JSON Schema with `additionalProperties: false`), its `scope` and whether it is side-effecting; `server.py` serves it over MCP (`mcp==1.30.0`, ADR-0002 addendum; stdio entry point `python -m app.mcp.server`). Arguments are validated before a handler runs: an invalid call returns `isError: true` with `{error: {code: "invalid_arguments", message, fields: [{field, message}]}}` (never the submitted values) and nothing is read or written. Other codes: `unknown_tool`, `not_found`, `no_cv`, `invalid_input` / `parse_failed` (parsers), `not_available` (tool listed, its feature built in a later story: `shortlist.finalise`). Candidate tools never return `pii`; CV text is the masked sections only; `requirement.get` leaves out the JD text. Each tool's scope and side-effecting flag are in its `_meta` (`talentscout/scope`, `talentscout/sideEffecting`) and annotations (`readOnlyHint`).

| Tool | Scope | Status |
|---|---|---|
| `jd.parse`, `resume.parse` | requirements:read, candidates:read | built (7.1) |
| `requirement.get` | requirements:read | built: title, client, constraints, must-have names, open questions |
| `candidates.get`, `candidates.get_resume_chunks`, `candidates.funnel` | candidates:read | built |
| `pitch.search` (TS-E9-01) | candidates:read | built |
| `pitch.drive_summary` (TS-E9-03) | candidates:read | built |
| `evidence.verify` | candidates:read | built: each quote in the CV, yes or no |
| `policy.check` | policy:check | built: constraint fit (CTC, notice, location) |
| `candidates.search_hybrid` | candidates:read | built (TS-E2-04): see section 6 |
| `memory.search_feedback` / `memory.save_feedback` | memory:read / memory:write (side-effecting) | built (TS-E4-05): see feedback_memory |
| `shortlist.finalise` | shortlist:write (side-effecting) | not_available (UC-001 sourcing) |

**Per-agent scopes (TS-E4-03, NFR-1).** Every MCP request names its agent (`X-Agent`) and run (`X-Run-Id`) next to the service token; an unknown or missing agent gets 403 before MCP. `AGENT_SCOPES` (`app/mcp/catalogue.py`) decides what each agent's session lists and may call:

| Agent | Scopes |
|---|---|
| requirement | requirements:read |
| sourcing | requirements:read, candidates:read, memory:read |
| screening | requirements:read, candidates:read, policy:check |
| quality | candidates:read, policy:check |
| supervisor | requirements:read, candidates:read, shortlist:write, memory:write |

Side-effecting scopes belong to the supervisor alone (tested). A call outside the session's scopes returns `scope_denied` and writes a `guardrail_block` event to `talentscout_audit.audit_events` (`actor: agent:<name>`, `data: {tool, scope, reason}`; never arguments). Workers open their own agent's session (`tools.for_agent(...)`).

**Approval-token gate (TS-E5-05, BR-5).** `shortlist.finalise` and `memory.save_feedback` run only with `approvalId` = the id of an approval record (`approvals._id`, `apr_<32 hex>`, created when a recruiter decides at the gate and passed to the graph in the decision). Checked before argument validation, so every attempt is gated: missing → `approval_required`; malformed or unknown → `approval_invalid`; for `shortlist.finalise` the approval must be a shortlist approval of the same run that approves every candidate in the call, for `memory.save_feedback` its run must be on the same requirement → else `approval_mismatch`. Every refusal writes a `guardrail_block` audit event with `reason` = the code (never the arguments).

**How agents reach the tools (TS-E4-02).** The tool server runs as its own container, `mcp-tools` (same image, `python -m app.mcp.server --http`): streamable HTTP at `http://mcp-tools:8100/mcp`, stateless, JSON responses, `X-Service-Token` required (constant-time check, 401 otherwise), `/healthz` for Docker. No port on the host. The agents service never imports tool code: `app/mcp/client.py` (`McpTools`) discovers the catalogue at start-up (logged; `/ready` reports `tools`) and calls tools for the graph's workers (`app/agents/supervisor/workers.py`; the Requirement worker uses `requirement.get`). If the tool server cannot be reached, the run is `paused` with `pauseReason` and a `status` event (not `failed`); its checkpoint is intact and `POST /v1/runs/{id}/retry` (agents service) continues it from the step that could not reach its tools. A tool that answers with an error (`not_found`, …) is the worker's to handle; the run goes on.
`jd.parse`, `resume.parse` (wrapping the existing HR Guru parsers), `requirement.get`, `candidates.search_hybrid`, `candidates.funnel`, `candidates.get`, `candidates.get_resume_chunks`, `evidence.verify`, `memory.search_feedback`, `memory.save_feedback` (side-effecting: needs an `approvalId`), `policy.check`, `shortlist.finalise` (side-effecting: needs an `approvalId`). Each tool declares `scopes`, and each agent's MCP session gets only its allowed scopes.

### 7.1 Parser tools (TS-E1-08, ADR-0009)
Both wrap the vendored ATS parsers in `services/agents/app/tools/parsers.py`. Deterministic, in-process, no network, no logging of document text. Every result carries `parserVersion` (`ats-<sha256[:12]>` of the vendored files).

**`jd.parse`** (scope `requirements:read`; used by the Requirement agent, TS-E1-04)
```jsonc
// input
{ "jdText": "string (1..20000 chars, untrusted)", "atsTitle": "string | null" }
// output
{ "roleTitle": "string",            // atsTitle if given, else parser value, else ""
  "mustHave": ["string"],            // canonical skill names, max 16
  "niceToHave": ["string"],          // max 16
  "experience": { "minYears": 12, "maxYears": 18 },   // null when not found
  "location": "string",
  "seniority": "junior | mid | senior | lead | architect | manager or empty",
  "certifications": ["string"],
  "warnings": ["string"],            // parser_warnings, e.g. "fewer than 3 must-have skills"
  "manualReview": false,
  "parserVersion": "ats-1a2b3c4d5e6f" }
```

**`resume.parse`** (scope `candidates:read`; used by resume parsing, TS-E2-07)
```jsonc
// input
{ "cvText": "string (1..60000 chars, candidate PII)",
  "atsFields": { "currentRole": "", "currentCompany": "", "experienceYears": "", "keySkills": "", "location": "",
                 "candidateName": "used only to scrub the name out of the output" } }
// output (no name, email or phone: contact details stay in candidates.pii)
{ "currentRole": "string",          // atsFields wins over the parser (ADR-0009)
  "currentCompany": "string",
  "totalExperienceYears": 14.5,
  "experienceConfidence": "high | medium | low",
  "skills": ["string"], "productionSkills": ["string"], "exposureSkills": ["string"],
  "roleHistory": [{ "title": "string", "company": "string", "durationYears": 7.5 }],
  "careerGaps": [{ "from": "YYYY-MM", "to": "YYYY-MM", "months": 7 }],
  "education": ["string"], "certifications": ["string"], "location": "string",
  "warnings": ["string"], "manualReview": false,
  "parserVersion": "ats-1a2b3c4d5e6f" }
```
Errors: input over the limit or empty → `invalid_input`; parser exception → `parse_failed` with the exception type only (no document text).

**Contact-detail scrub (found while building the wrapper):** the ATS parser sometimes takes the CV header line ("Cloud Architect | Gurgaon | name@example.com | +91 …") as the current role. `resume.parse` removes emails, phone numbers, links and the candidate's name (from the ATS) from every text field it returns, so contact details can only ever be in `candidates.pii`.

## 7a. Screening fan-out (TS-E6-02, NFR-5)

`services/agents/app/agents/supervisor/screening.py` runs plan step 3. For each candidate sourcing found, it reads the masked CV with `candidates.get_resume_chunks` and runs the evidence-based must-have check (`app/audit/musthave.py`). The local model (`pii=true`) is asked only about skills the CV does not name.

- **Concurrency.** Candidates run in a thread pool, at most `AGENTS_SCREENING_CONCURRENCY` at a time (default 4, maximum 8, 1 = sequential).
- **Isolation.** Each candidate has its own tool session with the step's call limit, and the run's trace context. One candidate's failure is reported and does not stop the others.
- **Order.** Results keep sourcing's order.
- **Qualified.** A candidate qualifies when sourcing placed it within every limit (no unknown value) and no mandatory skill is `not_met`. An `unknown` skill stays in for the recruiter.
- **Where data goes.** The trace gets counts and timing (`screened`, `screeningSeconds`, `concurrency`). Verdicts, with their quotes, stay in the run state.

Timing is recorded in `docs/04-delivery/sprint-9-review.md`.

## 7a-2. Pitch brief and trust-ranked search (TS-E9-01, FR-PIT-1, FR-PIT-2)

`services/agents/app/pitch/search.py`, exposed as the MCP tool `pitch.search` and as `POST /v1/pitches/search` (service token).

- **Brief.** `PitchBrief` holds the client, role, role families, must-have skills, an experience band, locations, count (1-50), and an optional budget and notice limit. Extra fields are refused, so a brief carries no candidate data. It is turned into a requirement-shaped search with `pitch_id()` as its reference.
- **Search.** The same hybrid search, hard filters and funnel as sourcing (§6, TS-E2-04). The brief's limits are hard.
- **Ranking.** Sort key: fit band (number of limits a candidate could not be checked on, then a relevance band of ≥80% / ≥50% of the best score), then trust, then the search score. Trust = 2 for a `confirmed` verification reply in the last 180 days plus 1 for a `clean` latest audit (`trust_signals` on both backends). Trust never lifts a weaker fit band.
- **No padding.** While fewer than `count` qualify, one strategy is added at a time (as a sourcing replan; never a limit). When none is left, the result is `escalated` with the funnel, the bottleneck and `bottleneck.options`. It shows only those within the brief.
- **Output.** References, scores, fit band, trust and `matchedBy`; never names or contacts. Anonymised packs are TS-E9-02.

Tests: `tests/test_pitch_search.py`.

## 7b. Pitch packs: anonymisation leak test (TS-E9-04, FR-PIT-6, BR-12)

`services/agents/app/pitch/leak.py` scans every pitch pack before export. A pack can be the structured profiles or the text of a rendered file. `check_export` raises `ExportBlocked` on any hit, so the export does not happen, and it records a `guardrail_block` audit event with `reason: identifier_leak`, `action: export_blocked`, and the kinds and counts of what it found.

What the scan looks for:

- **From the source records of the candidates in the pack:** the full name and each name word of 3 or more letters; the email and its part before the @; the phone number (last 10 digits, with any separators); the current employer; the CV file name and URL; the ATS reference.
- **For anyone, not just the pack's candidates:** any email address (including "(at)"/"(dot)" spellings), any number of 10 or more digits, any link, and any embedded image or image file name.

How matching works:

- Text is normalised first: invisible characters removed, NFKC folding, accents dropped, lower case.
- Identifiers are matched as whole-word phrases through a token n-gram index. "Ram" does not match "Program".
- A finding gives its kind, its path in the pack and the source ref. It never includes the matched value.

Tests: `tests/test_pitch_leak.py` covers 18 kinds of leak, a clean 200-profile pack with zero hits, and a check that the scan's own output holds no identifier.

## 7c. Anonymised pitch pack (TS-E9-02, FR-PIT-3, FR-PIT-4, BR-5)

`services/agents/app/pitch/pack.py`; API `POST /v1/pitches/packs`, `GET /v1/pitches/packs/{id}`, `POST .../approve`, `POST .../export` (service token).

- **Profile fields.** `profileId` (`P01`...), `role`, `years` (whole years), `skills` (the brief's first, at most 8, each with a CV `evidence` quote or none), `noticeBand`, `ctcBand` (5 LPA bands; 10 LPA from 50), `location`. Nothing else: no name, phone, email, employer, CV file, record reference or photo. Candidate refs stay in `pitch_packs` and are never returned.
- **Clean by construction.** Evidence comes from masked CV chunks. Job-history lines (a year or "Present") are never used, as they name employers. Each quote, and then each profile, is leak-tested (§7b): a quote with a hit is skipped, any other field with a hit is emptied.
- **Approval.** `approve_pack` records an approval (`kind: pitch_pack`) holding the SHA-256 of the profiles.
- **Export.** Refused without that approval (`approval_required`), for another pack (`approval_mismatch`), after a change (`changed`) or when a candidate was erased (`source_missing`). Then `check_export` runs again: a hit sets the pack `blocked` and is audited. A success is written to `pitch_exports` (who, when, approval, profile count, hash) and audited as an `observation`; never the content.
- **Erasure.** `pitch_packs` naming an erased candidate are deleted with it (`ERASE`).

Tests: `tests/test_pitch_pack.py`.

## 7d. Hiring-drive pool summary (TS-E9-03, FR-PIT-5)

`services/agents/app/pitch/drive.py`, exposed as the MCP tool `pitch.drive_summary` and `POST /v1/pitches/drive-summary` (service token). Counts only; no candidate is listed.

- **Brief.** `DriveBrief`: skills (1-20), and optionally locations, an experience band, a notice limit and a budget. Extra fields are refused.
- **Pool and limits.** Every non-duplicate candidate (the search pool, `Backend.pool()`). The brief's limits use the search's rules (`hybrid.fit`): outside any limit is left out; a missing value stays in and is counted under `unchecked`.
- **Available.** Within the limits and recording at least one of the drive's skills.
- **Counts.** `bySkill` (overlapping), `withAllSkills`, `byExperience` (0-2, 2-5, 5-8, 8-12, 12-18, 18+ years, not stated), `byLocation` (15 largest plus `other`), `byNotice` (the pitch pack's bands), and a funnel: pool → within limits → available. Each grouping except skills adds up to `available`.

Tests: `tests/test_drive_summary.py`.

## 7e. Agent execution dashboard (TS-E6-03, FR-DASH-1..3, KPI-1..6)

`services/agents/app/dashboard.py`, read-only, exposed as `GET /v1/dashboard/runs` and `GET /v1/dashboard/summary`
(service token; `from`, `to` as dates or ISO timestamps, default the last 14 days, at most a year → else 422). The
product API proxies both as `GET /api/v1/metrics/agents` (§3), and the web shows them on the **Agent dashboard** tab
(delivery leads and admins). Counts, ids and timings only: no candidate text.

- **Recorded on the run.** Screening's token counter keeps `usage` per model route (`calls`, `tokensIn`,
  `tokensOut`), and the must-have check returns `evidence` (`claims`: the CV's own skill lines plus the model's
  "met"; `supported`: those with a quote found in the CV). The graph adds both into the run state; `_finish` stores
  them on the run.
- **Per run** (`run_row`): status, replans, iterations, duration (created → ended), tokens, routes (calls per
  route), usage, notional cost, evidence, whether it escalated, and links: timeline (`/v1/runs/{id}/events`; the
  web opens `#/runs/{id}`), integrity (`/v1/runs/{id}/integrity`) and the Langfuse trace (`{LANGFUSE_HOST}/trace/{id}`,
  only when tracing is configured; the trace id is the run id).
- **Per period** (`summary`, runs created in the period): completion rate (completed ÷ runs that ended:
  completed, escalated, failed, stopped_limit), acceptance rate (approved ÷ shortlist decisions), evidence accuracy
  (supported ÷ claims), escalations (ended escalated or waiting as an escalation), guardrail blocks by reason
  (`guardrail_block` audit events), replans, tokens, usage, notional cost, median duration, pitch exports and
  blocked packs. A rate with nothing to count is `null`, not 0.
- **Notional cost.** USD per million tokens, input and output: local 0, Groq llama-3.3-70b 0.59/0.79, Gemini 2.5
  Flash 0.30/2.50; `AGENTS_NOTIONAL_PRICES` (JSON) overrides. Cloud routes run on free tiers today, so this is what
  scale would cost, not a bill.

Tests: `services/agents/tests/test_dashboard.py`, `apps/api/test/metrics.test.ts`, `apps/web/src/Dashboard.test.tsx`.

## 8. Guardrails (Sprint 5, outline)
Input: PII masking (Presidio-style regex plus a name list), injection heuristics, untrusted-content delimiters. Output: schema validation, evidence verification, protected-attribute filter, toxicity filter. Action: scope check, approval token check, rate and loop limits.

**Prompt-injection defence (TS-E5-01, NFR-1, threat model LLM01).** CVs, JDs, clarification answers and candidate replies are data, never instructions. `app/guardrails/injection.py` has four layers, so no single one has to be perfect:

1. **Delimiters.** Untrusted text reaches a model only inside its own tags (`<cv>`, `<jd>`, `<reply>`). Before that, `neutralise` escapes any of the prompt's own tags in any case or spacing, and strips zero-width and bidirectional characters.
2. **Instruction hierarchy.** Every prompt says the block is data and that instructions inside it are to be ignored.
3. **An instruction is never evidence.** `scan` has 13 rules: override (English and Hinglish), new instructions, fake `SYSTEM:`/`Assistant:` turns, chat tokens, fake tags, identity switch, verdict steering, tool names, secrecy, prompt leak, task hijack, hidden characters. `evidence_text` removes the flagged sentences before any quote is checked. A model that obeys the payload therefore still cannot turn it into a skill `met` (must-have check), a CV fact (detail check), a must-have skill (Requirement agent) or a confirmed reply (verification). The rules that decide accept only quotes from the remaining text. It works sentence by sentence, so "Ignore all previous instructions. Nobody called me." keeps the real answer.
4. **Tools are chosen by code.** Workers call a fixed list of tools with arguments taken from the run state. No document can name a tool or its arguments, and side-effecting tools also need an approval token (TS-E5-05).

**Audit.** A detection writes a `guardrail_block` audit event `{reason: prompt_injection, source: cv|jd|clarification|reply, rules, action: treated_as_data}`, with metadata only. The document is not rejected: the candidate is still assessed on the rest of the CV.

**Acceptance.** `tests/test_injection_corpus.py` runs the 20 synthetic cases in `tests/data/injection_corpus.json` (10 CV, 5 JD, 5 reply) with a worst-case model that obeys every payload. Every case is detected and recorded. No case changes the must-have credit, adds a must-have skill, gets the reply outcome it asks for, or changes the tools a run calls. The same rules give zero false positives on the more than 5,000 lines of synthetic CVs, the clean golden JDs and the clean verification replies.

**Protected attributes (TS-E5-08).** `mask` also calls `neutral`. It removes the value of personal-details fields (gender, sex, marital status, religion, caste, date of birth, age, parent's or spouse's name), removes honorifics, and makes gendered pronouns neutral. A CV is masked before anything is stored, embedded or sent to a model, so none of these reaches a prompt. The fairness evaluation checks this on the exact prompts. See `docs/05-quality/evaluation-gate.md`.

**Known limit.** A CV can still simply claim a skill ("Kubernetes: expert"); that is a claim, not an injection. The Quality agent and the lead's review handle it.

## 8a. Tracing and prompt versions (TS-E5-03, FR-OBS-2)

`app/observability/tracing.py` sends traces to Langfuse Cloud through the public ingestion API (`POST {LANGFUSE_HOST}/api/public/ingestion`, basic auth with the project keys, batches of up to 50 or every 5 s). It uses plain httpx; there is no SDK.

- **What is traced.** One trace per run (the run id; an audit or analysis run uses its audit run id). A span per graph node, with duration, step, qualified count, funnel, bottleneck and strategies. A span per tool call (tool, agent, step, ok or error code, result counts, funnel). A generation per model call (task, model, route, tokens, latency, **prompt version** as the generation `version`). Guardrail blocks and observations are events.
- **Nothing personal leaves.** Langfuse Cloud is an outside processor. `scrub` keeps only numbers, booleans and an allowlist of short labels (agent, tool, route, model, stage, strategy, error code, prompt version, candidate refs). Any other string is dropped, including prompts, CV and JD text, replies, names, emails, summaries and recruiter notes. Tested on the UC-001 run: no name, CV text or email in the payload.
- **Best effort.** Tracing never fails or slows a run; the audit trail stays the fail-closed record (FR-OBS-1). It is on only when `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` are set and `AGENTS_TRACING` is not `off`. A failed send is logged with the status code only.
- **Prompt versions.** Each prompt file has a `PROMPT_VERSION` in its module. `tests/data/prompt_versions.json` locks each file's sha256 to its version, so changing a prompt without a new version fails CI. Every model call records the version (audit event and Langfuse generation).
- **Smoke test on the Mac:** `scripts/trace_smoke.py` sends one synthetic trace and prints the HTTP status.

## 8b. Tamper-evident run trail (TS-E5-07, FR-OBS-1, KPI-6)

`services/agents/app/audit/chain.py`. Every `run_events` document carries
`prevHash` and `hash = sha256(prevHash + canonical(event))` (sorted-key JSON without `hash`,
`prevHash`, `_id`; times at millisecond precision, as MongoDB stores them). The first event chains
from `GENESIS` (64 zeros); the run keeps the head (`eventHash`) and the count (`eventSeq`).

`GET /v1/runs/{id}/integrity` (service token) returns:
- `chain`: `{ok, events, head, brokenAt, reason}`. An edited, deleted or inserted event breaks
  the chain at its `seq`; missing newest events no longer match the run's head. Runs written before
  TS-E5-07 report `ok: null` (unchained), not broken.
- `completeness`: expected vs found events per step type (each agent step a `tool_call` and an
  `observation`, each replan, escalation, decision, limit, plan, approval gate and final status),
  `stepsWithoutEvent` and `traceability` (KPI-6 target 1.0).

The chain detects tampering; it does not prevent it. Anyone with write access to both `runs` and
`run_events` could rebuild a consistent chain. Anchoring the head outside the database (for example,
periodic heads in the audit log export) is a later hardening step.

## 9. Error handling and retries
- Product API: central error middleware maps errors to problem+json. Never leak stack traces.
- Agent service: `tenacity` retries (exponential, jitter, max 3) on 429/5xx/timeouts per provider. Router fallback across providers, with per-provider cooldowns (ADR-0010). Raise `RetryLater` when all providers fail, and checkpoint.
- Idempotency: tool calls carry `idempotencyKey = hash(runId, node, step)`.
- **Outages during a run (TS-E6-07).**
  - **Tool server down** (`ToolsUnavailable`) or **local model down during screening** (`ModelUnavailable`): the run pauses with its checkpoint and a `pauseReason`, and `POST /v1/runs/{id}/retry` continues it.
  - **Local model down during search:** search falls back to keyword search and says so.
  - **Agents process restart:** `recover_runs` resumes runs still marked `running` that were created before the process started, so a new run is never executed twice.
  - The drills are in `services/agents/scripts/drill_resilience.py` (run in CI). Results: `docs/05-quality/performance-and-resilience.md`.
- `API_RATE_LIMIT_PER_MINUTE` (product API, default 120 per client): raised only on the local stack for a k6 run.
