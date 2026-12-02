import { type AuditDoc, type Decision, ownerOf } from "./types.js";

/** FR-AUD-9 recruiter scorecard. Submissions whose CV was lost with the old EC2 host are left out
 * (BR-13, `countsForRecruiter: false`). Informs coaching only; no automatic action (BR-9). */
export interface ScoreRow {
  recruiter: string; // TS-E7-09: the sourcer's ATS name, or the uploader when no sourcer is recorded
  recruiterKey: string;
  attributedTo: "sourcer" | "uploader";
  period: string; // "2026-W48" or "2026-11"
  submissions: number;
  averageScore: number | null;
  mismatchRate: number;
  duplicateRate: number;
  missingCvRate: number;
  confirmedFlags: number;
}

export function periodOf(date: Date, by: "week" | "month"): string {
  if (by === "month") return `${date.getUTCFullYear()}-${String(date.getUTCMonth() + 1).padStart(2, "0")}`;
  // ISO week: the week with the year's first Thursday is week 1.
  const d = new Date(Date.UTC(date.getUTCFullYear(), date.getUTCMonth(), date.getUTCDate()));
  const day = d.getUTCDay() || 7;
  d.setUTCDate(d.getUTCDate() + 4 - day);
  const yearStart = new Date(Date.UTC(d.getUTCFullYear(), 0, 1));
  const week = Math.ceil(((d.getTime() - yearStart.getTime()) / 86_400_000 + 1) / 7);
  return `${d.getUTCFullYear()}-W${String(week).padStart(2, "0")}`;
}

function submitted(a: AuditDoc): Date {
  const raw = a.submittedAt ? a.submittedAt.replace(" ", "T") : "";
  const d = raw ? new Date(raw.length === 19 ? `${raw}Z` : raw) : new Date(a.auditedAt);
  return Number.isNaN(d.getTime()) ? new Date(a.auditedAt) : d;
}

const rate = (n: number, of: number) => (of ? Math.round((1000 * n) / of) / 1000 : 0);

export function scorecard(audits: AuditDoc[], decisions: Decision[], by: "week" | "month"): ScoreRow[] {
  const accepted = new Map<string, number>();
  for (const d of decisions) if (d.decision === "accept") accepted.set(d.submissionRef, (accepted.get(d.submissionRef) ?? 0) + 1);
  const groups = new Map<string, { owner: ReturnType<typeof ownerOf>; period: string; list: AuditDoc[] }>();
  for (const a of audits) {
    if (!a.countsForRecruiter) continue;
    const period = periodOf(submitted(a), by);
    const owner = ownerOf(a);
    const key = `${owner.key}|${period}`;
    const g = groups.get(key) ?? { owner, period, list: [] };
    g.list.push(a);
    groups.set(key, g);
  }
  return [...groups.values()].map(({ owner, period, list }): ScoreRow => {
    const scored = list.filter((a) => a.score !== null);
    return {
      recruiter: owner.name, recruiterKey: owner.key, attributedTo: owner.attributedTo, period, submissions: list.length,
      averageScore: scored.length ? Math.round(scored.reduce((s, a) => s + (a.score ?? 0), 0) / scored.length) : null,
      mismatchRate: rate(list.filter((a) => a.flags.some((f) => f.endsWith(": mismatch"))).length, list.length),
      duplicateRate: rate(list.filter((a) => a.flags.includes("duplicate")).length, list.length),
      missingCvRate: rate(list.filter((a) => a.status === "invalid_no_cv").length, list.length),
      confirmedFlags: list.reduce((s, a) => s + (accepted.get(a.submissionRef) ?? 0), 0),
    }; // prettier-ignore
  }).sort((a, b) => a.recruiter.localeCompare(b.recruiter) || b.period.localeCompare(a.period));
}
