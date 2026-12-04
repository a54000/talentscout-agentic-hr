import { Router } from "express";
import { z } from "zod";
import type { AuditRepo } from "../audits/repo.js";
import type { AuthService } from "../auth/service.js";
import type { User } from "../auth/types.js";
import {
  requireAuth,
  requireRecentAuth,
  requireRole,
} from "../middleware/auth.js";
import type {
  Batch,
  VerificationClient,
  VerificationResult,
} from "../verification/client.js";

const BatchParam = z.object({
  batchId: z.string().regex(/^vb_\d{8}_[0-9a-f]{8}$/, "unknown batch"),
});
const CreateBody = z.object({ weekStart: z.iso.date() }).strict();
const MessageParam = z.object({
  messageId: z.string().regex(/^vm_[0-9a-f]{16}$/, "unknown message"),
});
const DecisionBody = z
  .object({
    decision: z.enum(["issue_confirmed", "no_issue"]),
    reason: z
      .string()
      .trim()
      .min(10, "Give a reason of at least 10 characters")
      .max(1000),
  })
  .strict();
const messageNotFound = () =>
  Object.assign(new Error("Message not found"), { status: 404 });
const notFound = () =>
  Object.assign(new Error("Batch not found"), { status: 404 });

/**
 * TS-E8-03 (UC-003): weekly verification batches. Delivery leads and admins only: recruiters are
 * the people being verified. A lead's batch covers their clients' requirements; drafting sends
 * nothing; approving needs a password entered in the last 10 minutes (TS-E5-06) and creates the
 * approval that sending (TS-E8-04) must present.
 */
export function verificationRouter(
  auth: AuthService,
  audits: AuditRepo,
  client: VerificationClient,
) {
  const router = Router();
  router.use(requireAuth(auth), requireRole("delivery_lead", "admin"));

  /** null = every requirement (admin); otherwise the lead's clients' requirements. */
  const scope = async (user: User) =>
    user.role === "admin"
      ? null
      : await audits.requirementRefsForClients(user.clientIds);
  const covers = (refs: string[] | null, b: Batch) =>
    refs === null ||
    (b.requirementRefs !== null &&
      b.requirementRefs.every((r) => refs.includes(r)));

  router.post("/batches", async (req, res) => {
    const { weekStart } = CreateBody.parse(req.body);
    const batch = await client.create(
      weekStart,
      req.user!.id,
      await scope(req.user!),
    );
    req.log?.info(
      {
        batch: batch.batchId,
        by: req.user!.id,
        messages: batch.counts.messages,
      },
      "verification batch drafted",
    );
    res.status(201).json(batch);
  });

  router.get("/batches", async (req, res) => {
    const refs = await scope(req.user!);
    res.json({ items: (await client.list()).filter((b) => covers(refs, b)) });
  });

  router.get("/batches/:batchId", async (req, res) => {
    const { batchId } = BatchParam.parse(req.params);
    const batch = await client.get(batchId);
    if (!batch || !covers(await scope(req.user!), batch)) throw notFound();
    res.json(batch);
  });

  router.post(
    "/batches/:batchId/approve",
    requireRecentAuth(auth),
    async (req, res) => {
      const { batchId } = BatchParam.parse(req.params);
      const batch = await client.get(batchId);
      if (!batch || !covers(await scope(req.user!), batch)) throw notFound();
      const done = await client.approve(batchId, req.user!.id);
      req.log?.info(
        { batch: batchId, by: req.user!.id },
        "verification batch approved",
      );
      res.json(done);
    },
  );

  // TS-E8-07 (FR-VER-11, BR-11): outcomes for the lead, side by side, and the lead's decision.
  // A lead sees only their clients' requirements. Recording a decision changes nothing else.
  const inScope = (refs: string[] | null, r: VerificationResult) =>
    refs === null ||
    (r.requirementRef !== null && refs.includes(r.requirementRef));

  router.get("/results", async (req, res) => {
    const all = req.query.all === "true";
    const refs = await scope(req.user!);
    const items = client.results ? await client.results(all) : [];
    res.json({ items: items.filter((r) => inScope(refs, r)) });
  });

  router.post("/messages/:messageId/decision", async (req, res) => {
    const { messageId } = MessageParam.parse(req.params);
    const { decision, reason } = DecisionBody.parse(req.body);
    if (!client.results || !client.decide) throw messageNotFound();
    const found = (await client.results(true)).find(
      (r) => r.messageId === messageId,
    );
    if (!found || !inScope(await scope(req.user!), found)) throw messageNotFound();
    const done = await client.decide(messageId, decision, reason, req.user!.id);
    req.log?.info(
      { message: messageId, by: req.user!.id, decision },
      "verification decision recorded",
    );
    res.json(done);
  });

  return router;
}
