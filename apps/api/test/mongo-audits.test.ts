import { randomUUID } from "node:crypto";
import { MongoClient } from "mongodb";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { MongoAuditRepo } from "../src/audits/repo.js";

// Runs when TEST_MONGODB_URI is set (CI starts a MongoDB service); skipped otherwise.
const uri = process.env.TEST_MONGODB_URI;
const dbName = `ts_audit_test_${randomUUID().slice(0, 8)}`;

describe.skipIf(!uri)("MongoAuditRepo", () => {
  let client: MongoClient;
  let repo: MongoAuditRepo;
  beforeAll(async () => {
    client = await new MongoClient(uri!).connect();
    const db = client.db(dbName);
    // Shaped like the agents service writes them (app/audit/pipeline.py).
    const base = { requirementRef: "ats:7", recruiterEmail: "rec@example.com", auditVersion: "audit@0.2", auditKey: "k",
      cvFileSha256: "f", status: "flagged", flags: ["experience: mismatch"], toReview: true, countsForRecruiter: true,
      cv: { result: "ok" }, auditedAt: new Date() }; // prettier-ignore
    await db.collection("submission_audits").insertMany([
      { ...base, submissionRef: "ats:1", version: 1, score: 50 },
      { ...base, submissionRef: "ats:1", version: 2, score: 71 },
      { ...base, submissionRef: "ats:2", version: 1, score: 90, requirementRef: "ats:8", recruiterEmail: "other@example.com" },
      // TS-E7-09: uploaded by the admin; one sourced by team member 12, one with no sourcer.
      { ...base, submissionRef: "ats:3", version: 1, score: 80, requirementRef: "ats:9", recruiterEmail: "admin@example.com", sourcerId: 12 },
      { ...base, submissionRef: "ats:4", version: 1, score: 80, requirementRef: "ats:9", recruiterEmail: "admin@example.com", sourcerId: null },
    ]);
    await db.collection("requirements").insertMany([
      { externalRef: "ats:7", title: "Java Developer", client: "Fictional Bank" },
      { externalRef: "ats:8", title: "Data Engineer", client: "Other Client" },
    ]);
    await db.collection("candidates").insertOne({ externalRef: "ats:1", requirementRef: "ats:7", currentTitle: "Java Developer",
      pii: { name: "Synthetic One", email: "s1@example.com" } }); // prettier-ignore
    repo = new MongoAuditRepo(db);
  });
  afterAll(async () => {
    await client?.db(dbName).dropDatabase();
    await client?.close();
  });

  it("returns the latest version per submission, scoped, without internal keys", async () => {
    const all = await repo.latest({});
    expect(all.map((a) => [a.submissionRef, a.version]).sort()).toEqual([["ats:1", 2], ["ats:2", 1], ["ats:3", 1], ["ats:4", 1]]);
    expect(all[0]).not.toHaveProperty("auditKey");
    const lead = await repo.latest({ requirementRefs: await repo.requirementRefsForClients(["Fictional Bank"]) });
    expect(lead.map((a) => a.submissionRef)).toEqual(["ats:1"]);
    expect((await repo.latest({ recruiterEmail: "other@example.com" })).map((a) => a.submissionRef)).toEqual(["ats:2"]);
    expect(await repo.get("ats:2", { recruiterEmail: "rec@example.com" })).toBeNull();
  });

  it("a recruiter with a team member id sees what they sourced plus what they uploaded with no sourcer (TS-E7-09)", async () => {
    const sourcer = await repo.latest({ recruiterEmail: "s12@example.com", teamMemberId: 12 });
    expect(sourcer.map((a) => a.submissionRef)).toEqual(["ats:3"]);
    const admin = await repo.latest({ recruiterEmail: "admin@example.com", teamMemberId: 99 });
    expect(admin.map((a) => a.submissionRef)).toEqual(["ats:4"]); // ats:3 belongs to its sourcer
  });

  it("stores one decision per flag and audit version, and joins names for authorised views", async () => {
    const d = { submissionRef: "ats:1", auditVersion: 2, flag: "experience: mismatch", by: "u1", at: new Date() };
    await repo.decide({ ...d, decision: "accept", reason: "confirmed" });
    await repo.decide({ ...d, decision: "override", reason: "CV outdated, checked by phone" });
    const saved = await repo.decisions(["ats:1"]);
    expect(saved).toHaveLength(1);
    expect(saved[0]).toMatchObject({ decision: "override" });
    const info = await repo.info(["ats:1"]);
    expect(info.get("ats:1")).toEqual({ candidateName: "Synthetic One", currentTitle: "Java Developer",
      requirementTitle: "Java Developer", client: "Fictional Bank" }); // prettier-ignore
  });
});
