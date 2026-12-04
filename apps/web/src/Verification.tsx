import { useCallback, useEffect, useState } from "react";
import { type Api, ApiError, REAUTH_REQUIRED, type VerificationBatch, type VerificationResult } from "./api";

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
          <p className="hint">Approving does not send yet: sending follows the approval, within 30 emails an hour. Approving also allows one reminder to candidates who have not replied after 72 hours.</p>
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

const OUTCOME: Record<string, string> = {
  confirmed: "Confirmed", not_contacted: "Says nobody contacted them", wrong_role: "Contacted about another role",
  details_mismatch: "Details differ", unknown: "Unclear reply", no_response: "No response", unreachable: "Email bounced",
}; // prettier-ignore
const FIELD: Record<string, string> = { ctc: "Current CTC", ectc: "Expected CTC", notice: "Notice period" };
const lpa = (v: number | null | undefined) => (typeof v === "number" ? `${v} LPA` : "not given");

/** TS-E8-07 (FR-VER-11, BR-11): the lead sees what the email asked, what the candidate replied and
 * what differs, side by side, and records a decision with a reason. Nothing else happens. */
export function VerificationResults({ api }: { api: Api }) {
  const [items, setItems] = useState<VerificationResult[] | null>(null);
  const [all, setAll] = useState(false);
  const [error, setError] = useState("");
  const load = useCallback(
    () => api.verificationResults(all).then((r) => setItems(r.items), (e: Error) => setError(e.message)),
    [api, all],
  );
  useEffect(() => {
    load();
  }, [load]);

  return (
    <section className="card" aria-labelledby="results-heading">
      <h2 id="results-heading">Verification results</h2>
      <p className="hint">
        Candidates' answers compared with what the recruiter entered. A decision is your record only: it changes no score and
        sends nothing to anyone.
      </p>
      <label className="inline">
        <input type="checkbox" checked={all} onChange={(e) => setAll(e.target.checked)} /> Show every outcome, not only those for you
      </label>
      {error && <p role="alert" className="error">{error}</p>}
      {items && items.length === 0 && <p className="note">Nothing waiting for you.</p>}
      <ol className="verify-results">
        {(items ?? []).map((r) => <ResultItem key={r.messageId} api={api} r={r} onSaved={load} />)}
      </ol>
    </section>
  );
}

function ResultItem({ api, r, onSaved }: { api: Api; r: VerificationResult; onSaved: () => void }) {
  const [decision, setDecision] = useState<"issue_confirmed" | "no_issue" | "">("");
  const [reason, setReason] = useState("");
  const [error, setError] = useState("");
  const e = r.entered;
  async function save() {
    setError("");
    try {
      await api.decideVerification(r.messageId, decision as "issue_confirmed" | "no_issue", reason);
      onSaved();
    } catch (err) {
      setError((err as Error).message);
    }
  }
  return (
    <li data-outcome={r.outcome}>
      <h3>
        {OUTCOME[r.outcome] ?? r.outcome} <span className="hint">· {r.submissionRef} · recruiter {r.ownerKey ?? "unknown"} · {r.to}</span>
      </h3>
      <div className="side-by-side">
        <div>
          <h4>What the recruiter entered (in the email)</h4>
          <dl>
            <dt>Role</dt><dd>{e.role ?? "not given"}{e.client ? ` with ${e.client}` : ""}</dd>
            <dt>Current CTC</dt><dd>{lpa(e.ctcLpa)}</dd>
            <dt>Expected CTC</dt><dd>{lpa(e.ectcLpa)}</dd>
            <dt>Notice</dt><dd>{e.servingNotice ? "serving notice" : typeof e.noticeDays === "number" ? `${e.noticeDays} days` : "not given"}</dd>
          </dl>
          <details><summary>The email</summary><pre className="email-body">{r.body}</pre></details>
        </div>
        <div>
          <h4>What the candidate replied</h4>
          {r.reply ? (
            <>
              <pre className="email-body" data-testid="reply-text">{r.reply.text || "(no text)"}</pre>
              {!r.reply.fromCandidate && <p className="warn">Sent from a different address than the one we wrote to.</p>}
              {r.reply.confidence === "low" && <p className="warn">The reply was hard to read: please check it yourself.</p>}
            </>
          ) : (
            <p className="note">{r.outcome === "unreachable" ? "The email bounced." : "No reply" + (r.followUpSentAt ? ", also after the reminder." : ".")}</p>
          )}
        </div>
      </div>
      {r.reply && r.reply.mismatches.length > 0 && (
        <table>
          <thead><tr><th>Detail</th><th>Entered</th><th>Candidate says</th><th>In their words</th></tr></thead>
          <tbody>
            {r.reply.mismatches.map((m) => (
              <tr key={m.field}><td>{FIELD[m.field] ?? m.field}</td><td>{m.entered}</td><td>{m.said}</td><td>“{m.quote}”</td></tr>
            ))}
          </tbody>
        </table>
      )}
      {r.decision ? (
        <p className="note" data-testid="decision">
          Decided: <strong>{r.decision.decision === "issue_confirmed" ? "issue confirmed" : "no issue"}</strong> — {r.decision.reason}
        </p>
      ) : (
        <fieldset>
          <legend>Your decision</legend>
          <label className="inline"><input type="radio" name={`d-${r.messageId}`} checked={decision === "issue_confirmed"} onChange={() => setDecision("issue_confirmed")} /> Issue confirmed</label>{" "}
          <label className="inline"><input type="radio" name={`d-${r.messageId}`} checked={decision === "no_issue"} onChange={() => setDecision("no_issue")} /> No issue</label>
          <label>
            Reason (required)
            <textarea value={reason} onChange={(ev) => setReason(ev.target.value)} rows={2} />
          </label>
          {error && <p role="alert" className="error">{error}</p>}
          <button type="button" onClick={save} disabled={!decision || reason.trim().length < 10}>Save decision</button>
        </fieldset>
      )}
    </li>
  );
}
