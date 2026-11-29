# How We Build TalentScout

A guide to how TalentScout is being built for HR Guru: how it was designed, built, tested and deployed, and the main problems we hit along the way. It is written for anyone who joins the project, reviews it, or wants to repeat the approach. Status as of **2026-11-29**: Sprint 0 is complete, Sprint 1 (ATS stabilisation) is built and waiting for the PO's live checks, and Sprint 2 (product foundation and ATS connector) has started early.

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
TalentScout:  React web ──► Express API ──► Agent service (Python, LangGraph)
                                                 │  tools only via the MCP server
                                                 ▼
                                   MongoDB (data + vector search) · Redis · Langfuse
                                   Models: local Ollama for real data; free cloud tiers only for synthetic data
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
services/agents   FastAPI + LangGraph agent service, including the read-only ATS connector
ops/backup        nightly backup, restore drill, launchd schedule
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
The old EC2 host sent six daily and weekly WhatsApp reports to the team group through systemd timers, and they stopped with the host. They now run as two Docker services: **`ats-scheduler`** (the six jobs at their old India times, sent at most once a day, with a 60-minute grace period if the Mac was asleep) and **`whatsapp-relay`** (the WhatsApp Web session, refusing to start without a token). `--list`, `--run-now` and `--dry-run` make them easy to check. Only internal team messages go through this relay.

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

## 5. Testing

| Layer | What | Where it runs |
|---|---|---|
| Unit tests | Web and API (Vitest, 23 auth tests), agents and connector (pytest), ATS security helpers, the no-cloud-AI guard and the report scheduler | Every PR |
| ATS smoke test | Starts the real ATS and checks health, admin login, main pages and APIs, that retired routes return 410, and a **2-row bulk upload end to end** | SQLite, PostgreSQL, PostgreSQL with gunicorn × 3 |
| Crash test | Kills a bulk-upload job after row 1, resumes it, and checks both rows are saved exactly once | PostgreSQL with the external worker, every PR |
| Parser quality floor | 5 labelled JDs and 5 synthetic CVs through the ATS parsers; fails if a score drops below the ADR-0009 baseline | Every PR |
| Connector contract | Against a bootstrapped ATS schema: the reader role cannot insert, update, delete or read private tables; new, changed and deleted rows sync correctly | PostgreSQL + MongoDB, every PR |
| Database tests | Auth storage on a real MongoDB, including two parallel refreshes of one token (only one may win) | MongoDB service, every PR |
| Security | CodeQL (security-extended), Semgrep, gitleaks, npm audit, pip-audit, Trivy (files and images) | Every PR; images also on merge |
| Load test | 25 simulated recruiters on 10,000 synthetic candidates, with and without a 100-CV upload (all NFR targets met) | Ad hoc, never on the live ATS |
| Live checks | After each ATS change, the PO checks the main flows on the live system: edit a candidate, upload a CV and a JD, send an email, run a bulk upload | Mac, before a story is closed |
| Planned | Agent evaluations (golden JDs, audit precision, reply classification, prompt injection) as a CI gate | Sprints 3–9 |

Rules: tests use **synthetic data only**; a failing check is fixed at its root cause, never skipped; and a story isn't Done until its failure case is tested.

## 6. Deployment

```
branch ──► PR ──► CI + security + image checks ──► PO approves ──► merge to main
                                                                      │
                     ┌────────────────────────────────────────────────┤
                     ▼                                                ▼
     CD: build 5 images → Trivy gate (critical = stop)     Live ATS on the Mac (manual):
         → SBOM → push to GHCR (tag = commit)                git pull
         → demo deploy (skipped: no demo host yet)           docker compose up -d --build ats ats-worker
                                                             → PO checks the main flows
```

**Live runtime:** `ats` (3 web processes), `ats-worker` (bulk uploads) and `ats-db` (PostgreSQL, no open port) run in Docker on the Mac, with `ats-scheduler` and `whatsapp-relay` for the reports (profile `reports`) and `ats-connector` for TalentScout (profile `connector`). Recruiters reach them at `https://ats.hrgp.in` through Cloudflare Tunnel. Backups run every night at 21:00, and UptimeRobot alerts on downtime. Day-to-day steps are in the [restore runbook](../runbooks/ats-local-restore.md).

**Known gaps (now in the backlog):**
- The Mac rebuilds images from source instead of pulling the scanned images from GHCR (TS-EA-16, Sprint 2).
- Deploying is manual and has no automatic backup, health check or rollback step (TS-EA-17, Sprint 3).
- There's no staging copy; the smoke test on a copy of the schema is the safety net for now.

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

## 8. Where we are and what is next

**Done:**
- **Sprint 0:** documents, backlog and Jira, CI/CD and security scanning, and the ATS restored and live with backups and monitoring.
- **Sprint 1 (built):** ATS security hardening (0 CodeQL alerts), AI screening removed, background bulk upload, load test (all targets met) and scheduled reports. Waiting for the PO's live checks on the Mac, the model spike run and the recruiter baseline.
- **Sprint 2 (so far):** parser reuse decision (ADR-0009), read-only ATS connector (waiting for the PO to start it on the Mac) and logins and roles.

**Next:**
- **Sprint 2:** model router that keeps candidate data on the local model (TS-E1-03), Requirement agent (TS-E1-04), requirement screens on ATS data (TS-E1-01), and running the live ATS from the scanned images (TS-EA-16).
- **Sprints 3–10:** **submission audit (UC-002)** → verification (UC-003) → pitches (UC-004) → dashboard, performance and pilot (ending 2027-05-07).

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
