import { createHash } from "node:crypto";
import { Router } from "express";
import { z } from "zod";
import { requirementScope } from "../auth/scope.js";
import type { AuthService } from "../auth/service.js";
import { requireAuth, requireRole } from "../middleware/auth.js";
import type { AgentClient } from "../requirements/agent-client.js";
import type { RequirementRepo } from "../requirements/repo.js";
import { ConstraintsInput, type RequirementDoc } from "../requirements/types.js";

const ListQuery = z.object({
  status: z.enum(["draft", "analysed", "needs_human"]).optional(),
  q: z.string().trim().max(100).optional(),
  page: z.coerce.number().int().min(1).max(1000).default(1),
});
const IdParam = z.object({ id: z.coerce.number().int().positive() });
const PAGE_SIZE = 50;

class NotFound extends Error {
  readonly status = 404;
  constructor() {
    super("Requirement not found");
  }
}

export const jdHash = (text: string) => createHash("sha256").update(text).digest("hex").slice(0, 16);

/** Requirements come from the ATS (connector). TalentScout adds constraints and analysis (TS-E1-01). */
export function requirementsRouter(auth: AuthService, repo: RequirementRepo, agents: AgentClient) {
  const router = Router();
  router.use(requireAuth(auth));
  const canEdit = requireRole("recruiter", "delivery_lead", "admin");

  router.get("/", async (req, res) => {
    const { status, q, page } = ListQuery.parse(req.query);
    const { items, total } = await repo.list({ scope: requirementScope(req.user!), status, q, page, pageSize: PAGE_SIZE });
    const counts = await repo.candidateCounts(items.map((r) => r.externalRef));
    res.json({
      items: items.map((r) => ({
        id: r.atsId,
        title: r.title,
        client: r.client,
        atsStatus: r.atsStatus,
        status: r.status ?? "draft",
        candidateCount: counts.get(r.externalRef) ?? 0,
        hasConstraints: Boolean(r.constraints),
        atsUpdatedAt: r.atsUpdatedAt ?? null,
      })),
      total,
      page,
      pageSize: PAGE_SIZE,
    });
  });

  const load = async (id: number, user: Parameters<typeof requirementScope>[0]): Promise<RequirementDoc> => {
    const doc = await repo.get(id, requirementScope(user));
    if (!doc) throw new NotFound(); // also when it exists but is outside the user's scope
    return doc;
  };

  router.get("/:id", async (req, res) => {
    const { id } = IdParam.parse(req.params);
    const r = await load(id, req.user!);
    const counts = await repo.candidateCounts([r.externalRef]);
    res.json({
      id: r.atsId,
      title: r.title,
      client: r.client,
      atsStatus: r.atsStatus,
      status: r.status ?? "draft",
      jdText: r.jdText,
      candidateCount: counts.get(r.externalRef) ?? 0,
      constraints: r.constraints ?? null,
      constraintsVersion: r.constraintsVersion ?? 0,
      parser: r.parser ?? null,
      analysis: r.analysis ?? null,
      analysisMeta: r.analysisMeta ?? null,
      // The ATS JD or the constraints changed after the analysis was made: show it as out of date.
      analysisStale: Boolean(
        r.analysisMeta &&
          (r.analysisMeta.jdHash !== jdHash(r.jdText) || r.analysisMeta.constraintsVersion !== (r.constraintsVersion ?? 0)),
      ),
    });
  });

  router.put("/:id/constraints", canEdit, async (req, res) => {
    const { id } = IdParam.parse(req.params);
    const body = ConstraintsInput.parse(req.body);
    const r = await load(id, req.user!);
    const version = (r.constraintsVersion ?? 0) + 1;
    await repo.update(id, {
      constraints: { ...body, mandatory: true },
      constraintsVersion: version,
      constraintsUpdatedBy: req.user!.id,
      constraintsUpdatedAt: new Date(),
    });
    req.log?.info({ requirement: id, version, by: req.user!.id }, "constraints saved");
    res.json({ constraints: { ...body, mandatory: true }, constraintsVersion: version });
  });

  router.post("/:id/analyse", canEdit, async (req, res) => {
    const { id } = IdParam.parse(req.params);
    const r = await load(id, req.user!);
    if (!r.jdText.trim()) {
      throw Object.assign(new Error("This requirement has no JD text in the ATS"), { status: 422 });
    }
    const out = await agents.analyse(r.jdText, r.title, r.constraints);
    const meta = {
      runId: out.runId ?? null,
      jdHash: jdHash(r.jdText),
      constraintsVersion: r.constraintsVersion ?? 0,
      promptVersion: out.promptVersion,
      attempts: out.attempts,
      routes: out.routes,
      removed: out.removed,
      addedFromParser: out.addedFromParser,
      errors: out.errors,
      analysedBy: req.user!.id,
      analysedAt: new Date(),
    };
    await repo.update(id, { status: out.status, analysis: out.analysis, parser: out.parser, analysisMeta: meta });
    req.log?.info({ requirement: id, status: out.status, attempts: out.attempts, routes: out.routes }, "requirement analysed");
    res.json({ status: out.status, analysis: out.analysis, parser: out.parser, analysisMeta: meta, analysisStale: false });
  });

  return router;
}
