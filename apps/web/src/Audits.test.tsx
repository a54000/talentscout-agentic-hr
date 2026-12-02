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

const LEAD = { id: "u2", email: "lead@example.com", role: "delivery_lead" };
const ROW = { id: 7, status: "flagged", score: 71, flags: ["experience: mismatch"], openFlags: 1, recruiter: "Asha (synthetic)", attributedTo: "sourcer", uploadedBy: "admin@example.com",
  submittedAt: "2026-11-24 10:00:00", candidateName: "Synthetic One", currentTitle: "Java Developer",
  requirementTitle: "Java Developer", client: "Fictional Bank" }; // prettier-ignore
let decisions: unknown[];
const detail = () => ({
  ...ROW, version: 2, cv: { result: "ok" }, pendingChecks: [], decisions,
  deductions: [{ check: "detail_accuracy", points: 5, why: "experience: mismatch" }],
  checks: {
    detail_accuracy: { fields: { experience: { result: "mismatch", entered: 12, cv: 6, quote: "Total experience: 6 years" } } },
    must_have: { skills: [{ skill: "Java", verdict: "met", quote: "Java Developer, Sample Soft" }, { skill: "Kafka", verdict: "unknown", quote: "" },
      { skill: "Spring Boot", verdict: "met", inferred: true, quote: "Created auto-configured web services with starters" },
      { skill: "Kubernetes", verdict: "unknown", quote: "", openQuestion: "q2", why: "open client question: Is Kubernetes mandatory?" }] },
    constraint_fit: { items: { ctc: { result: "unknown", why: "open client question: Can the budget go above 45 LPA?", openQuestion: "q1" } } },
  },
}); // prettier-ignore

beforeEach(() => {
  window.location.hash = "#/audits";
  decisions = [];
});

const lead = () =>
  fakeApi({
    "GET /health": () => [200, { status: "ok" }],
    "POST /auth/refresh": () => [200, { accessToken: "t", user: LEAD }],
    "GET /audits/queue": () => [200, { items: [ROW], total: 1, pageSize: 50 }],
    "GET /audits/cleanup": () => [200, { total: 7, byReason: { file_lost: 2, never_attached: 5 }, byRecruiter: { "a@example.com": 1, "b@example.com": 6 } }],
    "GET /audits/7": () => [200, detail()],
    "POST /audits/7/decisions": (init) => {
      decisions = [{ ...JSON.parse(String(init.body)), by: "u2", at: "2026-11-30T10:00:00Z" }];
      return [201, decisions];
    },
    "GET /audits/scorecard": () => [200, { by: "week", rows: [{ recruiter: "Asha (synthetic)", recruiterKey: "tm:12", attributedTo: "sourcer", period: "2026-W48", submissions: 3,
      averageScore: 82, mismatchRate: 0.333, duplicateRate: 0, missingCvRate: 0.333, confirmedFlags: 1 }] }], // prettier-ignore
  });

describe("review queue (TS-E7-05)", () => {
  it("shows flagged submissions and the CV clean-up count to a lead", async () => {
    const { fetcher } = lead();
    render(<App fetcher={fetcher} />);
    expect(await screen.findByRole("heading", { name: "Review queue" })).toBeInTheDocument();
    expect(await screen.findByText("Synthetic One")).toBeInTheDocument();
    expect(screen.getByText("Synthetic One").closest("tr")).toHaveTextContent("Asha (synthetic)"); // the sourcer (TS-E7-09)
    expect(screen.getByText(/1 to decide/)).toBeInTheDocument();
    expect(await screen.findByText(/7 older submissions without a CV/)).toHaveTextContent("2 lost with the old server, 5 never attached");
    expect(screen.getAllByRole("listitem").map((li) => li.textContent)).toEqual(["b@example.com: 6", "a@example.com: 1"]); // largest first
  });

  it("shows the recruiter's entry next to the CV fact and records the lead's decision with a reason", async () => {
    const { fetcher, calls } = lead();
    render(<App fetcher={fetcher} />);
    fireEvent.click(await screen.findByText("Synthetic One"));
    expect(await screen.findByText("Total experience: 6 years")).toBeInTheDocument();
    expect(screen.getByText("Mismatch")).toBeInTheDocument();
    expect(screen.getByText(/Kafka/).closest("li")).toHaveTextContent("unknown");
    expect(screen.getByText("Kubernetes").closest("li")).toHaveTextContent("unknown — open client question: Is Kubernetes mandatory?");
    expect(screen.getByText("Expected CTC").closest("li")).toHaveTextContent("unknown — open client question: Can the budget go above 45 LPA?");
    expect(screen.getByText("Spring Boot").closest("li")).toHaveTextContent("Spring Boot: met (inferred) — Created auto-configured web services with starters");
    const accept = screen.getByRole("button", { name: "Accept flag" });
    expect(accept).toBeDisabled(); // a reason is required
    fireEvent.change(screen.getByLabelText("Reason for experience: mismatch"), { target: { value: "CV says 6 years" } });
    fireEvent.click(accept);
    expect(await screen.findByText(/accepted: CV says 6 years/)).toBeInTheDocument();
    expect(calls).toContain("POST /audits/7/decisions");
  });

  it("a recruiter sees their flags without decision buttons", async () => {
    const { fetcher } = fakeApi({
      "GET /health": () => [200, { status: "ok" }],
      "POST /auth/refresh": () => [200, { accessToken: "t", user: { id: "u1", email: "rec@example.com", role: "recruiter" } }],
      "GET /audits/7": () => [200, detail()],
    });
    window.location.hash = "#/audits/7";
    render(<App fetcher={fetcher} />);
    expect(await screen.findByText(/awaiting the lead/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Accept flag" })).toBeNull();
  });

  it("shows the scorecard by week", async () => {
    const { fetcher, calls } = lead();
    window.location.hash = "#/scorecard";
    render(<App fetcher={fetcher} />);
    expect(await screen.findByText("2026-W48")).toBeInTheDocument();
    expect(screen.getByText("2026-W48").closest("tr")).toHaveTextContent("Asha (synthetic)");
    expect(screen.getAllByText("33%")).toHaveLength(2);
    await waitFor(() => expect(calls).toContain("GET /audits/scorecard?by=week"));
  });
});
