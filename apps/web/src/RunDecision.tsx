import { type FormEvent, useState } from "react";
import type { Api, RunView } from "./api";

/** TS-E3-07: approve or reject what a run waits for (FR-AGT-8). A rejection needs a reason (BR-1). */
export function RunDecision({ api, run, onDecided }: { api: Api; run: RunView; onDecided: (r: RunView) => void }) {
  const [decision, setDecision] = useState<"approve" | "reject" | "">("");
  const [reason, setReason] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const kind = run.pendingApproval?.kind ?? "shortlist";
  const needsReason = decision === "reject" && reason.trim().length < 5;

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!decision || needsReason) return;
    setBusy(true);
    setError("");
    try {
      onDecided(await api.decideRun(run.runId, [{ item: kind, decision, reason: reason.trim() }]));
    } catch (err) {
      setError((err as Error).message);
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
      {error && <p role="alert" className="error">{error}</p>}
      <button type="submit" disabled={busy || !decision || needsReason}>{busy ? "Sending…" : "Send decision"}</button>
    </form>
  );
}
