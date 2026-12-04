# DPDP pack: candidate data in TalentScout

For the **data protection contact** at HR Guru, to review and sign off before TalentScout uses real candidate data beyond the audit, in particular before the first verification email (UC-003). It covers what is held, why, for how long, where it goes, and how a person's data is erased. Law: the Digital Personal Data Protection Act, 2023 (DPDP Act). Built in TS-E5-10 (NFR-2). This is an engineering pack, not legal advice: the items marked **decision** need HR Guru's own judgement.

## 1. What personal data TalentScout holds, and why

The **HR Guru ATS is the system of record** (ADR-0007). Recruiters enter candidates there. TalentScout reads a copy through a read-only database role and never writes to the ATS.

| Where (MongoDB, on the Mac) | What | Personal data? | Purpose |
|---|---|---|---|
| `candidates` | Synced ATS fields (title, experience, CTC, notice, location, skills); `pii` sub-document: name, email, phone | Yes. `pii` is shown only to authorised users, never sent to a model, log or trace | Audit submissions (UC-002); later verification (UC-003) and sourcing (UC-001) |
| `candidates.cvParse.sections` | CV text in sections, **masked**: no email, phone or links | Yes (career history) | Check submissions against the CV |
| `resume_chunks` | Masked CV chunks with their embeddings (vectors) | Yes (derived from the CV) | Search (UC-001) |
| `submission_audits`, `audit_decisions` | Audit results with short CV quotes; leads' decisions | Yes (quotes, judgements) | Quality review, recruiter coaching |
| Lead decisions on verification (`leadDecision` on the message) | Issue confirmed or not, with the lead's reason | Yes (a judgement about a submission) | A fair, recorded human decision (BR-11); no automatic action |
| `feedback_memory` | A recruiter's approved rejection reason ("no hands-on EKS"), **masked** (no name, email, phone), its embedding, the role family and the candidate's ATS id | Yes (a judgement about a candidate) | Future searches avoid the same mistakes (TS-E4-05); embedded on the local model only; erased with the candidate |
| `opt_outs` | A hash (sha256) of the address of each candidate who replied STOP or unsubscribed; when and how | No plain address (a one-way hash) | Never contact them again, even after a re-import (TS-E8-09) |
| `erasures` | Which ATS record was erased, when, by whom, why | No (an ATS id only) | Prove an erasure; stop re-copying |
| `talentscout_audit.audit_events`, `run_events`, `admin_actions` | Metadata: model, tokens, counts, ids, who did what | No candidate data (tested) | Accountability (FR-OBS-1) |
| `verification_messages`, `verification_replies` | The email sent (address, first name, the recruiter's entries) and the candidate's reply (new text only) | Yes. Never logged or sent to a cloud model | Confirm the candidate was contacted and the details are right (UC-003) |

**Never held:** protected attributes (religion, caste, health, marital status, age) are not used in any check. Real candidate data is never in the code repository, CI, test fixtures or traces: synthetic data only (ADR-0005).

## 2. Where the data goes (processors)

| Flow | Personal data? | Control |
|---|---|---|
| Models: `llama3.1:8b` and `nomic-embed-text` on the Mac (Ollama) | Yes, masked CV text | Local only. The router refuses any candidate task bound for a cloud model, and a CI scan requires every model call to declare it (TS-E5-02) |
| Cloud models (free tiers) | **No.** JDs and synthetic data only | Masking plus the router policy, tested |
| Cloudflare Tunnel (ATS web traffic) | In transit, encrypted | TLS; the ATS is the system of record |
| GitHub, CI | No (synthetic data only) | gitleaks and CodeQL on every PR |
| Email provider (Sprint 7) | The candidate's email address and the message | **Decision:** which mailbox and provider |

## 3. Lawful basis and notice

- **Basis.** Candidates share their details to be considered for jobs. Checking a submission (UC-002) and confirming it with the candidate (UC-003) are part of that purpose. **Decision:** whether HR Guru relies on consent captured at application (and how the ATS records it) or on a legitimate use under the Act. The LLD has a `consent` field on candidates; the ATS does not record consent today.
- **Notice in every verification email (Sprint 7):** who is writing (HR Guru), why (to confirm an application), that replying is optional, how to stop (reply STOP, or the unsubscribe link: TS-E8-09), and whom to contact.
- **Opt-out (built, TS-E8-09):** a reply whose first word is STOP, or the unsubscribe link, ends all verification messages: unsent ones are cancelled, new batches leave the person out, and sending refuses them (the attempt is logged). One confirmation email is sent, never a second. Opt-outs are kept as hashed contacts so they survive re-imports. The link needs one public path on a TalentScout hostname (runbook Q1); until then, reply STOP works and mail clients show an Unsubscribe button that sends it.

## 4. Retention

| Data | Kept for | How |
|---|---|---|
| TalentScout's copy of a candidate and everything derived from it | **12 months after the candidate's last activity in the ATS** (`AGENTS_RETENTION_DAYS`, default 365) | Each candidate gets `retentionUntil` at sync. The connector purges anything past it every cycle and records an `erasure` (reason `retention`). New activity in the ATS lets the candidate back in |
| Verification replies | 12 months after receipt (UC-003) | `retentionUntil` with a MongoDB TTL index: deleted automatically. Erased with the candidate on request |
| Audit trail metadata | Kept (no candidate data) | Append-only |
| The ATS record | The ATS's own policy | **Decision:** HR Guru's retention period for the ATS itself |

## 5. Right to erasure: the procedure

When a candidate asks to be erased (by email to HR Guru, or STOP plus an erasure request):

1. **Check identity:** reply from the same email address the ATS holds, or a call to the same phone.
2. **Erase in TalentScout.** An admin, with a password entered in the last 10 minutes, calls `POST /api/v1/admin/erasures {candidateId}` (runbook section P). This deletes the candidate, the CV sections, chunks and embeddings, audits, lead decisions, feedback memory notes about them, and verification emails and replies. It records the erasure (who, when, counts), writes an `erasure` audit event, and stops the connector copying the candidate again, even if the ATS row changes.
3. **Delete in the ATS** with the ATS's own delete (an admin action in the ATS). Until then, TalentScout keeps it out.
4. **Confirm to the person** within the time the Act requires; note the date in the request log.

Tested: an erasure removes every copy, survives the next sync, and is logged with counts only. A recruiter or a stale session cannot erase.

## 6. Breach response

1. Contain: stop the affected service (`docker compose stop <service>`), rotate the exposed secret (`ops/dev/env_add.sh`), revoke sessions (disable users on the Users screen).
2. Assess what data, whose, and how many, from the audit trail (metadata) and logs (counts only).
3. Notify the Data Protection Board and the affected people as the Act and its rules require. **Decision:** who at HR Guru does this.
4. Record it in the RAID log as an issue with the root cause and the fix.

## 7. Sign-off checklist (RAID D-05)

| # | Item | Status |
|---|---|---|
| 1 | Data inventory above reviewed | ☐ |
| 2 | Lawful basis chosen (consent or legitimate use), and how the ATS records it | ☐ decision |
| 3 | Notice text for verification emails approved | ☐ (draft in TS-E8-03) |
| 4 | Opt-out works (STOP and unsubscribe) | ☐ built and tested (TS-E8-09); try once on the Mac with your own address |
| 5 | Retention: 12 months in TalentScout; the ATS's own period decided | ☐ decision |
| 6 | Erasure procedure tried once on a synthetic record on the Mac | ☐ |
| 7 | Email provider and mailbox chosen; credentials only in `.env` | ☐ decision |
| 8 | Breach contact named | ☐ decision |

Signed off by: ______________________ (data protection contact), date: __________
