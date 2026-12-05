import { Router } from "express";
import { z } from "zod";
import type { AuthService } from "../auth/service.js";
import { requireAuth, requireRole } from "../middleware/auth.js";
import type { MetricsClient, RunRow } from "../metrics/client.js";

const day = z.union([z.iso.date(), z.iso.datetime({ offset: true })]);
const Query = z.object({
  from: day.optional(),
  to: day.optional(),
  limit: z.coerce.number().int().min(1).max(500).default(100),
});
const RunParam = z.object({ runId: z.string().regex(/^run_[0-9]{14}_[0-9a-f]{8}$/, "unknown run") });

/**
 * TS-E6-03 (FR-DASH-1/2): the agent execution dashboard. Delivery leads and admins only. Counts,
 * ids and timings: the agents service sends no candidate text. Links point at this API (timeline,
 * integrity) or at the trace in Langfuse.
 */
export function metricsRouter(auth: AuthService, client: MetricsClient) {
  const router = Router();
  router.use(requireAuth(auth), requireRole("delivery_lead", "admin"));

  const link = (r: RunRow): RunRow => ({
    ...r,
    links: {
      timeline: `/api/v1/runs/${encodeURIComponent(r.runId)}/events`,
      integrity: `/api/v1/metrics/agents/runs/${encodeURIComponent(r.runId)}/integrity`,
      trace: r.links.trace,
    },
  });

  router.get("/agents", async (req, res) => {
    const { from, to, limit } = Query.parse(req.query);
    const [summary, runs] = await Promise.all([client.summary({ from, to }), client.runs({ from, to }, limit)]);
    res.json({ summary, runs: runs.items.map(link) });
  });

  router.get("/agents/runs/:runId/integrity", async (req, res) => {
    const { runId } = RunParam.parse(req.params);
    const out = await client.integrity(runId);
    if (!out) throw Object.assign(new Error("Run not found"), { status: 404 });
    res.json(out);
  });

  return router;
}
