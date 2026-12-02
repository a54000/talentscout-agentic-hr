/** Submission audits written by the agents service (TS-E7-02…04, E7-01, E7-03, E3-03). Read-only here,
 * except lead decisions, which live in their own collection (TS-E7-05). */
export interface AuditDoc {
  submissionRef: string; // "ats:<candidate id>"
  requirementRef: string;
  recruiterEmail: string; // the uploader (ATS recruiter_email)
  // TS-E7-09: who the submission counts against: the sourcer (ATS team member), else the uploader.
  // Missing on audits saved before TS-E7-09 until the next cycle re-attributes them.
  attributedTo?: "sourcer" | "uploader";
  sourcerId?: number | null;
  ownerKey?: string; // "tm:<team member id>" or "email:<uploader email>"
  ownerName?: string;
  submittedAt?: string | null; // ATS created_at
  version: number;
  auditVersion: string;
  auditedAt: Date;
  status: "invalid_no_cv" | "incomplete" | "flagged" | "clean";
  score: number | null;
  flags: string[];
  actions?: string[];
  toReview: boolean;
  countsForRecruiter: boolean;
  historical?: boolean; // submitted before the audit went live (AUDIT_LIVE_FROM): not queued, not scored for recruiters
  cv: { result: string; reason?: string; fileLost?: boolean; action?: string };
  checks?: Record<string, Record<string, unknown> & { credit: number; why?: string }>;
  deductions?: { check: string; points: number; why: string }[];
  pendingChecks?: string[];
}

export interface Decision {
  submissionRef: string;
  auditVersion: number; // the audit `version` the lead looked at
  flag: string;
  decision: "accept" | "override";
  reason: string;
  by: string; // user id
  at: Date;
}

/** What the queue and detail show about the submission and its requirement (authorised users only). */
export interface SubmissionInfo {
  candidateName: string;
  currentTitle: string;
  requirementTitle: string;
  client: string;
}

export interface AuditScope {
  requirementRefs?: string[]; // delivery lead: requirements of their clients
  recruiterEmail?: string; // recruiter: submissions they uploaded that have no sourcer…
  teamMemberId?: number | null; // …and every submission they sourced (TS-E7-09)
}

/** Who an audit counts against (TS-E7-09), with a fallback for audits saved before it. */
export function ownerOf(a: AuditDoc): { key: string; name: string; attributedTo: "sourcer" | "uploader" } {
  return {
    key: a.ownerKey ?? `email:${a.recruiterEmail}`,
    name: a.ownerName ?? a.recruiterEmail,
    attributedTo: a.attributedTo ?? "uploader",
  };
}
