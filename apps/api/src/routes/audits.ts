import { Router } from "express";
import { z } from "zod";
import type { AuthService } from "../auth/service.js";
import type { User } from "../auth/types.js";
import { requireAuth, requireRole } from "../middleware/auth.js";
import type { AuditRepo } from "../audits/repo.js";
import { scorecard } from "../audits/scorecard.js";
import { type AuditDoc, type AuditScope, type Decision, ownerOf } from "../audits/types.js";

const PAGE_SIZE = 50;
const QueueQuery = z.object({
  state: z.enum(["open", "decided", "all"]).default("open"),
  page: z.coerce.number().int().min(1).max(1000).default(1),
});
const ScoreQuery = z.object({ by: z.enum(["week", "month"]).default("week") });
const IdParam = z.object({ id: z.coerce.number().int().positive() });
const DecisionBody = z
  .object({
    flag: z.string().trim().min(1).max(120),
    decision: z.enum(["accept", "override"]),
    reason: z.string().trim().min(5, "say why in a few words").max(500),
  })
  .strict();

class NotFound extends Error {
  readonly status = 404;
  constructor() {
    super("Audit not found");
  }
}

/** FR-AUTH-3 for audits: admins all, delivery leads their clients' requirements, recruiters their own submissions. */
async function scopeFor(user: User, repo: AuditRepo): Promise<AuditScope> {
  if (user.role === "admin") return {};
  if (user.role === "delivery_lead") return { requirementRefs: await repo.requirementRefsForClients(user.clientIds) };
  return { recruiterEmail: user.email, teamMemberId: user.atsTeamMemberId };
}

const decidedFor = (a: AuditDoc, decisions: Decision[]) =>
  decisions.filter((d) => d.submissionRef === a.submissionRef && d.auditVersion === a.version);

/** TS-E7-05: the lead review queue, audit detail with decisions, recruiter scorecards, CV clean-up. */
export function auditsRouter(auth: AuthService, repo: AuditRepo) {
  const router = Router();
  router.use(requireAuth(auth));
  const lead = requireRole("delivery_lead", "admin");

  router.get("/queue", async (req, res) => {
    const { state, page } = QueueQuery.parse(req.query);
    const audits = (await repo.latest(await scopeFor(req.user!, repo))).filter((a) => a.toReview && a.countsForRecruiter);
    const decisions = await repo.decisions(audits.map((a) => a.submissionRef));
    const rows = audits.map((a) => {
      const done = decidedFor(a, decisions);
      const open = a.flags.filter((f) => !done.some((d) => d.flag === f));
      return { a, open: open.length };
    });
    const picked = rows
      .filter((r) => state === "all" || (state === "open" ? r.open > 0 : r.open === 0))
      .sort((x, y) => (y.open > 0 ? 1 : 0) - (x.open > 0 ? 1 : 0) || (x.a.score ?? -1) - (y.a.score ?? -1));
    const slice = picked.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE);
    const info = await repo.info(slice.map((r) => r.a.submissionRef));
    res.json({
      total: picked.length, pageSize: PAGE_SIZE,
      items: slice.map(({ a, open }) => ({
        id: Number(a.submissionRef.split(":")[1]), status: a.status, score: a.score, flags: a.flags, openFlags: open,
        recruiter: ownerOf(a).name, attributedTo: ownerOf(a).attributedTo, uploadedBy: a.recruiterEmail,
        submittedAt: a.submittedAt ?? null, auditedAt: a.auditedAt,
        ...(info.get(a.submissionRef) ?? { candidateName: "", currentTitle: "", requirementTitle: "", client: "" }),
      })),
    }); // prettier-ignore
  });

  router.get("/scorecard", async (req, res) => {
    const { by } = ScoreQuery.parse(req.query);
    const audits = await repo.latest(await scopeFor(req.user!, repo));
    const decisions = await repo.decisions(audits.map((a) => a.submissionRef));
    res.json({ by, rows: scorecard(audits, decisions, by) });
  });

  /** BR-13: submissions from before the audit went live that have no CV, listed once for clean-up:
   * the file was lost with the old EC2 host, or no CV was ever attached. Not in the queue or scorecards. */
  router.get("/cleanup", lead, async (req, res) => {
    const old = (await repo.latest(await scopeFor(req.user!, repo))).filter((a) => a.historical && a.status === "invalid_no_cv");
    const info = await repo.info(old.slice(0, 500).map((a) => a.submissionRef));
    const byRecruiter: Record<string, number> = {};
    const byReason = { file_lost: 0, never_attached: 0 };
    for (const a of old) {
      const name = ownerOf(a).name;
      byRecruiter[name] = (byRecruiter[name] ?? 0) + 1;
      byReason[a.cv?.fileLost ? "file_lost" : "never_attached"] += 1;
    }
    res.json({
      total: old.length, byReason, byRecruiter,
      items: old.slice(0, 500).map((a) => ({ id: Number(a.submissionRef.split(":")[1]), recruiter: ownerOf(a).name,
        submittedAt: a.submittedAt ?? null, reason: a.cv?.fileLost ? "file_lost" : "never_attached",
        ...(info.get(a.submissionRef) ?? {}) })),
    }); // prettier-ignore
  });

  router.get("/:id", async (req, res) => {
    const { id } = IdParam.parse(req.params);
    const a = await repo.get(`ats:${id}`, await scopeFor(req.user!, repo));
    if (!a) throw new NotFound();
    const [info, decisions] = await Promise.all([repo.info([a.submissionRef]), repo.decisions([a.submissionRef])]);
    const owner = ownerOf(a);
    res.json({ id, ...a, recruiter: owner.name, attributedTo: owner.attributedTo, uploadedBy: a.recruiterEmail,
      ...(info.get(a.submissionRef) ?? {}), decisions: decidedFor(a, decisions) }); // prettier-ignore
  });

  router.post("/:id/decisions", lead, async (req, res) => {
    const { id } = IdParam.parse(req.params);
    const body = DecisionBody.parse(req.body);
    const a = await repo.get(`ats:${id}`, await scopeFor(req.user!, repo));
    if (!a) throw new NotFound();
    if (!a.flags.includes(body.flag)) throw Object.assign(new Error("That flag is not on this audit"), { status: 400 });
    const decision: Decision = { submissionRef: a.submissionRef, auditVersion: a.version, ...body, by: req.user!.id, at: new Date() };
    await repo.decide(decision);
    req.log?.info({ submission: a.submissionRef, flag: body.flag, decision: body.decision, by: req.user!.id }, "audit decision");
    res.status(201).json(decidedFor(a, await repo.decisions([a.submissionRef])));
  });

  return router;
}
