import { randomUUID } from "node:crypto";
import request from "supertest";
import { beforeEach, describe, expect, it } from "vitest";
import { createApp } from "../src/app.js";
import { MemoryAuditRepo } from "../src/audits/repo.js";
import { MemoryAuthRepo } from "../src/auth/repo.js";
import { AuthService } from "../src/auth/service.js";
import type { Role } from "../src/auth/types.js";
import { loadConfig } from "../src/config.js";
import type { MetricsClient, RunRow } from "../src/metrics/client.js";
import { MemoryRequirementRepo } from "../src/requirements/repo.js";
import { noAgents, noRuns } from "./helpers.js";

const config = loadConfig({ NODE_ENV: "test", LOG_LEVEL: "silent", BCRYPT_COST: "4" });
const PASSWORD = "correct horse battery";
const RUN = "run_20261120090000_0a1b2c3d";
let users: MemoryAuthRepo;
let app: ReturnType<typeof createApp>;
let asked: unknown[];

const row: RunRow = {
  runId: RUN, requirementRef: "ats:9001", status: "completed", replans: 1, iterations: 4,
  createdAt: "2026-11-20T09:00:00Z", endedAt: "2026-11-20T09:03:00Z", durationSeconds: 180, tokens: 1000,
  routes: { local: 4 }, usage: { local: { calls: 4, tokensIn: 800, tokensOut: 200 } }, notionalCostUsd: 0,
  evidence: { claims: 10, supported: 9 }, escalated: false,
  links: { timeline: `/v1/runs/${RUN}/events`, integrity: `/v1/runs/${RUN}/integrity`, trace: `https://lf.example.test/trace/${RUN}` },
}; // prettier-ignore

const fake: MetricsClient = {
  runs: async (period, limit) => {
    asked.push({ period, limit });
    return { from: "a", to: "b", items: [row] };
  },
  summary: async () => ({ from: "a", to: "b", runs: 1, completionRate: 1 }),
  integrity: async (id) => (id === RUN ? { runId: id, chain: { ok: true } } : null),
};

async function addUser(email: string, role: Role) {
  const hash = await new AuthService(users, config.JWT_SECRET, 4).hashPassword(PASSWORD);
  await users.insertUser({ id: randomUUID(), email, passwordHash: hash, role, clientIds: [], atsTeamMemberId: null,
    disabled: false, tokenVersion: 0, createdAt: new Date() }); // prettier-ignore
}
const as = async (email: string) =>
  `Bearer ${(await request(app).post("/api/v1/auth/login").send({ email, password: PASSWORD })).body.accessToken}`;

beforeEach(async () => {
  users = new MemoryAuthRepo();
  asked = [];
  app = createApp(config, { repo: users, requirements: new MemoryRequirementRepo(), agents: noAgents,
    audits: new MemoryAuditRepo(), runs: noRuns, metrics: fake }); // prettier-ignore
  await addUser("lead@example.com", "delivery_lead");
  await addUser("rec@example.com", "recruiter");
});

describe("agent execution dashboard (TS-E6-03)", () => {
  it("a lead sees the period KPIs and the runs, with links through this API", async () => {
    const res = await request(app)
      .get("/api/v1/metrics/agents?from=2026-11-19&to=2026-11-21&limit=50")
      .set("Authorization", await as("lead@example.com"));
    expect(res.status).toBe(200);
    expect(res.body.summary.completionRate).toBe(1);
    expect(res.body.runs[0].links).toEqual({
      timeline: `/api/v1/runs/${RUN}/events`,
      integrity: `/api/v1/metrics/agents/runs/${RUN}/integrity`,
      trace: `https://lf.example.test/trace/${RUN}`,
    });
    expect(asked).toEqual([{ period: { from: "2026-11-19", to: "2026-11-21" }, limit: 50 }]);
  });

  it("the integrity check is proxied; an unknown run is 404", async () => {
    const lead = await as("lead@example.com");
    const ok = await request(app).get(`/api/v1/metrics/agents/runs/${RUN}/integrity`).set("Authorization", lead);
    expect(ok.status).toBe(200);
    expect(ok.body.chain.ok).toBe(true);
    const other = "run_20261120090000_ffffffff";
    expect((await request(app).get(`/api/v1/metrics/agents/runs/${other}/integrity`).set("Authorization", lead)).status).toBe(404);
  });

  it("recruiters and anonymous callers are refused; bad input is 400", async () => {
    expect((await request(app).get("/api/v1/metrics/agents")).status).toBe(401);
    const rec = await as("rec@example.com");
    expect((await request(app).get("/api/v1/metrics/agents").set("Authorization", rec)).status).toBe(403);
    const lead = await as("lead@example.com");
    for (const q of ["?from=yesterday", "?limit=0", "?limit=501"]) {
      expect((await request(app).get("/api/v1/metrics/agents" + q).set("Authorization", lead)).status).toBe(400);
    }
  });
});
