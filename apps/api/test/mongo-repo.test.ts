import { randomUUID } from "node:crypto";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { DuplicateEmail, MongoAuthRepo } from "../src/auth/repo.js";

// Runs when TEST_MONGODB_URI is set (CI starts a MongoDB service); skipped otherwise.
const uri = process.env.TEST_MONGODB_URI;
const db = `ts_auth_test_${randomUUID().slice(0, 8)}`;

describe.skipIf(!uri)("MongoAuthRepo", () => {
  let repo: MongoAuthRepo;
  beforeAll(async () => {
    repo = await MongoAuthRepo.connect(uri!, db);
  });
  afterAll(async () => {
    await (repo as unknown as { db: { dropDatabase(): Promise<unknown> } }).db.dropDatabase();
    await repo.close();
  });

  const user = (email: string) => ({
    id: randomUUID(),
    email,
    passwordHash: "x",
    role: "recruiter" as const,
    clientIds: [],
    atsTeamMemberId: null,
    disabled: false,
    tokenVersion: 0,
    createdAt: new Date(),
  });

  it("enforces unique emails", async () => {
    await repo.insertUser(user("a@example.com"));
    await expect(repo.insertUser(user("a@example.com"))).rejects.toBeInstanceOf(DuplicateEmail);
  });

  it("lets only one of two parallel refreshes consume a token", async () => {
    const now = new Date();
    await repo.insertRefresh({
      hash: "h1",
      userId: "u1",
      familyId: "f1",
      expiresAt: new Date(now.getTime() + 60_000),
      usedAt: null,
      revokedAt: null,
    });
    const results = await Promise.all([repo.consumeRefresh("h1", now), repo.consumeRefresh("h1", now)]);
    expect(results.filter(Boolean)).toHaveLength(1);
    expect((await repo.findRefresh("h1"))?.usedAt).toBeTruthy();
    expect(await repo.revokeAllRefresh("u1", now)).toBe(1);
  });
});
