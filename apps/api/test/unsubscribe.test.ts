import request from "supertest";
import { describe, expect, it } from "vitest";
import { createApp } from "../src/app.js";
import { MemoryAuditRepo } from "../src/audits/repo.js";
import { MemoryAuthRepo } from "../src/auth/repo.js";
import { loadConfig } from "../src/config.js";
import { MemoryRequirementRepo } from "../src/requirements/repo.js";
import type { VerificationClient } from "../src/verification/client.js";
import { noAgents, noRuns } from "./helpers.js";

const config = loadConfig({
  NODE_ENV: "test",
  LOG_LEVEL: "silent",
  BCRYPT_COST: "4",
});
const M = "vm_0123456789abcdef";
const T = "a".repeat(32);

function setup() {
  const calls: [string, string][] = [];
  const optedOut = new Set<string>();
  const verification: VerificationClient = {
    create: () => Promise.reject(new Error("unused")),
    list: async () => [],
    get: async () => null,
    approve: () => Promise.reject(new Error("unused")),
    unsubscribe: async (m, t) => {
      calls.push([m, t]);
      if (t !== T) return null;
      if (optedOut.has(m)) return "already_opted_out";
      optedOut.add(m);
      return "opted_out";
    },
  };
  const app = createApp(config, {
    repo: new MemoryAuthRepo(), requirements: new MemoryRequirementRepo(), agents: noAgents,
    audits: new MemoryAuditRepo(), runs: noRuns, verification,
  }); // prettier-ignore
  return { app, calls };
}

describe("unsubscribe link (TS-E8-09)", () => {
  it("opening the link only shows a button; pressing it unsubscribes, without a login", async () => {
    const { app, calls } = setup();
    const page = await request(app).get(`/api/v1/unsubscribe?m=${M}&t=${T}`);
    expect(page.status).toBe(200);
    expect(page.text).toContain('<form method="post">');
    expect(page.text).not.toContain(T); // the link is not echoed back
    expect(calls).toEqual([]); // a mail scanner opening the link changes nothing
    const done = await request(app)
      .post(`/api/v1/unsubscribe?m=${M}&t=${T}`) // the form posts back to the link's own URL
      .type("form")
      .send("");
    expect(done.status).toBe(200);
    expect(done.text).toContain("You are unsubscribed");
    expect(calls).toEqual([[M, T]]);
  });

  it("accepts the one-click POST mail clients send (RFC 8058)", async () => {
    const { app, calls } = setup();
    const r = await request(app)
      .post(`/api/v1/unsubscribe?m=${M}&t=${T}`)
      .type("form")
      .send("List-Unsubscribe=One-Click");
    expect(r.status).toBe(200);
    expect(calls).toEqual([[M, T]]);
  });

  it("a malformed or wrong link is a plain 404 that echoes nothing back", async () => {
    const { app, calls } = setup();
    const bad = await request(app).get(`/api/v1/unsubscribe?m=<script>&t=${T}`);
    expect(bad.status).toBe(404);
    expect(bad.text).not.toContain("<script>");
    const wrong = await request(app)
      .post(`/api/v1/unsubscribe?m=${M}&t=${"b".repeat(32)}`)
      .type("form")
      .send("");
    expect(wrong.status).toBe(404);
    expect(wrong.text).toContain("Link not recognised");
    expect(calls).toEqual([[M, "b".repeat(32)]]);
  });
});
