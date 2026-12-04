# High-Level Design (HLD)

Version 0.5 (2026-11-29: revised to match what is built after Sprint 1 and the first Sprint 2 stories; see §9 for what changed). Architecture decisions are recorded in [adr/](adr/). The HR Guru ATS is the system of record for candidates, CVs and requirements ([ADR-0006](adr/0006-monorepo-with-hr-guru-ats.md), [ADR-0007](adr/0007-ats-as-system-of-record.md)).

## 1. Architecture at a glance

```mermaid
flowchart TB
  subgraph Client
    WEB[React SPA<br/>Vite + TypeScript]
    RUI[Recruiters' browser<br/>ATS UI]
  end

  subgraph ATSTier["HR Guru ATS (system of record)"]
    ATS[ATS app<br/>Flask + gunicorn x3<br/>candidates, CVs, requirements]
    WRK[ats-worker<br/>background bulk upload]
    SCH[ats-scheduler<br/>6 WhatsApp team reports]
    APG[(ATS PostgreSQL)]
    UPL[(CV / JD uploads)]
    WAR[WhatsApp relay]
    MAIL[ATS email sender<br/>+ reply mailbox]
    ATS --> APG
    ATS --> UPL
    WRK --> APG
    WRK --> UPL
    SCH --> WAR
  end

  CON[ats-connector<br/>read-only sync, every 5 min<br/>row fingerprints]

  subgraph Product["Product tier (MERN)"]
    API[Express API / BFF<br/>logins, roles, REST, SSE]
  end

  subgraph Agentic["Agentic tier (Python)"]
    AGS[Agent Service<br/>FastAPI + LangGraph]
    SUP((Supervisor))
    REQ[Requirement]
    SCR[Screening / audit]
    QA[Quality]
    VER[Verification]
    SRC[Sourcing]
    PIT[Pitch]
    FUT[Future phase:<br/>Delivery agent]
    AGS --- SUP
    SUP --> REQ & SRC & SCR & QA & VER & PIT
    SUP -.-> FUT
  end

  subgraph Tools["Tool tier"]
    MCP[MCP Server<br/>Node + TypeScript<br/>recruitment tools]
  end

  subgraph Models["Model tier"]
    GW[LLM router<br/>PII policy + fallback<br/>cooldowns, ADR-0010]
    OLL[Ollama on Mac<br/>local LLM + embeddings]
    FREE[Free cloud tiers<br/>Groq / Gemini<br/>no candidate data]
    GW --> OLL
    GW --> FREE
  end

  subgraph Data
    MDB[(MongoDB Atlas<br/>data + vector + text search<br/>+ LangGraph checkpoints)]
    RDS[(Redis<br/>cache, rate limiter, queues)]
  end

  OBS[Langfuse<br/>traces, cost, evals]

  RUI -->|HTTPS via Cloudflare Tunnel| ATS
  APG -.->|SELECT-only role| CON
  UPL -.->|read-only| CON
  CON -->|profiles with separate pii, requirement snapshots| MDB
  MCP -->|message.send with approval token| WAR & MAIL
  WAR & MAIL -.->|replies, read-only| MCP
  CAND[Candidates] <-->|verification messages| WAR & MAIL
  WEB -->|HTTPS JSON / SSE| API
  API -->|REST + service token| AGS
  API --> MDB
  AGS -->|MCP over streamable HTTP| MCP
  MCP --> MDB
  AGS --> GW
  AGS --> MDB
  AGS --> RDS
  AGS -.->|OpenTelemetry| OBS
```

**Built so far (see the Status column in §2):** the ATS tier, the connector, logins and roles in the API, the parser decision and the LLM router. The agents, MCP server, search, Redis and Langfuse are designed but not built yet.

**Why three tiers?** ([ADR-0001](adr/0001-hybrid-mern-plus-python-agents.md))
- The **product tier** stays MERN: React, Express, MongoDB, Node. It owns users, RBAC and the UI.
- The **agentic tier** uses Python because the agent ecosystem (LangGraph checkpointing, Langfuse, Ragas, DeepEval) is most mature there.
- The **MCP server** is the *only* way agents touch business data. Agents never get database credentials, so tool permissions are enforced in one place.

## 2. Components

| Component | Tech | Responsibility | Owns data | Status |
|---|---|---|---|---|
| HR Guru ATS | Flask, gunicorn (3 processes), PostgreSQL 16, server-rendered templates | Live recruiter system: candidate and CV upload (including Naukri-sourced candidates), requirements, submissions, reports. Runs in Docker on the Mac, published through Cloudflare Tunnel. **No AI screening and no cloud AI** (removed, R-11) | candidates, CVs, requirements, submissions (**source of truth**) | Live |
| `ats-worker` | Same image, `upload_worker.py` | Processes bulk uploads in the background; each row and its progress in one transaction, so a crash resumes without duplicates | upload jobs | Built (TS-EA-12) |
| `ats-scheduler` + WhatsApp relay | Python scheduler; Node `whatsapp-web.js` relay | Six team reports at fixed India times, once a day each; relay refuses to start without a token. Internal team messages only | scheduler state | Built (TS-EA-14) |
| Verification channels | The same WhatsApp relay and the ATS Gmail sender, plus an IMAP reply mailbox | Send approved verification messages, return replies; called only through the `message.send` / `message.replies` MCP tools ([ADR-0008](adr/0008-candidate-verification-outreach.md)) | message log (in TalentScout) | Planned (Sprints 6–7) |
| ATS connector | Python (agents image), `ats-connector` service | Read-only sync every 5 minutes through the `talentscout_reader` role: **md5 fingerprint per row** (the ATS doesn't always update `updated_at`), fetch only new or changed rows, delete removed rows with their chunks, refuse mass deletes. Contact details in a separate `pii` part | — (writes `candidates`, `requirements`, `connector_runs` to MongoDB) | Built (TS-EA-08) |
| ATS parsers (reused) | Six pure-Python modules from `apps/ats`, vendored into the agents image ([ADR-0009](adr/0009-ats-parser-reuse.md)) | `jd.parse` / `resume.parse` tools; deterministic, no network, no logging; quality floor in CI | — | Decided; wrapper built with TS-E1-04 / TS-E2-07 |
| Web | React 19, Vite, TypeScript, TanStack Query | UI for requirements, the audit review queue, the agent execution dashboard, approvals | — | Skeleton |
| API / BFF | Node 22, Express 5, Zod, MongoDB driver, `jose` (JWT), `bcryptjs` | Logins (15-min access token, rotating refresh cookie with reuse detection), roles per route, data scope per user, admin user management, later requirements, approvals and SSE | users, refresh tokens, later requirement constraints and approvals | Auth built (TS-E1-02) |
| Agent Service | Python 3.12, FastAPI, Pydantic; LangGraph from Sprint 4 | Agents, guardrails, model calls; run orchestration and checkpointing later | runs, checkpoints | Router built; agents next |
| LLM router v0 | Python, `httpx` (`app/llm/router.py`) | Every model call: plans per task, `pii` policy, fallback; cooldown on 429/503 and a refused key or bad reply moves on (TS-E6-01); LiteLLM not added (ADR-0010) | — | Built (TS-E1-03, TS-E6-01) |
| MCP Server | Node 22, `@modelcontextprotocol/sdk` | Typed, permissioned tools over recruitment data; enforces tool scopes per agent | — | Planned (Sprint 6) |
| Ollama | Native on macOS | Local LLM (8B class, chosen by spike TS-E0-06) and the embedding model; the PII-safe path | — | Installed by the PO; model choice pending |
| MongoDB | `mongodb-atlas-local` 8 in Docker (dev and pilot); Atlas free optional | Documents, later `$vectorSearch` and `$search`, checkpoints | all TalentScout data | In use |
| Redis | Docker | Response cache, rate limiter for free tiers, job queue | ephemeral | Planned |
| Langfuse | Cloud Hobby (free) | Traces, prompt versions, evaluation scores, cost; masked data only | traces | Planned (Sprint 8) |

## 3. Key flows

Agent combinations per use case, in priority order: **UC-002 audit** = Supervisor → Requirement → Screening → Quality (§3.2). **UC-003 verification** = Supervisor → Verification (§3.3). **UC-004 pitches** = Supervisor → Sourcing → Screening → Pitch, reusing the search and replan flow in §3.4.

### 3.1 Data in: ATS → TalentScout (built)

```mermaid
sequenceDiagram
  autonumber
  participant R as Recruiter
  participant ATS as ATS + ats-worker
  participant PG as ATS PostgreSQL
  participant C as ats-connector
  participant M as MongoDB
  R->>ATS: upload candidates + CVs against a requirement
  ATS->>PG: rows (bulk upload in the background)
  loop every 5 minutes, role talentscout_reader (SELECT only)
    C->>PG: id + md5(row) for every candidate and requirement
    C->>PG: full rows only for new or changed ids
    C->>M: upsert (TalentScout-owned fields kept), delete rows gone from the ATS
  end
  Note over C: Refuses a run that would delete over 50% of the copy
```


### 3.2 Submission audit (UC-002)

```mermaid
sequenceDiagram
  autonumber
  participant C as ATS connector
  participant S as Supervisor
  participant RQ as Requirement agent
  participant SC as Screening agent (local model)
  participant Q as Quality agent
  actor L as Delivery Lead
  C->>S: new submission (candidate, requirement, recruiter entries, CV)
  S->>RQ: must-haves for requirement (cached per version)
  S->>SC: must-have evidence + CV facts (experience, company, role, location, skills)
  S->>S: rules: constraint fit, duplicates, completeness, score
  S->>Q: verify every quote is in the CV
  Q-->>S: unsupported claims removed
  S-->>L: audit record, flagged if score below 60 or any mismatch
  L->>S: accept / override flag with reason (feedback memory)
  Note over S: Nothing is written to the ATS
```

### 3.3 Candidate verification (UC-003)

```mermaid
sequenceDiagram
  autonumber
  actor L as Delivery Lead
  participant S as Supervisor
  participant V as Verification agent
  participant M as MCP message tools
  participant CH as WhatsApp relay / email
  actor K as Candidate
  L->>S: verify weekly sample
  S->>V: draft messages (template, opt-outs excluded)
  V-->>L: drafts (interrupt: approval_required)
  L->>S: approve batch (step-up re-auth) → approval token
  V->>M: message.send(token) — rate-limited
  M->>CH: send
  CH->>K: "Were you contacted for {role}? Interested? Details correct?"
  K-->>CH: reply / no reply / STOP
  CH-->>M: replies (read-only)
  V->>V: classify locally, compare with recruiter entries
  alt no reply in 48 h
    V->>M: one email follow-up (same approval)
  end
  V-->>L: outcomes, not_contacted / wrong_role escalated with evidence
  L->>S: decision + reason (no automatic action on recruiter)
```

### 3.4 Sourcing run for pitches (happy path with a replan)

```mermaid
sequenceDiagram
  autonumber
  actor R as Recruiter
  participant W as Web
  participant A as API
  participant S as Agent Service (Supervisor)
  participant M as MCP Server
  participant L as LLM router
  R->>W: Start sourcing for REQ-42
  W->>A: POST /requirements/42/runs
  A->>S: POST /runs {requirementId, userCtx}
  S->>L: plan(goal, constraints)
  S->>M: candidates.search_hybrid(plan.query, filters)
  M-->>S: funnel 500 → 80 → 25 → 12 → 2
  Note over S: Objective (5 candidates) not met.<br/>Bottleneck = notice period (12 → 2)
  S->>L: replan (serving notice, alternative titles)<br/>mandatory constraints unchanged
  S->>M: candidates.search_hybrid(new strategies)
  M-->>S: 6 qualifying candidates
  S->>S: Screening → Quality (evidence check)
  S-->>A: event: approval_required (shortlist)
  A-->>W: SSE: shortlist ready
  R->>W: Approve 6, reject 3 with reasons
  W->>A: POST /runs/:id/decisions
  A->>S: resume(thread_id, decisions)
  S->>M: memory.save_feedback(reasons, approvalId)
  S-->>A: event: shortlist_approved
  Note over S,A: If below 5 after 3 replans: event escalation_required<br/>with funnel, strategies tried, options
```

### 3.5 Failure and resume
1. Every LangGraph node transition is checkpointed to MongoDB (`thread_id = run_id`).
2. A free tier returns 429. The router tries the next provider, then falls back to local Ollama (requests without candidate data only).
3. If every provider fails, the node raises `RetryLater`. The run status becomes `paused_rate_limited` and a scheduled retry resumes from the last checkpoint. No step is repeated, because tool calls carry idempotency keys.

## 4. Model routing ([ADR-0004](adr/0004-zero-cost-model-routing.md))

| Task (router plan) | Candidate data? | Route | Fallback |
|---|---|---|---|
| Embeddings | Any | Ollama `nomic-embed-text` (local) | — |
| `audit.evidence`, `reply.classify`, resume extraction | **Yes** | Ollama 8B, local only | Fail and retry later. **Never cloud**, even if Ollama is down |
| `requirement.analyse` (JD only) | No | Groq → Gemini | Ollama |
| Planning, reflection on masked summaries | No (masked) | Groq → Gemini | Ollama |
| Evaluation judge | Synthetic only | Groq → Gemini | Ollama |

Every request carries `task` and `pii`. With `pii: true` the router raises `PolicyViolation` **before sending** if the task's plan contains any cloud route, and checks again right before each send; an environment override cannot change this. A route marked local must point at this machine. Tests for all of this are release-blocking. Logs record the route, model, tokens and latency, never the prompt or the answer.

## 5. Security architecture

| Layer | Controls |
|---|---|
| Edge / API | Helmet headers, CORS allow-list, rate limiting (login: 10 tries / 15 min), Zod validation on every input, JWT HS256 (15 min) re-checked against the user on every request, rotating refresh token (hash at rest, `HttpOnly; SameSite=Strict`, reuse = sign out everywhere), Origin check on cookie routes, roles per route, data scope per user, MongoDB filters only with `$eq` on strings |
| Service-to-service | Shared service token (dev) → mTLS or signed JWT (pilot); agent service is not exposed publicly |
| Candidate messaging | Approval token per batch (named lead, step-up re-auth); opt-out registry checked before every send; per-channel rate limits; templates versioned; replies treated as untrusted data and classified locally; relay requires a token |
| Agents | Untrusted-content wrapping for resumes, JDs and candidate replies (treated as data, not instructions); allow-listed tools per agent; argument schema validation; approval tokens for side-effecting tools; loop, time and token limits |
| ATS boundary | `talentscout_reader`: `SELECT` on 4 tables only, read-only transactions, 30 s statement timeout, 3 connections; a CI contract test proves it cannot write or read users, passwords or settings. CV files mounted read-only. No TalentScout code path writes to the ATS. The ATS is published only through Cloudflare Tunnel; its database has no host port |
| ATS itself | No cloud AI for candidate data (switch plus a test that fails if a cloud AI client returns); SQL columns from allow-lists; file paths contained; generic error messages with a reference id; 0 CodeQL alerts |
| Data | PII masking before any cloud call; encryption at rest (Atlas); field-level separation of protected attributes; retention job; erasure endpoint |
| Supply chain | Lockfiles, Dependabot, CodeQL, Semgrep, npm audit / pip-audit, gitleaks, Trivy image scans, SBOM |
| Audit | Append-only audit events; every approval linked to user and time |

Threat model (STRIDE plus OWASP LLM Top 10): [threat-model.md](threat-model.md).

## 6. Deployment views

**ATS (live, from Sprint 0):** on the Mac in Docker Compose:
- always: `ats`, `ats-worker`, `ats-db`, `tunnel` (profile `live`);
- profile `reports`: `ats-scheduler`, `whatsapp-relay`;
- profile `connector`: `ats-connector` and `mongo`.

Recruiters reach it at `https://ats.hrgp.in` through Cloudflare Tunnel (no public IP). Nightly `pg_dump` plus uploads backup to the Mac and Google Drive, restore drill, uptime alerts. See the [runbook](../runbooks/ats-local-restore.md). `ats`, `ats-worker` and `ats-scheduler` run the CD-scanned GHCR image pinned by digest (`ops/deploy/use_ghcr_image.sh`, TS-EA-16); `/healthz` reports the commit and digest. Remaining gap: a one-command deploy with backup, health check and rollback (TS-EA-17).

**Dev and pilot (primary):** MacBook M2 16 GB.
- `docker compose up` runs web, api, agents and mongo (atlas-local) today; mcp, redis and the gateway join as they are built.
- Ollama runs **natively** so it can use the Metal GPU. Containers reach it through `host.docker.internal:11434`.

**Demo (optional):** OCI Always Free ARM VM (2 OCPU / 12 GB as of June 2026). It runs web, api, agents and mcp as containers from GHCR. MongoDB Atlas free and Langfuse Cloud Hobby are managed. The demo uses **synthetic data only** and cloud model routes (there is no GPU for local models).

**CI/CD:** GitHub Actions.
- PR checks: lint, unit, integration, evaluations, security scans.
- On every PR and merge: 5 images (api, web, agents, ats, whatsapp-relay) are built and scanned (Trivy, critical = stop), with an SBOM. On merge they are pushed to GHCR. The demo VM deploys if its secrets are configured (none yet).
- Contract and quality gates: ATS smoke tests (SQLite, PostgreSQL, gunicorn, crash-resume), parser quality floor, connector contract test, auth tests on a real MongoDB.

## 7. Quality attributes and tactics

| Attribute | Tactic |
|---|---|
| Reliability | Checkpointing, idempotent tools, retries, provider fallback |
| Cost | Cache, small context, local model for bulk work, token budgets, notional cost tracking |
| Explainability | Evidence citations, persisted plans, trace links in the UI |
| Fairness | Protected-attribute masking, job-relevant criteria only, fairness evaluation (counterfactual name swap) |
| Evolvability | MCP decouples tools; the router decouples models (LiteLLM could sit behind it, ADR-0010); A2A for external agents |
| Data integrity | The ATS stays the only source of truth; TalentScout's copy is rebuilt from it by fingerprint and can be dropped and resynced at any time |

## 8. Technology versions (baseline 2026-11-27)

Node 22 LTS, Express 5, React 19 + Vite 8, Python 3.12, FastAPI 0.16x, LangGraph 1.2.x, MCP TypeScript SDK 1.32.x, MongoDB 8 (Atlas), Redis 7. Exact versions are pinned in lockfiles.

## 9. Revision history

| Version | Date | Change |
|---|---|---|
| 0.5 | 2026-11-29 | Matched to the build: status column; ATS workers and scheduler; connector by row fingerprint instead of `updated_at`, with a mass-delete guard (resume parsing and embeddings move to TS-E2-07 / TS-E2-02); parsers vendored (ADR-0009); API auth design; in-house LLM router v0 with per-task plans (LiteLLM later); OpenRouter dropped from the free tiers; data-in flow (§3.1); ATS security controls; Compose profiles and deployment gaps |
| 0.4 | 2026-11-28 | Scope change: audit, verification and pitches (ADR-0008) |
| 0.1–0.3 | 2026-11-27 | Initial design, ATS as system of record (ADR-0007) |
