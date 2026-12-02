import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { App } from "./App";

type Handler = (init: RequestInit) => [number, unknown];
function fakeApi(routes: Record<string, Handler>) {
  const calls: string[] = [];
  const fetcher = (async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const url = new URL(String(input), "http://x");
    const key = `${init.method ?? "GET"} ${url.pathname.replace("/api/v1", "")}`;
    calls.push(`${key}${url.search}`);
    const [status, body] = (routes[key] ?? (() => [404, { title: "Not Found" }]))(init);
    return new Response(JSON.stringify(body), { status });
  }) as typeof fetch;
  return { fetcher, calls };
}

const ROW = { id: 42, title: "AWS Cloud Architect", client: "Fictional Bank", atsStatus: "Open", status: "analysed",
  candidateCount: 3, hasConstraints: true, openQuestions: 2 }; // prettier-ignore
const api = (role: string) =>
  fakeApi({
    "GET /health": () => [200, { status: "ok" }],
    "POST /auth/refresh": () => [200, { accessToken: "t", user: { id: "u", email: "x@example.com", role } }],
    "GET /requirements": () => [200, { items: [ROW], total: 1, page: 1, pageSize: 50 }],
    "GET /requirements/reminders": () => [200, { items: [{ id: 42, title: "AWS Cloud Architect", client: "Fictional Bank",
      openQuestions: 2, openSince: "2026-11-25T10:00:00Z" }] }], // prettier-ignore
  });

beforeEach(() => {
  window.location.hash = "#/requirements";
});

describe("open client questions (TS-E1-09)", () => {
  it("shows the badge and filters the list to requirements with open questions", async () => {
    const { fetcher, calls } = api("recruiter");
    render(<App fetcher={fetcher} />);
    expect(await screen.findByText("2 open questions")).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText("Open questions only"));
    await waitFor(() => expect(calls).toContain("GET /requirements?page=1&openQuestions=true"));
    expect(calls).not.toContain("GET /requirements/reminders"); // recruiters do not get the lead panel
  });

  it("lists a lead's requirements with questions open for more than 2 working days", async () => {
    const { fetcher } = api("delivery_lead");
    render(<App fetcher={fetcher} />);
    const panel = await screen.findByRole("region", { name: "Open client questions" });
    expect(panel).toHaveTextContent("AWS Cloud Architect");
    expect(panel).toHaveTextContent("2 open since 2026-11-25");
  });
});
