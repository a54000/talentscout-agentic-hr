import { createHash } from "node:crypto";
import { Router } from "express";
import { z } from "zod";
import { requirementScope } from "../auth/scope.js";
import type { AuthService } from "../auth/service.js";
import { requireAuth, requireRole } from "../middleware/auth.js";
import type { AgentClient } from "../requirements/agent-client.js";
import type { RequirementRepo } from "../requirements/repo.js";
import { type Clarification, ClarificationInput, ConstraintsInput, type RequirementDoc } from "../requirements/types.js";

const ListQuery = z.object({
  status: z.enum(["draft", "analysed", "needs_human"]).optional(),
  q: z.string().trim().max(100).optional(),
  openQuestions: z.enum(["true", "false"]).transform((v) => v === "true").optional(),
  page: z.coerce.number().int().min(1).max(1000).default(1),
});
const IdParam = z.object({ id: z.coerce.number().int().positive() });
const QuestionParam = IdParam.extend({ qid: z.string().regex(/^q[1-5]$/, "unknown question") });

type Question = { id: string; text: string };

/** Which analysis a question belongs to: question ids restart at q1 on every analysis. */
const runKey = (r: RequirementDoc) =>
  r.analysisMeta?.runId ?? (r.analysisMeta?.analysedAt ? new Date(r.analysisMeta.analysedAt).toISOString() : "none");

const briefVersion = (r: RequirementDoc) => r.version ?? r.constraintsVersion ?? 0;

/** The current analysis questions with what the recruiter did with each. */
function questionsWithStatus(r: RequirementDoc) {
  const questions = ((r.analysis?.questions as Question[] | undefined) ?? []).filter((q) => q && q.id && q.text);
  const done = new Map((r.clarifications ?? []).map((c) => [c.key, c]));
  return questions.map((q) => {
    const c = done.get(`${runKey(r)}:${q.id}`);
    return { id: q.id, text: q.text, status: c?.status ?? "open", answer: c?.answer ?? null };
  });
}

/** Every answer so far (all analyses), newest per question text, for the next analysis run. */
function answeredForAgent(r: RequirementDoc) {
  const latest = new Map<string, Clarification>();
  for (const c of r.clarifications ?? []) {
    if (c.status === "answered" && c.answer) latest.set(c.question.trim().toLowerCase(), c);
  }
  return [...latest.values()].slice(-10).map((c) => ({ question: c.question.slice(0, 300), answer: c.answer! }));
}
const PAGE_SIZE = 50;

/** The moment `n` working days (Mon-Fri) before `now`. */
export function workingDaysAgo(now: Date, n: number): Date {
  const d = new Date(now);
  let left = n;
  while (left > 0) {
    d.setUTCDate(d.getUTCDate() - 1);
    const day = d.getUTCDay();
    if (day !== 0 && day !== 6) left -= 1;
  }
  return d;
}

/** TS-E1-09: how many questions of the current analysis are still open. */
const openCount = (r: RequirementDoc) => questionsWithStatus(r).filter((q) => q.status === "open").length;
/** TS-E1-10: the open questions, for the audit (id and text only). */
const openList = (r: RequirementDoc) =>
  questionsWithStatus(r).filter((q) => q.status === "open").map((q) => ({ id: q.id, text: q.text.slice(0, 300) }));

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
    const { status, q, openQuestions, page } = ListQuery.parse(req.query);
    const { items, total } = await repo.list({ scope: requirementScope(req.user!), status, q, openQuestions, page, pageSize: PAGE_SIZE });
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
        openQuestions: r.openQuestions ?? 0,
        atsUpdatedAt: r.atsUpdatedAt ?? null,
      })),
      total,
      page,
      pageSize: PAGE_SIZE,
    });
  });

  // TS-E1-09: open client questions waiting more than 2 working days, oldest first (lead dashboard).
  router.get("/reminders", async (req, res) => {
    const before = workingDaysAgo(new Date(), 2);
    const rows = await repo.reminders(requirementScope(req.user!), before);
    res.json({
      before,
      items: rows.map((r) => ({ id: r.atsId, title: r.title, client: r.client, openQuestions: r.openQuestions ?? 0,
        openSince: r.openQuestionsSince ?? null })), // prettier-ignore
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
    if (r.analysis && (r.openQuestions === undefined || r.openQuestionList === undefined)) {
      // TS-E1-09 backfill for analyses made before the count was stored: once, from the analysis date.
      const open = openCount(r);
      const since = open && r.analysisMeta?.analysedAt ? new Date(r.analysisMeta.analysedAt) : null;
      await repo.update(id, { openQuestions: open, openQuestionsSince: since, openQuestionList: openList(r) });
    }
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
      version: briefVersion(r),
      questions: questionsWithStatus(r),
      parser: r.parser ?? null,
      analysis: r.analysis ?? null,
      analysisMeta: r.analysisMeta ?? null,
      // The ATS JD, the constraints or the answers changed after the analysis: show it as out of date.
      analysisStale: Boolean(
        r.analysisMeta &&
          (r.analysisMeta.jdHash !== jdHash(r.jdText) ||
            (r.analysisMeta.version ?? r.analysisMeta.constraintsVersion) !== briefVersion(r)),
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
      version: briefVersion(r) + 1,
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
    const out = await agents.analyse(r.jdText, r.title, r.constraints, answeredForAgent(r));
    const meta = {
      runId: out.runId ?? null,
      jdHash: jdHash(r.jdText),
      constraintsVersion: r.constraintsVersion ?? 0,
      version: briefVersion(r),
      promptVersion: out.promptVersion,
      attempts: out.attempts,
      routes: out.routes,
      removed: out.removed,
      addedFromParser: out.addedFromParser,
      errors: out.errors,
      analysedBy: req.user!.id,
      analysedAt: new Date(),
    };
    const questions = ((out.analysis?.questions as unknown[] | undefined) ?? []).length;
    await repo.update(id, {
      status: out.status, analysis: out.analysis, parser: out.parser, analysisMeta: meta,
      openQuestions: questions, openQuestionsSince: questions ? meta.analysedAt : null, // a new analysis: all open
      openQuestionList: openList({ ...r, analysis: out.analysis, analysisMeta: meta }),
    }); // prettier-ignore
    req.log?.info({ requirement: id, status: out.status, attempts: out.attempts, routes: out.routes }, "requirement analysed");
    res.json({ status: out.status, analysis: out.analysis, parser: out.parser, analysisMeta: meta, analysisStale: false });
  });

  // TS-E1-05: answer or dismiss a question from the current analysis (FR-REQ-3).
  router.patch("/:id/questions/:qid", canEdit, async (req, res) => {
    const { id, qid } = QuestionParam.parse(req.params);
    const body = ClarificationInput.parse(req.body);
    const r = await load(id, req.user!);
    const question = questionsWithStatus(r).find((q) => q.id === qid);
    if (!question) throw Object.assign(new Error("This analysis has no such question"), { status: 404 });
    const entry: Clarification = {
      key: `${runKey(r)}:${qid}`,
      qid,
      question: question.text,
      status: body.action === "answer" ? "answered" : "dismissed",
      answer: body.action === "answer" ? body.answer : null,
      by: req.user!.id,
      at: new Date(),
    };
    const clarifications = [...(r.clarifications ?? []).filter((c) => c.key !== entry.key), entry];
    // An answer changes the brief (version + 1, the analysis becomes out of date); a dismissal does not.
    const version = body.action === "answer" ? briefVersion(r) + 1 : briefVersion(r);
    const open = openCount({ ...r, clarifications });
    await repo.update(id, { clarifications, version, openQuestions: open, openQuestionsSince: open ? (r.openQuestionsSince ?? null) : null,
      openQuestionList: openList({ ...r, clarifications }) }); // prettier-ignore
    req.log?.info({ requirement: id, qid, action: body.action, version, by: req.user!.id }, "question updated");
    res.json({ question: { id: qid, text: question.text, status: entry.status, answer: entry.answer }, version });
  });

  return router;
}
