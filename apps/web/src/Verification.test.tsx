import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { App } from "./App";
import { lastMonday } from "./Verification";

const ID = "vb_20261207_0a1b2c3d";
const MSG = { messageId: "vm_1", submissionRef: "ats:1", reason: "flagged", to: "person1@example.com", status: "draft",
  subject: "Your application for AWS Cloud Architect with Fictional Bank (ref ABC12345)",
  body: "Dear Synthetic,\n\nThis is HR Guru.\n\nIf you do not want to hear from us again, reply STOP." }; // prettier-ignore

const RESULT = {
  messageId: "vm_0000000000000001", batchId: ID, submissionRef: "ats:1", requirementRef: "ats:7", ownerKey: "tm:12",
  reason: "flagged", outcome: "details_mismatch", toLead: true, to: "person1@example.com", subject: "s", body: "Dear Synthetic",
  entered: { role: "AWS Cloud Architect", client: "Fictional Bank", ctcLpa: 38, ectcLpa: 46, noticeDays: 30, servingNotice: false },
  sentAt: null, followUpSentAt: null,
  reply: { receivedAt: "2026-12-09T10:00:00Z", text: "Yes, but my notice is 60 days.", fromCandidate: true,
    mismatches: [{ field: "notice", entered: 30, said: 60, quote: "my notice is 60 days" }], interested: "unknown", confidence: "high" },
  decision: null,
}; // prettier-ignore

function fakeApi(role: string) {
  let batch: Record<string, unknown> = { batchId: ID, weekStart: "2026-12-07", status: "draft", createdAt: "2026-12-08T09:00:00Z",
    counts: { messages: 1, flagged: 1, sample: 0, leftOut: { beforeGoLive: 0, noEmail: 2, optedOut: 1, erased: 0 } }, messages: [MSG] }; // prettier-ignore
  const posts: string[] = [];
  const decisions: string[] = [];
  let results: Record<string, unknown>[] = [RESULT];
  let fresh = false;
  const fetcher = (async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const path = new URL(String(input), "http://x").pathname.replace("/api/v1", "");
    const method = init.method ?? "GET";
    const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
    if (path === "/health") return json({ status: "ok" });
    if (path === "/auth/refresh") return json({ accessToken: "t", user: { id: "u", email: "x@example.com", role } });
    if (path === "/auth/reauth") {
      fresh = true;
      return json({ accessToken: "fresh", expiresIn: 900 });
    }
    if (path === "/verification/batches" && method === "POST") {
      posts.push(String(init.body));
      return json(batch, 201);
    }
    if (path === "/verification/batches") return json({ items: [batch] });
    if (path === `/verification/batches/${ID}/approve`) {
      if (!fresh) return json({ type: "urn:talentscout:problem:reauth-required", title: "Enter your password again", status: 403 }, 403);
      batch = { ...batch, status: "approved", messages: [{ ...MSG, status: "approved" }] };
      return json(batch);
    }
    if (path === `/verification/batches/${ID}`) return json(batch);
    if (path === "/verification/results") return json({ items: results });
    if (path === "/verification/messages/vm_0000000000000001/decision") {
      decisions.push(String(init.body));
      results = results.map((r) => ({ ...r, decision: { ...JSON.parse(String(init.body)), decidedBy: "u", at: "2026-12-10T09:00:00Z" } }));
      return json(results[0]!.decision);
    }
    return json({}, 404);
  }) as typeof fetch;
  return { fetcher, posts, decisions };
}

beforeEach(() => {
  window.location.hash = "#/verification";
});

describe("verification batches (TS-E8-03)", () => {
  it("a lead drafts a week's batch, reads every email and approves it after re-entering the password", async () => {
    const { fetcher, posts } = fakeApi("delivery_lead");
    render(<App fetcher={fetcher} />);
    fireEvent.change(await screen.findByLabelText(/Week starting/), { target: { value: "2026-12-07" } });
    fireEvent.click(screen.getByRole("button", { name: "Draft batch" }));
    await waitFor(() => expect(posts).toEqual([JSON.stringify({ weekStart: "2026-12-07" })]));
    expect(await screen.findByText(/left out: 2 no email, 1 opted out/)).toBeInTheDocument();
    expect(screen.getByText(/person1@example.com/)).toBeInTheDocument();
    expect(screen.getByText(/reply STOP/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Approve 1 emails" }));
    fireEvent.change(await screen.findByLabelText(/enter your password again to approve/), { target: { value: "pw-1234567890" } });
    fireEvent.click(screen.getByRole("button", { name: "Confirm and approve" }));
    await waitFor(() => expect(screen.getByTestId("batch-status")).toHaveTextContent("approved"));
    expect(screen.queryByRole("button", { name: /Approve/ })).toBeNull();
  });

  it("a lead sees the entry and the reply side by side and records a decision with a reason (TS-E8-07)", async () => {
    const { fetcher, decisions } = fakeApi("delivery_lead");
    render(<App fetcher={fetcher} />);
    expect(await screen.findByText("Details differ")).toBeInTheDocument();
    expect(screen.getByText("30 days")).toBeInTheDocument();
    expect(screen.getByTestId("reply-text")).toHaveTextContent("my notice is 60 days");
    expect(screen.getByText("“my notice is 60 days”")).toBeInTheDocument();
    const save = screen.getByRole("button", { name: "Save decision" });
    fireEvent.click(screen.getByLabelText(/Issue confirmed/));
    fireEvent.change(screen.getByLabelText(/Reason/), { target: { value: "short" } });
    expect(save).toBeDisabled(); // a reason is required
    fireEvent.change(screen.getByLabelText(/Reason/), { target: { value: "Candidate gave 60 days; recruiter to update" } });
    fireEvent.click(save);
    await waitFor(() => expect(screen.getByTestId("decision")).toHaveTextContent("issue confirmed"));
    expect(decisions).toEqual([JSON.stringify({ decision: "issue_confirmed", reason: "Candidate gave 60 days; recruiter to update" })]);
  });

  it("is not shown to recruiters", async () => {
    window.location.hash = "#/requirements";
    const { fetcher } = fakeApi("recruiter");
    render(<App fetcher={fetcher} />);
    await screen.findByRole("navigation", { name: "Sections" });
    expect(screen.queryByRole("button", { name: "Verification" })).toBeNull();
  });

  it("last week's Monday", () => {
    expect(lastMonday(new Date(2026, 11, 10))).toBe("2026-11-30"); // a Thursday -> Monday of the week before
    expect(lastMonday(new Date(2026, 11, 7))).toBe("2026-11-30"); // a Monday -> the Monday before
  });
});
