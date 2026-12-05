import request from "supertest";
import { describe, expect, it } from "vitest";
import { createApp } from "../src/app.js";
import { loadConfig } from "../src/config.js";
import { memoryDeps } from "./helpers.js";

const app = createApp(loadConfig({ NODE_ENV: "test", LOG_LEVEL: "silent", BCRYPT_COST: "4" }), memoryDeps());

describe("api skeleton", () => {
  it("reports health", async () => {
    const res = await request(app).get("/api/v1/health");
    expect(res.status).toBe(200);
    expect(res.body).toMatchObject({ status: "ok", service: "api" });
  });

  it("sets security headers and hides the framework", async () => {
    const res = await request(app).get("/api/v1/health");
    expect(res.headers["x-powered-by"]).toBeUndefined();
    expect(res.headers["x-content-type-options"]).toBe("nosniff");
  });

  it("returns problem+json for unknown routes", async () => {
    const res = await request(app).get("/api/v1/does-not-exist");
    expect(res.status).toBe(404);
    expect(res.headers["content-type"]).toContain("application/problem+json");
    expect(res.body).toMatchObject({ status: 404, title: "Not Found" });
  });

  it("allows 120 requests a minute per client unless the local stack raises it (TS-E6-07)", async () => {
    const res = await request(app).get("/api/v1/health");
    expect(res.headers["ratelimit-policy"]).toContain("q=120;");
    const raised = createApp(
      loadConfig({ NODE_ENV: "test", LOG_LEVEL: "silent", BCRYPT_COST: "4", API_RATE_LIMIT_PER_MINUTE: "100000" }),
      memoryDeps(),
    );
    expect((await request(raised).get("/api/v1/health")).headers["ratelimit-policy"]).toContain("q=100000;");
    expect(() => loadConfig({ API_RATE_LIMIT_PER_MINUTE: "5" })).toThrow();
  });

  it("rejects invalid configuration at startup", () => {
    expect(() => loadConfig({ PORT: "not-a-number" })).toThrow();
  });
});
