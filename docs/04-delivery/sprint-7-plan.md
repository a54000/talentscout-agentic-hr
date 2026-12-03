# Sprint 7 plan: candidate verification by email (UC-003)

> **Confirmed by the PO on 2026-12-03:** verification by **email only**, with an email opt-out (TS-E8-09).

| | |
|---|---|
| **Planned dates** | 2027-03-15 → 2027-03-26 (about 13 weeks ahead: work can start now; dates unchanged) |
| **Goal** | A lead approves a weekly verification batch; emails go out within rate limits with the approval token; replies are read and classified on the local model and compared with what the recruiter entered; no reply gets one follow-up; mismatches reach the lead side by side; the DPDP pack is ready for sign-off. |
| **Points** | 31 committed (29 + TS-E8-09 opt-out) + 5 stretch. Sprint 6 delivered 39 |
| **Why this sprint matters** | UC-003 is the check that catches submissions where the candidate was never contacted or the details were invented (KPI-10). The audit (UC-002) checks the CV against the entry; only the candidate can confirm the rest. |

## Stories, in order

| # | Story | Jira | Pts | Change for email only |
|---|---|---|---|---|
| 1 | TS-E5-10 DPDP compliance pack | TS-61 | 3 | First: erasure and retention before any candidate is contacted |
| 2 | TS-E8-03 Verification batches, templates and drafting | TS-85 | 5 | Email templates only; batch = all audit-flagged submissions + 20% random sample per recruiter; a lead approves (step-up, TS-E5-06) |
| 3 | TS-E8-04 `message.send`: approval token and rate limits | TS-86 | 5 | Email (SMTP) instead of WhatsApp with email fallback. Approval token (TS-E5-05) and idempotency key (TS-E4-04) already exist; 30/hour, 150/day caps |
| 4 | TS-E8-05 Reply capture | TS-87 | 3 | Email replies only (IMAP), matched to the sent message; bounces = unreachable |
| 4a | TS-E8-09 Email opt-out (STOP) | TS-106 | 2 | New (PO, 2026-12-03): STOP or the unsubscribe link opts a candidate out; drafting and sending refuse them; one confirmation |
| 5 | TS-E8-08 Verification evaluation set | TS-90 | 3 | Synthetic replies (incl. Hinglish, partial answers, injection attempts). Built **before** classification, as with the audit: measure first |
| 6 | TS-E8-06 Local reply classification and comparison | TS-88 | 5 | Unchanged: local model only (replies are candidate PII) |
| 7 | TS-E8-07 Follow-up, escalation and results view | TS-89 | 5 | One email follow-up after 72 h without a reply (was WhatsApp then email) |
| | *Stretch:* TS-E4-05 Long-term feedback memory | TS-52 | 5 | Moved from Sprint 6; independent of UC-003 |

The acceptance criteria of TS-E8-04, TS-E8-05 and TS-E8-07 are updated for email only in the backlog and Jira.

## How the main stories will be built

- **Sending (TS-E8-04):**
  - `message.send` is a new side-effecting MCP tool. It is the supervisor's scope only, needs an approval id that covers the batch, and runs once per idempotency key, so a resumed run never sends twice.
  - SMTP goes through a mailbox the PO provides. The credentials live only in `.env`, never in a prompt, log or trace.
  - Rate limits are enforced in the tool, not in the agent.
- **Replies (TS-E8-05, TS-E8-06):**
  - Replies are read from the same mailbox (IMAP), matched by a reference in the subject, and classified by `llama3.1:8b` on the Mac, never a cloud model.
  - The reply text is treated as data (the same injection defences as the CV prompts).
  - Outcomes: `confirmed`, `not_contacted`, `wrong_role`, `details_mismatch` (with each field), `no_response`, `unreachable`.
- **Measure first (TS-E8-08):** a labelled synthetic reply set, with model replies recorded on the Mac once and replayed in CI as a gate, exactly as for the audit.

## Risks and decisions

| Risk or decision | Mitigation |
|---|---|
| Opt-out for email | Decided (PO, 2026-12-03): TS-E8-09, STOP or an unsubscribe link; opt-outs kept as hashed contacts |
| A shared or personal mailbox gets flagged as spam at volume | Caps of 30/hour and 150/day; plain-text templates; SPF/DKIM on the sending domain (owner action) |
| Candidates reply in mixed Hindi/English or partially | The evaluation set includes them; `unknown` is a safe outcome that goes to the lead |
| Replies contain instructions to the model | Treated as data; tested in the evaluation set (FR-VER-8) |

## What is needed from you (PO) before or during Sprint 7

1. ~~Confirm email only and the opt-out~~: decided 2026-12-03.
2. A mailbox for verification: SMTP and IMAP host, an app password in `.env` via `ops/dev/env_add.sh` (never in chat), and permission to send from that address.
3. The wording of the verification email (a draft template will be in the PR for TS-E8-03).
4. Still open: logins for leads and recruiters (Users tab), the recruiter baseline (TS-E0-08).
