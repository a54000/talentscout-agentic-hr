# Sprint 6 plan: fair audits, approvals on screen, MCP tools with scopes

| | |
|---|---|
| **Planned dates** | 2027-03-01 → 2027-03-12 (about 11 weeks ahead: work can start now; dates unchanged) |
| **Goal** | Audits count against the sourcer and recognise skills in other words; recruiters decide waiting runs on screen, with step-up re-authentication; agents use tools only through the MCP server, with per-agent scopes and approval tokens. |
| **Points** | 31 committed + 8 stretch (39 in the sprint). Sprint 4 delivered 32, Sprint 5 21 after 8 points were removed |
| **Why this sprint matters** | The audit is live: who a flag counts against (sourcer) and whether wording alone causes a flag (inferred skills) decide whether recruiters trust it, so those come first. The approval gate works only through the API today; recruiters need a screen. MCP with scopes and approval tokens is the safety layer every later agent (UC-001 sourcing, UC-004 pitches) is built on. |

## Stories, in order

| # | Story | Jira | Pts | Depends on | Why this position |
|---|---|---|---|---|---|
| 1 | TS-E7-09 Audits and scorecards count against the sourcer | TS-104 | 3 | — | PO decision; scorecards are live and about 4,487 submissions currently sit under the admin account |
| 2 | TS-E7-08 Must-have: skills in other words count as "met (inferred)" | TS-103 | 2 | TS-E7-07 | PO decision; fewer wording-only flags. Measured: 0% → 76% recognised, false `met` 0% |
| 3 | TS-E3-07 Approval screen for runs waiting at the gate | TS-102 | 3 | TS-E3-06, TS-E3-05 | New at the review: without it, a waiting run can only be decided with `curl` |
| 3a | TS-E1-11 Admin screen for TalentScout users | TS-105 | 3 | — | PO request: leads and recruiters need logins; until then `ops/dev/ats_team_list.sh` and `create-user` (runbook K) |
| 4 | TS-E5-06 Step-up re-authentication for approvals | TS-58 | 3 | TS-E3-07 | Approvals are the riskiest click; re-enter the password when the session is older than 10 minutes |
| 5 | TS-E1-10 Checks that depend on an open question show "unknown" | TS-101 | 3 | TS-E1-09 | Split from TS-E1-09; a vague brief must not look like a weak candidate |
| 6 | TS-E4-01 MCP server with recruitment tools | TS-48 | 5 | — | The tool catalogue from the LLD, with JSON Schemas and structured errors |
| 7 | TS-E4-02 Agents consume tools via MCP client | TS-49 | 3 | TS-E4-01 | Agents discover tools at start; MCP down pauses the run instead of crashing it |
| 8 | TS-E4-03 Per-agent tool scopes | TS-50 | 3 | TS-E4-02 | Each agent may call only its own tools; a denied call writes a `guardrail_block` audit event |
| 9 | TS-E5-05 Approval-token gate on side-effecting tools | TS-57 | 3 | TS-E3-06, TS-E4-01 | `shortlist.finalise` and `memory.save_feedback` refuse without a matching approval id |
| 10 | *Stretch:* TS-E5-04 Loop, time and token limits | TS-56 | 3 | TS-E3-01 | Partly there (20 iterations, 3 replans); adds time and token limits and `stopped_limit` with a partial result |
| 11 | *Stretch:* TS-E4-04 Durable execution | TS-51 | 5 | TS-E3-06 | Runs already survive restarts **at the gate** (SQLite checkpoints, ADR-0002 addendum); this adds resume after a crash **mid-run** and idempotency keys so no tool call runs twice |

Moved to Sprint 7: TS-E4-05 Long-term feedback memory (5), to make room for the two PO stories.

## How the main stories will be built

- **TS-E7-09:**
  - The connector already reads `sourcer_id`. The audit takes the sourcer's team-member id and email from the ATS team table, falling back to the uploader with `attributedTo: uploader`.
  - Recruiter scope, the queue and scorecards switch to the sourcer.
  - Existing audits are re-attributed in place, with no new version, because the audit result does not change.
  - Tested with synthetic submissions uploaded by an admin.
- **TS-E7-08:**
  - A model `met` whose quote is in the CV but doesn't name the skill becomes `met` with `inferred: true`. The audit detail and queue show it as "met (inferred)" with the quote.
  - The Quality agent still removes any quote that isn't in the CV.
  - The golden gate pins false `met` at 0%; the recorded replies already cover this, so no new Mac run is needed.
- **TS-E3-07:**
  - A "Runs" tab lists the runs waiting in my scope, oldest first.
  - Each run's page gets approve/reject per item, and a rejection needs a reason.
  - It uses the existing `POST /runs/:id/decisions`, and the live view shows the run resuming.
  - The API needs one new list endpoint (`GET /runs?status=awaiting_approval`).
- **TS-E4-01…03, TS-E5-05:**
  - A Python MCP server in the agents service exposes the LLD catalogue: `requirement.get`, `jd.parse`, `resume.parse`, `candidates.search_hybrid`, `evidence.verify`, `shortlist.finalise`, `memory.save_feedback` and the rest.
  - Workers call tools through an MCP client, and scopes are a per-agent allow-list checked by the server.
  - Side-effecting tools need an `approvalId` from the `approvals` collection that matches the run, and the candidate where there is one.

## Risks

| Risk | Mitigation |
|---|---|
| Re-attributing to the sourcer changes recruiters' scorecards overnight | Tell leads before it ships; the change is shown in the audit (`attributedTo`); historical submissions are already excluded from scorecards |
| "Met (inferred)" lets a loose quote through on real CVs (the golden set's absent skills never tempted the model) | Shown as inferred with the quote, so a lead can override it; false `met` gated at 0% in CI; we watch overrides in the first two weeks |
| MCP adds a hop and a new failure point for every tool call | Server in the same container at first; run pauses with a clear error when it is down (TS-E4-02); contract tests |
| Sprint 7 (UC-003) has no confirmed channel after TS-E8-01/02 were removed | PO decision needed before Sprint 7 planning (see below) |

## What is needed from you (PO) during Sprint 6

1. **Before Sprint 7 planning:** decide how verification (UC-003) should contact candidates now that WhatsApp is out: email only, or postpone UC-003.
2. Tell the leads that scorecards will count submissions against the sourcer once TS-E7-09 ships.
3. Pull and rebuild after each merge you want to try on the Mac; the PR says which images changed.
4. Create logins for leads and recruiters now with runbook K (steps 4–5); the screen follows in TS-E1-11.
5. Start the recruiter baseline (TS-E0-08), at least the 5-minute ATS numbers, before people rely on the audit.
