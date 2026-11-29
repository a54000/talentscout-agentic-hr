import { z } from "zod";

/** Recruiter-entered hiring constraints (FR-REQ-1). All are mandatory for the agents (BR-2). */
export const ConstraintsInput = z
  .object({
    minExperienceYears: z.number().min(0).max(50).nullable().default(null),
    maxExperienceYears: z.number().min(0).max(50).nullable().default(null),
    locations: z.array(z.string().trim().min(1).max(80)).max(10).default([]),
    workMode: z.enum(["onsite", "hybrid", "remote"]).nullable().default(null),
    budgetMaxLpa: z.number().positive("must be greater than 0").max(1000).nullable().default(null),
    noticeMaxDays: z.number().int().min(0).max(180, "must be 180 days or less").nullable().default(null),
    mandatorySkills: z.array(z.string().trim().min(1).max(60)).max(15).default([]),
  })
  .strict()
  .refine(
    (c) => c.minExperienceYears === null || c.maxExperienceYears === null || c.minExperienceYears <= c.maxExperienceYears,
    { path: ["maxExperienceYears"], message: "must be at least minExperienceYears" },
  );
export type ConstraintsInput = z.infer<typeof ConstraintsInput>;

export type RequirementStatus = "draft" | "analysed" | "needs_human";

/** A requirement as stored in MongoDB: fields synced from the ATS plus TalentScout-owned fields. */
export interface RequirementDoc {
  externalRef: string; // "ats:<id>"
  atsId: number;
  title: string;
  client: string;
  jdText: string;
  atsStatus: string;
  assignedRecruiterId: number | null;
  assignedSourcerId: number | null;
  atsUpdatedAt?: string;
  // TalentScout-owned (the connector never overwrites these)
  status?: RequirementStatus;
  constraints?: ConstraintsInput & { mandatory: true };
  constraintsVersion?: number;
  constraintsUpdatedBy?: string;
  constraintsUpdatedAt?: Date;
  analysis?: Record<string, unknown> | null;
  parser?: Record<string, unknown>;
  analysisMeta?: AnalysisMeta;
}

export interface AnalysisMeta {
  runId: string | null; // audit trail of this analysis (TS-E1-06): talentscout_audit.audit_events
  jdHash: string; // the JD the analysis was made from; a different hash means it is stale
  constraintsVersion: number;
  promptVersion: string;
  attempts: number;
  routes: string[];
  removed: string[];
  addedFromParser: string[];
  errors: string[];
  analysedBy: string;
  analysedAt: Date;
}

/** What the agent service returns from POST /v1/requirements/analyse. */
export interface AgentAnalysis {
  status: "analysed" | "needs_human";
  analysis: Record<string, unknown> | null;
  parser: Record<string, unknown>;
  attempts: number;
  errors: string[];
  removed: string[];
  addedFromParser: string[];
  routes: string[];
  promptVersion: string;
  runId?: string | null;
}
