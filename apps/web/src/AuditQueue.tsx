import { useEffect, useState } from "react";
import type { Api, AuditRow } from "./api";

const STATUS: Record<AuditRow["status"], string> = {
  invalid_no_cv: "No CV", incomplete: "Incomplete", flagged: "Flagged", clean: "Clean",
}; // prettier-ignore

/** TS-E7-05: flagged submissions for the lead (a recruiter sees only their own). */
export function AuditQueue({ api, open }: { api: Api; open: (id: number) => void }) {
  const [state, setState] = useState<"open" | "decided" | "all">("open");
  const [data, setData] = useState<{ items: AuditRow[]; total: number } | null>(null);
  const [lost, setLost] = useState<Awaited<ReturnType<Api["cleanup"]>> | null>(null);
  const [error, setError] = useState("");
  const isLead = api.user?.role !== "recruiter";

  useEffect(() => {
    api.auditQueue(state).then((d) => (setData(d), setError("")), (e: Error) => setError(e.message));
  }, [api, state]);
  useEffect(() => {
    if (isLead) api.cleanup().then(setLost, () => setLost(null));
  }, [api, isLead]);

  return (
    <section className="card" aria-labelledby="queue-heading">
      <h2 id="queue-heading">{isLead ? "Review queue" : "My flagged submissions"}</h2>
      <p className="note">
        Submissions the audit flagged: score below the review threshold, a mismatch with the CV, a duplicate or no CV.
        Every flag shows its evidence; a lead accepts or overrides it with a reason.
      </p>
      <div className="filters">
        <select aria-label="Show" value={state} onChange={(e) => setState(e.target.value as typeof state)}>
          <option value="open">To review</option>
          <option value="decided">Reviewed</option>
          <option value="all">All</option>
        </select>
      </div>
      {error && <p role="alert" className="error">{error}</p>}
      {data && data.items.length === 0 && <p className="note">Nothing to review.</p>}
      {data && data.items.length > 0 && (
        <table>
          <thead>
            <tr><th>Candidate</th><th>Requirement</th><th>Recruiter</th><th>Status</th><th className="num">Score</th><th>Flags</th></tr>
          </thead>
          <tbody>
            {data.items.map((r) => (
              <tr key={r.id}>
                <td><button type="button" className="link" onClick={() => open(r.id)}>{r.candidateName || `Submission ${r.id}`}</button></td>
                <td>{r.requirementTitle}<span className="hint"> · {r.client}</span></td>
                <td>{r.recruiter}{r.attributedTo === "uploader" && <span className="hint"> (uploader: no sourcer in the ATS)</span>}</td>
                <td>{STATUS[r.status]}</td>
                <td className="num">{r.score ?? "–"}</td>
                <td>{r.flags.join(", ")}{r.openFlags > 0 && <span className="hint"> · {r.openFlags} to decide</span>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {isLead && lost && lost.total > 0 && (
        <details className="note">
          <summary>
            {lost.total} older submissions without a CV, from before the audit went live (not in this queue or the scorecards):{" "}
            {lost.byReason.file_lost} lost with the old server, {lost.byReason.never_attached} never attached
          </summary>
          <ul>{Object.entries(lost.byRecruiter).sort((a, b) => b[1] - a[1]).map(([r, n]) => <li key={r}>{r}: {n}</li>)}</ul>
        </details>
      )}
    </section>
  );
}
