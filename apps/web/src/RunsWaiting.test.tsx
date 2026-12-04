import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { App } from "./App";

const RUN_ID = "run_20261202093000_0a1b2c3d";
const WAITING = {
  runId: RUN_ID, requirementRef: "ats:42", status: "awaiting_approval", plan: [],
  pendingApproval: { kind: "escalation", escalation: "objective not met after 3 replans", qualified: 0,
    options: ["Relax notice to 45 days?", "Close the search and tell the client?"] },
  createdAt: "2026-12-02T09:30:00Z", endedAt: null,
}; // prettier-ignore

/** A fake API: one waiting run; a decision completes it. Events stream ends at once. */
function fakeApi(role: string) {
  let run: Record<string, unknown> = { ...WAITING };
  const posted: unknown[] = [];
  const fetcher = (async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const url = new URL(String(input), "http://x");
    const key = `${init.method ?? "GET"} ${url.pathname.replace("/api/v1", "")}`;
    const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
    if (key === "GET /health") return json({ status: "ok" });
    if (key === "POST /auth/refresh") return json({ accessToken: "t", user: { id: "u", email: "x@example.com", role } });
    if (key === "GET /runs") return json({ items: run.status === "awaiting_approval" ? [{ ...run, requirement: { title: "AWS Cloud Architect", client: "Fictional Bank" } }] : [] });
    if (key === `GET /runs/${RUN_ID}`) return json(run);
    if (key === `GET /runs/${RUN_ID}/events`) return new Response(`event: end\ndata: {}\n\n`, { status: 200 });
    if (key === `POST /runs/${RUN_ID}/decisions`) {
      posted.push(JSON.parse(String(init.body)));
      run = { ...run, status: "completed", pendingApproval: null };
      return json(run);
    }
    return json({ title: "Not Found" }, 404);
  }) as typeof fetch;
  return { fetcher, posted };
}

beforeEach(() => {
  window.location.hash = "#/runs";
});

describe("approval screen (TS-E3-07)", () => {
  it("lists waiting runs and lets a recruiter reject with a reason", async () => {
    const { fetcher, posted } = fakeApi("recruiter");
    render(<App fetcher={fetcher} />);
    const row = (await screen.findByText("AWS Cloud Architect")).closest("tr")!;
    expect(row).toHaveTextContent("Escalation: objective not met after 3 replans");
    fireEvent.click(screen.getByRole("button", { name: "Decide" }));

    expect(await screen.findByRole("heading", { name: "Your decision" })).toBeInTheDocument();
    expect(screen.getByRole("list", { name: "Escalation options" })).toHaveTextContent("Relax notice to 45 days?"); // TS-E3-02
    fireEvent.click(screen.getByLabelText("Reject"));
    const send = screen.getByRole("button", { name: "Send decision" });
    expect(send).toBeDisabled(); // a rejection needs a reason (BR-1)
    expect(screen.getByText("A rejection needs a reason.")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText(/Reason/), { target: { value: "Budget stays at 45 LPA" } });
    fireEvent.click(send);

    await waitFor(() => expect(screen.getByTestId("run-status")).toHaveTextContent("completed"));
    expect(posted).toEqual([{ decisions: [{ item: "escalation", decision: "reject", reason: "Budget stays at 45 LPA" }] }]);
    expect(screen.queryByRole("heading", { name: "Your decision" })).not.toBeInTheDocument();
  });

  it("is read-only for a delivery lead", async () => {
    const { fetcher } = fakeApi("delivery_lead");
    render(<App fetcher={fetcher} />);
    expect(await screen.findByText("Recruiters decide these; you can follow them.")).toBeInTheDocument();
    fireEvent.click(await screen.findByRole("button", { name: "View" }));
    expect(await screen.findByText(/Waiting for a recruiter's decision/)).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Your decision" })).not.toBeInTheDocument();
  });
});

describe("step-up before a decision (TS-E5-06)", () => {
  it("asks for the password when the server wants it, then sends the decision", async () => {
    const { fetcher: base, posted } = fakeApi("recruiter");
    let fresh = false;
    const reauths: string[] = [];
    const fetcher = (async (input: RequestInfo | URL, init: RequestInit = {}) => {
      const path = new URL(String(input), "http://x").pathname.replace("/api/v1", "");
      if (path === "/auth/reauth") {
        const { password } = JSON.parse(String(init.body));
        reauths.push(password);
        if (password !== "correct horse battery")
          return new Response(JSON.stringify({ type: "about:blank", title: "Wrong password", status: 403 }), { status: 403 });
        fresh = true;
        return new Response(JSON.stringify({ accessToken: "fresh", expiresIn: 900 }));
      }
      if (path.endsWith("/decisions") && !fresh)
        return new Response(JSON.stringify({ type: "urn:talentscout:problem:reauth-required", title: "Enter your password again to approve", status: 403 }), { status: 403 });
      return base(input, init);
    }) as typeof fetch;
    window.location.hash = `#/runs/${RUN_ID}`;
    render(<App fetcher={fetcher} />);
    fireEvent.click(await screen.findByLabelText("Approve"));
    fireEvent.click(screen.getByRole("button", { name: "Send decision" }));

    const pw = await screen.findByLabelText(/enter your password again/);
    expect(posted).toEqual([]);
    fireEvent.change(pw, { target: { value: "not it" } });
    fireEvent.click(screen.getByRole("button", { name: "Confirm and send" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Wrong password");

    fireEvent.change(screen.getByLabelText(/enter your password again/), { target: { value: "correct horse battery" } });
    fireEvent.click(screen.getByRole("button", { name: "Confirm and send" }));
    await waitFor(() => expect(screen.getByTestId("run-status")).toHaveTextContent("completed"));
    expect(posted).toEqual([{ decisions: [{ item: "escalation", decision: "approve", reason: "" }] }]);
    expect(reauths).toEqual(["not it", "correct horse battery"]);
  });
});
