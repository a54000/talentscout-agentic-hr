import { useEffect, useState } from "react";
import type { Api, RunView } from "./api";

type Waiting = RunView & { requirement: { title: string; client: string } };

/** TS-E3-07: runs waiting at the approval gate, oldest first. Recruiters decide on the run page. */
export function RunsWaiting({ api, open }: { api: Api; open: (runId: string) => void }) {
  const [items, setItems] = useState<Waiting[] | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    api.waitingRuns().then((r) => setItems(r.items), (e: Error) => setError(e.message));
  }, [api]);
  const decides = api.user?.role === "recruiter" || api.user?.role === "admin";

  return (
    <section className="card" aria-labelledby="runs-heading">
      <h2 id="runs-heading">Runs waiting for a decision</h2>
      {!decides && <p className="hint">Recruiters decide these; you can follow them.</p>}
      {error && <p role="alert" className="error">{error}</p>}
      {!items && !error && <p>Loading…</p>}
      {items && items.length === 0 && <p className="note">No runs are waiting.</p>}
      {items && items.length > 0 && (
        <table>
          <thead>
            <tr><th>Requirement</th><th>Waits for</th><th>Since</th><th /></tr>
          </thead>
          <tbody>
            {items.map((r) => (
              <tr key={r.runId}>
                <td>{r.requirement.title}<span className="hint"> · {r.requirement.client}</span></td>
                <td>{r.pendingApproval?.kind === "escalation" ? `Escalation: ${r.pendingApproval.escalation ?? ""}` : `Shortlist of ${r.pendingApproval?.qualified ?? 0}`}</td>
                <td>{new Date(r.createdAt).toLocaleString()}</td>
                <td><button type="button" className="link" onClick={() => open(r.runId)}>{decides ? "Decide" : "View"}</button></td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}
