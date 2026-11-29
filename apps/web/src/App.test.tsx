import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { App } from "./App";

type Handler = (init: RequestInit) => [number, unknown];

/** A fake API: routes "METHOD /path" to handlers and records the calls. */
function fakeApi(routes: Record<string, Handler>) {
  const calls: string[] = [];
  const fetcher = (async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const url = new URL(String(input), "http://x");
    const key = `${init.method ?? "GET"} ${url.pathname.replace("/api/v1", "")}`;
    calls.push(`${key}${url.search}`);
    const [status, body] = (routes[key] ?? (() => [404, { title: "Not Found" }]))(init);
    return new Response(status === 204 ? null : JSON.stringify(body), { status });
  }) as typeof fetch;
  return { fetcher, calls };
}

const USER = { id: "u1", email: "rec@example.com", role: "recruiter" };
const ROW = { id: 42, title: "AWS Cloud Architect", client: "Fictional Bank", atsStatus: "Open", status: "draft", candidateCount: 12, hasConstraints: false };
const DETAIL = {
  ...ROW, jdText: "Mandatory: AWS, Terraform", constraints: null, constraintsVersion: 0, parser: null,
  analysis: null, analysisMeta: null, analysisStale: false,
}; // prettier-ignore

let detail: typeof DETAIL & Record<string, unknown>;
beforeEach(() => {
  window.location.hash = "";
  detail = { ...DETAIL };
});

const loggedIn = (extra: Record<string, Handler> = {}) =>
  fakeApi({
    "GET /health": () => [200, { status: "ok" }],
    "POST /auth/refresh": () => [200, { accessToken: "t", user: USER }],
    "GET /requirements": () => [200, { items: [ROW], total: 1, page: 1, pageSize: 50 }],
    "GET /requirements/42": () => [200, detail],
    ...extra,
  });

describe("App", () => {
  it("asks for a login when there is no session, then shows the requirements", async () => {
    let signedIn = false;
    const { fetcher } = fakeApi({
      "GET /health": () => [200, { status: "ok" }],
      "POST /auth/refresh": () => [401, {}],
      "POST /auth/login": (init) => {
        const body = JSON.parse(String(init.body));
        signedIn = body.password === "right password";
        return signedIn ? [200, { accessToken: "t", user: USER }] : [401, { title: "Invalid email or password" }];
      },
      "GET /requirements": () => [200, { items: [ROW], total: 1, page: 1, pageSize: 50 }],
    });
    render(<App fetcher={fetcher} />);
    fireEvent.change(await screen.findByLabelText("Email"), { target: { value: "rec@example.com" } });
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "wrong" } });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Invalid email or password.");
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "right password" } });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByText("AWS Cloud Architect")).toBeInTheDocument();
    expect(screen.getByText("12")).toBeInTheDocument();
    expect(screen.getByText("API Online")).toBeInTheDocument();
  });

  it("searches requirements by text", async () => {
    const { fetcher, calls } = loggedIn();
    render(<App fetcher={fetcher} />);
    fireEvent.change(await screen.findByLabelText("Search title or client"), { target: { value: "aws" } });
    await waitFor(() => expect(calls.some((c) => c.includes("q=aws"))).toBe(true));
  });

  it("shows the field the API rejected when saving constraints", async () => {
    window.location.hash = "#/requirements/42";
    const { fetcher } = loggedIn({
      "PUT /requirements/42/constraints": () => [
        400,
        { title: "Invalid request", errors: [{ field: "budgetMaxLpa", message: "must be greater than 0" }] },
      ],
    });
    render(<App fetcher={fetcher} />);
    fireEvent.change(await screen.findByLabelText("Budget max (LPA)"), { target: { value: "-1" } });
    fireEvent.click(screen.getByRole("button", { name: "Save constraints" }));
    expect(await screen.findByText("must be greater than 0")).toBeInTheDocument();
  });

  it("saves constraints, runs the agent and shows its must-haves with evidence", async () => {
    window.location.hash = "#/requirements/42";
    let saved: Record<string, unknown> = {};
    const { fetcher } = loggedIn({
      "PUT /requirements/42/constraints": (init) => {
        saved = JSON.parse(String(init.body));
        detail = { ...detail, constraints: { ...saved, mandatory: true } as never, constraintsVersion: 1 };
        return [200, { constraintsVersion: 1 }];
      },
      "POST /requirements/42/analyse": () => {
        detail = {
          ...detail, status: "analysed",
          analysis: { role_title: "AWS Cloud Architect", must_have: [{ name: "Terraform", evidence: "Mandatory: AWS, Terraform" }],
            nice_to_have: [], seniority: "architect", ambiguities: [], questions: [{ id: "q1", text: "Is hybrid work allowed?" }], confidence: 0.8 },
          analysisMeta: { promptVersion: "req-analyse@1.0.0", routes: ["local"], attempts: 1, removed: [], errors: [], analysedAt: "" },
        } as never; // prettier-ignore
        return [200, {}];
      },
    });
    render(<App fetcher={fetcher} />);
    fireEvent.change(await screen.findByLabelText("Budget max (LPA)"), { target: { value: "45" } });
    fireEvent.change(screen.getByLabelText("Mandatory skills"), { target: { value: "AWS, Terraform" } });
    fireEvent.click(screen.getByRole("button", { name: "Save constraints" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Constraints saved (version 1)");
    expect(saved).toMatchObject({ budgetMaxLpa: 45, mandatorySkills: ["AWS", "Terraform"], noticeMaxDays: null });

    fireEvent.click(screen.getByRole("button", { name: "Analyse JD" }));
    expect(await screen.findByText("Terraform")).toBeInTheDocument();
    expect(screen.getByText(/Mandatory: AWS, Terraform”/)).toBeInTheDocument();
    expect(screen.getByText("Is hybrid work allowed?")).toBeInTheDocument();
    expect(screen.getByText("Analysed")).toBeInTheDocument();
  });

  it("warns when the analysis is out of date or needs a human", async () => {
    window.location.hash = "#/requirements/42";
    detail = { ...detail, status: "needs_human", analysisStale: true };
    render(<App fetcher={loggedIn().fetcher} />);
    expect(await screen.findByText(/changed after this analysis/)).toBeInTheDocument();
    expect(screen.getByText(/could not produce a valid analysis/)).toBeInTheDocument();
  });
});

describe("session refresh", () => {
  it("sends one refresh even when asked twice at once, and retries once after a 409", async () => {
    const { Api } = await import("./api");
    let n = 0;
    const { fetcher, calls } = fakeApi({
      "POST /auth/refresh": () => (++n === 1 ? [409, {}] : [200, { accessToken: "t", user: USER }]),
    });
    const api = new Api(fetcher);
    const [a, b] = await Promise.all([api.refresh(), api.refresh()]);
    expect([a, b]).toEqual([true, true]);
    expect(calls.filter((c) => c.startsWith("POST /auth/refresh"))).toHaveLength(2); // 409, then the retry
  });
});
