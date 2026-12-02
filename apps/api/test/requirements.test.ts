import { randomUUID } from "node:crypto";
import request from "supertest";
import { beforeEach, describe, expect, it } from "vitest";
import { createApp } from "../src/app.js";
import { MemoryAuditRepo } from "../src/audits/repo.js";
import { noRuns } from "./helpers.js";
import { MemoryAuthRepo } from "../src/auth/repo.js";
import { AuthService } from "../src/auth/service.js";
import type { Role, User } from "../src/auth/types.js";
import { loadConfig } from "../src/config.js";
import { AgentUnavailable, type AgentClient } from "../src/requirements/agent-client.js";
import { MemoryRequirementRepo } from "../src/requirements/repo.js";
import type { AgentAnalysis, RequirementDoc } from "../src/requirements/types.js";

const config = loadConfig({ NODE_ENV: "test", LOG_LEVEL: "silent", BCRYPT_COST: "4" });
const PASSWORD = "correct horse battery";
const UC001_JD =
  "Investment bank (fictional) is hiring an AWS Cloud Architect in Gurgaon. Experience: 12-18 years. " +
  "Mandatory: AWS, Terraform, Kubernetes, networking, security, cloud migration and disaster recovery.";
const UC001 = {
  minExperienceYears: 12,
  maxExperienceYears: 18,
  locations: ["Gurgaon"],
  workMode: null,
  budgetMaxLpa: 45,
  noticeMaxDays: 30,
  mandatorySkills: ["AWS", "Terraform", "Kubernetes", "Networking", "Security", "Cloud Migration", "Disaster Recovery"],
};

let users: MemoryAuthRepo;
let reqs: MemoryRequirementRepo;
let agentCalls: unknown[][];
let agentReply: AgentAnalysis | Error;
let app: ReturnType<typeof createApp>;

const agents: AgentClient = {
  analyse: async (...args) => {
    agentCalls.push(args);
    if (agentReply instanceof Error) throw agentReply;
    return agentReply;
  },
};

function req(atsId: number, extra: Partial<RequirementDoc> = {}): RequirementDoc {
  return {
    externalRef: `ats:${atsId}`, atsId, title: `Role ${atsId}`, client: "Fictional Bank", jdText: UC001_JD,
    atsStatus: "Open", assignedRecruiterId: 7, assignedSourcerId: null, atsUpdatedAt: "2026-11-01 10:00:00", ...extra,
  }; // prettier-ignore
}

async function addUser(email: string, role: Role, extra: Partial<User> = {}) {
  const hash = await new AuthService(users, config.JWT_SECRET, 4).hashPassword(PASSWORD);
  await users.insertUser({
    id: randomUUID(), email, passwordHash: hash, role, clientIds: [], atsTeamMemberId: null,
    disabled: false, tokenVersion: 0, createdAt: new Date(), ...extra,
  }); // prettier-ignore
}

async function token(email: string) {
  const res = await request(app).post("/api/v1/auth/login").send({ email, password: PASSWORD });
  return `Bearer ${res.body.accessToken}`;
}

beforeEach(async () => {
  users = new MemoryAuthRepo();
  reqs = new MemoryRequirementRepo();
  agentCalls = [];
  agentReply = {
    status: "analysed",
    analysis: { role_title: "AWS Cloud Architect", must_have: [{ name: "AWS", evidence: "Mandatory: AWS" }] },
    parser: { mustHave: ["AWS"], parserVersion: "ats-test" },
    attempts: 1, errors: [], removed: [], addedFromParser: [], routes: ["local"], promptVersion: "req-analyse@1.0.0",
    runId: "run_test_1",
  }; // prettier-ignore
  app = createApp(config, { repo: users, requirements: reqs, agents, audits: new MemoryAuditRepo(), runs: noRuns });
  reqs.docs.set(1, req(1));
  reqs.docs.set(2, req(2, { client: "Other Client", assignedRecruiterId: 99 }));
  reqs.docs.set(3, req(3, { client: "Fictional Bank", assignedRecruiterId: 99, assignedSourcerId: 7 }));
  reqs.candidates = [{ requirementRef: "ats:1" }, { requirementRef: "ats:1" }, { requirementRef: "ats:2" }];
  await addUser("rec@example.com", "recruiter", { atsTeamMemberId: 7 });
  await addUser("lead@example.com", "delivery_lead", { clientIds: ["Fictional Bank"] });
  await addUser("admin@example.com", "admin");
  await addUser("new@example.com", "recruiter"); // not linked to the ATS yet
});

describe("requirement list (scoped, FR-AUTH-3)", () => {
  it("shows title, client, status and candidate count, only for the user's requirements", async () => {
    const rec = await request(app).get("/api/v1/requirements").set("Authorization", await token("rec@example.com"));
    expect(rec.status).toBe(200);
    expect(rec.body.items.map((r: { id: number }) => r.id)).toEqual([3, 1]); // assigned as recruiter or sourcer
    expect(rec.body.items[1]).toMatchObject({ title: "Role 1", client: "Fictional Bank", status: "draft", candidateCount: 2 });

    const lead = await request(app).get("/api/v1/requirements").set("Authorization", await token("lead@example.com"));
    expect(lead.body.items.map((r: { id: number }) => r.id)).toEqual([3, 1]); // their client only

    const admin = await request(app).get("/api/v1/requirements").set("Authorization", await token("admin@example.com"));
    expect(admin.body.total).toBe(3);

    const unlinked = await request(app).get("/api/v1/requirements").set("Authorization", await token("new@example.com"));
    expect(unlinked.body.total).toBe(0);
  });

  it("filters by status and text, and needs a login", async () => {
    const auth = await token("admin@example.com");
    expect((await request(app).get("/api/v1/requirements?q=role%202").set("Authorization", auth)).body.total).toBe(1);
    expect((await request(app).get("/api/v1/requirements?status=analysed").set("Authorization", auth)).body.total).toBe(0);
    expect((await request(app).get("/api/v1/requirements?status=bogus").set("Authorization", auth)).status).toBe(400);
    expect((await request(app).get("/api/v1/requirements")).status).toBe(401);
  });

  it("a requirement outside the user's scope looks like it does not exist", async () => {
    const res = await request(app).get("/api/v1/requirements/2").set("Authorization", await token("rec@example.com"));
    expect(res.status).toBe(404);
  });
});

describe("constraints (FR-REQ-1)", () => {
  it("stores the UC-001 values as mandatory and leaves the ATS fields unchanged", async () => {
    const before = structuredClone(reqs.docs.get(1)!);
    const auth = await token("rec@example.com");
    const res = await request(app).put("/api/v1/requirements/1/constraints").set("Authorization", auth).send(UC001);
    expect(res.status).toBe(200);
    expect(res.body).toMatchObject({ constraints: { ...UC001, mandatory: true }, constraintsVersion: 1 });

    const after = reqs.docs.get(1)!;
    for (const key of ["externalRef", "atsId", "title", "client", "jdText", "atsStatus", "assignedRecruiterId", "atsUpdatedAt"] as const) {
      expect(after[key]).toEqual(before[key]);
    }
    const detail = await request(app).get("/api/v1/requirements/1").set("Authorization", auth);
    expect(detail.body.constraints.mandatorySkills).toHaveLength(7);
    expect(detail.body.constraints.mandatory).toBe(true);
  });

  it.each([
    [{ ...UC001, budgetMaxLpa: -1 }, "budgetMaxLpa"],
    [{ ...UC001, noticeMaxDays: 181 }, "noticeMaxDays"],
    [{ ...UC001, minExperienceYears: 20 }, "maxExperienceYears"],
    [{ ...UC001, salary: 10 }, "(body)"],
  ])("rejects invalid input with problem+json naming the field (%#)", async (body, field) => {
    const res = await request(app).put("/api/v1/requirements/1/constraints").set("Authorization", await token("rec@example.com")).send(body);
    expect(res.status).toBe(400);
    expect(res.headers["content-type"]).toContain("application/problem+json");
    expect(res.body.errors.map((e: { field: string }) => e.field)).toContain(field);
    expect(reqs.docs.get(1)!.constraints).toBeUndefined();
  });

  it("cannot be saved on a requirement outside the user's scope", async () => {
    const res = await request(app).put("/api/v1/requirements/2/constraints").set("Authorization", await token("rec@example.com")).send(UC001);
    expect(res.status).toBe(404);
    expect(reqs.docs.get(2)!.constraints).toBeUndefined();
  });
});

describe("analysis (FR-REQ-2, FR-REQ-4)", () => {
  it("runs the Requirement agent with the JD and constraints and shows the result with its status", async () => {
    const auth = await token("rec@example.com");
    await request(app).put("/api/v1/requirements/1/constraints").set("Authorization", auth).send(UC001);
    const res = await request(app).post("/api/v1/requirements/1/analyse").set("Authorization", auth);
    expect(res.status).toBe(200);
    expect(agentCalls[0]![0]).toBe(UC001_JD);
    expect(agentCalls[0]![2]).toMatchObject({ budgetMaxLpa: 45, noticeMaxDays: 30 });

    const detail = await request(app).get("/api/v1/requirements/1").set("Authorization", auth);
    expect(detail.body).toMatchObject({ status: "analysed", jdText: UC001_JD, analysisStale: false });
    expect(detail.body.parser.parserVersion).toBe("ats-test");
    expect(detail.body.analysis.must_have[0].name).toBe("AWS");
    expect(detail.body.analysisMeta).toMatchObject({
      promptVersion: "req-analyse@1.0.0", routes: ["local"], constraintsVersion: 1, runId: "run_test_1",
    }); // prettier-ignore
  });

  it("marks the analysis stale when the ATS JD or the constraints change", async () => {
    const auth = await token("admin@example.com");
    await request(app).post("/api/v1/requirements/1/analyse").set("Authorization", auth);
    reqs.docs.get(1)!.jdText = UC001_JD + " Updated by the client."; // what the next connector sync would do
    expect((await request(app).get("/api/v1/requirements/1").set("Authorization", auth)).body.analysisStale).toBe(true);
    await request(app).post("/api/v1/requirements/1/analyse").set("Authorization", auth);
    await request(app).put("/api/v1/requirements/1/constraints").set("Authorization", auth).send(UC001);
    expect((await request(app).get("/api/v1/requirements/1").set("Authorization", auth)).body.analysisStale).toBe(true);
  });

  it("records needs_human when the agent gives up", async () => {
    agentReply = { ...(agentReply as AgentAnalysis), status: "needs_human", analysis: null, attempts: 3, errors: ["attempt 1: x"] };
    const auth = await token("rec@example.com");
    expect((await request(app).post("/api/v1/requirements/1/analyse").set("Authorization", auth)).body.status).toBe("needs_human");
    const list = await request(app).get("/api/v1/requirements?status=needs_human").set("Authorization", auth);
    expect(list.body.items.map((r: { id: number }) => r.id)).toEqual([1]);
  });

  it("returns 503 when no model is available, and changes nothing", async () => {
    agentReply = new AgentUnavailable("No model is available right now. Try again later.");
    const res = await request(app).post("/api/v1/requirements/1/analyse").set("Authorization", await token("rec@example.com"));
    expect(res.status).toBe(503);
    expect(reqs.docs.get(1)!.status).toBeUndefined();
  });

  it("refuses a requirement without JD text", async () => {
    reqs.docs.get(1)!.jdText = "  ";
    const res = await request(app).post("/api/v1/requirements/1/analyse").set("Authorization", await token("rec@example.com"));
    expect(res.status).toBe(422);
    expect(agentCalls).toHaveLength(0);
  });
});

describe("clarification questions (TS-E1-05, FR-REQ-3)", () => {
  const withQuestions = () => {
    agentReply = {
      ...(agentReply as AgentAnalysis),
      analysis: {
        role_title: "AWS Cloud Architect",
        must_have: [{ name: "AWS", evidence: "Mandatory: AWS" }],
        questions: [
          { id: "q1", text: "Is hybrid work allowed?" },
          { id: "q2", text: "Which AWS certifications are preferred?" },
        ],
      },
    };
  };

  it("answering a question stores the answer and increments the requirement version", async () => {
    withQuestions();
    const auth = await token("rec@example.com");
    await request(app).post("/api/v1/requirements/1/analyse").set("Authorization", auth);
    const before = (await request(app).get("/api/v1/requirements/1").set("Authorization", auth)).body;
    expect(before.questions).toEqual([
      { id: "q1", text: "Is hybrid work allowed?", status: "open", answer: null },
      { id: "q2", text: "Which AWS certifications are preferred?", status: "open", answer: null },
    ]);
    expect(before.analysisStale).toBe(false);

    const res = await request(app)
      .patch("/api/v1/requirements/1/questions/q1")
      .set("Authorization", auth)
      .send({ action: "answer", answer: "Yes, 3 days a week in the Gurgaon office" });
    expect(res.status).toBe(200);
    expect(res.body.version).toBe(before.version + 1);

    const after = (await request(app).get("/api/v1/requirements/1").set("Authorization", auth)).body;
    expect(after.version).toBe(before.version + 1);
    expect(after.questions[0]).toMatchObject({ status: "answered", answer: "Yes, 3 days a week in the Gurgaon office" });
    expect(after.analysisStale).toBe(true); // the brief changed: run the analysis again
    const stored = reqs.docs.get(1)!.clarifications!;
    expect(stored).toHaveLength(1);
    expect(stored[0]).toMatchObject({ qid: "q1", question: "Is hybrid work allowed?", status: "answered" });
  });

  it("dismissing hides the question, is recorded, and does not change the version", async () => {
    withQuestions();
    const auth = await token("rec@example.com");
    await request(app).post("/api/v1/requirements/1/analyse").set("Authorization", auth);
    const before = (await request(app).get("/api/v1/requirements/1").set("Authorization", auth)).body;
    const res = await request(app).patch("/api/v1/requirements/1/questions/q2").set("Authorization", auth).send({ action: "dismiss" });
    expect(res.status).toBe(200);
    const after = (await request(app).get("/api/v1/requirements/1").set("Authorization", auth)).body;
    expect(after.questions[1]).toMatchObject({ id: "q2", status: "dismissed", answer: null });
    expect(after.version).toBe(before.version);
    expect(reqs.docs.get(1)!.clarifications![0]).toMatchObject({ status: "dismissed", by: expect.any(String) });
  });

  it("the next analysis receives the answers, and its new questions start open", async () => {
    withQuestions();
    const auth = await token("rec@example.com");
    await request(app).post("/api/v1/requirements/1/analyse").set("Authorization", auth);
    await request(app).patch("/api/v1/requirements/1/questions/q1").set("Authorization", auth).send({ action: "answer", answer: "Yes, hybrid" });
    await request(app).patch("/api/v1/requirements/1/questions/q2").set("Authorization", auth).send({ action: "dismiss" });
    agentReply = { ...(agentReply as AgentAnalysis), runId: "run_test_2" };
    await request(app).post("/api/v1/requirements/1/analyse").set("Authorization", auth);
    expect(agentCalls.at(-1)![3]).toEqual([{ question: "Is hybrid work allowed?", answer: "Yes, hybrid" }]); // dismissed not sent
    const after = (await request(app).get("/api/v1/requirements/1").set("Authorization", auth)).body;
    expect(after.questions.map((q: { status: string }) => q.status)).toEqual(["open", "open"]); // a new analysis
    expect(after.analysisStale).toBe(false);
  });

  it("rejects unknown questions, empty answers, other actions and other recruiters' requirements", async () => {
    withQuestions();
    const auth = await token("rec@example.com");
    await request(app).post("/api/v1/requirements/1/analyse").set("Authorization", auth);
    const patch = (path: string, body: object) => request(app).patch(path).set("Authorization", auth).send(body);
    expect((await patch("/api/v1/requirements/1/questions/q5", { action: "dismiss" })).status).toBe(404);
    expect((await patch("/api/v1/requirements/1/questions/x1", { action: "dismiss" })).status).toBe(400);
    expect((await patch("/api/v1/requirements/1/questions/q1", { action: "answer", answer: "   " })).status).toBe(400);
    expect((await patch("/api/v1/requirements/1/questions/q1", { action: "delete" })).status).toBe(400);
    expect((await patch("/api/v1/requirements/2/questions/q1", { action: "dismiss" })).status).toBe(404);
    expect(reqs.docs.get(1)!.clarifications).toBeUndefined();
  });
});

describe("open-question reminders (TS-E1-09)", () => {
  const twoQuestions = () => {
    agentReply = {
      ...(agentReply as AgentAnalysis),
      analysis: {
        role_title: "AWS Cloud Architect",
        must_have: [{ name: "AWS", evidence: "Mandatory: AWS" }],
        questions: [
          { id: "q1", text: "Is hybrid work allowed?" },
          { id: "q2", text: "Which AWS certifications are preferred?" },
        ],
      },
    };
  };
  const list = async (auth: string, qs = "") =>
    (await request(app).get(`/api/v1/requirements${qs}`).set("Authorization", auth)).body.items as { id: number; openQuestions: number }[];

  it("shows an 'N open questions' badge, filters to them, and clears when all are answered or dismissed", async () => {
    twoQuestions();
    const auth = await token("rec@example.com");
    await request(app).post("/api/v1/requirements/1/analyse").set("Authorization", auth);
    expect((await list(auth)).find((r) => r.id === 1)!.openQuestions).toBe(2);
    expect((await list(auth, "?openQuestions=true")).map((r) => r.id)).toEqual([1]);

    await request(app).patch("/api/v1/requirements/1/questions/q1").set("Authorization", auth).send({ action: "answer", answer: "Yes, 3 days a week" });
    expect((await list(auth)).find((r) => r.id === 1)!.openQuestions).toBe(1);
    await request(app).patch("/api/v1/requirements/1/questions/q2").set("Authorization", auth).send({ action: "dismiss" });
    expect((await list(auth)).find((r) => r.id === 1)!.openQuestions).toBe(0);
    expect(await list(auth, "?openQuestions=true")).toEqual([]);
    expect(reqs.docs.get(1)!.openQuestionsSince).toBeNull();
  });

  it("TS-E1-10: keeps the open questions' text for the audit, and drops each one once answered", async () => {
    twoQuestions();
    const auth = await token("rec@example.com");
    await request(app).post("/api/v1/requirements/1/analyse").set("Authorization", auth);
    expect(reqs.docs.get(1)!.openQuestionList).toEqual([
      { id: "q1", text: "Is hybrid work allowed?" },
      { id: "q2", text: "Which AWS certifications are preferred?" },
    ]);
    await request(app).patch("/api/v1/requirements/1/questions/q1").set("Authorization", auth).send({ action: "answer", answer: "Yes, 3 days a week" });
    expect(reqs.docs.get(1)!.openQuestionList).toEqual([{ id: "q2", text: "Which AWS certifications are preferred?" }]);
  });

  it("lists my clients' requirements with questions open more than 2 working days, oldest first", async () => {
    const day = 86_400_000;
    reqs.docs.get(1)!.openQuestions = 2;
    reqs.docs.get(1)!.openQuestionsSince = new Date(Date.now() - 6 * day); // well over 2 working days
    reqs.docs.get(3)!.openQuestions = 1;
    reqs.docs.get(3)!.openQuestionsSince = new Date(Date.now() - 9 * day); // older still
    reqs.docs.get(2)!.openQuestions = 1;
    reqs.docs.get(2)!.openQuestionsSince = new Date(Date.now() - 9 * day); // another client: not the lead's
    const lead = await token("lead@example.com");
    const res = await request(app).get("/api/v1/requirements/reminders").set("Authorization", lead);
    expect(res.status).toBe(200);
    expect(res.body.items.map((r: { id: number }) => r.id)).toEqual([3, 1]);

    reqs.docs.get(1)!.openQuestionsSince = new Date(); // raised today: not yet a reminder
    const again = await request(app).get("/api/v1/requirements/reminders").set("Authorization", lead);
    expect(again.body.items.map((r: { id: number }) => r.id)).toEqual([3]);
  });

  it("counts working days only", async () => {
    const { workingDaysAgo } = await import("../src/routes/requirements.js");
    const monday = new Date("2026-12-07T10:00:00Z");
    expect(workingDaysAgo(monday, 2).toISOString().slice(0, 10)).toBe("2026-12-03"); // Thursday, skipping the weekend
  });

  it("open questions block nothing: the analysis can run again while they are open", async () => {
    twoQuestions();
    const auth = await token("rec@example.com");
    await request(app).post("/api/v1/requirements/1/analyse").set("Authorization", auth);
    const again = await request(app).post("/api/v1/requirements/1/analyse").set("Authorization", auth);
    expect(again.status).toBe(200);
  });
});
