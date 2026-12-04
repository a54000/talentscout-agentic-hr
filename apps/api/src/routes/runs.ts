import { Router } from "express";
import { z } from "zod";
import { requirementScope } from "../auth/scope.js";
import type { AuthService } from "../auth/service.js";
import type { User } from "../auth/types.js";
import {
  requireAuth,
  requireRecentAuth,
  requireRole,
} from "../middleware/auth.js";
import type { RequirementRepo } from "../requirements/repo.js";
import type { RunClient } from "../runs/client.js";

const StartBody = z
  .object({ requirementId: z.number().int().positive() })
  .strict();
const RunParam = z.object({
  runId: z.string().regex(/^run_[0-9]{14}_[0-9a-f]{8}$/, "unknown run"),
});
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
  .refine(
    (b) =>
      b.decisions.every(
        (d) => d.decision === "approve" || d.reason.length >= 5,
      ),
    {
      path: ["decisions"],
      message: "every rejection needs a reason",
    },
  );

const notFound = () =>
  Object.assign(new Error("Run not found"), { status: 404 });

/** Runs that will not produce more events. `awaiting_approval` is not one: a decision resumes it. */
const FINISHED = new Set(["completed", "failed", "stopped_limit"]); // stopped_limit: TS-E5-04
const EVENT_TYPES = new Set([
  "plan",
  "tool_call",
  "observation",
  "replan",
  "escalation",
  "awaiting_approval",
  "decision",
  "status",
  "limit",
  "memory",
  "memory_saved",
]);

/**
 * One SSE message. Served as `text/event-stream` (with `nosniff`), never HTML. The id and event
 * name are checked (an integer, a known type) so nothing can add lines; `data` is one line of JSON
 * because JSON.stringify escapes every newline.
 */
function sseMessage(event: string, data: unknown, id?: number): string {
  if (!EVENT_TYPES.has(event) && event !== "end" && event !== "problem")
    throw new Error("unknown run event type");
  const idLine = id === undefined ? "" : `id: ${Math.trunc(Number(id))}\n`;
  return `${idLine}event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
}

export interface StreamOptions {
  pollMs: number; // how often the stream asks the agents service for new events
  waitingPollMs: number; // slower while the run waits for a person
  heartbeatMs: number; // a comment line keeps proxies from closing an idle stream
  maxMs: number; // then the stream ends; the browser reconnects with Last-Event-ID and misses nothing
}
const STREAM: StreamOptions = {
  pollMs: 1000,
  waitingPollMs: 3000,
  heartbeatMs: 15_000,
  maxMs: 5 * 60_000,
};

/** The cursor to resume from: the `Last-Event-ID` a reconnecting browser sends, else `?after=`. */
function cursor(lastEventId: unknown, after: unknown): number {
  for (const v of [lastEventId, after]) {
    const n = Number(Array.isArray(v) ? v[0] : v);
    if (Number.isInteger(n) && n >= 0) return n;
  }
  return 0;
}

/** TS-E3-06: start a supervisor run, see it, and decide at its approval gate (FR-AGT-8, BR-1).
 *  TS-E3-05: watch it live over Server-Sent Events (FR-AGT-10). */
export function runsRouter(
  auth: AuthService,
  requirements: RequirementRepo,
  runs: RunClient,
  stream: Partial<StreamOptions> = {},
) {
  const opts = { ...STREAM, ...stream };
  const router = Router();
  router.use(requireAuth(auth));
  // Recruiters own shortlists and escalations; a delivery lead reviews audits but does not decide runs.
  const decides = requireRole("recruiter", "admin");

  const atsId = (ref: string) => Number(ref.replace(/^ats:/, ""));
  const inScope = async (ref: string, user: User) =>
    Boolean(await requirements.get(atsId(ref), requirementScope(user)));

  router.post("/", decides, async (req, res) => {
    const { requirementId } = StartBody.parse(req.body);
    const r = await requirements.get(
      requirementId,
      requirementScope(req.user!),
    );
    if (!r)
      throw Object.assign(new Error("Requirement not found"), { status: 404 });
    if (!r.constraints)
      throw Object.assign(
        new Error("Enter the hiring constraints before starting a run (BR-2)"),
        { status: 400 },
      );
    const run = await runs.start(
      r.externalRef,
      r.constraints as Record<string, unknown>,
      req.user!.id,
    );
    req.log?.info(
      { runId: run.runId, requirement: r.externalRef, by: req.user!.id },
      "run started",
    );
    res.status(201).json(run);
  });

  // TS-E3-07: runs waiting for a decision, in the caller's scope, oldest first, with the requirement.
  router.get("/", async (req, res) => {
    const { status } = z
      .object({ status: z.literal("awaiting_approval") })
      .parse(req.query);
    const all = await runs.list(status);
    const refs = new Map<string, { title: string; client: string } | null>();
    for (const ref of new Set(all.map((r) => r.requirementRef))) {
      const r = await requirements.get(atsId(ref), requirementScope(req.user!));
      refs.set(ref, r ? { title: r.title, client: r.client } : null);
    }
    const items = all
      .filter((r) => refs.get(r.requirementRef))
      .map((r) => ({ ...r, requirement: refs.get(r.requirementRef) }));
    res.json({ items });
  });

  router.get("/:runId", async (req, res) => {
    const { runId } = RunParam.parse(req.params);
    const run = await runs.get(runId);
    if (!run || !(await inScope(run.requirementRef, req.user!)))
      throw notFound();
    res.json(run);
  });

  // TS-E3-05: plan, tool_call, observation, replan ... as they happen. Each SSE message carries the
  // event's seq as its id, so a reconnect (Last-Event-ID) replays exactly what was missed.
  router.get("/:runId/events", async (req, res) => {
    const { runId } = RunParam.parse(req.params);
    const run = await runs.get(runId);
    if (!run || !(await inScope(run.requirementRef, req.user!)))
      throw notFound();
    let after = cursor(req.headers["last-event-id"], req.query.after);
    res.writeHead(200, {
      "Content-Type": "text/event-stream; charset=utf-8",
      "Cache-Control": "no-store",
      Connection: "keep-alive",
      "X-Accel-Buffering": "no",
    });
    res.write("retry: 2000\n\n");
    let open = true;
    req.on("close", () => (open = false));
    const started = Date.now();
    let beat = Date.now();
    try {
      while (open) {
        const page = await runs.events(runId, after);
        if (!page) break;
        for (const e of page.items) {
          const seq = Math.trunc(Number(e.seq));
          if (!Number.isFinite(seq) || seq <= after || !EVENT_TYPES.has(e.type))
            continue; // malformed or repeated
          // nosemgrep: javascript.express.security.audit.xss.direct-response-write.direct-response-write -- text/event-stream, checked by sseMessage
          res.write(
            sseMessage(
              e.type,
              { seq, type: e.type, at: e.at, data: e.data },
              seq,
            ),
          );
          after = seq;
        }
        if (FINISHED.has(page.status) && page.items.length === 0) {
          // nosemgrep: javascript.express.security.audit.xss.direct-response-write.direct-response-write -- text/event-stream, checked by sseMessage
          res.write(sseMessage("end", { status: String(page.status) }));
          break;
        }
        if (Date.now() - started >= opts.maxMs) break;
        if (Date.now() - beat >= opts.heartbeatMs) {
          res.write(": keep-alive\n\n");
          beat = Date.now();
        }
        if (page.items.length === 0) {
          await new Promise((r) =>
            setTimeout(
              r,
              page.status === "awaiting_approval"
                ? opts.waitingPollMs
                : opts.pollMs,
            ),
          );
        }
      }
    } catch (err) {
      // Headers are sent: report on the stream; the browser retries from its last id.
      req.log?.warn(
        { runId, err: (err as Error).message },
        "run event stream failed",
      );
      if (open)
        res.write(
          sseMessage("problem", {
            message: "The agent service is not reachable. Retrying.",
          }),
        );
    }
    res.end();
  });

  // TS-E5-06: approving or rejecting needs the password entered in the last 10 minutes.
  router.post(
    "/:runId/decisions",
    decides,
    requireRecentAuth(auth),
    async (req, res) => {
      const { runId } = RunParam.parse(req.params);
      const { decisions } = DecisionsBody.parse(req.body);
      const run = await runs.get(runId);
      if (!run || !(await inScope(run.requirementRef, req.user!)))
        throw notFound();
      const done = await runs.decide(runId, req.user!.id, decisions);
      req.log?.info(
        { runId, by: req.user!.id, decisions: decisions.length },
        "run decided",
      );
      res.json(done);
    },
  );

  return router;
}
