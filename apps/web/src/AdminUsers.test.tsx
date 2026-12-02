import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { App } from "./App";

type U = { id: string; email: string; role: string; clientIds: string[]; atsTeamMemberId: number | null; disabled: boolean };

/** A fake admin API holding users in memory; records every write. */
function fakeApi(role = "admin") {
  const users: U[] = [{ id: "u0", email: "admin@example.com", role: "admin", clientIds: [], atsTeamMemberId: null, disabled: false }];
  const writes: { method: string; path: string; body: Record<string, unknown> }[] = [];
  const fetcher = (async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const path = new URL(String(input), "http://x").pathname.replace("/api/v1", "");
    const method = init.method ?? "GET";
    const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
    if (path === "/health") return json({ status: "ok" });
    if (path === "/auth/refresh") return json({ accessToken: "t", user: { id: "u0", email: "admin@example.com", role } });
    if (path === "/admin/users" && method === "GET") return json({ users });
    if (path === "/admin/ats-team") return json({ members: [{ id: 12, name: "Asha (synthetic)", role: "Recruiter" }] });
    if (path === "/admin/clients") return json({ clients: ["Fictional Bank", "Other Client"] });
    if (path === "/admin/users" && method === "POST") {
      const body = JSON.parse(String(init.body));
      writes.push({ method, path, body });
      users.push({ id: `u${users.length}`, disabled: false, ...body });
      return json({ user: users.at(-1) }, 201);
    }
    if (path.startsWith("/admin/users/") && method === "PATCH") {
      const body = JSON.parse(String(init.body));
      writes.push({ method, path, body });
      const u = users.find((x) => x.id === path.split("/").pop())!;
      // Only the fields the screen may change (no mass assignment, even in a fake).
      if (typeof body.role === "string") u.role = body.role;
      if (Array.isArray(body.clientIds)) u.clientIds = body.clientIds;
      if (body.atsTeamMemberId !== undefined) u.atsTeamMemberId = body.atsTeamMemberId;
      if (typeof body.disabled === "boolean") u.disabled = body.disabled;
      return json({ user: u });
    }
    return json({}, 404);
  }) as typeof fetch;
  return { fetcher, writes };
}

beforeEach(() => {
  window.location.hash = "#/users";
});

describe("admin users screen (TS-E1-11)", () => {
  it("adds a recruiter by picking their ATS team member, and a lead by picking clients", async () => {
    const { fetcher, writes } = fakeApi();
    render(<App fetcher={fetcher} />);
    fireEvent.click(await screen.findByRole("button", { name: "Add user" }));
    const form = screen.getByRole("form", { name: "Add user" });
    fireEvent.change(within(form).getByLabelText("Email"), { target: { value: "asha@example.com" } });
    fireEvent.change(within(form).getByLabelText(/First password/), { target: { value: "a long enough password" } });
    const create = within(form).getByRole("button", { name: "Create user" });
    expect(create).toBeDisabled(); // a recruiter needs their team member
    fireEvent.change(within(form).getByLabelText("ATS team member"), { target: { value: "12" } });
    fireEvent.click(create);
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("asha@example.com can now sign in"));
    expect(writes[0]?.body).toEqual({ email: "asha@example.com", password: "a long enough password", role: "recruiter",
      atsTeamMemberId: 12, clientIds: [] }); // prettier-ignore
    expect(screen.getByText("asha@example.com").closest("tr")).toHaveTextContent("Asha (synthetic)");

    fireEvent.click(screen.getByRole("button", { name: "Add user" }));
    const lead = screen.getByRole("form", { name: "Add user" });
    fireEvent.change(within(lead).getByLabelText("Email"), { target: { value: "lead@example.com" } });
    fireEvent.change(within(lead).getByLabelText("Role"), { target: { value: "delivery_lead" } });
    fireEvent.change(within(lead).getByLabelText(/First password/), { target: { value: "a long enough password" } });
    fireEvent.click(within(lead).getByLabelText("Fictional Bank"));
    fireEvent.click(within(lead).getByRole("button", { name: "Create user" }));
    await waitFor(() => expect(writes).toHaveLength(2));
    expect(writes[1]?.body).toMatchObject({ role: "delivery_lead", clientIds: ["Fictional Bank"], atsTeamMemberId: null });
  });

  it("disables a user (not yourself) and resets a password from Edit", async () => {
    const { fetcher, writes } = fakeApi();
    render(<App fetcher={fetcher} />);
    const self = (await screen.findByText("admin@example.com")).closest("tr")!;
    expect(within(self).queryByRole("button", { name: "Disable" })).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Add user" }));
    const form = screen.getByRole("form", { name: "Add user" });
    fireEvent.change(within(form).getByLabelText("Email"), { target: { value: "rec@example.com" } });
    fireEvent.change(within(form).getByLabelText("ATS team member"), { target: { value: "12" } });
    fireEvent.change(within(form).getByLabelText(/First password/), { target: { value: "a long enough password" } });
    fireEvent.click(within(form).getByRole("button", { name: "Create user" }));
    const row = (await screen.findByText("rec@example.com")).closest("tr")!;
    fireEvent.click(within(row).getByRole("button", { name: "Disable" }));
    await waitFor(() => expect(writes.at(-1)?.body).toEqual({ disabled: true }));

    fireEvent.click(within(row).getByRole("button", { name: "Edit" }));
    const edit = screen.getByRole("form", { name: "Edit user" });
    fireEvent.change(within(edit).getByLabelText(/New password/), { target: { value: "a brand new password" } });
    fireEvent.click(within(edit).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(writes.at(-1)?.body).toMatchObject({ password: "a brand new password", atsTeamMemberId: 12 }));
  });

  it("is not offered to other roles", async () => {
    const { fetcher } = fakeApi("delivery_lead");
    render(<App fetcher={fetcher} />);
    await screen.findByRole("navigation", { name: "Sections" });
    expect(screen.queryByRole("button", { name: "Users" })).toBeNull();
    expect(screen.queryByRole("heading", { name: "Users" })).toBeNull();
  });
});
