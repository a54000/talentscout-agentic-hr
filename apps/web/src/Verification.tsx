import { useCallback, useEffect, useState } from "react";
import { type Api, ApiError, REAUTH_REQUIRED, type VerificationBatch } from "./api";

/** Monday of last week: the week a batch normally covers. */
export function lastMonday(today = new Date()): string {
  const d = new Date(Date.UTC(today.getFullYear(), today.getMonth(), today.getDate()));
  d.setUTCDate(d.getUTCDate() - ((d.getUTCDay() + 6) % 7) - 7);
  return d.toISOString().slice(0, 10);
}

const LEFT_OUT: Record<string, string> = { beforeGoLive: "before go-live", noEmail: "no email", optedOut: "opted out", erased: "erased" };

/** TS-E8-03: weekly verification batches. Drafting sends nothing; a lead reviews every email and approves. */
export function VerificationList({ api, open }: { api: Api; open: (batchId: string) => void }) {
  const [items, setItems] = useState<VerificationBatch[] | null>(null);
  const [week, setWeek] = useState(lastMonday());
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    api.batches().then((r) => setItems(r.items), (e: Error) => setError(e.message));
  }, [api]);

  async function draft() {
    setBusy(true);
    setError("");
    try {
      open((await api.draftBatch(week)).batchId);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card" aria-labelledby="verify-heading">
      <h2 id="verify-heading">Candidate verification</h2>
      <p className="hint">Each week: every submission the audit flagged, plus a 20% random sample per recruiter. Nothing is sent until you approve.</p>
      <p>
        <label className="inline">
          Week starting (Monday)
          <input type="date" value={week} onChange={(e) => setWeek(e.target.value)} />
        </label>{" "}
        <button type="button" onClick={draft} disabled={busy}>{busy ? "Drafting…" : "Draft batch"}</button>
      </p>
      {error && <p role="alert" className="error">{error}</p>}
      {items && items.length === 0 && <p className="note">No batches yet.</p>}
      {items && items.length > 0 && (
        <table>
          <thead><tr><th>Week</th><th>Status</th><th className="num">Emails</th><th /></tr></thead>
          <tbody>
            {items.map((b) => (
              <tr key={b.batchId}>
                <td>{b.weekStart}</td><td>{b.status}</td><td className="num">{b.counts.messages}</td>
                <td><button type="button" className="link" onClick={() => open(b.batchId)}>Open</button></td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}

export function VerificationBatchView({ api, batchId, back }: { api: Api; batchId: string; back: () => void }) {
  const [b, setB] = useState<VerificationBatch | null>(null);
  const [error, setError] = useState("");
  const [askPassword, setAskPassword] = useState(false);
  const [password, setPassword] = useState("");
  const load = useCallback(() => api.batch(batchId).then(setB, (e: Error) => setError(e.message)), [api, batchId]);
  useEffect(() => {
    load();
  }, [load]);

  async function approve() {
    setError("");
    try {
      if (askPassword) {
        await api.reauth(password);
        setPassword("");
        setAskPassword(false);
      }
      setB({ ...(await api.approveBatch(batchId)), messages: b?.messages });
      await load();
    } catch (e) {
      if (e instanceof ApiError && e.type === REAUTH_REQUIRED) setAskPassword(true);
      else setError((e as Error).message);
    }
  }

  if (!b) return <section className="card">{error ? <p role="alert" className="error">{error}</p> : <p>Loading…</p>}</section>;
  const left = Object.entries(b.counts.leftOut).filter(([, n]) => n > 0);
  return (
    <section className="card" aria-labelledby="batch-heading">
      <button type="button" className="link" onClick={back}>← All batches</button>
      <h2 id="batch-heading">Verification, week of {b.weekStart}</h2>
      <p className="note">
        Status <strong data-testid="batch-status">{b.status}</strong> · {b.counts.messages} emails ({b.counts.flagged} flagged, {b.counts.sample} sampled)
        {left.length > 0 && <> · left out: {left.map(([k, n]) => `${n} ${LEFT_OUT[k] ?? k}`).join(", ")}</>}
      </p>
      {error && <p role="alert" className="error">{error}</p>}
      {b.status === "draft" && (
        <div>
          {askPassword && (
            <label>
              For your security, enter your password again to approve
              <input type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />
            </label>
          )}
          <button type="button" onClick={approve} disabled={(b.messages ?? []).length === 0 || (askPassword && !password)}>
            {askPassword ? "Confirm and approve" : `Approve ${b.counts.messages} emails`}
          </button>
          <p className="hint">Approving does not send yet: sending follows the approval, within 30 emails an hour.</p>
        </div>
      )}
      <ol className="batch-messages">
        {(b.messages ?? []).map((m) => (
          <li key={m.messageId}>
            <details>
              <summary><strong>{m.subject}</strong> <span className="hint">· {m.to} · {m.reason}</span></summary>
              <pre className="email-body">{m.body}</pre>
            </details>
          </li>
        ))}
      </ol>
    </section>
  );
}
