import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { App } from "./App";

const RUN = "run_20261120090000_0a1b2c3d";
const SUMMARY = {
  from: "2026-11-19", to: "2026-11-21", runs: 6, byStatus: { completed: 2 }, completionRate: 0.5, acceptanceRate: 0.75,
  decisions: { approved: 3, rejected: 1 }, evidenceAccuracy: 0.8545, evidence: { claims: 55, supported: 47 }, escalations: 2,
  guardrailBlocks: 3, guardrailBlocksByReason: { prompt_injection: 2, pii_to_cloud: 1 }, replans: 1, tokens: 6000,
  notionalCostUsd: 1.38, medianDurationSeconds: 180, pitch: { exports: 1, blocked: 1 },
}; // prettier-ignore
const ROW = {
  runId: RUN, requirementRef: "ats:9001", status: "completed", replans: 1, createdAt: "2026-11-20T09:00:00Z",
  durationSeconds: 180, tokens: 1000, routes: { groq: 2, local: 4 }, notionalCostUsd: 1.38, evidence: { claims: 10, supported: 9 },
  escalated: false, links: { timeline: `/api/v1/runs/${RUN}/events`, integrity: "x", trace: `https://lf.example.test/trace/${RUN}` },
}; // prettier-ignore

function fakeApi(role: string) {
  const asked: string[] = [];
  const fetcher = (async (input: RequestInfo | URL) => {
    const url = new URL(String(input), "http://x");
    const path = url.pathname.replace("/api/v1", "");
    const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
    if (path === "/health") return json({ status: "ok" });
    if (path === "/auth/refresh") return json({ accessToken: "t", user: { id: "u", email: "x@example.com", role } });
    if (path === "/metrics/agents") {
      asked.push(url.search);
      return json({ summary: SUMMARY, runs: [ROW] });
    }
    if (path === `/metrics/agents/runs/${RUN}/integrity`)
      return json({ runId: RUN, chain: { ok: true, events: 12, reason: null }, completeness: { ok: true, expected: 5, found: 5 } });
    return json({ items: [] });
  }) as typeof fetch;
  return { fetcher, asked };
}

beforeEach(() => {
  window.location.hash = "#/dashboard";
});

describe("agent dashboard (TS-E6-03)", () => {
  it("shows the period KPIs and each run with its routes, cost and links", async () => {
    const { fetcher, asked } = fakeApi("delivery_lead");
    render(<App fetcher={fetcher} />);
    expect(await screen.findByText("Agent dashboard", { selector: "h2" })).toBeTruthy();
    await screen.findByText(RUN);
    expect(screen.getByText("50%")).toBeTruthy(); // completion
    expect(screen.getByText("75%")).toBeTruthy(); // acceptance
    expect(screen.getByText(/47 of 55 skill claims hold/)).toBeTruthy();
    expect(screen.getByText(/prompt injection: 2, pii to cloud: 1/)).toBeTruthy();
    expect(screen.getByText("groq ×2, local ×4")).toBeTruthy();
    expect(screen.getByText("9/10")).toBeTruthy();
    expect(screen.getByText("Trace").getAttribute("href")).toBe(`https://lf.example.test/trace/${RUN}`);
    expect(asked[0]).toMatch(/^\?from=\d{4}-\d{2}-\d{2}&to=\d{4}-\d{2}-\d{2}$/);

    fireEvent.click(screen.getByText("Check integrity"));
    expect(await screen.findByText(/Intact/)).toBeTruthy();
    fireEvent.click(screen.getByText("Timeline"));
    await waitFor(() => expect(window.location.hash).toBe(`#/runs/${RUN}`));
  });

  it("recruiters do not get the tab", async () => {
    const { fetcher, asked } = fakeApi("recruiter");
    render(<App fetcher={fetcher} />);
    await screen.findByText("Scorecard");
    expect(screen.queryByText("Agent dashboard")).toBeNull();
    expect(asked).toEqual([]);
  });
});
