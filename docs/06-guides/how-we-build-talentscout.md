# How We Build TalentScout

A guide to how TalentScout is being built for HR Guru: how it was designed, built, tested and deployed, and the main problems we hit along the way. It is written for anyone who joins the project, reviews it, or wants to repeat the approach. Status as of **2026-12-03**: Sprints 0–6 are complete. The **submission quality audit (UC-002)** runs live on the Mac, now evidence-checked by a Quality agent, fair to sourcers, and aware of open client questions. The **UC-001 agent graph** runs with an approval gate, a live view, hard limits and crash recovery, and its agents reach tools only through an MCP server with per-agent scopes and approval tokens. **Sprint 7 (candidate verification by email, UC-003) is under way:** the DPDP pack, weekly verification batches approved by a lead, sending by email within limits, and the email opt-out are built; reply capture is next. 64 of 91 stories (222 of 329 points) are done, about 13 weeks ahead of the plan; 4 stories were removed from scope.

Contents:
1. [What we are building](#1-what-we-are-building)
2. [How we work](#2-how-we-work)
3. [Design](#3-design)
4. [Build](#4-build)
5. [Testing](#5-testing)
6. [Deployment](#6-deployment)
7. [Main issues faced and how we solved them](#7-main-issues-faced-and-how-we-solved-them)
8. [Where we are and what is next](#8-where-we-are-and-what-is-next)
9. [Lessons learned](#9-lessons-learned)

---

## 1. What we are building

**HR Guru ATS** is the live applicant tracking system that HR Guru's recruiters use every day (25 recruiters in the MVP). Sourcers find candidates, mostly on Naukri, screen them, and upload them into the ATS against a client requirement. The ATS is the **system of record**: candidates, CVs, the details recruiters enter, and requirements.

**TalentScout** is a team of supervised AI agents that acts as the **quality and trust layer over the ATS**. In priority order:

| # | Use case | What it does |
|---|---|---|
| 1 | [UC-002 Submission quality audit](../00-discovery/UC-002-submission-quality-audit.md) | Checks every submission against the requirement and the candidate's own CV: must-have skills with evidence, recruiter-entered details vs the CV, budget and notice fit, duplicates, completeness. Produces a score, a lead review queue and recruiter scorecards |
| 2 | [UC-003 Candidate verification](../00-discovery/UC-003-candidate-verification.md) | Asks the candidate on WhatsApp and email, after a lead approves the message: were you contacted for this role, are you interested, are these details right? Flags possible false submissions |
| 3 | [UC-004 Client pitches and drives](../00-discovery/UC-004-client-pitches-and-drives.md) | Reuses the audited, verified pool for anonymised client pitch packs and hiring-drive summaries |

Ground rules that shaped every decision:
- **People decide.** Agents recommend. They never reject candidates, never act against recruiters automatically, and never contact anyone without an approval.
- **Real candidate data stays on HR Guru hardware.** It is processed only by local models, never sent to free cloud AI services, and never put in git, logs or test data.
- **$0 cash budget.** Free tiers and owned hardware only (a MacBook M2, 16 GB).

## 2. How we work

**Lifecycle with gates.** The project follows six phases, and each ends with a gate ([ways of working](../04-delivery/ways-of-working.md)):

```
Discovery → Solution & architecture → Engineering planning → Incremental build → AI governance → Deployment & pilot
 (BRD/PRD)     (HLD, ADRs, threat model)  (backlog, sprints)    (2-week sprints)     (guardrails, evals)   (pilot report)
```

**One developer, several hats.** The same person acts as Product Owner, Engineering Manager, Architect, Tech Lead, Developer and QA, using AI coding assistants (Claude Code, Codex). Each hat has written responsibilities, so it's always clear which decision was made in which role.

**Scrum, with written rules:**
- **Definition of Ready:** a user story, Given/When/Then acceptance criteria including a failure case, an estimate, and the privacy impact noted.
- **Definition of Done:** merged through a PR with CI green, tests for the new logic, no new high or critical vulnerabilities, no secrets or real personal data, docs updated, and the acceptance criteria demonstrated. For changes to the live ATS, the PO also confirms it works on the live system.

**One backlog source of truth.** Stories live in [`backlog.json`](../04-delivery/backlog.json). A script (`scripts/backlog_to_md.py`) generates the backlog, the sprint plan and the [task checklist](../04-delivery/task-checklist.md), and CI fails if they drift apart. Every story also exists in Jira (project `TS`) with the same ID, points and sprint.

**Change control.** Work happens on short-lived branches (`feat/…`, `fix/…`, `docs/…`), which reach `main` only through a PR with green checks. Merges happen only with the PO's explicit OK. Commit messages carry the story ID, for example `fix(ats): TS-EA-07 …`.

## 3. Design

### 3.1 From requirements to scope
1. **Discovery:** [requirements gathering](../00-discovery/requirements-gathering.md), the AS-IS recruiter workflow, business problems and a [baseline measurement plan](../00-discovery/baseline-measurement-plan.md).
2. **[BRD](../01-business/BRD.md):** business problems, KPIs (KPI-1…11) and business rules (BR-1…12), for example "only a human can reject a candidate" and "opt-outs apply to every channel".
3. **[PRD](../02-product/PRD.md) and [FRD](../02-product/FRD.md):** the agents, features F-00…F-24, user journeys, and testable functional and non-functional requirements, such as "ATS pages p95 < 1 s" and "bulk upload accepted in < 5 s".
4. **[Technical scope and budget](../01-business/technical-scope-and-budget.md):** 87 stories, 322 points, 11 two-week sprints ending 2027-05-07, $0 cash, with notional cloud costs tracked.

### 3.2 Architecture
See the [HLD](../03-architecture/HLD.md) and [LLD](../03-architecture/LLD.md). Three tiers around the ATS:

```
Recruiters ──► HR Guru ATS (Flask + PostgreSQL)  ◄── system of record
                    │ read-only connector (SELECT-only role)
                    ▼
TalentScout:  ATS connector (every 5 min): sync → CV parse → audit → embed
                    │
                    ▼
              MongoDB (atlas-local: data, vector + text search, append-only audit trail)
                    ▲
              React web ──► Express API ──► Agent service (Python: LLM router, Requirement agent, audit checks)
                                                 │
                                   Models: local Ollama (llama3.1:8b, nomic-embed-text) for anything with
                                   candidate data; free cloud tiers only for JDs and synthetic data
                                                 │  LangGraph supervisor (UC-001): plan → workers → approval gate
                                                 ▼
                                   MCP tool server (mcp-tools): 12 recruitment tools, per-agent scopes,
                                   approval tokens, idempotency keys; never returns contact details
              Planned: Redis queues, Langfuse traces
```

Key decisions are recorded as ADRs (architecture decision records):

| ADR | Decision |
|---|---|
| [0001](../03-architecture/adr/0001-hybrid-mern-plus-python-agents.md) | MERN for the product; Python for the agents, which have the strongest agent ecosystem |
| [0002](../03-architecture/adr/0002-langgraph-orchestration.md) | LangGraph for orchestration: checkpoints, human-in-the-loop interrupts, replanning |
| [0003](../03-architecture/adr/0003-mongodb-atlas-vector-search.md) | MongoDB Atlas for documents and vector and text search together |
| [0004](../03-architecture/adr/0004-zero-cost-model-routing.md) | Zero-cost model routing; requests carrying personal data go only to the local model |
| [0005](../03-architecture/adr/0005-public-repo-synthetic-data.md) | Public repository (free CI and CodeQL), so synthetic data only |
| [0006](../03-architecture/adr/0006-monorepo-with-hr-guru-ats.md) | The ATS lives in the same repository, imported without its git history |
| [0007](../03-architecture/adr/0007-ats-as-system-of-record.md) | The ATS is the system of record; TalentScout reads it, never writes |
| [0008](../03-architecture/adr/0008-candidate-verification-outreach.md) | Verification messages go only through the ATS's own channels, each batch approved by a lead |
| [0009](../03-architecture/adr/0009-ats-parser-reuse.md) | Reuse the ATS JD and CV parsers as a vendored library behind `jd.parse` / `resume.parse`, with a quality floor in CI |
| [0010](../03-architecture/adr/0010-keep-in-house-router-not-litellm.md) | Keep the in-house model router (fallback, cooldowns, PII refusal); LiteLLM evaluated and not added |

ADR-0002 has two addenda: run checkpoints live in SQLite on a volume (the MongoDB saver pulls in the whole LangChain stack), and the MCP SDK is pinned to 1.30.0 (2.x rewrote its server API). ADR-0004 has an addendum from the model spike: **`llama3.1:8b`** is the default local model (best valid-JSON rate and recall on the Mac), and `nomic-embed-text` (768 dimensions) the embedding model.

### 3.3 Security and privacy by design
- **[Threat model](../03-architecture/threat-model.md):** STRIDE plus the OWASP Top 10 for LLM applications, covering for example prompt injection inside CVs and candidate replies, spoofed replies, and identity leaks in pitch packs.
- **Data rules:** synthetic data in the repository; protected attributes are never used in screening; replies and CVs are classified locally; there's a retention and erasure path (DPDP Act 2023).
- **[RAID log](../04-delivery/RAID-log.md):** risks are tracked with owners, from "the live ATS has no backups" to "the unofficial WhatsApp library can get the number restricted".

## 4. Build

### 4.1 Repository layout (monorepo)
```
apps/web          React + Vite front end
apps/api          Express API / BFF, including logins and roles
apps/ats          HR Guru ATS (Flask), plus its tests, scripts, the upload worker and the report scheduler
services/agents   FastAPI agent service: LLM router, Requirement agent, ATS connector, CV ingest, audit, synthetic data
ops/backup        nightly backup, restore drill, launchd schedule
ops/deploy        deploy the live ATS from scanned GHCR images, with backup and automatic rollback
ops/dev           one-command local stack check
docs/             everything in this guide, version-controlled with the code
.github/          CI, security and CD workflows, Dependabot
```

### 4.2 Sprint 0: walking skeleton (PR #1)
Before any feature work: the inception documents, a minimal web app, API and agent service, Dockerfiles, Docker Compose, and the three pipelines (CI, security, CD). Every later story is therefore built, tested and scanned from its first commit.

### 4.3 Bringing the live ATS back (PR #2, epic TS-EA)
The live ATS had been hosted on AWS EC2, and that host was torn down, so recruiters had no system. We:
1. **Imported** the latest ATS code (the `hireflow` repository) into `apps/ats`. We took **no git history** and left out a folder containing real candidate data.
2. **Made it run on macOS and Linux:** replaced a Windows-only file lock, added a Dockerfile, a PostgreSQL service and an empty-schema bootstrap.
3. **Upgraded dependencies:** 61 known vulnerabilities, 7 of them critical, went to 0.
4. **Restored the data** from the last SQLite copy into PostgreSQL with a script that refuses to touch a non-empty database: 9,988 candidates and 1,685 requirements.
5. **Published it** at `https://ats.hrgp.in` through a Cloudflare Tunnel, with no public IP or open ports.
6. **Protected it:** nightly backups to the Mac and Google Drive with a restore drill, and an uptime monitor with alerts.
7. **Sped it up:** 24 database indexes (12–26× faster lookups) and 3 web processes instead of 1.

### 4.4 Hardening the ATS (Sprint 1, PRs #13–#15)
- **Security alerts in the imported code:** 59 → 2, and the 2 left are false positives. SQL column names now come only from fixed lists, file paths can't escape the uploads folder, slow regular expressions were rewritten, and users no longer see internal error details (they get a reference number that links to the log).
- **AI screening removed from the ATS (Sprint 1, ending in PR #22).** It sent real CVs to free cloud AI services. First a switch blocked cloud AI for candidate data; then the PO decided to remove AI screening and JD/CV matching altogether: about 1,900 lines of Python, 94 front-end functions, about a dozen modules and 3 packages (including the Gemini client) deleted. Retired routes answer `410 Gone`, and a test fails if any cloud AI client or endpoint comes back. Screening moves to TalentScout's audit agent, on the local model.
- **Result:** CodeQL alerts in the ATS Python code went from 74 to **0** (the last 2 false positives disappeared with the dead code).

### 4.5 Background bulk upload (Sprint 1, PR #17)
Bulk upload used to parse every CV inside one web request, about 1 s per CV, and blocked other recruiters while it ran. Now:
- the request saves the files and returns a **job id in well under a second**;
- a separate **`ats-worker`** process does the work, and the page shows live progress;
- each candidate row and the job's progress are saved **in one transaction**, so a crashed worker resumes where it stopped **without duplicates**;
- one bad row is reported on its own and no longer stops the rest.

### 4.6 Performance baseline and load test (Sprint 1, PR #21)
A script simulates **25 recruiters** on a copy with 10,000 synthetic candidates, first on their own and then while a 100-CV bulk upload runs. Every target was met: worst p95 **92 ms** (target 1 s), requests **no slower** during an upload (1.0×), and an upload accepted in **0.03 s** instead of 32 s before. The slowest endpoint (the requirement list, which returns all 1,667 requirements) is noted for paging later. Details: [ATS performance baseline](../05-quality/ats-performance-baseline.md). The test is never run against the live ATS.

### 4.7 Scheduled WhatsApp reports (Sprint 1, PR #23)
**On hold since 2026-11-30 (PO: not in use); the services stay off and can be started again with runbook I.** The old EC2 host sent six daily and weekly WhatsApp reports to the team group through systemd timers, and they stopped with the host. They now run as two Docker services: **`ats-scheduler`** (the six jobs at their old India times, sent at most once a day, with a 60-minute grace period if the Mac was asleep) and **`whatsapp-relay`** (the WhatsApp Web session, refusing to start without a token). `--list`, `--run-now` and `--dry-run` make them easy to check. Only internal team messages go through this relay.

### 4.8 Preparing the model choice and the baseline (Sprint 1, PR #24)
Two kits the PO runs on the Mac, because they need the real hardware or real data:
- **Model spike (TS-E0-06):** a standard-library script that compares local Ollama models on labelled synthetic JDs: valid JSON, must-have recall and precision, tokens per second and memory. It decides the default local model.
- **Recruiter baseline (TS-E0-08):** an aggregate-only metrics script (no names, emails or phones) plus audit and verification sheets, so the KPIs have a "before" number. Filled sheets are git-ignored.

### 4.9 Reusing the ATS parsers (Sprint 2, PR #26, ADR-0009)
Rather than rebuild JD and CV parsing, we reviewed the ATS parsers and **measured them on 10 labelled synthetic documents**: JD must-have recall 74%, precision 93%, but the role title was never found; CV email, phone, skills and location 100%, but the current company was never found. Decision: copy the six pure-Python parser modules into the agent service as a library behind the `jd.parse` and `resume.parse` tools, with no network and no logging. The weak fields come from the recruiter-entered ATS columns and from the Requirement agent. The scores are now a **quality floor in CI**: a parser change that lowers them fails the build. The same review re-scoped TS-E1-01: requirements are created in the ATS, and TalentScout only adds constraints and analysis.

### 4.10 Read-only ATS connector (Sprint 2, PR #27)
TalentScout reads the ATS through a database role, `talentscout_reader`, that can only `SELECT` from four tables (candidates, requirements, their checks and submissions). Users, passwords, tokens and settings are out of reach. Every 5 minutes the connector:
1. reads an **md5 fingerprint of every row** (computed in PostgreSQL), not just `updated_at`;
2. fetches only new or changed rows and upserts them into MongoDB, keeping names, emails, phones and notes in a separate `pii` part that never goes to a model or a log;
3. deletes candidates that are gone from the ATS, with their resume chunks;
4. **refuses a run that would delete more than half** of the copy (a sign of a wrong or empty database) until an operator confirms it.

Measured on 10,000 synthetic candidates: first sync 7.7 s, 100 changes 0.2 s, no change 0.07 s. A contract test in CI runs it against the real ATS schema and proves the role cannot write.

### 4.11 Logins and roles (Sprint 2, PR #28)
TalentScout has its own logins, separate from the ATS:
- **Tokens:** a 15-minute access token, and a 7-day refresh token in an `HttpOnly; SameSite=Strict` cookie, stored only as a hash.
- **Stolen-session detection:** each refresh replaces the token. If an old token is used again, it was stolen, so **every session of that user ends at once**, including live access tokens.
- **Login protection:** passwords use bcrypt (cost 12). Logins are limited to 10 tries per 15 minutes, and an unknown email takes as long as a wrong password, so attempts can't reveal who has an account.
- **Roles and visibility:** each route declares its roles (recruiter, delivery lead, admin), so a recruiter calling an admin route gets 403. A scope filter limits what each user sees: recruiters their ATS assignments, leads their clients, admins everything.
- **Admin tools:** an admin manages users; changing a user's role or access signs them out everywhere. The first admin is created with a script that reads the password from the environment.

### 4.12 One model router, personal data stays local (Sprint 2, PR #30)
Every model call goes through one router. Each request says what it is for (`task`) and whether it carries candidate data (`pii`). With `pii=true` only the local Ollama model is allowed: if a task's plan names a cloud route, the router raises an error instead of quietly re-routing, and a second check runs right before sending. Without personal data, free cloud tiers come first (Groq, Gemini) and the local model is the fallback on 429s, timeouts and outages. Logs and traces carry token counts and latency, never prompt or reply text. These tests are release-blocking.

### 4.13 Requirement agent and requirement screens (Sprint 2, PRs #32–#33, #39)
- **Agent:** turns a JD into a structured brief (must-have and nice-to-have skills with a JD quote each, seniority, constraints, ambiguities, up to 5 questions). Strict schema, at most 2 repair attempts, then `needs_human`. Skills without evidence in the JD are dropped; the ATS parser's skills are added back only when clean.
- **Screens:** requirements come from the ATS; recruiters add hiring constraints (all mandatory for the agents: experience, budget, notice, locations, skills), run the agent and see the result. What the recruiter enters always wins over the JD.
- **Real model:** run 1 on the Mac gave 8/10 valid; fixing value slips and glued skill names gave **10/10 valid, 100% must-have recall, 98.6% precision**.

### 4.14 Live ATS from scanned images, safe deploys (Sprints 2–3, PRs #34, #41, #45)
- The Mac runs the **same images CI built and scanned**, pinned by digest, instead of building from source (`ops/deploy/use_ghcr_image.sh`).
- **`ops/deploy/deploy_ats.sh <commit>`:** fresh backup (stop if it fails) → switch images → health and smoke checks → **automatic rollback** on failure → one line in `deploys.log`.
- CD builds **amd64 and arm64** images, scans both and publishes one multi-platform tag, so the M2 Mac runs the ATS natively instead of under emulation.

### 4.15 Measured agent quality and an audit trail (Sprint 3, PRs #42–#44)
- **Golden JD gate:** real `llama3.1:8b` replies to the 10 golden JDs are recorded once on the Mac. CI replays them through the current code and fails if recall drops more than 10 points below the baseline.
- **Audit events:** every model call (route, model, tokens, latency, prompt version) and outcome is written to `audit_events`. **MongoDB itself refuses edits and deletes** for the app's user, so the trail is append-only whatever the code does, and an analysis that can't be recorded is refused. This needed MongoDB with logins: two users, a one-shot `mongo-setup` service, and every port bound to `127.0.0.1`.

### 4.16 Clarification questions (Sprint 3, PR #46)
Recruiters answer or dismiss the agent's questions on the requirement page. Answers raise the requirement version and are given to the next analysis; dismissals are recorded. A reminder story for open questions (TS-E1-09) is planned for Sprint 5.

### 4.17 Synthetic data with labels (Sprint 3, PR #47)
A deterministic generator writes 2,000 synthetic candidates into a **development** ATS database only (it refuses any database not named `*_dev`). It reproduces the UC-001 funnel (500 → 80 → 25 → 12 → 2) and **55 labelled audit submissions**: clean ones, recruiter-vs-CV mismatches (experience, CTC, notice, location), cross-recruiter duplicates and incomplete rows, each with its expected audit result.

### 4.18 CVs: parse, mask, embed (Sprint 3, PRs #49–#52)
The connector now also turns each CV on the ATS uploads volume (mounted read-only) into:
- **`cvParse`:** text from `.docx`/`.pdf`, structured fields, and sections with emails, phones, links and the candidate's name masked. The raw CV text is never stored. Unreadable CVs (scans, old `.doc`) are `needs_review` with the reason; missing files are `not_available`.
- **`resume_chunks`:** masked sections in chunks of at most 1,200 characters, embedded with `nomic-embed-text` on the Mac; the router refuses any cloud route for embeddings. Only new or changed chunks are embedded again.
- **Search indexes as code:** `vector_index` (768 dimensions, cosine, filters) and `text_index`, created by `mongo-setup`, safe to re-run.

The live run showed the real picture: **1,081 of 1,091 CV files were lost with the EC2 host**; 9 are on the Mac (see issue 21).

### 4.19 One-command local stack (Sprint 3, PRs #54, #56, #57)
`docker compose up -d --build --wait web` starts MongoDB → setup → Redis → agents → API → web, each waiting until the previous one is healthy. `ops/dev/stack_check.sh` then prints each service's health, whether the agents service reaches Ollama with both models pulled (`/ready`) and MongoDB, and ends with `Stack OK`. A CI job runs the same start-up for real on every PR, with a stand-in Ollama on the runner host.

### 4.20 Submission quality audit, UC-002 (Sprint 4, PRs #53, #58–#63)
After every connector cycle, each new or changed submission is audited once (an audit key covers the submission, its CV, its requirement and the duplicate outcome); a change appends a new version. Nothing is written to the ATS, which a contract test proves with table checksums. The checks:

| Check (weight) | How | Story |
|---|---|---|
| CV present (BR-13) | No CV file = `invalid_no_cv`: no score, no model call, straight to the lead. CVs lost with EC2 are invalid but not counted against the recruiter | TS-E7-02 |
| Completeness (5) | Required fields entered | TS-E7-02 |
| Constraint fit (20) | Expected CTC vs budget, notice (or last working day) vs maximum, location: within / outside / unknown | TS-E7-02 |
| Detail accuracy (25) | The local model reads facts from the masked CV with a quote for each; rules compare them with what the recruiter entered: consistent / mismatch with the CV quote / not in CV | TS-E7-01 |
| Must-have skills (40) | One verdict per mandatory skill; `met` only if the quote is in the CV and names the skill, otherwise `unknown` | TS-E3-03 |
| Duplicates (10) | Same email or phone within a requirement = duplicate of the earliest; same name, company and similar CV = possible duplicate. Contacts compared as hashes in memory only | TS-E7-03 |

Leads see the results in a **review queue**: each flag with its evidence (the recruiter's entry next to the CV fact and quote), accepted or overridden with a reason. **Recruiter scorecards** show, per week or month, submissions, average score, mismatch, duplicate and no-CV rates and confirmed flags, for coaching only (BR-9). Recruiters see only their own; leads their clients; a clean-up note lists the CVs lost with EC2. How well it works is measured, not assumed (4.21).

### 4.21 Measuring the audit on the real model (Sprint 4, PRs #64, #66)
The golden audit evaluation (TS-E7-06) runs the whole audit on the 55 labelled synthetic submissions and scores status accuracy, precision and recall per flag kind, and must-have verdicts. The PO ran it once on the Mac with `llama3.1:8b` and recorded the replies (about 30 minutes):
- every recruiter-vs-CV mismatch, duplicate and missing field was found, with no false flags (100% precision and recall);
- but the model marked **7% of listed skills `not_met` and 35% `unknown`**, so status accuracy was only **80%**.

The fix was code, not prompt tuning: a CV line that names the skill (or a known alias such as EKS for Kubernetes) makes it `met` with that line as the quote, preferring lines that describe work over the skills list; only the skills the CV doesn't name go to the model. Replaying the recorded replies through the fixed code gave **100% status accuracy** and 0% false `not_met`, without a second model run. The replies and baseline are committed, and CI replays them on every PR. Every synthetic CV names all its skills, so the model's own part of the must-have check is measured next (TS-E7-07).

### 4.22 The audit go-live date (Sprint 4, PR #67)
The first live audit marked 9,983 of 9,985 submissions `invalid_no_cv`: 1,090 whose CV file was lost with EC2 and **8,898 historical records that never had a CV attached**. They would have buried every real flag and made recruiter scorecards meaningless. The PO set a go-live date (`AUDIT_LIVE_FROM`, 2026-12-01): earlier submissions are still audited but marked `historical`, kept out of the queue and scorecards, and the ones without a CV are listed once in a clean-up report ("file lost" or "never attached"). From the go-live date, BR-13 applies in full.

### 4.23 The UC-001 agent graph (Sprint 4, PR #68)
A LangGraph supervisor hands work to requirement, sourcing, screening and quality nodes, which report back; one function, `route_next`, decides the next step, approval, a replan (at most 3) or an escalation, with a 20-step hard stop. A run stores its plan (4 steps, each with a goal and a measurable success criterion) before any worker acts. The hiring constraints are frozen: after every node a fingerprint proves no worker changed them, and a test where a worker raises the budget shows the run stopping and escalating. The diagram in the docs is generated from the code, and CI fails if it drifts. LangChain's cloud tracing (LangSmith) is forced off, so run data stays on the Mac. The workers are stubs for now; sourcing, the bottleneck diagnosis and the approval gate are the next stories.

### 4.24 Must-have checks on hard cases (Sprint 5, PRs #70, #71)
The first audit evaluation only had CVs that name every skill, so it measured the lexical step, not the model. 144 new labelled cases cover skills written out, described in other words ("container orchestration" for Kubernetes) and truly absent. The model's replies were recorded on the Mac once and replayed in CI. They showed the model never claimed a skill falsely (0% false `met`), but its "not in the CV" was right only 71% of the time. So a model-only `not_met` no longer counts against a recruiter: it becomes "not found, please check" for the lead.

### 4.25 Privacy enforced on every model call (Sprint 5, PR #74)
Every model request now declares whether it carries personal data (`pii=`), and a code scan fails CI if any call does not. Candidate tasks (audit, CV, reply, screening, verification) are forced to the local model or refused. Anything bound for a cloud model is masked (emails, phone numbers). One test suite proves no candidate email, phone or name reaches a cloud-bound prompt from any agent.

### 4.26 The Quality agent (Sprint 5, PR #75)
A last, rules-only pass before a lead sees an audit. Every quote behind a `met` or a `mismatch` must be in the stored CV and support the claim. Anything unsupported is removed and flagged `quality: unsupported evidence`. It has no model, so it cannot itself invent anything. Tested with fabricated quotes and manipulated replies.

### 4.27 The approval gate (Sprint 5, PR #76)
The graph's approval node calls `interrupt()`: a run waits (`awaiting_approval`) for a recruiter's decisions on a shortlist or an escalation. Checkpoints live in a SQLite file on a Docker volume, so a waiting run survives restarts (ADR-0002 addendum). Each decision is stored with who and when, and every rejection needs a reason (BR-1). Delivery leads can see runs but get 403 on decisions.

### 4.28 Open client questions (Sprints 5–6, PRs #77, #89)
Requirements show an "N open questions" badge and filter; leads get a panel of questions open more than 2 working days. Then the audit learned to respect them (TS-E1-10). Plain rules on the question text map it to budget, notice, location or a named mandatory skill. A check on that point that would count against the submission becomes "unknown" with the question as the reason and is left out of the score, while a clear pass stands. Answering the question re-audits the submission.

### 4.29 Watching a run live (Sprint 5, PR #81)
Every graph step is stored in order (`run_events`: plan, tool_call, observation, replan, escalation, decision, status). The API streams them to the browser as Server-Sent Events; each message's id is its sequence number, so a dropped connection reconnects with `Last-Event-ID` and gets exactly what it missed. The browser reads the stream with `fetch`, because the access token goes in a header. Starting a run now returns at once and the graph runs in the background.

### 4.30 Scope changes: WhatsApp out (Sprint 5, PRs #78, #79, #80)
The WhatsApp relay hardening (TS-E8-01) was built and tested before the PO confirmed WhatsApp is not used; the PR was closed unmerged and the story removed, together with the WhatsApp opt-out registry (TS-E8-02). Lesson 17 below. On 2026-12-03 the PO chose **email only** for candidate verification, with a new email opt-out story (TS-E8-09).

### 4.31 Fairer audits (Sprint 6, PRs #84, #85)
- **Count against the sourcer.** About 4,487 submissions were uploaded by the admin account. Audits, the queue and scorecards now belong to the ATS sourcer, and fall back to the uploader (marked as such) only when no sourcer is recorded. The read-only database role was given just three columns of the ATS team table (id, name, role): never emails, phones or stored keys. A contract test proves it.
- **"Met (inferred)".** A model `met` whose quote is in the CV but describes the skill in other words now counts, shown with its quote and open to a lead's override. Recognition of such skills went from 0% to 73%, with false `met` still at 0%. A test CV with a planted instruction showed the looser rule could be abused, so three guards went in first: at least 4 words, nothing instruction-like, one quote per skill.

### 4.32 People and approvals on screen (Sprint 6, PRs #83, #86, #87, #88)
- **Users screen (admins):** add a recruiter by picking their ATS team member, or a lead by ticking clients; edit, reset a password, disable. Every change is recorded in `admin_actions`, never with a password. Before the screen existed, a read-only team-list script and a `create-user` command did the same.
- **Runs tab:** lists runs waiting for a decision, oldest first. A recruiter approves or rejects on the run page; leads see it read-only.
- **Step-up re-authentication:** approving needs the password entered in the last 10 minutes. The access token carries `auth_time`, and a refresh keeps the original time, so a stolen session cookie can never approve.

### 4.33 Agents use tools only through MCP (Sprint 6, PRs #90–#93)
- **The server:** the recruitment catalogue (12 tools) served over the Model Context Protocol, each tool with a JSON Schema, a scope and a side-effect flag. Invalid arguments get a structured error naming each field, never echoing values, and nothing is read or written. Candidate tools never return contact details.
- **The client:** the server runs as its own container (`mcp-tools`, service token required). The agents service discovers the tools at start-up. If the server is down, a run **pauses** with a clear reason instead of failing, and a retry continues it from its checkpoint.
- **Per-agent scopes:** each request names its agent; each agent sees and may call only its own tools. Write tools belong to the supervisor alone. A refused call is a `guardrail_block` audit event.
- **Approval tokens:** finalising a shortlist or saving feedback needs the id of a recruiter's approval that covers exactly that run and those candidates. Every refusal is audited.

### 4.34 Limits and crash recovery (Sprint 6, PRs #94, #95)
- **Hard limits (FR-AGT-5):** 13 agent steps (PO decision: room for a 4-step pass plus 3 replans; the FRD said 12), 5 tool calls per step, 10 minutes of working time (time spent paused does not count), and a token budget. A breach ends the run as `stopped_limit` with what it found so far. Limits stop further work, but a finished plan still reaches its approval or escalation.
- **Durable execution:** at start-up, runs left `running` by a crash continue from their last checkpoint; finished steps are not redone. Tools that change data take an idempotency key built from the run, step and call. The tool server stores each key with its result, so a repeated step gets the stored result instead of acting twice. Tested by killing a run mid-step and restarting it.

### 4.35 Keeping the stack safe (Sprints 5–6, PRs #72, #73, #76)
- **Dependencies:** two critical `cross-spawn` advisories. One was in our dependencies (#72). The other was inside the npm bundled with the Node base image, so the runtime images now remove npm after installing.
- **The `.env` file:** after a glued `.env` line took the public site down (issue 33 below), `ops/dev/env_add.sh` replaced every `echo >> .env` in the runbook, and the stack check now inspects `.env` (glued lines, duplicates, final newline, readable tunnel token), printing names only.

### 4.36 DPDP pack: erasure and retention (Sprint 7, PR #97)
- **Before any candidate is contacted**, the data protection pack lists what TalentScout holds, where it goes, the lawful basis, retention, erasure and breach steps, with a sign-off checklist for HR Guru (`docs/01-business/dpdp-pack.md`). The items that need HR Guru's judgement are marked **decision**.
- **Erasure on request:** an admin, with a freshly entered password, erases a candidate. Every TalentScout copy goes (record, CV sections, chunks and vectors, audits, decisions, memory). The erasure is recorded with counts only, and the connector refuses to copy that ATS row again.
- **Retention:** each candidate is kept 12 months after their last ATS activity; the connector purges anything older every cycle and records it.

### 4.37 Verification batches (Sprint 7, PR #98)
- **Who gets an email:** every submission of the week the audit flagged, plus a 20% random sample of the rest per recruiter (seeded, so the same week gives the same batch). Left out, with counts: submissions before the audit went live, no email, opted out, erased.
- **Drafts, not sends:** each message fills a versioned template with the role, client and the recruiter's entries (CTC, expected CTC, notice), so the candidate confirms or corrects them. The template carries the DPDP notice.
- **A lead approves** the whole batch on the Verification screen after reading every email, with a freshly entered password. The approval id is what sending must present.

### 4.38 Sending by email (Sprint 7, PR #99)
- **`message.send`** is a new MCP tool for the supervisor only. It sends only messages covered by an approved verification batch, refuses drafts and opted-out addresses, and never sends the same message twice (idempotency key plus a `sent` status).
- **Rate limits in the tool, not the agent:** 30 an hour and 150 a day; the rest wait as `queued`. A dispatcher offers approved messages right after approval and every 5 minutes after.
- **SMTP over TLS** from a mailbox HR Guru chooses; the settings live only in `.env`. Each message has a Message-ID built from its id, so replies can be matched. Nothing logs addresses or text.

### 4.39 Email opt-out (Sprint 7, PR #100)
- **Two ways out:** reply STOP (first word, any case), or the unsubscribe link. Mail clients also show an Unsubscribe button (the `List-Unsubscribe` header).
- **What it does:** unsent messages to that person are cancelled, new batches leave them out, and sending refuses them, with the attempt audited. One confirmation email, never a second.
- **Kept as a hash:** only the sha256 of the address is stored, so the opt-out survives re-imports without keeping the address.
- **The link is safe to open:** it is signed (HMAC); opening it shows a button, so a mail scanner that follows links unsubscribes nobody; the page never echoes the link. It needs one public path, `/api/v1/unsubscribe` (runbook Q1); until then, STOP works.

## 5. Testing

| Layer | What | Where it runs |
|---|---|---|
| Unit and component tests | Agents service 247 (router policy, Requirement agent, connector, CV ingest, embeddings, audit checks, Quality agent, supervisor graph, runs, MCP server, client, scopes, approval gate, limits, crash recovery, erasure and retention, verification batches, sending, opt-out), API 73 (auth and step-up, requirements, audits, runs and the event stream, users, erasures, verification, the unsubscribe page), web 26 (requirement, audit, run, approval, user and verification screens), ATS helpers, the no-cloud-AI guard | Every PR |
| ATS smoke and crash tests | Real ATS on SQLite, PostgreSQL and gunicorn × 3: health, login, pages, retired routes return 410, a bulk upload end to end, and a worker killed mid-job that resumes without duplicates | Every PR |
| Contract tests on real PostgreSQL | The reader role cannot write or read private tables; new, changed and deleted rows sync; **ATS table checksums are unchanged after a sync and audit** | Every PR |
| MongoDB tests | Auth storage and parallel refreshes; append-only audit events (an update must be refused); vector and text search on atlas-local; audit repository | Every PR |
| Agent quality gates | Parser quality floor; **must-have golden cases** (144 skill cases; false `met` must stay 0%, other-words recognition must not drop); **golden JD gate** (recorded `llama3.1:8b` replies replayed, recall drop > 10 points fails); **golden audit evaluation** on 55 labelled submissions (recorded `llama3.1:8b` replies replayed; status accuracy, precision and recall per flag kind; a drop of more than 10 points fails); the supervisor graph diagram must match the code | Every PR |
| Privacy tests | Personal data never routed to a cloud model, even by a plan or env override; every model call declares `pii`; no email, phone or name in cloud-bound prompts, audit records, events, logs or tool results; prompt injection inside a CV cannot create evidence or inferred skills | Every PR, release-blocking |
| Agent safety tests | Each agent lists and calls only its own tools; side-effecting tools refuse without a matching approval; every refusal is audited; a run killed mid-step resumes without redoing finished steps; a repeated idempotency key never acts twice; hard limits stop runaway runs | Every PR |
| Verification and DPDP tests | An erasure removes every copy and survives the next sync; no email without an approved batch; over 30 an hour the rest queue; a message is never sent twice; an opted-out candidate is never drafted or sent to, and gets one confirmation only; opt-outs hold no address; a wrong unsubscribe link changes nothing | Every PR |
| Local stack | `docker compose up --wait` of the whole TalentScout stack and `stack_check.sh` | Every PR |
| Security | CodeQL (security-extended), Semgrep, gitleaks, npm audit, pip-audit, Trivy (files and images) | Every PR; images (amd64 and arm64) also on merge |
| Load test | 25 simulated recruiters on 10,000 synthetic candidates, with and without a 100-CV upload | Ad hoc, never on the live ATS |
| Live checks | The PO checks each change on the Mac: deploys, connector log lines, the review queue | Mac, before a story is closed |

Rules: tests use **synthetic data only**; a failing check is fixed at its root cause, never skipped; and a story isn't Done until its failure case is tested.

## 6. Deployment

```
branch ──► PR ──► CI (14 checks: tests, quality gates, local stack, security) ──► PO approves ──► merge to main
                                                                      │
                     ┌────────────────────────────────────────────────┤
                     ▼                                                ▼
     CD: build images for amd64 + arm64              Live ATS on the Mac:
         → Trivy gate (critical = stop) → SBOM         ops/deploy/deploy_ats.sh <commit>
         → push to GHCR (one multi-platform tag)       (backup → switch → checks → rollback if needed)
                                                     TalentScout on the Mac:
                                                       git pull; docker compose up -d --build --wait web
                                                       docker compose --profile connector up -d --build ats-connector
```

**Live runtime on the Mac:**
- **ATS:** `ats` (3 web processes), `ats-worker` (bulk uploads) and `ats-db` (PostgreSQL, no open port), plus `ats-scheduler` and `whatsapp-relay` for the WhatsApp reports (on hold since 2026-11-30). Recruiters reach it at `https://ats.hrgp.in` through Cloudflare Tunnel.
- **TalentScout:** `mongo` (atlas-local with logins and a fixed hostname), `mongo-setup`, `redis`, `mcp-tools` (the agents' tool server, internal only), `agents` (resumes interrupted runs at start-up), `api`, `web` (http://localhost:8080, this Mac only) and `ats-connector` (sync, CV parse, audit and embeddings every 5 minutes). Ollama runs natively for the Metal GPU. After pulling: `docker compose up -d --build`; after a change to the reader role's grants, re-run its SQL once (runbook J1a).
- **Safety nets:** nightly backups at 21:00, UptimeRobot alerts, deploy log and automatic rollback, and every published port bound to `127.0.0.1`. Day-to-day steps are in the [runbook](../runbooks/ats-local-restore.md).

**Known gaps:** no staging copy (the CI contract and stack tests are the safety net); TalentScout is reachable only on the Mac until the pilot; the EC2 CV files are lost (PO decision 2026-11-30); no free-tier cloud accounts yet, so JD analysis also runs on the local model.

## 7. Main issues faced and how we solved them

| # | Issue | Impact | What we did |
|---|---|---|---|
| 1 | **Live ATS host torn down.** The EC2 server was deleted | Recruiters had no ATS; data after 2026-05-26 and all CV/JD files were not recoverable | Restored from the last SQLite copy into PostgreSQL on the Mac, published it through Cloudflare Tunnel, and added nightly off-machine backups, a restore drill and uptime alerts so this can't happen silently again. The missing period is tracked as a risk |
| 2 | **The code only ran on Windows.** A Windows-only file lock broke startup on macOS and Linux | The ATS couldn't start | Replaced it with a cross-platform lock and added a smoke test on Linux in CI |
| 3 | **No PostgreSQL schema** ("relation candidates does not exist") | Migration to PostgreSQL failed | Wrote a bootstrap that builds the schema the ATS expects, refuses a non-empty database, and is tested in CI |
| 4 | **61 vulnerable dependencies (7 critical)**, including a login library signature bypass | Real security exposure on a live system with personal data | Upgraded 12 packages to 0 known vulnerabilities; Dependabot now watches them with a 7-day cooldown |
| 5 | **Candidate data in a public repository's history** (the old `hireflow` repo) | Personal data exposure | Made the repo private, imported the code without history, and listed the other old public ATS repos for review |
| 6 | **Port clashes on the Mac** (5432, 5433 already in use) | Database container wouldn't start | Removed the host port completely; restores run inside the container, which also reduces exposure |
| 7 | **Tunnel token problems**, including a token pasted into chat | Tunnel down; a leaked credential | Fixed the token format and rotated the exposed token. Rule: secrets only in git-ignored `.env` files |
| 8 | **macOS privacy blocked the scheduled backup** writing to Google Drive | Silent backup failures | Granted Full Disk Access to the shell that runs it, and the script now reports this cause clearly and sends a macOS notification on failure |
| 9 | **The ATS froze during bulk uploads.** Everything ran in one request, there were no database indexes, and there was one process | Recruiters blocked each other | Indexes (12–26× faster), 3 processes, then background uploads with a separate worker |
| 10 | **Startup race:** 3 web processes created the indexes at the same time | Some indexes missing (logs showed 7/24, 9/24…) | A database advisory lock makes one process build them and the others wait |
| 11 | **The first CD runs failed:** the web image's nginx base had 5 critical vulnerabilities | Images couldn't be published | `apk upgrade` fixed only part of it, so we switched to Alpine's patched nginx. The image scan now also runs **on PRs**, so this is caught before merge |
| 12 | **74 security alerts in the imported ATS code, 2 critical** (server-side request forgery in the Google Sheet import) | Risk on the live system | Fixed the 2 critical ones first and merged, then cut the rest from 59 to 2 false positives (see 4.4) |
| 13 | **Real CVs were going to free cloud AI**: Gemini, OpenRouter and OpenAI for screening, and HuggingFace for CV parsing (found while testing bulk upload) | Breaks the rule that personal data stays local; free tiers may use the data | One switch, off by default, blocks every path. The PO then removed AI screening from the ATS altogether |
| 14 | **Scope misunderstanding:** we first designed TalentScout to source and screen from scratch | Wrong priorities | The PO clarified that sourcers already screen before uploading. We re-planned around audit → verification → pitches, with 3 new use cases, ADR-0008 and 18 new stories (+2 sprints) |
| 15 | **Restart could duplicate candidates** in the new background upload | Duplicate rows after a crash | Progress is saved in the same transaction as each row; tested by killing the worker mid-job (CI, and 400 rows by hand) |
| 16 | **Reports failed on a fresh database:** a column (`is_ex_employee`) existed only in the old production database | Scheduled reports crashed outside the restored copy | The ATS now adds the column at startup (SQLite and PostgreSQL); found by running the reports against a bootstrapped schema |
| 17 | **The ATS doesn't always update `updated_at`**, for example when deleting a requirement unlinks its candidates | A sync by `updated_at` would silently miss changes | The connector compares an md5 fingerprint of each row instead; the contract test makes exactly this kind of change |
| 18 | **NoSQL injection flagged by CodeQL** in the new login code: request values used directly in MongoDB filters | An object like `{"$ne": ""}` could act as a query operator | Request bodies were already validated, but every filter value now must be a string matched with `$eq`, and updates copy only known fields; a test sends an operator object |
| 19 | **React StrictMode refreshed the session twice** on page load, and the second use of the refresh token looked like theft | Users were signed out at once | A 10-second grace on the server (409 instead of revoking) plus one shared refresh request in the browser |
| 20 | **The agents image couldn't read its own code on the Mac** (a checkout with a strict umask) | Containers crashed with permission errors | Files are made readable in the image; later issue 25 changed how |
| 21 | **All 1,091 CVs reported missing.** The connector looked for files in the top folder; the ATS keeps them in subfolders named in `cv_url` | No CV could be parsed | Found from the live log, fixed to use `cv_url`. The real picture then appeared: 1,081 files were lost with EC2. The PO made it a rule (BR-13): a submission without a CV is invalid, but lost files don't count against recruiters |
| 22 | **MongoDB with logins wouldn't start** ("error writing key file") | TalentScout down after the switch-over | Docker reused an old anonymous volume for `/data/configdb`; a fresh named volume fixed it (runbook M) |
| 23 | **The live ATS ran under emulation** on the M2 (amd64 images) | Slower, and a warning on every start | CD now builds, scans and publishes arm64 images too |
| 24 | **The audit's CV facts leaned towards the recruiter's entries.** The CV parser receives the entries as hints | A comparison against those facts would hide mismatches | The detail check reads facts from the CV text itself (local model, quote required) |
| 25 | **CI's Docker dropped folder permissions** with `COPY --chmod=a=rX`; Docker Desktop didn't | The agents image couldn't find `app.db.setup` in the new local-stack job | Two guesses failed, then a one-step diagnostic showed `drw-r--r--` folders; an explicit `chmod` after the copy works everywhere |
| 26 | **Search indexes created too early:** MongoDB answered pings before its search service was up | `mongo-setup` failed now and then | MongoDB counts as healthy only with its search service up, and the setup retries while it starts |
| 27 | **MongoDB exited after being recreated** ("RSGhost", exit 2) | The connector stopped syncing on the Mac | The image names its replica set after the container's hostname, which was random. Reproduced and fixed here: a fixed hostname, and the original one in `.env` for existing data |
| 28 | **The Mac's `.env` still named `qwen3:8b`** from before the model decision | The agents service was set up for a model that wasn't pulled | The new `/ready` check caught it on the first run |
| 29 | **CodeQL flagged NoSQL injection** in the new audit decisions | Request values reached a MongoDB update | The stored decision is now built field by field from typed values |
| 30 | **The model marked listed skills as missing.** In the first real audit evaluation `llama3.1:8b` called 7% of skills a CV lists `not_met` and 35% `unknown` | Clean submissions would have been flagged; status accuracy 80% | CV lines that name the skill decide first, the model only the rest; replaying the recorded replies proved 100% (4.21) |
| 31 | **8,898 historical submissions never had a CV** | The review queue and scorecards would have been unusable | The audit go-live date: history is audited but not queued or scored (4.22) |
| 32 | **A rebuilt container still ran old code.** `git pull` updates files, not the running image | The fix seemed not to work on the Mac | Rebuild the service after every pull; the connector log line (`audited`, `detail`) shows which code ran |
| 33 | **ats.hrgp.in went offline (Cloudflare 1033).** A password appended with `echo >> .env` to a file without a final newline was glued onto the tunnel-token line | Recruiters could not reach the ATS | Token line split and the tunnel recreated the same day, checking names only, no secret shown. Prevention: `ops/dev/env_add.sh` and a `.env` check in the stack check (I-04) |
| 34 | **A critical advisory inside the Node base image** (the npm it bundles), not in our code | The image scan blocked a PR | npm removed from the runtime images after install; only what runs stays |
| 35 | **The model's "not in the CV" was wrong 29% of the time** on skills described in other words | Recruiters would have been marked down unfairly | A model-only `not_met` became "not found, please check" for the lead (4.24) |
| 36 | **A WhatsApp story was built before confirming WhatsApp was wanted** | About half a day of work closed unmerged | Stories touching an external channel now get a one-line PO check before they start |
| 37 | **A looser skill rule could be abused** by a planted instruction in a CV | Every skill would have counted as met | Three guards before merge, and the hostile test is now part of every rule that relaxes a check (4.31) |
| 38 | **Two requirements contradicted each other:** 12 steps (FR-AGT-5) versus 3 replans (UC-001) needs 13 | Unmet runs stopped instead of escalating | Built as written, which made the conflict visible in one test; the PO chose 13 the same day |
| 39 | **The newest MCP SDK (2.x) had rewritten its server API** | Building on an unfamiliar API was risky | Pinned 1.30.0 behind one small module, recorded in an ADR addendum, upgrade contained |
| 40 | **Generated backlog pages conflicted between parallel PRs** and stories were left "in progress" after merge | Merge conflicts; a misleading backlog | Conflicts are solved by regenerating, never by hand; the merge-ready PR marks its story done |
| 41 | **A Jira story was set to Done before its PR merged**; the merge was then refused (conflicts, CI not run) | Jira showed work as finished that was not in `main` | Moved back to In Progress, conflicts resolved, CI rerun, then merged. Rule: Done only after a successful merge |
| 42 | **The runbook told the PO to run `env_add.sh` with no value for the mailbox password**, which the script refused; the only alternative was typing the password on the command line | The password would have landed in shell history | `env_add.sh NAME` now asks for the value without showing it |
| 43 | **Semgrep blocked the unsubscribe page** for writing the link's values into HTML, even though they were validated as hex | A blocking security check | The page no longer echoes anything: its button posts back to the link's own URL |

## 8. Where we are and what is next

**Done:**
- **Sprint 0:** documents, backlog and Jira, CI/CD and security scanning, and the ATS restored and live with backups and monitoring.
- **Sprint 1:** ATS security hardening (0 CodeQL alerts), AI screening removed, background bulk upload, load test and scheduled reports.
- **Sprint 2:** parser reuse (ADR-0009), read-only connector, logins and roles, model router, Requirement agent (10/10 valid, 100% recall on `llama3.1:8b`), requirement screens, ATS from scanned images.
- **Sprint 3:** safe deploys with rollback, golden JD gate, append-only audit trail, clarification questions, synthetic data with labels, CV parsing, masking and embedding, search indexes, one-command local stack.
- **Sprint 4:** the full submission audit (UC-002) with the CV rule and go-live date, review queue and scorecards, live on the Mac; the golden audit evaluation on the real model (80% → 100% after a fix); the UC-001 supervisor graph skeleton.
- **Sprint 5 (21 points):** must-have golden cases on hard cases, privacy enforced on every model call, the Quality agent, the approval gate with persistent checkpoints, open-question reminders, the live run view. WhatsApp relay and opt-out removed from scope.
- **Sprint 7 so far (15 of 31 points):** the DPDP pack (erasure and retention), weekly verification batches approved by a lead, `message.send` by email with approval tokens, rate limits and no double sends, and the email opt-out.
- **Sprint 6 (39 points):** audits count against the sourcer, "met (inferred)", open questions held out of the score, the approval screen with step-up re-authentication, the Users screen, the MCP tool server with per-agent scopes and approval tokens, hard run limits and crash recovery.

**Next:**
- **Rest of Sprint 7 (16 points + 5 stretch):** reply capture by IMAP (bounces = unreachable, STOP = opt-out), a labelled synthetic reply set first, local reply classification and comparison, one follow-up and the escalation view. Needs from the PO: a mailbox in `.env` (runbook Q), the wording of the email, and the DPDP decisions (lawful basis, ATS retention, breach contact).
- **Sprints 8–10:** pool search and the real UC-001 sourcing and screening agents → client pitches (UC-004) → dashboard, performance and the recruiter pilot (ending 2027-05-07).

The live view of every task is the [task checklist](../04-delivery/task-checklist.md) and the [sprint plan](../04-delivery/sprint-plan.md).

## 9. Lessons learned

1. **Restore and protect the live system first.** Features are worthless if recruiters have no ATS or no backups.
2. **Ask "who already does this?" before designing agents.** Learning that sourcers already screen changed the product from a sourcing tool into an audit and trust layer.
3. **Make privacy rules executable.** "No real CVs to cloud AI" was in the BRD from day one, but only a code switch with tests caught every path, including one nobody knew about.
4. **Move checks earlier.** Image scans that only ran after a merge let a bad image reach `main`; now they run on every PR.
5. **Test the failure, not just the happy path.** Killing the worker mid-upload is what proved "no duplicates", not the normal runs.
6. **Small PRs, explicit approvals, one source of truth for the backlog.** They keep a fast-moving project traceable from requirement to commit to Jira.
7. **Measure what you reuse.** Ten labelled documents showed exactly where the ATS parsers are strong and weak, turned the reuse decision into numbers, and became a CI floor.
8. **Don't trust another system's bookkeeping.** `updated_at` looked like a safe change marker until a test showed the ATS skips it; comparing the data itself is more reliable at this scale.
9. **Least privilege, proven by a test.** The connector's database role isn't just documented as read-only: a test in CI tries to write and to read private tables, and must fail.
10. **Real data tells you what tests can't.** The connector worked perfectly on synthetic CVs; only the live log showed the subfolder layout, and then that most CV files were gone. That second finding became a business rule.
11. **Diagnose before you fix.** Two quick guesses at the CI permission bug failed; a single diagnostic step that printed the folder modes found it in one run.
12. **A check you run on every PR finds problems on the first day.** The local-stack job caught an engine-specific build bug and a start-up race that the Mac never showed; the `/ready` check caught a stale model setting on its first run.
13. **Evidence or `unknown`.** Model output is accepted only with a quote that is really in the CV and names what it claims. Tests with over-claiming, inventing and instruction-following models prove a skill the CV doesn't show can never be marked met.
14. **Keep the human decision explicit.** Flags are suggestions with evidence; a lead accepts or overrides each one with a reason, and scorecards are for coaching only.
15. **One real-model run is worth a hundred mocked tests.** Every unit test passed with stand-in models; only the recorded `llama3.1:8b` run showed the must-have check would flag clean submissions. Recording the replies made the fix verifiable in seconds and turned it into a permanent gate.
16. **Look at the live counts before switching a rule on.** The CV rule was right, but applied to historical data it would have flooded the queue; a go-live date kept the rule strict and the screen usable.
17. **Ask "is this needed?" before building an integration.** A WhatsApp story was built and tested before the PO confirmed WhatsApp is not used. A one-line check would have saved half a day.
18. **Measure the model's "no" as well as its "yes".** The model almost never claimed a skill falsely, but its "not in the CV" was wrong 29% of the time. Only labelled hard cases showed it.
19. **Write the hostile test before relaxing a rule.** A planted instruction in a CV showed "met (inferred)" could be abused; the guards went in before merge, not after an incident.
20. **Build exactly what is written, then ask.** Two requirements contradicted each other (12 steps, 3 replans); building to the letter made the conflict visible in one test, and the PO decided it the same day.
21. **Agents get the least power, enforced outside the agent.** Scopes, approval tokens and idempotency keys live in the tool server, not in agent code, so a confused or manipulated agent still cannot act beyond its role or act twice.
22. **Privacy duties come before the first message.** Erasure, retention and opt-out were built and tested before any candidate could be emailed, so the first real send is already compliant.
23. **Make the safe path the easy path.** A tool that asks for a password without showing it, a link that only shows a button, an opt-out stored as a hash: each removes a way to get it wrong instead of relying on care.
