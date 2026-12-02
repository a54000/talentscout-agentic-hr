import { randomUUID } from "node:crypto";
import request from "supertest";
import { beforeEach, describe, expect, it } from "vitest";
import { createApp } from "../src/app.js";
import { MemoryAuditRepo } from "../src/audits/repo.js";
import { periodOf, scorecard } from "../src/audits/scorecard.js";
import type { AuditDoc } from "../src/audits/types.js";
import { MemoryAuthRepo } from "../src/auth/repo.js";
import { AuthService } from "../src/auth/service.js";
import type { Role, User } from "../src/auth/types.js";
import { loadConfig } from "../src/config.js";
import { MemoryRequirementRepo } from "../src/requirements/repo.js";
import { noAgents, noRuns } from "./helpers.js";

const config = loadConfig({ NODE_ENV: "test", LOG_LEVEL: "silent", BCRYPT_COST: "4" });
const PASSWORD = "correct horse battery";
let users: MemoryAuthRepo;
let audits: MemoryAuditRepo;
let app: ReturnType<typeof createApp>;

function audit(id: number, extra: Partial<AuditDoc> = {}): AuditDoc {
  return {
    submissionRef: `ats:${id}`, requirementRef: "ats:7", recruiterEmail: "rec@example.com",
    submittedAt: "2026-11-24 10:00:00", version: 1, auditVersion: "audit@0.2", auditedAt: new Date("2026-11-30T08:00:00Z"),
    status: "clean", score: 92, flags: [], toReview: false, countsForRecruiter: true, cv: { result: "ok" }, ...extra,
  }; // prettier-ignore
}

const experienceMismatch = {
  status: "flagged" as const, score: 71, toReview: true, flags: ["experience: mismatch"],
  checks: { detail_accuracy: { credit: 0.8, fields: { experience: { result: "mismatch", entered: 12, cv: 6, quote: "Total experience: 6 years" } } } },
  deductions: [{ check: "detail_accuracy", points: 5, why: "experience: mismatch" }],
}; // prettier-ignore

async function addUser(email: string, role: Role, extra: Partial<User> = {}) {
  const hash = await new AuthService(users, config.JWT_SECRET, 4).hashPassword(PASSWORD);
  await users.insertUser({ id: randomUUID(), email, passwordHash: hash, role, clientIds: [], atsTeamMemberId: null,
    disabled: false, tokenVersion: 0, createdAt: new Date(), ...extra }); // prettier-ignore
}
const as = async (email: string) =>
  `Bearer ${(await request(app).post("/api/v1/auth/login").send({ email, password: PASSWORD })).body.accessToken}`;

beforeEach(async () => {
  users = new MemoryAuthRepo();
  audits = new MemoryAuditRepo();
  app = createApp(config, { repo: users, requirements: new MemoryRequirementRepo(), agents: noAgents, audits, runs: noRuns });
  audits.requirements.set("ats:7", { client: "Fictional Bank" });
  audits.requirements.set("ats:8", { client: "Other Client" });
  audits.audits = [
    audit(1, { ...experienceMismatch, version: 1, score: 60 }),
    audit(1, { ...experienceMismatch, version: 2 }), // latest version wins
    audit(2), // clean: not in the queue
    audit(3, { status: "invalid_no_cv", score: null, toReview: true, flags: ["missing: CV"], cv: { result: "invalid_no_cv", reason: "no_cv_attached" } }),
    audit(4, { status: "invalid_no_cv", score: null, toReview: false, flags: ["missing: CV"], countsForRecruiter: false,
      historical: true, submittedAt: "2026-05-20 09:00:00", cv: { result: "invalid_no_cv", reason: "file_missing", fileLost: true } }),
    audit(6, { status: "invalid_no_cv", score: null, toReview: false, flags: ["missing: CV"], countsForRecruiter: false,
      historical: true, submittedAt: "2026-04-02 09:00:00", cv: { result: "invalid_no_cv", reason: "no_cv_attached", fileLost: false } }),
    audit(5, { ...experienceMismatch, requirementRef: "ats:8", recruiterEmail: "other@example.com" }),
  ]; // prettier-ignore
  audits.submissions.set("ats:1", { candidateName: "Synthetic One", currentTitle: "Java Developer", requirementTitle: "Java Developer",
    client: "Fictional Bank", requirementRef: "ats:7" }); // prettier-ignore
  await addUser("rec@example.com", "recruiter");
  await addUser("lead@example.com", "delivery_lead", { clientIds: ["Fictional Bank"] });
  await addUser("admin@example.com", "admin");
});

describe("lead review queue (FR-AUD-8)", () => {
  it("lists flagged and invalid_no_cv submissions, latest version, lowest score first; not CVs lost with EC2", async () => {
    const res = await request(app).get("/api/v1/audits/queue").set("Authorization", await as("lead@example.com"));
    expect(res.status).toBe(200);
    expect(res.body.items.map((i: { id: number }) => i.id)).toEqual([3, 1]); // no score first; 4 is file lost; 5 another client
    expect(res.body.items[1]).toMatchObject({ score: 71, flags: ["experience: mismatch"], openFlags: 1,
      candidateName: "Synthetic One", requirementTitle: "Java Developer" }); // prettier-ignore
  });

  it("shows the recruiter's entry next to the CV fact, and the lead accepts or overrides each flag with a reason", async () => {
    const lead = await as("lead@example.com");
    const detail = await request(app).get("/api/v1/audits/1").set("Authorization", lead);
    expect(detail.body.version).toBe(2);
    expect(detail.body.checks.detail_accuracy.fields.experience).toEqual({ result: "mismatch", entered: 12, cv: 6, quote: "Total experience: 6 years" });

    const noReason = await request(app).post("/api/v1/audits/1/decisions").set("Authorization", lead)
      .send({ flag: "experience: mismatch", decision: "accept", reason: "" }); // prettier-ignore
    expect(noReason.status).toBe(400);
    const wrongFlag = await request(app).post("/api/v1/audits/1/decisions").set("Authorization", lead)
      .send({ flag: "duplicate", decision: "accept", reason: "not on this audit" }); // prettier-ignore
    expect(wrongFlag.status).toBe(400);
    const ok = await request(app).post("/api/v1/audits/1/decisions").set("Authorization", lead)
      .send({ flag: "experience: mismatch", decision: "accept", reason: "CV says 6 years; recruiter typed 12" }); // prettier-ignore
    expect(ok.status).toBe(201);
    expect(ok.body[0]).toMatchObject({ decision: "accept", auditVersion: 2, flag: "experience: mismatch" });

    const open = await request(app).get("/api/v1/audits/queue").set("Authorization", lead);
    expect(open.body.items.map((i: { id: number }) => i.id)).toEqual([3]);
    const decided = await request(app).get("/api/v1/audits/queue?state=decided").set("Authorization", lead);
    expect(decided.body.items.map((i: { id: number }) => i.id)).toEqual([1]);
  });

  it("only leads and admins decide, and only within their scope", async () => {
    const body = { flag: "experience: mismatch", decision: "override", reason: "CV is outdated, confirmed by phone" };
    const rec = await request(app).post("/api/v1/audits/1/decisions").set("Authorization", await as("rec@example.com")).send(body);
    expect(rec.status).toBe(403);
    const other = await request(app).post("/api/v1/audits/5/decisions").set("Authorization", await as("lead@example.com")).send(body);
    expect(other.status).toBe(404); // another client's submission
    const admin = await request(app).post("/api/v1/audits/5/decisions").set("Authorization", await as("admin@example.com")).send(body);
    expect(admin.status).toBe(201);
  });
});

describe("recruiter scorecard (FR-AUD-9, BR-13)", () => {
  it("shows submissions, average score, mismatch, duplicate and missing-CV rates and confirmed flags", async () => {
    const lead = await as("lead@example.com");
    await request(app).post("/api/v1/audits/1/decisions").set("Authorization", lead)
      .send({ flag: "experience: mismatch", decision: "accept", reason: "confirmed with the CV" }); // prettier-ignore
    const res = await request(app).get("/api/v1/audits/scorecard?by=week").set("Authorization", lead);
    expect(res.body.rows).toEqual([{ recruiter: "rec@example.com", recruiterKey: "email:rec@example.com", attributedTo: "uploader",
      period: "2026-W48", submissions: 3, averageScore: 82,
      mismatchRate: 0.333, duplicateRate: 0, missingCvRate: 0.333, confirmedFlags: 1 }]); // file lost (ats:4) left out
    const month = await request(app).get("/api/v1/audits/scorecard?by=month").set("Authorization", lead);
    expect(month.body.rows[0].period).toBe("2026-11");
  });

  it("a recruiter sees only their own scorecard and flags", async () => {
    const rec = await as("rec@example.com");
    const card = await request(app).get("/api/v1/audits/scorecard").set("Authorization", rec);
    expect(card.body.rows.map((r: { recruiter: string }) => r.recruiter)).toEqual(["rec@example.com"]);
    const queue = await request(app).get("/api/v1/audits/queue").set("Authorization", rec);
    expect(queue.body.items.map((i: { id: number }) => i.id).sort()).toEqual([1, 3]);
    expect((await request(app).get("/api/v1/audits/5").set("Authorization", rec)).status).toBe(404);
    expect((await request(app).get("/api/v1/audits/cleanup").set("Authorization", rec)).status).toBe(403);
  });

  it("submissions from before the go-live date without a CV are listed once for clean-up, not queued or scored", async () => {
    const res = await request(app).get("/api/v1/audits/cleanup").set("Authorization", await as("lead@example.com"));
    expect(res.body).toMatchObject({ total: 2, byReason: { file_lost: 1, never_attached: 1 }, byRecruiter: { "rec@example.com": 2 } });
    expect(res.body.items.map((i: { id: number; reason: string }) => [i.id, i.reason]).sort()).toEqual([[4, "file_lost"], [6, "never_attached"]]);
  });
});

describe("scorecard periods", () => {
  it("uses ISO weeks and calendar months", () => {
    expect(periodOf(new Date("2026-11-30T00:00:00Z"), "week")).toBe("2026-W49");
    expect(periodOf(new Date("2027-01-01T00:00:00Z"), "week")).toBe("2026-W53");
    expect(periodOf(new Date("2026-11-30T00:00:00Z"), "month")).toBe("2026-11");
    expect(scorecard([audit(9, { countsForRecruiter: false })], [], "week")).toEqual([]);
  });
});

describe("submissions count against the sourcer (TS-E7-09)", () => {
  const bySourcer = (id: number, sourcerId: number | null, extra: Partial<AuditDoc> = {}) =>
    audit(id, { recruiterEmail: "admin@example.com", sourcerId, ownerKey: sourcerId ? `tm:${sourcerId}` : "email:admin@example.com",
      ownerName: sourcerId ? `Sourcer ${sourcerId}` : "Admin", attributedTo: sourcerId ? "sourcer" : "uploader", ...extra }); // prettier-ignore

  beforeEach(async () => {
    audits.audits.push(
      bySourcer(20, 12, { ...experienceMismatch }), // uploaded by the admin, sourced by team member 12
      bySourcer(21, 12),
      bySourcer(22, 13),
      bySourcer(23, null), // no sourcer: counts against the uploader (admin)
    );
    await addUser("sourcer12@example.com", "recruiter", { atsTeamMemberId: 12 });
  });

  it("a recruiter sees what they sourced, even when the admin uploaded it", async () => {
    const rec = await as("sourcer12@example.com");
    const card = await request(app).get("/api/v1/audits/scorecard").set("Authorization", rec);
    expect(card.body.rows).toEqual([expect.objectContaining({ recruiter: "Sourcer 12", recruiterKey: "tm:12", attributedTo: "sourcer", submissions: 2 })]);
    const queue = await request(app).get("/api/v1/audits/queue").set("Authorization", rec);
    expect(queue.body.items).toEqual([expect.objectContaining({ id: 20, recruiter: "Sourcer 12", attributedTo: "sourcer", uploadedBy: "admin@example.com" })]);
    expect((await request(app).get("/api/v1/audits/22").set("Authorization", rec)).status).toBe(404); // sourced by 13
    expect((await request(app).get("/api/v1/audits/23").set("Authorization", rec)).status).toBe(404); // the admin's own
  });

  it("the admin's scorecard line holds only submissions with no sourcer", async () => {
    const card = await request(app).get("/api/v1/audits/scorecard").set("Authorization", await as("admin@example.com"));
    const rows = Object.fromEntries(card.body.rows.map((r: { recruiterKey: string; submissions: number }) => [r.recruiterKey, r.submissions]));
    expect(rows).toMatchObject({ "tm:12": 2, "tm:13": 1, "email:admin@example.com": 1 });
  });
});

