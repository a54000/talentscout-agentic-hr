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
import type { Batch, VerificationClient } from "../src/verification/client.js";
import { noAgents, noRuns } from "./helpers.js";

const config = loadConfig({ NODE_ENV: "test", LOG_LEVEL: "silent", BCRYPT_COST: "4" });
const PASSWORD = "correct horse battery";
let users: MemoryAuthRepo;
let clock: Date;
let app: ReturnType<typeof createApp>;
let created: (string[] | null)[];
let approved: string[];

const batch = (id: string, refs: string[] | null, status = "draft"): Batch => ({
  batchId: id, weekStart: "2026-12-07", status, createdBy: "u", createdAt: "2026-12-08T09:00:00Z", templateVersion: "verify-email@1",
  counts: { messages: 2, flagged: 1, sample: 1, leftOut: {} }, requirementRefs: refs,
  messages: [{ messageId: "vm_1", submissionRef: "ats:1", requirementRef: "ats:7", ownerKey: "tm:12", reason: "flagged",
    to: "person1@example.com", subject: "s", body: "b", status }],
}); // prettier-ignore
const MINE = "vb_20261207_0a1b2c3d";
const OTHER = "vb_20261207_ffffffff";

function fake(): VerificationClient {
  const store = new Map<string, Batch>([[MINE, batch(MINE, ["ats:7"])], [OTHER, batch(OTHER, ["ats:7", "ats:8"])]]);
  return {
    create: async (_week, _by, refs) => {
      created.push(refs);
      return batch("vb_20261207_00000001", refs);
    },
    list: async () => [...store.values()],
    get: async (id) => store.get(id) ?? null,
    approve: async (id, by) => {
      approved.push(`${id}:${by}`);
      return { ...store.get(id)!, status: "approved", approvalId: `apr_${"a".repeat(32)}` };
    },
  };
}

async function addUser(email: string, role: Role, extra: Partial<User> = {}) {
  const hash = await new AuthService(users, config.JWT_SECRET, 4).hashPassword(PASSWORD);
  await users.insertUser({ id: randomUUID(), email, passwordHash: hash, role, clientIds: [], atsTeamMemberId: null,
    disabled: false, tokenVersion: 0, createdAt: new Date(), ...extra }); // prettier-ignore
}
const as = async (email: string) =>
  `Bearer ${(await request(app).post("/api/v1/auth/login").send({ email, password: PASSWORD })).body.accessToken}`;

beforeEach(async () => {
  users = new MemoryAuthRepo();
  clock = new Date();
  created = [];
  approved = [];
  const audits = new MemoryAuditRepo();
  audits.requirements.set("ats:7", { client: "Fictional Bank" });
  audits.requirements.set("ats:8", { client: "Other Client" });
  app = createApp(config, { repo: users, requirements: new MemoryRequirementRepo(), agents: noAgents, audits, runs: noRuns,
    verification: fake(), now: () => clock }); // prettier-ignore
  await addUser("lead@example.com", "delivery_lead", { clientIds: ["Fictional Bank"] });
  await addUser("rec@example.com", "recruiter", { atsTeamMemberId: 12 });
  await addUser("admin@example.com", "admin");
});

describe("verification batches (TS-E8-03)", () => {
  it("a lead drafts a batch for their clients only, and sees only batches within their clients", async () => {
    const lead = await as("lead@example.com");
    const res = await request(app).post("/api/v1/verification/batches").set("Authorization", lead).send({ weekStart: "2026-12-07" });
    expect(res.status).toBe(201);
    expect(created).toEqual([["ats:7"]]);
    const list = await request(app).get("/api/v1/verification/batches").set("Authorization", lead);
    expect(list.body.items.map((b: Batch) => b.batchId)).toEqual([MINE]); // OTHER also covers another client
    expect((await request(app).get(`/api/v1/verification/batches/${OTHER}`).set("Authorization", lead)).status).toBe(404);
    const admin = await as("admin@example.com");
    await request(app).post("/api/v1/verification/batches").set("Authorization", admin).send({ weekStart: "2026-12-07" });
    expect(created.at(-1)).toBeNull(); // an admin's batch covers every requirement
  });

  it("approving needs a fresh password; recruiters cannot see batches at all", async () => {
    const lead = await as("lead@example.com");
    const ok = await request(app).post(`/api/v1/verification/batches/${MINE}/approve`).set("Authorization", lead);
    expect(ok.status).toBe(200);
    expect(ok.body.approvalId).toMatch(/^apr_/);
    clock = new Date(clock.getTime() + 11 * 60_000);
    const stale = await request(app).post(`/api/v1/verification/batches/${MINE}/approve`).set("Authorization", lead);
    expect(stale.status).toBe(403);
    expect(stale.body.type).toBe("urn:talentscout:problem:reauth-required");
    expect(approved).toHaveLength(1);
    const rec = await as("rec@example.com");
    expect((await request(app).get("/api/v1/verification/batches").set("Authorization", rec)).status).toBe(403);
    expect((await request(app).post("/api/v1/verification/batches").set("Authorization", rec).send({ weekStart: "2026-12-07" })).status).toBe(403);
  });
});
