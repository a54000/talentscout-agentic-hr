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
import { type RunClient, type RunDecision, type RunView, RunServiceError } from "../src/runs/client.js";
import { noAgents } from "./helpers.js";

const config = loadConfig({ NODE_ENV: "test", LOG_LEVEL: "silent", BCRYPT_COST: "4" });
const PASSWORD = "correct horse battery";
const RUN_ID = "run_20261202093000_0a1b2c3d";
let users: MemoryAuthRepo;
let reqs: MemoryRequirementRepo;
let app: ReturnType<typeof createApp>;
let calls: { start: unknown[][]; decide: unknown[][] };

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
    decide: async (id, by, decisions: RunDecision[]) => {
      calls.decide.push([id, by, decisions]);
      if (!run || run.status !== "awaiting_approval") throw new RunServiceError(409, "not waiting for approval");
      run = { ...run, status: "completed", pendingApproval: null, decision: { decidedBy: by, decisions } };
      return run;
    },
  };
}

function req(atsId: number, extra: Partial<RequirementDoc> = {}): RequirementDoc {
  return { externalRef: `ats:${atsId}`, atsId, title: `Role ${atsId}`, client: "Fictional Bank", jdText: "JD",
    atsStatus: "Open", assignedRecruiterId: 7, assignedSourcerId: null, ...extra }; // prettier-ignore
}

async function addUser(email: string, role: Role, extra: Partial<User> = {}) {
  const hash = await new AuthService(users, config.JWT_SECRET, 4).hashPassword(PASSWORD);
  await users.insertUser({ id: randomUUID(), email, passwordHash: hash, role, clientIds: [], atsTeamMemberId: null,
    disabled: false, tokenVersion: 0, createdAt: new Date(), ...extra }); // prettier-ignore
}
const as = async (email: string) =>
  `Bearer ${(await request(app).post("/api/v1/auth/login").send({ email, password: PASSWORD })).body.accessToken}`;
const DECISIONS = { decisions: [{ item: "ats:101", decision: "approve" }, { item: "ats:102", decision: "reject", reason: "Notice 90 days" }] };

beforeEach(async () => {
  users = new MemoryAuthRepo();
  reqs = new MemoryRequirementRepo();
  calls = { start: [], decide: [] };
  app = createApp(config, { repo: users, requirements: reqs, agents: noAgents, audits: new MemoryAuditRepo(), runs: fakeRuns() });
  reqs.docs.set(1, req(1, { constraints: { budgetMaxLpa: 45, mandatory: true } as unknown as RequirementDoc["constraints"] }));
  reqs.docs.set(2, req(2)); // no constraints yet
  reqs.docs.set(3, req(3, { client: "Other", assignedRecruiterId: 99, constraints: { mandatory: true } as unknown as RequirementDoc["constraints"] }));
  await addUser("rec@example.com", "recruiter", { atsTeamMemberId: 7 });
  await addUser("lead@example.com", "delivery_lead", { clientIds: ["Fictional Bank"] });
});

describe("approval gate (TS-E3-06)", () => {
  it("a recruiter starts a run, it waits at the gate, and their decisions resume it", async () => {
    const rec = await as("rec@example.com");
    const started = await request(app).post("/api/v1/runs").set("Authorization", rec).send({ requirementId: 1 });
    expect(started.status).toBe(201);
    expect(started.body).toMatchObject({ runId: RUN_ID, status: "awaiting_approval", pendingApproval: { kind: "shortlist" } });
    expect(calls.start[0]![0]).toBe("ats:1");

    const decided = await request(app).post(`/api/v1/runs/${RUN_ID}/decisions`).set("Authorization", rec).send(DECISIONS);
    expect(decided.status).toBe(200);
    expect(decided.body.status).toBe("completed");
    const [, by, decisions] = calls.decide[0]!;
    expect(by).toBe((await users.findUserByEmail("rec@example.com"))!.id); // the logged-in user, not the body
    expect(decisions).toHaveLength(2);

    const again = await request(app).post(`/api/v1/runs/${RUN_ID}/decisions`).set("Authorization", rec).send(DECISIONS);
    expect(again.status).toBe(409);
  });

  it("a delivery lead cannot start a run or submit decisions (403), but can see the run", async () => {
    const rec = await as("rec@example.com");
    await request(app).post("/api/v1/runs").set("Authorization", rec).send({ requirementId: 1 });
    const lead = await as("lead@example.com");
    expect((await request(app).post(`/api/v1/runs/${RUN_ID}/decisions`).set("Authorization", lead).send(DECISIONS)).status).toBe(403);
    expect((await request(app).post("/api/v1/runs").set("Authorization", lead).send({ requirementId: 1 })).status).toBe(403);
    expect((await request(app).get(`/api/v1/runs/${RUN_ID}`).set("Authorization", lead)).status).toBe(200);
    expect(calls.decide).toHaveLength(0);
  });

  it("needs constraints, stays in scope, and every rejection needs a reason", async () => {
    const rec = await as("rec@example.com");
    expect((await request(app).post("/api/v1/runs").set("Authorization", rec).send({ requirementId: 2 })).status).toBe(400);
    expect((await request(app).post("/api/v1/runs").set("Authorization", rec).send({ requirementId: 3 })).status).toBe(404);
    await request(app).post("/api/v1/runs").set("Authorization", rec).send({ requirementId: 1 });
    const noReason = { decisions: [{ item: "ats:102", decision: "reject" }] };
    expect((await request(app).post(`/api/v1/runs/${RUN_ID}/decisions`).set("Authorization", rec).send(noReason)).status).toBe(400);
    expect((await request(app).get("/api/v1/runs/not-a-run").set("Authorization", rec)).status).toBe(400);
  });
});
