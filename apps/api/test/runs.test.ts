import { randomUUID } from "node:crypto";
import request from "supertest";
import { beforeEach, describe, expect, it } from "vitest";
import { createApp } from "../src/app.js";
import { MemoryAuditRepo } from "../src/audits/repo.js";
import { MemoryAuthRepo } from "../src/auth/repo.js";
import { AuthService } from "../src/auth/service.js";
import type { Role, User } from "../src/auth/types.js";
import { loadConfig } from "../src/config.js";
import { MemoryRequirementRepo } from "../src/requirements/repo.js";
import type { RequirementDoc } from "../src/requirements/types.js";
import {
  type RunClient,
  type RunDecision,
  type RunEvent,
  type RunView,
  RunServiceError,
} from "../src/runs/client.js";
import { noAgents } from "./helpers.js";

const config = loadConfig({
  NODE_ENV: "test",
  LOG_LEVEL: "silent",
  BCRYPT_COST: "4",
});
const PASSWORD = "correct horse battery";
const RUN_ID = "run_20261202093000_0a1b2c3d";
let users: MemoryAuthRepo;
let reqs: MemoryRequirementRepo;
let app: ReturnType<typeof createApp>;
/** Waiting runs on other requirements (TS-E3-07 scope tests). */
let otherRuns: RunView[] = [];
let calls: { start: unknown[][]; decide: unknown[][]; events: number[] };
/** The fake run's event log (TS-E3-05) and its status as the agents service would report it. */
let log: { status: string; events: RunEvent[] };
const ev = (seq: number, type: RunEvent["type"], data: Record<string, unknown> = {}): RunEvent => ({
  seq, type, at: `2026-12-02T09:30:0${seq % 10}Z`, data }); // prettier-ignore

/** A fake agents service: one run that waits at the approval gate until decided. */
function fakeRuns(): RunClient {
  let run: RunView | null = null;
  return {
    start: async (ref, constraints, by) => {
      calls.start.push([ref, constraints, by]);
      run = { runId: RUN_ID, requirementRef: ref, startedBy: by, status: "awaiting_approval", plan: [],
        pendingApproval: { kind: "shortlist", escalation: null, qualified: 5 }, escalation: null, decision: null,
        createdAt: "2026-12-02T09:30:00Z", endedAt: null }; // prettier-ignore
      return run;
    },
    get: async (id) => (run && id === run.runId ? run : null),
    list: async (status) => [run, ...otherRuns].filter((r): r is RunView => !!r && r.status === status),
    events: async (id, after) => {
      calls.events.push(after);
      if (!run || id !== run.runId) return null;
      const items = log.events.filter((e) => e.seq > after);
      return { status: log.status, items, next: items.at(-1)?.seq ?? after };
    },
    decide: async (id, by, decisions: RunDecision[]) => {
      calls.decide.push([id, by, decisions]);
      if (!run || run.status !== "awaiting_approval")
        throw new RunServiceError(409, "not waiting for approval");
      run = {
        ...run,
        status: "completed",
        pendingApproval: null,
        decision: { decidedBy: by, decisions },
      };
      return run;
    },
  };
}

function req(
  atsId: number,
  extra: Partial<RequirementDoc> = {},
): RequirementDoc {
  return { externalRef: `ats:${atsId}`, atsId, title: `Role ${atsId}`, client: "Fictional Bank", jdText: "JD",
    atsStatus: "Open", assignedRecruiterId: 7, assignedSourcerId: null, ...extra }; // prettier-ignore
}

async function addUser(email: string, role: Role, extra: Partial<User> = {}) {
  const hash = await new AuthService(users, config.JWT_SECRET, 4).hashPassword(
    PASSWORD,
  );
  await users.insertUser({ id: randomUUID(), email, passwordHash: hash, role, clientIds: [], atsTeamMemberId: null,
    disabled: false, tokenVersion: 0, createdAt: new Date(), ...extra }); // prettier-ignore
}
const as = async (email: string) =>
  `Bearer ${(await request(app).post("/api/v1/auth/login").send({ email, password: PASSWORD })).body.accessToken}`;
const DECISIONS = {
  decisions: [
    { item: "ats:101", decision: "approve" },
    { item: "ats:102", decision: "reject", reason: "Notice 90 days" },
  ],
};

beforeEach(async () => {
  users = new MemoryAuthRepo();
  reqs = new MemoryRequirementRepo();
  calls = { start: [], decide: [], events: [] };
  otherRuns = [];
  log = { status: "completed", events: [] };
  app = createApp(config, {
    repo: users,
    requirements: reqs,
    agents: noAgents,
    audits: new MemoryAuditRepo(),
    runs: fakeRuns(),
  });
  reqs.docs.set(
    1,
    req(1, {
      constraints: {
        budgetMaxLpa: 45,
        mandatory: true,
      } as unknown as RequirementDoc["constraints"],
    }),
  );
  reqs.docs.set(2, req(2)); // no constraints yet
  reqs.docs.set(
    3,
    req(3, {
      client: "Other",
      assignedRecruiterId: 99,
      constraints: {
        mandatory: true,
      } as unknown as RequirementDoc["constraints"],
    }),
  );
  await addUser("rec@example.com", "recruiter", { atsTeamMemberId: 7 });
  await addUser("lead@example.com", "delivery_lead", {
    clientIds: ["Fictional Bank"],
  });
});

describe("approval gate (TS-E3-06)", () => {
  it("a recruiter starts a run, it waits at the gate, and their decisions resume it", async () => {
    const rec = await as("rec@example.com");
    const started = await request(app)
      .post("/api/v1/runs")
      .set("Authorization", rec)
      .send({ requirementId: 1 });
    expect(started.status).toBe(201);
    expect(started.body).toMatchObject({
      runId: RUN_ID,
      status: "awaiting_approval",
      pendingApproval: { kind: "shortlist" },
    });
    expect(calls.start[0]![0]).toBe("ats:1");

    const decided = await request(app)
      .post(`/api/v1/runs/${RUN_ID}/decisions`)
      .set("Authorization", rec)
      .send(DECISIONS);
    expect(decided.status).toBe(200);
    expect(decided.body.status).toBe("completed");
    const [, by, decisions] = calls.decide[0]!;
    expect(by).toBe((await users.findUserByEmail("rec@example.com"))!.id); // the logged-in user, not the body
    expect(decisions).toHaveLength(2);

    const again = await request(app)
      .post(`/api/v1/runs/${RUN_ID}/decisions`)
      .set("Authorization", rec)
      .send(DECISIONS);
    expect(again.status).toBe(409);
  });

  it("a delivery lead cannot start a run or submit decisions (403), but can see the run", async () => {
    const rec = await as("rec@example.com");
    await request(app)
      .post("/api/v1/runs")
      .set("Authorization", rec)
      .send({ requirementId: 1 });
    const lead = await as("lead@example.com");
    expect(
      (
        await request(app)
          .post(`/api/v1/runs/${RUN_ID}/decisions`)
          .set("Authorization", lead)
          .send(DECISIONS)
      ).status,
    ).toBe(403);
    expect(
      (
        await request(app)
          .post("/api/v1/runs")
          .set("Authorization", lead)
          .send({ requirementId: 1 })
      ).status,
    ).toBe(403);
    expect(
      (
        await request(app)
          .get(`/api/v1/runs/${RUN_ID}`)
          .set("Authorization", lead)
      ).status,
    ).toBe(200);
    expect(calls.decide).toHaveLength(0);
  });

  it("needs constraints, stays in scope, and every rejection needs a reason", async () => {
    const rec = await as("rec@example.com");
    expect(
      (
        await request(app)
          .post("/api/v1/runs")
          .set("Authorization", rec)
          .send({ requirementId: 2 })
      ).status,
    ).toBe(400);
    expect(
      (
        await request(app)
          .post("/api/v1/runs")
          .set("Authorization", rec)
          .send({ requirementId: 3 })
      ).status,
    ).toBe(404);
    await request(app)
      .post("/api/v1/runs")
      .set("Authorization", rec)
      .send({ requirementId: 1 });
    const noReason = { decisions: [{ item: "ats:102", decision: "reject" }] };
    expect(
      (
        await request(app)
          .post(`/api/v1/runs/${RUN_ID}/decisions`)
          .set("Authorization", rec)
          .send(noReason)
      ).status,
    ).toBe(400);
    expect(
      (
        await request(app)
          .get("/api/v1/runs/not-a-run")
          .set("Authorization", rec)
      ).status,
    ).toBe(400);
  });
});

describe("live run view (TS-E3-05)", () => {
  const EVENTS = [
    ev(1, "plan", {
      steps: [{ step: 1, agent: "requirement", goal: "Confirm the brief" }],
    }),
    ev(2, "tool_call", { agent: "requirement", step: 1 }),
    ev(3, "observation", {
      agent: "requirement",
      summary: "requirement: not built yet",
    }),
    ev(4, "replan", { replans: 1 }),
    ev(5, "status", { status: "completed" }),
  ];
  /** Parses an SSE body into its messages. */
  const messages = (body: string) =>
    body
      .split("\n\n")
      .filter((block) => /^(id|event):/m.test(block))
      .map((block) =>
        Object.fromEntries(
          block
            .split("\n")
            .map((l) => [
              l.slice(0, l.indexOf(":")),
              l.slice(l.indexOf(":") + 2),
            ]),
        ),
      );

  const start = async (auth: string) =>
    (
      await request(app)
        .post("/api/v1/runs")
        .set("Authorization", auth)
        .send({ requirementId: 1 })
    ).body;

  it("streams plan, tool_call, observation and replan in order, then ends when the run is finished", async () => {
    const rec = await as("rec@example.com");
    await start(rec);
    log.events = EVENTS;
    const res = await request(app)
      .get(`/api/v1/runs/${RUN_ID}/events`)
      .set("Authorization", rec)
      .buffer(true)
      .parse((r, cb) => {
        let data = "";
        r.on("data", (c: Buffer) => (data += c.toString()));
        r.on("end", () => cb(null, data));
      });
    expect(res.status).toBe(200);
    expect(res.headers["content-type"]).toMatch(/^text\/event-stream/);
    expect(res.headers["cache-control"]).toBe("no-store");
    const msgs = messages(res.body as string);
    expect(msgs.map((m) => m.event)).toEqual([
      "plan",
      "tool_call",
      "observation",
      "replan",
      "status",
      "end",
    ]);
    expect(msgs.slice(0, 5).map((m) => Number(m.id))).toEqual([1, 2, 3, 4, 5]);
    expect(JSON.parse(msgs[1]?.data ?? "")).toEqual(EVENTS[1]);
  });

  it("TS-E5-04: a run stopped by a hard limit streams its limit event and then ends", async () => {
    const rec = await as("rec@example.com");
    await start(rec);
    log = { status: "stopped_limit", events: [EVENTS[0]!, ev(2, "limit", { reason: "iteration limit: 12 agent steps", steps: 12, qualified: 2 }),
      ev(3, "status", { status: "stopped_limit" })] }; // prettier-ignore
    const res = await request(app).get(`/api/v1/runs/${RUN_ID}/events`).set("Authorization", rec);
    expect(messages(res.text).map((m) => m.event)).toEqual(["plan", "limit", "status", "end"]);
  });

  it("a reconnect with Last-Event-ID replays only what was missed", async () => {
    const rec = await as("rec@example.com");
    await start(rec);
    log.events = EVENTS;
    const res = await request(app).get(`/api/v1/runs/${RUN_ID}/events`).set("Authorization", rec).set("Last-Event-ID", "3")
      .buffer(true).parse((r, cb) => { let d = ""; r.on("data", (c: Buffer) => (d += c.toString())); r.on("end", () => cb(null, d)); }); // prettier-ignore
    expect(messages(res.body as string).map((m) => m.id)).toEqual([
      "4",
      "5",
      undefined,
    ]);
    expect(calls.events[0]).toBe(3);
  });

  it("a lead in scope can watch; out of scope, unknown or without a token is refused", async () => {
    const rec = await as("rec@example.com");
    await start(rec);
    log.events = EVENTS;
    const lead = await as("lead@example.com");
    expect(
      (
        await request(app)
          .get(`/api/v1/runs/${RUN_ID}/events`)
          .set("Authorization", lead)
      ).status,
    ).toBe(200);
    expect(
      (await request(app).get(`/api/v1/runs/${RUN_ID}/events`)).status,
    ).toBe(401);
    expect(
      (
        await request(app)
          .get("/api/v1/runs/run_20261202093000_ffffffff/events")
          .set("Authorization", rec)
      ).status,
    ).toBe(404);
    await addUser("other@example.com", "delivery_lead", {
      clientIds: ["Other"],
    });
    expect(
      (
        await request(app)
          .get(`/api/v1/runs/${RUN_ID}/events`)
          .set("Authorization", await as("other@example.com"))
      ).status,
    ).toBe(404);
  });
  it("when the agent service fails, the stream says so and ends; the browser retries from its last id", async () => {
    const rec = await as("rec@example.com");
    await start(rec);
    log = { status: "running", events: [] };
    Object.defineProperty(log, "events", { get: () => { throw new RunServiceError(503, "down"); } }); // prettier-ignore
    const res = await request(app)
      .get(`/api/v1/runs/${RUN_ID}/events`)
      .set("Authorization", rec);
    expect(res.status).toBe(200);
    expect(res.text).toContain("retry: 2000");
    expect(res.text).toContain("event: problem");
  });
});

describe("approval screen list (TS-E3-07)", () => {
  const waiting = (runId: string, ref: string): RunView => ({ runId, requirementRef: ref, startedBy: "u", status: "awaiting_approval",
    plan: [], pendingApproval: { kind: "escalation", escalation: "objective not met", qualified: 0 }, escalation: "objective not met",
    decision: null, createdAt: "2026-12-02T08:00:00Z", endedAt: null }); // prettier-ignore

  it("lists waiting runs in my scope, oldest first, with their requirement", async () => {
    const rec = await as("rec@example.com");
    await request(app).post("/api/v1/runs").set("Authorization", rec).send({ requirementId: 1 });
    otherRuns = [waiting("run_20261202080000_00000003", "ats:3")]; // another recruiter's requirement
    const res = await request(app).get("/api/v1/runs?status=awaiting_approval").set("Authorization", rec);
    expect(res.status).toBe(200);
    expect(res.body.items.map((r: RunView) => r.runId)).toEqual([RUN_ID]);
    expect(res.body.items[0].requirement).toEqual({ title: "Role 1", client: "Fictional Bank" });
    const lead = await as("lead@example.com"); // Fictional Bank only: sees run 1, not 3
    expect((await request(app).get("/api/v1/runs?status=awaiting_approval").set("Authorization", lead)).body.items).toHaveLength(1);
    expect((await request(app).get("/api/v1/runs?status=completed").set("Authorization", rec)).status).toBe(400);
  });
});

