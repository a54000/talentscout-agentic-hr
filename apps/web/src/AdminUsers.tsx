import { type FormEvent, useCallback, useEffect, useState } from "react";
import { type Api, ApiError, type ManagedUser, type User, type UserChanges } from "./api";

type Member = { id: number; name: string; role: string };
const ROLE_LABEL: Record<User["role"], string> = { recruiter: "Recruiter", delivery_lead: "Delivery lead", admin: "Admin" };

interface Draft {
  id: string | null; // null: a new user
  email: string;
  role: User["role"];
  atsTeamMemberId: number | null;
  clientIds: string[];
  password: string;
}
const EMPTY: Draft = { id: null, email: "", role: "recruiter", atsTeamMemberId: null, clientIds: [], password: "" };

/** TS-E1-11: add and manage recruiters, delivery leads and admins. Admin only (FR-AUTH-2). */
export function AdminUsers({ api }: { api: Api }) {
  const [users, setUsers] = useState<ManagedUser[] | null>(null);
  const [team, setTeam] = useState<Member[]>([]);
  const [clients, setClients] = useState<string[]>([]);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");

  const load = useCallback(() => {
    api.users().then((r) => setUsers(r.users), (e: Error) => setError(e.message));
  }, [api]);
  useEffect(() => {
    load();
    api.atsTeam().then((r) => setTeam(r.members), () => undefined);
    api.clients().then((r) => setClients(r.clients), () => undefined);
  }, [api, load]);

  const memberName = (id: number | null) => (id === null ? "" : (team.find((m) => m.id === id)?.name ?? `Team member ${id}`));
  const scope = (u: ManagedUser) =>
    u.role === "recruiter"
      ? memberName(u.atsTeamMemberId) || "no team member"
      : u.role === "delivery_lead"
        ? u.clientIds.join(", ") || "no clients"
        : "everything";

  async function change(u: ManagedUser, changes: UserChanges, done: string) {
    setError("");
    try {
      await api.updateUser(u.id, changes);
      setMessage(done);
      load();
    } catch (e) {
      setError((e as Error).message);
    }
  }

  async function save(e: FormEvent) {
    e.preventDefault();
    if (!draft) return;
    setError("");
    const scopeFields = {
      atsTeamMemberId: draft.role === "recruiter" ? draft.atsTeamMemberId : null,
      clientIds: draft.role === "delivery_lead" ? draft.clientIds : [],
    };
    try {
      if (draft.id === null) {
        await api.createUser({ email: draft.email.trim(), password: draft.password, role: draft.role, ...scopeFields });
        setMessage(`${draft.email.trim()} can now sign in. Give them their first password in person or by phone.`);
      } else {
        await api.updateUser(draft.id, { role: draft.role, ...scopeFields, ...(draft.password ? { password: draft.password } : {}) });
        setMessage(`${draft.email} updated and signed out everywhere.`);
      }
      setDraft(null);
      load();
    } catch (err) {
      const fields = err instanceof ApiError && err.fields.length ? `: ${err.fields.map((f) => `${f.field} ${f.message}`).join("; ")}` : "";
      setError(`${(err as Error).message}${fields}`);
    }
  }

  const invalid =
    !!draft &&
    ((draft.id === null && (!draft.email.includes("@") || draft.password.length < 12)) ||
      (draft.id !== null && draft.password !== "" && draft.password.length < 12) ||
      (draft.role === "recruiter" && draft.atsTeamMemberId === null) ||
      (draft.role === "delivery_lead" && draft.clientIds.length === 0));

  const edit = (u: ManagedUser) => {
    setDraft({ id: u.id, email: u.email, role: u.role, atsTeamMemberId: u.atsTeamMemberId, clientIds: u.clientIds, password: "" });
    setMessage("");
  };

  return (
    <section className="card" aria-labelledby="users-heading">
      <h2 id="users-heading">Users</h2>
      <p className="hint">
        A recruiter sees what they sourced (their ATS team member). A delivery lead sees their clients. Changing a user signs them out
        everywhere.
      </p>
      {message && <p role="status" className="ok">{message}</p>}
      {error && <p role="alert" className="error">{error}</p>}
      {!draft && (
        <button type="button" onClick={() => { setDraft({ ...EMPTY }); setMessage(""); }}>
          Add user
        </button>
      )}

      {draft && (
        <form onSubmit={save} aria-label={draft.id ? "Edit user" : "Add user"} className="user-form">
          <label>
            Email
            <input type="email" value={draft.email} disabled={draft.id !== null} onChange={(e) => setDraft({ ...draft, email: e.target.value })} />
          </label>
          <label>
            Role
            <select value={draft.role} onChange={(e) => setDraft({ ...draft, role: e.target.value as User["role"] })}>
              {(Object.keys(ROLE_LABEL) as User["role"][]).map((r) => (
                <option key={r} value={r}>{ROLE_LABEL[r]}</option>
              ))}
            </select>
          </label>
          {draft.role === "recruiter" && (
            <label>
              ATS team member
              <select
                value={draft.atsTeamMemberId ?? ""}
                onChange={(e) => setDraft({ ...draft, atsTeamMemberId: e.target.value ? Number(e.target.value) : null })}
              >
                <option value="">Choose…</option>
                {team.map((m) => (
                  <option key={m.id} value={m.id}>{m.name}{m.role ? ` (${m.role})` : ""}</option>
                ))}
              </select>
              {team.length === 0 && <span className="hint">No ATS team synced yet (runbook J1a).</span>}
            </label>
          )}
          {draft.role === "delivery_lead" && (
            <fieldset className="client-picks">
              <legend>Clients</legend>
              {clients.map((c) => (
                <label key={c} className="inline">
                  <input
                    type="checkbox"
                    checked={draft.clientIds.includes(c)}
                    onChange={(e) =>
                      setDraft({ ...draft, clientIds: e.target.checked ? [...draft.clientIds, c] : draft.clientIds.filter((x) => x !== c) })
                    }
                  />
                  {c}
                </label>
              ))}
              {clients.length === 0 && <span className="hint">No clients with requirements yet.</span>}
            </fieldset>
          )}
          <label>
            {draft.id ? "New password (leave empty to keep)" : "First password (12+ characters)"}
            <input type="password" autoComplete="new-password" value={draft.password} onChange={(e) => setDraft({ ...draft, password: e.target.value })} />
          </label>
          <button type="submit" disabled={invalid}>{draft.id ? "Save" : "Create user"}</button>{" "}
          <button type="button" className="link" onClick={() => setDraft(null)}>Cancel</button>
        </form>
      )}

      {users && (
        <table>
          <thead>
            <tr><th>Email</th><th>Role</th><th>Sees</th><th>Status</th><th /></tr>
          </thead>
          <tbody>
            {users.map((u) => (
              <tr key={u.id}>
                <td>{u.email}</td>
                <td>{ROLE_LABEL[u.role]}</td>
                <td>{scope(u)}</td>
                <td>{u.disabled ? "Disabled" : "Active"}</td>
                <td>
                  <button type="button" className="link" onClick={() => edit(u)}>Edit</button>{" "}
                  {u.id !== api.user?.id && (
                    <button
                      type="button"
                      className="link"
                      onClick={() => change(u, { disabled: !u.disabled }, `${u.email} ${u.disabled ? "enabled" : "disabled and signed out"}.`)}
                    >
                      {u.disabled ? "Enable" : "Disable"}
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}
