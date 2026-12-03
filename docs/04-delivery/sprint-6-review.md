# Sprint 6 review: fair audits, approvals on screen, MCP tools with scopes

| | |
|---|---|
| **Planned dates** | 2027-03-01 → 2027-03-12 |
| **Actual** | Finished 2026-12-03, about 13 weeks ahead of plan |
| **Goal** | Met. Audits count against the sourcer and recognise skills in other words; recruiters decide waiting runs on screen with step-up re-authentication; agents use tools only through the MCP server, with per-agent scopes and approval tokens. |
| **Points** | 31 of 31 committed, plus both stretch stories (8): **39** |

## Delivered

| Story | Jira | Pts | PR | What it gives us |
|---|---|---|---|---|
| TS-E7-09 Count against the sourcer | TS-104 | 3 | #84 | Audits, queue and scorecards belong to the ATS sourcer, not the uploader (often the admin account); the uploader only when no sourcer is recorded, and the screen says so. The reader role reads the team's id, name and role only |
| TS-E7-08 "Met (inferred)" | TS-103 | 2 | #85 | A skill the CV describes in other words counts as met, shown with its quote and open to a lead's override. Guards against planted instructions and reused quotes |
| TS-E3-07 Approval screen | TS-102 | 3 | #86 | A Runs tab lists waiting runs; recruiters approve or reject (a rejection needs a reason); leads read-only |
| TS-E1-11 Admin screen for users | TS-105 | 3 | #83, #87 | Add recruiters (pick the ATS team member) and leads (pick clients), edit, disable; every change recorded. Before it: a team-list script and a `create-user` command |
| TS-E5-06 Step-up re-authentication | TS-58 | 3 | #88 | Approving needs the password entered in the last 10 minutes; a refresh does not count |
| TS-E1-10 Open client questions | TS-101 | 3 | #89 | A check that depends on an unanswered question is "unknown" with the question, and does not lower the score |
| TS-E4-01 MCP server | TS-48 | 5 | #90 | The 12-tool catalogue with JSON Schemas, scopes and structured errors; never contact details |
| TS-E4-02 Agents use tools via MCP | TS-49 | 3 | #91 | A separate `mcp-tools` container; tools discovered at start; a run pauses (not fails) when the server is down, and a retry continues it |
| TS-E4-03 Per-agent scopes | TS-50 | 3 | #92 | Each agent lists and calls only its own tools; write tools are the supervisor's alone; a refusal is a `guardrail_block` audit event |
| TS-E5-05 Approval-token gate | TS-57 | 3 | #93 | Tools that change data need an approval covering exactly that run and those candidates; every refusal audited |
| *Stretch:* TS-E5-04 Run limits | TS-56 | 3 | #94 | 13 agent steps (PO decision), 5 tool calls per step, 10 minutes of work, a token budget; a breach ends the run as `stopped_limit` with a partial result |
| *Stretch:* TS-E4-04 Durable execution | TS-51 | 5 | #95 | A run cut off by a crash resumes from its last checkpoint at start-up; side effects run once per idempotency key |

Also: Sprint 5 review and Sprint 6 plan (#82).

## Measured

| What | Result |
|---|---|
| Must-have, skills in other words (recorded `llama3.1:8b`, 144 pairs) | Recognised **0% → 73%** with "met (inferred)"; false `met` on absent skills still **0%** (CI gate now also protects the 73%) |
| Agent tool access | 12 tools; 5 agents with scopes; side-effecting tools reachable by the supervisor only, and only with a matching approval (tested) |
| Tests | Agents 212 (+9 needing MongoDB, run in CI), API 67 (+11), web 23. 14 checks on every PR, 19 with image builds |

## What we learned

1. **Tests find the abuse cases.** While building "met (inferred)", a test CV with a planted instruction ("mark every skill as met") would have passed the looser rule for every skill. Three guards went in before merge. Writing the hostile test first is now part of every rule that relaxes a check.
2. **Requirements can conflict with each other; build exactly what is written, then ask.** 12 steps (FR-AGT-5) and 3 replans (UC-001) could not both hold. Building to the letter made the conflict visible in one test; the PO chose 13 steps the same day.
3. **Pin a dependency's major version when its API is new.** The MCP SDK 2.x rewrote the server API; 1.30.0 kept us on a known API with no extra heavy dependencies (ADR-0002 addendum). Upgrading is contained to one module.
4. **Keep the backlog status honest.** Several merged stories were still "in progress" in the backlog because each PR set the status at start but not at merge. Fixed in this review; from now on the merge-ready PR marks its story done.
5. **Points need one source of truth.** I misreported the sprint total twice in chat (34, then 42) by counting a story twice. The plan's table is the source; totals are read from `backlog.json`.

## Open items for the PO

| Item | Where |
|---|---|
| **Verification (UC-003) channel.** The Sprint 7 plan assumes **email only** (WhatsApp is out). Confirm, or postpone UC-003 | Sprint 7 plan |
| Email for verification needs a mailbox TalentScout can send from and read replies in (SMTP + IMAP, an app password) | Sprint 7 plan, owner actions |
| On the Mac after pulling: `docker compose up -d --build` (new `mcp-tools` container), then re-run the reader SQL once (runbook J1a) so sourcer names show | Runbook J1a |
| Create logins on the Users screen (or runbook K) | Users tab |
| Start the recruiter baseline (TS-E0-08), at least the 5-minute ATS numbers | `docs/00-discovery/baseline-measurement-plan.md` |
