import { render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { Api, parseSse, type RunEvent } from "./api";
import { App } from "./App";

const RUN_ID = "run_20261202093000_0a1b2c3d";
const ev = (
  seq: number,
  type: string,
  data: Record<string, unknown>,
): RunEvent => ({ seq, type, at: "2026-12-02T09:30:00Z", data });
const EVENTS = [
  ev(1, "plan", {
    steps: [
      { step: 1, agent: "requirement", goal: "Confirm the brief" },
      { step: 2, agent: "sourcing", goal: "Find candidates" },
    ],
  }),
  ev(2, "tool_call", { agent: "requirement", step: 1 }),
  ev(3, "observation", {
    agent: "requirement",
    summary: "requirement: not built yet",
  }),
  ev(4, "replan", { replans: 1 }),
  ev(5, "status", { status: "completed" }),
];
const sse = (events: RunEvent[], end = false) =>
  events
    .map(
      (e) => `id: ${e.seq}\nevent: ${e.type}\ndata: ${JSON.stringify(e)}\n\n`,
    )
    .join("") + (end ? `event: end\ndata: {"status":"completed"}\n\n` : "");

/** A stream that sends `chunks` and then closes (a dropped connection unless the last chunk ends the run). */
function stream(chunks: string[]): Response {
  const body = new ReadableStream<Uint8Array>({
    start(c) {
      for (const chunk of chunks) c.enqueue(new TextEncoder().encode(chunk));
      c.close();
    },
  });
  return new Response(body, {
    status: 200,
    headers: { "Content-Type": "text/event-stream" },
  });
}

describe("SSE parsing (TS-E3-05)", () => {
  it("splits complete messages, keeps the unfinished tail, ignores comments", () => {
    const { messages, rest } = parseSse(
      `retry: 2000\n\n: keep-alive\n\nid: 1\nevent: plan\ndata: {"a":1}\n\nid: 2\nevent: tool`,
    );
    expect(messages).toEqual([{ id: "1", event: "plan", data: '{"a":1}' }]);
    expect(rest).toBe("id: 2\nevent: tool");
  });
});

describe("watchRun (TS-E3-05)", () => {
  it("after a dropped connection, reconnects with Last-Event-ID and sees every event once, in order", async () => {
    const sent: (string | null)[] = [];
    let call = 0;
    const fetcher = (async (
      _input: RequestInfo | URL,
      init: RequestInit = {},
    ) => {
      sent.push(new Headers(init.headers).get("Last-Event-ID"));
      call += 1;
      // First connection drops halfway through event 3; the second replays from 3 and ends.
      if (call === 1)
        return stream([
          sse(EVENTS.slice(0, 2)),
          sse([EVENTS[2]!]).slice(0, 10),
        ]);
      return stream([sse(EVENTS.slice(2), true)]);
    }) as typeof fetch;
    const seen: number[] = [];
    const states: string[] = [];
    await new Api(fetcher).watchRun(
      RUN_ID,
      (e) => seen.push(e.seq),
      (s) => states.push(s),
      new AbortController().signal,
      1,
    );
    expect(seen).toEqual([1, 2, 3, 4, 5]);
    expect(sent).toEqual([null, "2"]);
    expect(states).toEqual(["live", "reconnecting", "live", "ended"]);
  });

  it("stops for a run that is not there (404)", async () => {
    const fetcher = (async () =>
      new Response(JSON.stringify({ title: "Run not found" }), {
        status: 404,
      })) as typeof fetch;
    const states: [string, string | undefined][] = [];
    await new Api(fetcher).watchRun(
      RUN_ID,
      () => undefined,
      (s, d) => states.push([s, d]),
      new AbortController().signal,
      1,
    );
    expect(states).toEqual([["ended", "Run not found"]]);
  });
});

/** The app's API with one completed run whose events are `events`. */
function runFetcher(events: RunEvent[]): typeof fetch {
  const run = { runId: RUN_ID, requirementRef: "ats:42", status: "completed", plan: [], pendingApproval: null,
      createdAt: "2026-12-02T09:30:00Z", endedAt: null }; // prettier-ignore
  const fetcher = (async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const path = new URL(String(input), "http://x").pathname.replace(
      "/api/v1",
      "",
    );
    const key = `${init.method ?? "GET"} ${path}`;
    if (key === "GET /health")
      return new Response(JSON.stringify({ status: "ok" }));
    if (key === "POST /auth/refresh")
      return new Response(
        JSON.stringify({
          accessToken: "t",
          user: { id: "u", email: "r@example.com", role: "recruiter" },
        }),
      );
    if (key === `GET /runs/${RUN_ID}`) return new Response(JSON.stringify(run));
    if (key === `GET /runs/${RUN_ID}/events`)
      return stream([sse(events, true)]);
    return new Response("{}", { status: 404 });
  }) as typeof fetch;
  return fetcher;
}

describe("run page (TS-E3-05)", () => {
  beforeEach(() => {
    window.location.hash = `#/runs/${RUN_ID}`;
  });

  it("shows the plan, the agents' steps and the replan as they arrive", async () => {
    const fetcher = runFetcher(EVENTS);
    render(<App fetcher={fetcher} />);
    const list = await screen.findByRole("list");
    await waitFor(() => expect(list.querySelectorAll("li")).toHaveLength(5));
    const items = [...list.querySelectorAll("li")].map((li) =>
      li.getAttribute("data-type"),
    );
    expect(items).toEqual([
      "plan",
      "tool_call",
      "observation",
      "replan",
      "status",
    ]);
    expect(list).toHaveTextContent(
      "2 steps: 1. requirement – Confirm the brief; 2. sourcing – Find candidates",
    );
    expect(list).toHaveTextContent("Step 1: the requirement agent is working");
    expect(list).toHaveTextContent(
      "Objective not met yet: replanning (attempt 1)",
    );
    expect(await screen.findByText("Run finished")).toBeInTheDocument();
    expect(screen.getByTestId("run-status")).toHaveTextContent("completed");
  });

  it("shows the past feedback the sourcing agent used and the reasons saved (TS-E4-05)", async () => {
    const events = [
      ev(1, "memory", { agent: "sourcing", roleFamily: "Software Architecture",
        notes: [{ text: "No hands-on EKS", score: 0.71 }] }), // prettier-ignore
      ev(2, "memory_saved", { saved: 2, failed: 0 }),
      ev(3, "status", { status: "completed" }),
    ];
    render(<App fetcher={runFetcher(events)} />);
    const list = await screen.findByRole("list");
    await waitFor(() => expect(list.querySelectorAll("li")).toHaveLength(3));
    expect(list).toHaveTextContent(
      '1 note from earlier Software Architecture searches: "No hands-on EKS"',
    );
    expect(list).toHaveTextContent(
      "2 rejection reasons saved for future searches",
    );
  });

  it("shows the bottleneck, the strategy added and the escalation options (TS-E3-02)", async () => {
    const events = [
      ev(1, "replan", { replans: 1, bottleneck: "notice", strategies: ["serving_notice"],
        reason: "Primary bottleneck: notice period takes the count from 12 to 2." }), // prettier-ignore
      ev(2, "escalation", { reason: "only 6 of 7 qualify after 3 replans",
        strategiesTried: ["serving_notice", "alternative_titles"], options: ["Relax notice to 45 days?"] }), // prettier-ignore
      ev(3, "status", { status: "escalated" }),
    ];
    render(<App fetcher={runFetcher(events)} />);
    const list = await screen.findByRole("list");
    await waitFor(() => expect(list.querySelectorAll("li")).toHaveLength(3));
    expect(list).toHaveTextContent(
      "replanning (attempt 1). Primary bottleneck: notice period takes the count from 12 to 2.",
    );
    expect(list).toHaveTextContent(
      "Strategies tried: serving notice, alternative titles",
    );
    expect(list).toHaveTextContent("Options: Relax notice to 45 days?");
  });
});
