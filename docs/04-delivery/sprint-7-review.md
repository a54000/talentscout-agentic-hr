# Sprint 7 review: candidate verification by email (UC-003) and feedback memory

| | |
|---|---|
| **Planned dates** | 2027-03-15 → 2027-03-26 |
| **Actual** | Finished 2026-12-04, about 15 weeks ahead of plan |
| **Goal** | Met in code; not yet live. Each step works on its own and end to end in tests: <br>• a lead approves a verification batch; <br>• emails go out within the caps, carrying the approval token; <br>• replies are read and classified on the local model, then compared with the recruiter's entries; <br>• no reply gets exactly one follow-up; <br>• problems reach the lead side by side; <br>• the DPDP pack is ready for sign-off. <br>Going live needs the mailbox, the classifier baseline recorded on the Mac and the DPDP sign-off (open items below). |
| **Points** | 31 of 31 committed, plus the stretch story (5): **36** |

## Delivered

| Story | Jira | Pts | PR | What it gives us |
|---|---|---|---|---|
| TS-E5-10 DPDP compliance pack | TS-61 | 3 | #97 | Erasure on request (an admin with step-up) and retention, 12 months after the candidate's last ATS activity. An erased candidate is never copied again. There is a sign-off checklist for HR Guru |
| TS-E8-03 Batches, templates, drafting | TS-85 | 5 | #98 | Each batch holds every audit-flagged submission plus a 20% random sample per recruiter. Plain-text email template. A lead approves the batch with step-up |
| TS-E8-04 `message.send` | TS-86 | 5 | #99 | Sends email over SMTP. It needs the lead's approval of that exact message, sends once per idempotency key and is capped at 30 an hour and 150 a day |
| TS-E8-09 Email opt-out | TS-106 | 2 | #100 | STOP or the unsubscribe link opts a candidate out. They get one confirmation and are never emailed again, even after a re-import. The address is stored only as a hash |
| TS-E8-05 Reply capture | TS-87 | 3 | #102 | Replies are read over IMAP and matched to the sent email. Bounces count as unreachable. Unmatched mail is flagged and not stored. Replies are deleted after 12 months |
| TS-E8-08 Evaluation set | TS-90 | 3 | #103 | 40 synthetic replies, including Hinglish, partial answers and injection attempts. The classifier's output contract and a CI gate were built before the classifier |
| TS-E8-06 Local classification | TS-88 | 5 | #104 | The local model reads the reply and quotes it; rules decide the outcome against what the recruiter entered. Anything other than "confirmed", or hard to read, goes to the lead |
| TS-E8-07 Follow-up and results | TS-89 | 5 | #105 | One reminder after 72 h; `no_response` 72 h later. The lead sees the email, the reply and the entry side by side and records a decision with a reason. Nothing happens to a recruiter automatically (BR-11) |
| *Stretch:* TS-E4-05 Feedback memory | TS-52 | 5 | #106 | Approved rejection reasons are saved masked, embedded locally and tagged by role family. The Sourcing step retrieves them for similar requirements and shows them in the run trace |

Also: Sprint 6 review and Sprint 7 plan (#96), build guide update (#101).

## Measured

| What | Result |
|---|---|
| Verification evaluation set | 40 synthetic replies in 5 outcome categories, plus injection cases. Gate in CI: accuracy may not drop more than 10 points; missed problems, false accusations, injection failures and contract breaks may not rise |
| Classifier on the local model | **Not measured yet.** The baseline is recorded once on the Mac (`scripts/eval_verification.py --record --write-baseline`); until then the gate checks the contract only |
| Personal data | Replies, addresses and reasons never go to a cloud model, log or trace (tested). Opt-outs keep only a hash |
| Tests | Agents 302 (+11 needing MongoDB, run in CI), API 75, web 28. 14 checks on every PR |

## What we learned

1. **Check the schema before anything else reads the output.** A model answer with an invalid value and a made-up quote passed because the quote check ran first. Order now: schema, then quotes, then rules. The hostile test came first again.
2. **A rule that scores 100% on the set it was written from proves nothing.** A keyword classifier hit 100% on the evaluation set it was built against. It was dropped. Only recorded model replies, replayed in CI, count as a measurement.
3. **Count events by when they happened, not by current status.** The rate limit counted emails whose status was still `sent`, so a reply or bounce freed a slot. It now counts every send (and reminder) in the window. Found while adding the reminder.
4. **Formatters can move security suppressions.** Prettier rewrapped a file and moved a `nosemgrep` comment off the line it covers. Semgrep blocked the PR, correctly. Now only changed lines are formatted in files that hold suppressions.
5. **The Mac must be on the latest `main` before following a runbook step.** `ops/dev/env_add.sh` was "missing" because the Mac's copy was days old. Every owner action now starts with `git pull`.

## Open items for the PO

| Item | Where |
|---|---|
| **Free accounts (TS-E0-07)**: Groq and/or Google AI Studio, Langfuse (needed for TS-E5-03 in Sprint 8), Atlas (demo only, synthetic data). Keys via `ops/dev/env_add.sh NAME` | Task checklist; chat instructions 2026-12-04 |
| **Verification mailbox**: SMTP and IMAP host and an app password in `.env`. Nothing is emailed until it is set | Runbook Q |
| **Record the classifier baseline on the Mac** and commit the two files (synthetic data only) | `docs/05-quality/verification-eval.md` |
| Email wording (`verify-email@2`) and, optionally, the public unsubscribe link | Runbook Q1 |
| **DPDP sign-off** before the first real email: lawful basis, retention, breach contact | `docs/01-business/dpdp-pack.md` |
| On the Mac: `git pull`, then `docker compose up -d --build` | Runbook |
| Logins (Users tab) and the recruiter baseline (TS-E0-08) | Users tab; baseline plan |
