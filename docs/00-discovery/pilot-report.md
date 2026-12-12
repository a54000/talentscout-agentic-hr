# Pilot results report (TS-E6-06)

> **Template.** Fill the `…` placeholders after week 1 and again after week 2. Publish totals only: no candidate names, emails, phones or ATS ids. Recruiters appear as codes (R1, R2…); the PO keeps the mapping.

| | |
|---|---|
| **Decision this report informs** | Scale TalentScout to all recruiters, extend the pilot, or stop (BO-1, BO-2) |
| **Pilot dates** | … to … (2 weeks) |
| **Recruiters** | … (codes), on clients … |
| **Leads** | … |
| **Versions** | ATS commit …, TalentScout commit … |
| **Baseline** | [baseline-results.md](baseline-results.md) (TS-E0-08), window 2026-02-26 to 2026-05-26 |

## 1. Summary

*Three to five sentences, written last: what was tried, the headline numbers against target, and the recommendation.*

…

## 2. How the numbers were collected

| Source | What it gives | How |
|---|---|---|
| TalentScout dashboard, audits and verification | KPI-2, 3, 4, 5, 7, 8, 9, 10, cost | `ops/pilot/pilot_metrics.sh <start date>` on the Mac, after week 1 and week 2. It saves `~/HRGuruBackups/pilot/pilot-metrics-<date>.md`; copy its tables into section 3. |
| ATS | Submissions, missing CVs and info, progression, per week | The same script (`baseline_ats_metrics.py` for each pilot week) |
| Recruiters' time log | KPI-1 effort | [pilot_time_log.csv](baseline/pilot_time_log.csv): one row per requirement worked, with and without TalentScout. Save the filled copy as `pilot_time_log.filled.csv` (stays on the Mac, git-ignored). |
| Recruiters' and leads' notes | What helped, what got in the way | Short note per person at the end of each week (section 6) |

## 3. Results against the baseline and targets

*Paste the "TalentScout" table from the export here, then fill the baseline column.*

| Measure | Baseline | Week 1 | Week 2 | Pilot total | Target | Met? |
|---|---|---|---|---|---|---|
| KPI-1 Sourcing minutes per requirement (time log) | … (TS-E0-08 part 4) | … | … | … | 40% less | … |
| KPI-1 Profiles opened per submission (time log) | … | … | … | … | Lower | … |
| KPI-2 Evidence accuracy (claims with a CV quote) | … (audit, part 2) | … | … | … | 95%+ | … |
| KPI-3 Recruiter acceptance of suggested profiles | n/a (new) | … | … | … | 80%+ | … |
| KPI-4 Workflow completion | n/a (new) | … | … | … | 90%+ | … |
| KPI-5 Unauthorised external actions | n/a | … | … | … | Zero | … |
| KPI-7 Submissions audited within 1 hour | 0% (no audit before) | … | … | … | 95%+ | … |
| KPI-8 Audit flags confirmed by leads | n/a (new) | … | … | … | 80%+ | … |
| KPI-9 Verification response rate | … (part 3) | … | … | … | 40%+ | … |
| KPI-10 False submissions among verified | … (part 3) | … | … | … | Measured | … |
| Submissions without a CV (ATS) | 81.2% | … | … | … | Lower | … |
| Submissions with missing required info (ATS) | 81.7% | … | … | … | Lower | … |
| Progressed past submission (ATS) | 2.9% | … | … | … | Higher | … |
| Notional model cost (USD) | n/a | … | … | … | Within budget | … |

**Effort (KPI-1) from the time log:** median minutes per requirement with TalentScout … (n = …) against without … (n = …), a change of …%. Profiles opened per submission … against ….

## 4. Quality and evidence

- **Evidence accuracy:** … of … skill claims had a quote in the CV. Examples of unsupported claims (types only, no candidate text): ….
- **Audit:** … submissions audited, … flagged, leads confirmed … of … flags they decided. Most common flags: ….
- **Verification:** … messages sent, … answered, … false submissions (not contacted or wrong role).

## 5. Incidents and safety

| Date | What happened | Impact | Fixed by / status |
|---|---|---|---|
| … | … | … | … |

Guardrail blocks: … (by reason: …). Escalations to a person: …. Unauthorised external actions: … (target zero).

## 6. What recruiters and leads said

| Who | Helped | Got in the way | Would keep using? |
|---|---|---|---|
| R1 | … | … | yes / no / with changes |
| … | … | … | … |

## 7. Limitations

- **Different periods.** The ATS baseline is February to May 2026. The ATS was deactivated after May and restarted in December, so the pilot is compared with a different time of year, team and client mix.
- **Restored data.** Candidate data after 2026-05-26 was lost with the EC2 host; part of the 81% missing-CV rate may come from the restore rather than recruiter behaviour.
- **Small samples:** … recruiters, … requirements, 2 weeks; no randomisation of recruiters or requirements.
- **Self-reported times** in the time log; one lead's judgement in the audit.
- **Novelty effect:** recruiters may work differently while observed.
- **Baseline parts not done:** … (if any). Those rows compare week 1 with week 2 only.

## 8. Recommendation

*Scale / extend / stop, with the reasons from sections 3 to 6 and what must change first.*

…

| Next step | Owner | By |
|---|---|---|
| … | … | … |
