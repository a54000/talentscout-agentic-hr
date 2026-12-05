# Baseline results (TS-E0-08)

Totals only. The filled sheets (`*.filled.csv`) stay on the Mac. Method: [baseline-measurement-plan.md](baseline-measurement-plan.md).

| Part | Status |
|---|---|
| 1. ATS numbers | **Done** 2026-12-05 (below) |
| 2. Audit of 30 submissions | Open (Delivery Lead) |
| 3. Verification of 15 candidates | Open (Delivery Lead) |
| 4. Sourcing time log, 3 recruiters × 5 requirements | Open (recruiters) |

## 1. ATS numbers

Run on 2026-12-05 with `scripts/baseline_ats_metrics.py --days 90 --end 2026-05-26`. The window ends on 2026-05-26 because candidate data after that date was lost with the EC2 host. The 90 days to 2026-11-30 hold only 2 submissions.

### Window 2026-02-26 to 2026-05-26 (90 days)

| Metric | Value |
|---|---|
| Candidates submitted | 5,808 (452 per week) |
| Active recruiters | 40 |
| Submissions per recruiter per week (median, p25–p75) | 2.4 (0.5–8.5) |
| Flagged as duplicate by the ATS | 0 (0.0%) |
| With missing required info | 4,743 (81.7%) |
| Without a CV file | 4,718 (81.2%) |
| Not linked to a requirement | 5 (0.1%) |
| Progressed past submission (shortlisted → joined) | 166 (2.9%) |
| Requirements opened | 1,685 |
| Days from requirement to first submission (median, n) | 0.0 (n=130) |

Status mix (top 10): New 2,571, Feedback Pending 985, CV Shared 467, Screening Pending 168, Shortlisted 139, Screen Reject 132, Feedback pending 109, Screen Shortlisted 88, Screen shortlisted 79, HM Reject 79.

### Reading these numbers

- **Volume is high and uneven.** 40 recruiters, but the middle half submits between 0.5 and 8.5 candidates a week, so a few recruiters carry most of the load.
- **Missing CVs (81%) and missing required info (82%) are the largest data-quality gap.** Part of it may come from the restore: CV files uploaded before the data loss may not have been recovered. The audit (part 2) should check a few of these by hand before the pilot report treats the rate as recruiter behaviour.
- **0% duplicates is likely a gap in the ATS check, not a sign that there are no duplicates.** The audit measures duplicates directly.
- **Only 2.9% progress past submission,** and about 44% are still "New". Status names vary in letter case ("Feedback Pending" and "Feedback pending"); they are counted separately above.
- **"Days to first submission" covers only 130 of 1,685 requirements,** so it is not representative.

### Re-run

Once there are 4+ weeks of new submissions, run it again with `--end` set to that day, and add the window here.
