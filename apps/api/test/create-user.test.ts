import { describe, expect, it } from "vitest";
import { userFromEnv } from "../src/cli/user-env.js";

const base = { USER_EMAIL: "Rec@Example.com", USER_PASSWORD: "correct horse battery" };

describe("create-user settings", () => {
  it("a recruiter needs a team member id; a lead needs clients (semicolon-separated)", () => {
    expect(userFromEnv({ ...base, USER_ROLE: "recruiter", USER_TEAM_MEMBER_ID: "7" })).toEqual({
      email: "rec@example.com", password: base.USER_PASSWORD, role: "recruiter", atsTeamMemberId: 7, clientIds: [] }); // prettier-ignore
    expect(userFromEnv({ ...base, USER_ROLE: "delivery_lead", USER_CLIENTS: "Bank, Ltd; Insurer ;" })).toMatchObject({
      role: "delivery_lead", atsTeamMemberId: null, clientIds: ["Bank, Ltd", "Insurer"] }); // prettier-ignore
    expect(userFromEnv({ ...base, USER_ROLE: "recruiter" })).toEqual({ error: "A recruiter needs USER_TEAM_MEMBER_ID." });
    expect(userFromEnv({ ...base, USER_ROLE: "delivery_lead" })).toHaveProperty("error");
  });

  it("refuses bad input", () => {
    expect(userFromEnv({ ...base, USER_ROLE: "admin", USER_TEAM_MEMBER_ID: "7" })).toHaveProperty("error");
    expect(userFromEnv({ ...base, USER_PASSWORD: "short", USER_ROLE: "recruiter", USER_TEAM_MEMBER_ID: "7" })).toHaveProperty("error");
    expect(userFromEnv({ ...base, USER_EMAIL: "nope", USER_ROLE: "recruiter", USER_TEAM_MEMBER_ID: "7" })).toHaveProperty("error");
    expect(userFromEnv({ ...base, USER_ROLE: "recruiter", USER_TEAM_MEMBER_ID: "7.5" })).toHaveProperty("error");
  });
});
