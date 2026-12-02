import { useEffect, useState } from "react";
import type { Api, ScoreRow } from "./api";

const pct = (r: number) => `${Math.round(r * 100)}%`;

/** TS-E7-05 / FR-AUD-9: per recruiter, per week or month. For coaching only; no automatic action (BR-9). */
export function Scorecard({ api }: { api: Api }) {
  const [by, setBy] = useState<"week" | "month">("week");
  const [rows, setRows] = useState<ScoreRow[] | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    api.scorecard(by).then((d) => (setRows(d.rows), setError("")), (e: Error) => setError(e.message));
  }, [api, by]);
  return (
    <section className="card" aria-labelledby="score-heading">
      <h2 id="score-heading">{api.user?.role === "recruiter" ? "My scorecard" : "Recruiter scorecards"}</h2>
      <p className="note">For review and coaching only. Submissions from before the audit went live are not counted.</p>
      <div className="filters">
        <select aria-label="Period" value={by} onChange={(e) => setBy(e.target.value as "week" | "month")}>
          <option value="week">By week</option>
          <option value="month">By month</option>
        </select>
      </div>
      {error && <p role="alert" className="error">{error}</p>}
      {rows && rows.length === 0 && <p className="note">No audited submissions yet.</p>}
      {rows && rows.length > 0 && (
        <table>
          <thead>
            <tr><th>Recruiter</th><th>Period</th><th className="num">Submissions</th><th className="num">Avg score</th>
              <th className="num">Mismatch</th><th className="num">Duplicate</th><th className="num">No CV</th><th className="num">Confirmed flags</th></tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={`${r.recruiterKey}-${r.period}`}>
                <td>{r.recruiter}{r.attributedTo === "uploader" && <span className="hint"> (uploads with no sourcer)</span>}</td><td>{r.period}</td><td className="num">{r.submissions}</td>
                <td className="num">{r.averageScore ?? "–"}</td><td className="num">{pct(r.mismatchRate)}</td>
                <td className="num">{pct(r.duplicateRate)}</td><td className="num">{pct(r.missingCvRate)}</td>
                <td className="num">{r.confirmedFlags}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}
