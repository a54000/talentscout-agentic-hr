import { randomUUID } from "node:crypto";
import { MongoClient } from "mongodb";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { requirementScope } from "../src/auth/scope.js";
import type { User } from "../src/auth/types.js";
import { MongoRequirementRepo } from "../src/requirements/repo.js";

// Runs when TEST_MONGODB_URI is set (CI starts a MongoDB service); skipped otherwise.
const uri = process.env.TEST_MONGODB_URI;
const dbName = `ts_req_test_${randomUUID().slice(0, 8)}`;
const user = (extra: Partial<User>): User => ({
  id: "u", email: "", passwordHash: "", role: "admin", clientIds: [], atsTeamMemberId: null, disabled: false,
  tokenVersion: 0, createdAt: new Date(), ...extra,
}); // prettier-ignore

describe.skipIf(!uri)("MongoRequirementRepo", () => {
  let client: MongoClient;
  let repo: MongoRequirementRepo;
  beforeAll(async () => {
    client = await new MongoClient(uri!).connect();
    const db = client.db(dbName);
    // Documents shaped like the ATS connector writes them.
    await db.collection("requirements").insertMany([
      { externalRef: "ats:1", source: "ats", atsId: 1, title: "AWS Cloud Architect", client: "Fictional Bank", jdText: "JD",
        atsStatus: "Open", assignedRecruiterId: 7, assignedSourcerId: null },
      { externalRef: "ats:2", source: "ats", atsId: 2, title: "Data Engineer", client: "Other (Client)", jdText: "JD",
        atsStatus: "Open", assignedRecruiterId: 99, assignedSourcerId: 7, status: "analysed" },
      { externalRef: "ats:3", source: "ats", atsId: 3, title: "SAP FICO", client: "Other (Client)", jdText: "JD",
        atsStatus: "Open", assignedRecruiterId: 99, assignedSourcerId: null },
    ]); // prettier-ignore
    await db.collection("candidates").insertMany([{ requirementRef: "ats:1" }, { requirementRef: "ats:1" }, { requirementRef: "ats:3" }]);
    repo = new MongoRequirementRepo(db);
  });
  afterAll(async () => {
    await client.db(dbName).dropDatabase();
    await client.close();
  });

  const ids = async (u: User, extra: { status?: string; q?: string; openQuestions?: boolean } = {}) =>
    (await repo.list({ scope: requirementScope(u), page: 1, pageSize: 50, ...extra })).items.map((r) => r.atsId);

  it("applies each role's scope as a real MongoDB query", async () => {
    expect(await ids(user({ role: "admin" }))).toEqual([3, 2, 1]);
    expect(await ids(user({ role: "recruiter", atsTeamMemberId: 7 }))).toEqual([2, 1]);
    expect(await ids(user({ role: "delivery_lead", clientIds: ["Other (Client)"] }))).toEqual([3, 2]);
    expect(await ids(user({ role: "recruiter" }))).toEqual([]);
  });

  it("filters by status (missing status counts as draft) and by escaped text", async () => {
    const admin = user({ role: "admin" });
    expect(await ids(admin, { status: "draft" })).toEqual([3, 1]);
    expect(await ids(admin, { status: "analysed" })).toEqual([2]);
    expect(await ids(admin, { q: "(client)" })).toEqual([3, 2]); // regex characters are literal
    expect(await ids(admin, { q: ".*" })).toEqual([]);
  });

  it("counts candidates per requirement and writes only TalentScout-owned fields", async () => {
    const counts = await repo.candidateCounts(["ats:1", "ats:2", "ats:3"]);
    expect([counts.get("ats:1"), counts.get("ats:2"), counts.get("ats:3")]).toEqual([2, undefined, 1]);
    await repo.update(1, { constraintsVersion: 1, title: "HACKED" } as never);
    const doc = await repo.get(1, {});
    expect(doc).toMatchObject({ constraintsVersion: 1, title: "AWS Cloud Architect" });
    expect(await repo.get(3, requirementScope(user({ role: "recruiter", atsTeamMemberId: 7 })))).toBeNull();
  });

  it("filters to open questions and lists reminders oldest first, scoped (TS-E1-09)", async () => {
    const day = 86_400_000;
    await repo.update(2, { openQuestions: 1, openQuestionsSince: new Date(Date.now() - 9 * day) });
    await repo.update(3, { openQuestions: 2, openQuestionsSince: new Date(Date.now() - 5 * day) });
    await repo.update(1, { openQuestions: 0, openQuestionsSince: null });
    const admin = user({ role: "admin" });
    expect(await ids(admin, { openQuestions: true })).toEqual([3, 2]);
    const before = new Date(Date.now() - 3 * day);
    expect((await repo.reminders({}, before)).map((r) => r.atsId)).toEqual([2, 3]); // oldest first
    const lead = requirementScope(user({ role: "delivery_lead", clientIds: ["Fictional Bank"] }));
    expect((await repo.reminders(lead, before)).map((r) => r.atsId)).toEqual([]); // 2 and 3 are another client's
  });
});
