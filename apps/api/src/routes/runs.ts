import { Router } from "express";
import { z } from "zod";
import { requirementScope } from "../auth/scope.js";
import type { AuthService } from "../auth/service.js";
import type { User } from "../auth/types.js";
import { requireAuth, requireRole } from "../middleware/auth.js";
import type { RequirementRepo } from "../requirements/repo.js";
import type { RunClient } from "../runs/client.js";

const StartBody = z.object({ requirementId: z.number().int().positive() }).strict();
const RunParam = z.object({ runId: z.string().regex(/^run_[0-9]{14}_[0-9a-f]{8}$/, "unknown run") });
const DecisionsBody = z
  .object({
    decisions: z
      .array(
        z.object({
          item: z.string().trim().min(1).max(120),
          decision: z.enum(["approve", "reject"]),
          reason: z.string().trim().max(500).default(""),
        }).strict(), // prettier-ignore
      )
      .min(1)
      .max(100),
  })
  .strict()
  .refine((b) => b.decisions.every((d) => d.decision === "approve" || d.reason.length >= 5), {
    path: ["decisions"],
    message: "every rejection needs a reason",
  });

const notFound = () => Object.assign(new Error("Run not found"), { status: 404 });

/** TS-E3-06: start a supervisor run, see it, and decide at its approval gate (FR-AGT-8, BR-1). */
export function runsRouter(auth: AuthService, requirements: RequirementRepo, runs: RunClient) {
  const router = Router();
  router.use(requireAuth(auth));
  // Recruiters own shortlists and escalations; a delivery lead reviews audits but does not decide runs.
  const decides = requireRole("recruiter", "admin");

  const atsId = (ref: string) => Number(ref.replace(/^ats:/, ""));
  const inScope = async (ref: string, user: User) => Boolean(await requirements.get(atsId(ref), requirementScope(user)));

  router.post("/", decides, async (req, res) => {
    const { requirementId } = StartBody.parse(req.body);
    const r = await requirements.get(requirementId, requirementScope(req.user!));
    if (!r) throw Object.assign(new Error("Requirement not found"), { status: 404 });
    if (!r.constraints) throw Object.assign(new Error("Enter the hiring constraints before starting a run (BR-2)"), { status: 400 });
    const run = await runs.start(r.externalRef, r.constraints as Record<string, unknown>, req.user!.id);
    req.log?.info({ runId: run.runId, requirement: r.externalRef, by: req.user!.id }, "run started");
    res.status(201).json(run);
  });

  router.get("/:runId", async (req, res) => {
    const { runId } = RunParam.parse(req.params);
    const run = await runs.get(runId);
    if (!run || !(await inScope(run.requirementRef, req.user!))) throw notFound();
    res.json(run);
  });

  router.post("/:runId/decisions", decides, async (req, res) => {
    const { runId } = RunParam.parse(req.params);
    const { decisions } = DecisionsBody.parse(req.body);
    const run = await runs.get(runId);
    if (!run || !(await inScope(run.requirementRef, req.user!))) throw notFound();
    const done = await runs.decide(runId, req.user!.id, decisions);
    req.log?.info({ runId, by: req.user!.id, decisions: decisions.length }, "run decided");
    res.json(done);
  });

  return router;
}
