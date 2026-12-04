import { type FormEvent, useState } from "react";
import { type Api, ApiError, REAUTH_REQUIRED, type RunView } from "./api";

/** TS-E3-07: approve or reject what a run waits for (FR-AGT-8). A rejection needs a reason (BR-1). */
export function RunDecision({ api, run, onDecided }: { api: Api; run: RunView; onDecided: (r: RunView) => void }) {
  const [decision, setDecision] = useState<"approve" | "reject" | "">("");
  const [reason, setReason] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  // TS-E5-06: when the password was entered more than 10 minutes ago, ask for it, then send.
  const [askPassword, setAskPassword] = useState(false);
  const [password, setPassword] = useState("");
  const kind = run.pendingApproval?.kind ?? "shortlist";
  const needsReason = decision === "reject" && reason.trim().length < 5;

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!decision || needsReason || (askPassword && !password)) return;
    setBusy(true);
    setError("");
    try {
      if (askPassword) {
        await api.reauth(password);
        setPassword("");
        setAskPassword(false);
      }
      onDecided(await api.decideRun(run.runId, [{ item: kind, decision, reason: reason.trim() }]));
    } catch (err) {
      if (err instanceof ApiError && err.type === REAUTH_REQUIRED) {
        setAskPassword(true);
        setError("");
      } else {
        setError((err as Error).message);
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="card" onSubmit={submit} aria-labelledby="decide-heading">
      <h3 id="decide-heading">Your decision</h3>
      <p>
        {kind === "escalation"
          ? `The run escalated: ${run.pendingApproval?.escalation ?? "objective not met"}.`
          : `The shortlist of ${run.pendingApproval?.qualified ?? 0} candidates is ready.`}
      </p>
      {kind === "escalation" && (run.pendingApproval?.options?.length ?? 0) > 0 && (
        <>
          <p>Options the agent cannot take on its own:</p>
          <ul aria-label="Escalation options">
            {run.pendingApproval?.options?.map((o) => <li key={o}>{o}</li>)}
          </ul>
        </>
      )}
      <fieldset>
        <legend>Decision</legend>
        <label><input type="radio" name="decision" value="approve" checked={decision === "approve"} onChange={() => setDecision("approve")} /> Approve</label>
        <label><input type="radio" name="decision" value="reject" checked={decision === "reject"} onChange={() => setDecision("reject")} /> Reject</label>
      </fieldset>
      <label>
        Reason {decision === "reject" ? "(required, at least 5 characters)" : "(optional)"}
        <textarea value={reason} onChange={(e) => setReason(e.target.value)} maxLength={500} rows={2} />
      </label>
      {needsReason && <p className="hint">A rejection needs a reason.</p>}
      {askPassword && (
        <label>
          For your security, enter your password again to send this decision
          <input type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />
        </label>
      )}
      {error && <p role="alert" className="error">{error}</p>}
      <button type="submit" disabled={busy || !decision || needsReason || (askPassword && !password)}>
        {busy ? "Sending…" : askPassword ? "Confirm and send" : "Send decision"}
      </button>
    </form>
  );
}
