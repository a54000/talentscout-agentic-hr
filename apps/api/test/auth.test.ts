import { MemoryAtsDirectory } from "../src/admin/directory.js";
import { randomUUID } from "node:crypto";
import request from "supertest";
import { beforeEach, describe, expect, it } from "vitest";
import { createApp } from "../src/app.js";
import { MemoryAuthRepo } from "../src/auth/repo.js";
import { requirementScope } from "../src/auth/scope.js";
import { AuthService } from "../src/auth/service.js";
import type { Role, User } from "../src/auth/types.js";
import { loadConfig } from "../src/config.js";
import { memoryDeps } from "./helpers.js";

const config = loadConfig({ NODE_ENV: "test", LOG_LEVEL: "silent", BCRYPT_COST: "4", CORS_ORIGINS: "http://localhost:5173" });
const PASSWORD = "correct horse battery";

let repo: MemoryAuthRepo;
let clock: Date;
let app: ReturnType<typeof createApp>;

async function addUser(email: string, role: Role, extra: Partial<User> = {}): Promise<User> {
  const service = new AuthService(repo, config.JWT_SECRET, 4);
  const user: User = {
    id: randomUUID(),
    email,
    passwordHash: await service.hashPassword(PASSWORD),
    role,
    clientIds: [],
    atsTeamMemberId: null,
    disabled: false,
    tokenVersion: 0,
    createdAt: new Date(),
    ...extra,
  };
  await repo.insertUser(user);
  return user;
}

async function login(email: string, password = PASSWORD) {
  return request(app).post("/api/v1/auth/login").send({ email, password });
}

const setCookies = (res: request.Response): string[] => ([] as string[]).concat(res.headers["set-cookie"] ?? []);
const refreshCookie = (res: request.Response): string =>
  setCookies(res).find((c) => c.startsWith("ts_refresh="))?.split(";")[0] ?? "";

beforeEach(async () => {
  repo = new MemoryAuthRepo();
  clock = new Date("2027-01-04T09:00:00Z");
  app = createApp(config, memoryDeps({ repo, now: () => clock }));
  await addUser("admin@example.com", "admin");
  await addUser("rec@example.com", "recruiter", { atsTeamMemberId: 7 });
});

describe("login (FR-AUTH-1)", () => {
  it("returns a 15-minute access token and an httpOnly SameSite=Strict refresh cookie", async () => {
    const res = await login("Rec@Example.com");
    expect(res.status).toBe(200);
    expect(res.body.expiresIn).toBe(900);
    expect(res.body.user).toMatchObject({ email: "rec@example.com", role: "recruiter" });
    expect(res.body.user.passwordHash).toBeUndefined();
    const cookie = setCookies(res).join(";");
    expect(cookie).toContain("HttpOnly");
    expect(cookie).toContain("SameSite=Strict");
    expect(cookie).toContain("Path=/api/v1/auth");

    const me = await request(app).get("/api/v1/auth/me").set("Authorization", `Bearer ${res.body.accessToken}`);
    expect(me.status).toBe(200);
    expect(me.body.user.email).toBe("rec@example.com");
  });

  it("gives the same answer for a wrong password and an unknown email", async () => {
    const wrong = await login("rec@example.com", "nope");
    const unknown = await login("nobody@example.com");
    expect(wrong.status).toBe(401);
    expect(unknown.status).toBe(401);
    expect(wrong.body.title).toBe(unknown.body.title);
  });

  it("refuses disabled users", async () => {
    await addUser("gone@example.com", "recruiter", { disabled: true });
    expect((await login("gone@example.com")).status).toBe(401);
  });

  it("validates the body with problem+json naming the field", async () => {
    const res = await request(app).post("/api/v1/auth/login").send({ email: "not-an-email", password: "x" });
    expect(res.status).toBe(400);
    expect(res.headers["content-type"]).toContain("application/problem+json");
    expect(res.body.errors[0].field).toBe("email");
    expect(JSON.stringify(res.body)).not.toContain("not-an-email");
  });

  it("access tokens expire after 15 minutes", async () => {
    const { body } = await login("rec@example.com");
    clock = new Date(clock.getTime() + 16 * 60_000);
    const me = await request(app).get("/api/v1/auth/me").set("Authorization", `Bearer ${body.accessToken}`);
    expect(me.status).toBe(401);
  });

  it("rejects a token signed with another key", async () => {
    const other = createApp(loadConfig({ NODE_ENV: "test", LOG_LEVEL: "silent", BCRYPT_COST: "4" }), memoryDeps({ repo }));
    const { body } = await request(other).post("/api/v1/auth/login").send({ email: "rec@example.com", password: PASSWORD });
    const me = await request(app).get("/api/v1/auth/me").set("Authorization", `Bearer ${body.accessToken}`);
    expect(me.status).toBe(401);
  });
});

describe("roles (FR-AUTH-2)", () => {
  it("a recruiter calling an admin route gets 403", async () => {
    const { body } = await login("rec@example.com");
    const res = await request(app).get("/api/v1/admin/users").set("Authorization", `Bearer ${body.accessToken}`);
    expect(res.status).toBe(403);
  });

  it("no token gets 401; an admin can list and create users", async () => {
    expect((await request(app).get("/api/v1/admin/users")).status).toBe(401);
    const { body } = await login("admin@example.com");
    const auth = `Bearer ${body.accessToken}`;
    const created = await request(app)
      .post("/api/v1/admin/users")
      .set("Authorization", auth)
      .send({ email: "lead@example.com", password: "a long enough password", role: "delivery_lead", clientIds: ["Fictional Bank"] });
    expect(created.status).toBe(201);
    expect(created.body.user.passwordHash).toBeUndefined();
    const dup = await request(app)
      .post("/api/v1/admin/users")
      .set("Authorization", auth)
      .send({ email: "lead@example.com", password: "a long enough password", role: "recruiter" });
    expect(dup.status).toBe(409);
    const weak = await request(app)
      .post("/api/v1/admin/users")
      .set("Authorization", auth)
      .send({ email: "x@example.com", password: "short", role: "recruiter" });
    expect(weak.status).toBe(400);
    const list = await request(app).get("/api/v1/admin/users").set("Authorization", auth);
    expect(list.body.users).toHaveLength(3);
    expect(JSON.stringify(list.body)).not.toContain("passwordHash");
  });

  it("TS-E1-11: the admin screen's pickers and a stored record of every change, never a password", async () => {
    const directory = new MemoryAtsDirectory([{ id: 12, name: "Asha (synthetic)", role: "Recruiter" }], ["Other", "Fictional Bank"]);
    app = createApp(config, memoryDeps({ repo, now: () => clock, directory }));
    const auth = `Bearer ${(await login("admin@example.com")).body.accessToken}`;
    expect((await request(app).get("/api/v1/admin/ats-team").set("Authorization", auth)).body).toEqual({
      members: [{ id: 12, name: "Asha (synthetic)", role: "Recruiter" }] }); // prettier-ignore
    expect((await request(app).get("/api/v1/admin/clients").set("Authorization", auth)).body).toEqual({ clients: ["Fictional Bank", "Other"] });
    const created = await request(app).post("/api/v1/admin/users").set("Authorization", auth)
      .send({ email: "asha@example.com", password: "a long enough password", role: "recruiter", atsTeamMemberId: 12 }); // prettier-ignore
    await request(app).patch(`/api/v1/admin/users/${created.body.user.id}`).set("Authorization", auth).send({ password: "another long password" });
    expect(repo.adminActions.map((a) => [a.action, a.fields])).toEqual([
      ["user_created", ["email", "role", "atsTeamMemberId"]],
      ["user_updated", ["password"]],
    ]);
    expect(JSON.stringify(repo.adminActions)).not.toContain("long");
    const rec = `Bearer ${(await login("asha@example.com", "another long password")).body.accessToken}`;
    expect((await request(app).get("/api/v1/admin/ats-team").set("Authorization", rec)).status).toBe(403);
  });

  it("disabling a user ends their sessions immediately", async () => {
    const rec = await login("rec@example.com");
    const admin = await login("admin@example.com");
    const recUser = await repo.findUserByEmail("rec@example.com");
    const patch = await request(app)
      .patch(`/api/v1/admin/users/${recUser!.id}`)
      .set("Authorization", `Bearer ${admin.body.accessToken}`)
      .send({ disabled: true });
    expect(patch.status).toBe(200);
    const me = await request(app).get("/api/v1/auth/me").set("Authorization", `Bearer ${rec.body.accessToken}`);
    expect(me.status).toBe(401);
    expect((await request(app).post("/api/v1/auth/refresh").set("Cookie", refreshCookie(rec))).status).toBe(401);
  });

  it("an admin cannot lock themselves out", async () => {
    const admin = await login("admin@example.com");
    const res = await request(app)
      .patch(`/api/v1/admin/users/${admin.body.user.id}`)
      .set("Authorization", `Bearer ${admin.body.accessToken}`)
      .send({ role: "recruiter" });
    expect(res.status).toBe(400);
  });
});

describe("refresh rotation", () => {
  it("rotates the refresh token", async () => {
    const first = await login("rec@example.com");
    const second = await request(app).post("/api/v1/auth/refresh").set("Cookie", refreshCookie(first));
    expect(second.status).toBe(200);
    expect(second.body.accessToken).toBeTruthy();
    expect(refreshCookie(second)).not.toBe(refreshCookie(first));
  });

  it("a concurrent refresh (two tabs) is told to retry and signs nobody out", async () => {
    const tab = await login("rec@example.com");
    const first = await request(app).post("/api/v1/auth/refresh").set("Cookie", refreshCookie(tab));
    const second = await request(app).post("/api/v1/auth/refresh").set("Cookie", refreshCookie(tab));
    expect(first.status).toBe(200);
    expect(second.status).toBe(409);
    expect(setCookies(second).some((c) => c.startsWith("ts_refresh="))).toBe(false); // the new cookie is kept
    const me = await request(app).get("/api/v1/auth/me").set("Authorization", `Bearer ${first.body.accessToken}`);
    expect(me.status).toBe(200);
    expect((await request(app).post("/api/v1/auth/refresh").set("Cookie", refreshCookie(first))).status).toBe(200);
  });

  it("a reused refresh token revokes all sessions of that user", async () => {
    const laptop = await login("rec@example.com");
    const phone = await login("rec@example.com");
    const rotated = await request(app).post("/api/v1/auth/refresh").set("Cookie", refreshCookie(laptop));
    expect(rotated.status).toBe(200);
    clock = new Date(clock.getTime() + 11_000); // after the concurrent-refresh grace period

    // An attacker replays the stolen, already-used token.
    const replay = await request(app).post("/api/v1/auth/refresh").set("Cookie", refreshCookie(laptop));
    expect(replay.status).toBe(401);
    expect(replay.body.title).toContain("reuse");

    // Every session is gone: the rotated token, the other device, and the live access tokens.
    expect((await request(app).post("/api/v1/auth/refresh").set("Cookie", refreshCookie(rotated))).status).toBe(401);
    expect((await request(app).post("/api/v1/auth/refresh").set("Cookie", refreshCookie(phone))).status).toBe(401);
    const me = await request(app).get("/api/v1/auth/me").set("Authorization", `Bearer ${phone.body.accessToken}`);
    expect(me.status).toBe(401);
  });

  it("logout revokes the session; cross-site refresh is refused", async () => {
    const res = await login("rec@example.com");
    const evil = await request(app)
      .post("/api/v1/auth/refresh")
      .set("Origin", "https://evil.example")
      .set("Cookie", refreshCookie(res));
    expect(evil.status).toBe(403);
    expect((await request(app).post("/api/v1/auth/logout").set("Cookie", refreshCookie(res))).status).toBe(204);
    expect((await request(app).post("/api/v1/auth/refresh").set("Cookie", refreshCookie(res))).status).toBe(401);
  });

  it("refresh tokens expire after 7 days", async () => {
    const res = await login("rec@example.com");
    clock = new Date(clock.getTime() + 8 * 24 * 3600_000);
    expect((await request(app).post("/api/v1/auth/refresh").set("Cookie", refreshCookie(res))).status).toBe(401);
  });
});

describe("data scope (FR-AUTH-3)", () => {
  const base = { id: "u", email: "", passwordHash: "", clientIds: [], atsTeamMemberId: null, disabled: false, tokenVersion: 0, createdAt: new Date() };
  it("admins see all, leads their clients, recruiters their ATS assignments", () => {
    expect(requirementScope({ ...base, role: "admin" })).toEqual({});
    expect(requirementScope({ ...base, role: "delivery_lead", clientIds: ["Fictional Bank"] })).toEqual({
      client: { $in: ["Fictional Bank"] },
    });
    expect(requirementScope({ ...base, role: "recruiter", atsTeamMemberId: 7 })).toEqual({
      $or: [{ assignedRecruiterId: 7 }, { assignedSourcerId: 7 }],
    });
    expect(requirementScope({ ...base, role: "recruiter" })).toEqual({ _id: { $in: [] } });
  });
});

describe("configuration", () => {
  it("production needs a JWT secret and bcrypt cost >= 12", () => {
    expect(() => loadConfig({ NODE_ENV: "production" })).toThrow();
    expect(() => loadConfig({ NODE_ENV: "production", JWT_SECRET: "x".repeat(32), BCRYPT_COST: "10" })).toThrow();
    expect(() => loadConfig({ NODE_ENV: "production", JWT_SECRET: "x".repeat(32) })).toThrow(); // no service token
    expect(() =>
      loadConfig({ NODE_ENV: "production", JWT_SECRET: "x".repeat(32), AGENTS_SERVICE_TOKEN: "s".repeat(32) }),
    ).not.toThrow();
  });
});

describe("step-up re-authentication for approvals (TS-E5-06)", () => {
  const RUN = "/api/v1/runs/run_20270104090000_0a1b2c3d/decisions";
  const DECIDE = { decisions: [{ item: "escalation", decision: "approve" }] };
  const later = (minutes: number) => (clock = new Date(clock.getTime() + minutes * 60_000));

  it("a session whose password is older than 10 minutes must re-enter it before approving", async () => {
    const first = await login("rec@example.com");
    const token = `Bearer ${first.body.accessToken}`;
    // Fresh login: the step-up check passes (the fake run service then says the run is unknown).
    expect((await request(app).post(RUN).set("Authorization", token).send(DECIDE)).status).toBe(404);

    later(11);
    const stale = await request(app).post(RUN).set("Authorization", token).send(DECIDE);
    expect(stale.status).toBe(403);
    expect(stale.body.type).toBe("urn:talentscout:problem:reauth-required");

    // A refresh does not count as entering the password.
    const refreshed = await request(app).post("/api/v1/auth/refresh").set("Cookie", refreshCookie(first));
    const viaRefresh = `Bearer ${refreshed.body.accessToken}`;
    expect((await request(app).post(RUN).set("Authorization", viaRefresh).send(DECIDE)).status).toBe(403);

    const wrong = await request(app).post("/api/v1/auth/reauth").set("Authorization", viaRefresh).send({ password: "not it" });
    expect(wrong.status).toBe(403);
    const ok = await request(app).post("/api/v1/auth/reauth").set("Authorization", viaRefresh).send({ password: PASSWORD });
    expect(ok.status).toBe(200);
    expect(ok.body.expiresIn).toBe(15 * 60);
    expect((await request(app).post(RUN).set("Authorization", `Bearer ${ok.body.accessToken}`).send(DECIDE)).status).toBe(404);

    later(11); // and it lapses again
    expect((await request(app).post(RUN).set("Authorization", `Bearer ${ok.body.accessToken}`).send(DECIDE)).status).toBe(403);
  });

  it("re-authentication needs a valid session and only checks the signed-in user's own password", async () => {
    expect((await request(app).post("/api/v1/auth/reauth").send({ password: PASSWORD })).status).toBe(401);
    const admin = `Bearer ${(await login("admin@example.com")).body.accessToken}`;
    expect((await request(app).post("/api/v1/auth/reauth").set("Authorization", admin).send({ password: PASSWORD })).status).toBe(200);
    expect((await request(app).post("/api/v1/auth/reauth").set("Authorization", admin).send({ password: "" })).status).toBe(400);
  });
});

describe("DPDP erasure (TS-E5-10)", () => {
  const erased: string[][] = [];
  const agents = {
    analyse: () => Promise.reject(new Error("not in this test")),
    erase: async (ref: string, by: string) => {
      erased.push([ref, by]);
      return { candidateRef: ref, at: "2026-12-03T10:00:00Z", counts: { candidates: 1, resume_chunks: 3 } };
    },
  };

  it("an admin with a fresh password erases a candidate; the action is recorded; others are refused", async () => {
    erased.length = 0;
    app = createApp(config, { ...memoryDeps({ repo, now: () => clock }), agents });
    const admin = `Bearer ${(await login("admin@example.com")).body.accessToken}`;
    const res = await request(app).post("/api/v1/admin/erasures").set("Authorization", admin).send({ candidateId: 42 });
    expect(res.status).toBe(201);
    expect(res.body.counts).toEqual({ candidates: 1, resume_chunks: 3 });
    const adminId = (await repo.findUserByEmail("admin@example.com"))!.id;
    expect(erased).toEqual([["ats:42", adminId]]);
    expect(repo.adminActions.at(-1)).toMatchObject({ action: "candidate_erased", userId: "ats:42", by: adminId });

    clock = new Date(clock.getTime() + 11 * 60_000); // the password is now older than 10 minutes
    const stale = await request(app).post("/api/v1/admin/erasures").set("Authorization", admin).send({ candidateId: 43 });
    expect(stale.status).toBe(403);
    expect(stale.body.type).toBe("urn:talentscout:problem:reauth-required");

    const rec = `Bearer ${(await login("rec@example.com")).body.accessToken}`;
    expect((await request(app).post("/api/v1/admin/erasures").set("Authorization", rec).send({ candidateId: 42 })).status).toBe(403);
    expect(erased).toHaveLength(1);
  });
});
