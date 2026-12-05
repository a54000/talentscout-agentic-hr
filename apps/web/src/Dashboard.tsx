import { useEffect, useState } from "react";
import type { Api, DashboardRun, DashboardSummary, RunIntegrity } from "./api";

const pct = (r: number | null) => (r === null ? "–" : `${Math.round(r * 100)}%`);
const usd = (n: number) => `$${n.toFixed(n < 1 ? 4 : 2)}`;
const secs = (s: number | null) => (s === null ? "–" : s < 90 ? `${Math.round(s)}s` : `${(s / 60).toFixed(1)}m`);
const words = (k: string) => k.split("_").join(" ");
const isoDay = (d: Date) => d.toISOString().slice(0, 10);
const daysAgo = (n: number) => isoDay(new Date(Date.now() - n * 86_400_000));

/** TS-E6-03 (FR-DASH-1/2): what the agents did and what it would cost. Counts and ids only. */
export function Dashboard({ api, open }: { api: Api; open: (runId: string) => void }) {
  const [from, setFrom] = useState(daysAgo(14));
  const [to, setTo] = useState(daysAgo(-1));
  const [data, setData] = useState<{ summary: DashboardSummary; runs: DashboardRun[] } | null>(null);
  const [error, setError] = useState("");
  const [checks, setChecks] = useState<Record<string, RunIntegrity | string>>({});
  useEffect(() => {
    api.agentMetrics(from, to).then((d) => (setData(d), setError("")), (e: Error) => setError(e.message));
  }, [api, from, to]);
  const check = (runId: string) =>
    api.runIntegrity(runId).then(
      (r) => setChecks((c) => ({ ...c, [runId]: r })),
      (e: Error) => setChecks((c) => ({ ...c, [runId]: e.message })),
    );
  const s = data?.summary;
  const kpis: [string, string, string?][] = s
    ? [
        ["Runs", String(s.runs)],
        ["Completion rate", pct(s.completionRate), "reached the shortlist, of runs that ended"],
        ["Acceptance rate", pct(s.acceptanceRate), `${s.decisions.approved} approved, ${s.decisions.rejected} rejected`],
        ["Evidence accuracy", pct(s.evidenceAccuracy), `${s.evidence.supported} of ${s.evidence.claims} skill claims hold`],
        ["Escalations", String(s.escalations)],
        ["Guardrail blocks", String(s.guardrailBlocks),
          Object.entries(s.guardrailBlocksByReason).map(([k, v]) => `${words(k)}: ${v}`).join(", ")],
        ["Replans", String(s.replans)],
        ["Tokens", s.tokens.toLocaleString("en-IN"), `notional ${usd(s.notionalCostUsd)}`],
        ["Median duration", secs(s.medianDurationSeconds)],
        ["Pitch exports", String(s.pitch.exports), `${s.pitch.blocked} blocked`],
      ]
    : [];
  return (
    <section className="card" aria-labelledby="dash-heading">
      <h2 id="dash-heading">Agent dashboard</h2>
      <p className="note">
        Notional cost is what the tokens would cost at list price; the local model is free and cloud routes run on free tiers today.
      </p>
      <div className="filters">
        <label>From <input type="date" aria-label="From" value={from} onChange={(e) => e.target.value && setFrom(e.target.value)} /></label>
        <label>To <input type="date" aria-label="To" value={to} onChange={(e) => e.target.value && setTo(e.target.value)} /></label>
      </div>
      {error && <p role="alert" className="error">{error}</p>}
      {s && (
        <dl className="kpis">
          {kpis.map(([k, v, hint]) => (
            <div key={k}>
              <dt>{k}</dt>
              <dd>{v}{hint && <span className="hint"> {hint}</span>}</dd>
            </div>
          ))}
        </dl>
      )}
      {data && data.runs.length === 0 && <p className="note">No runs in this period.</p>}
      {data && data.runs.length > 0 && (
        <table>
          <thead>
            <tr><th>Run</th><th>Requirement</th><th>Status</th><th className="num">Replans</th><th className="num">Duration</th>
              <th className="num">Tokens</th><th>Model routes</th><th className="num">Notional cost</th><th className="num">Evidence</th>
              <th>Links</th></tr>
          </thead>
          <tbody>
            {data.runs.map((r) => {
              const c = checks[r.runId];
              return (
                <tr key={r.runId}>
                  <td><code>{r.runId}</code></td>
                  <td>{r.requirementRef ?? "–"}</td>
                  <td>{words(r.status)}{r.escalated && r.status !== "escalated" && " (escalation)"}</td>
                  <td className="num">{r.replans}</td>
                  <td className="num">{secs(r.durationSeconds)}</td>
                  <td className="num">{r.tokens.toLocaleString("en-IN")}</td>
                  <td>{Object.entries(r.routes).map(([k, n]) => `${k} ×${n}`).join(", ") || "–"}</td>
                  <td className="num">{usd(r.notionalCostUsd)}</td>
                  <td className="num">{r.evidence.claims ? `${r.evidence.supported}/${r.evidence.claims}` : "–"}</td>
                  <td>
                    <button type="button" className="link" onClick={() => open(r.runId)}>Timeline</button>{" "}
                    {r.links.trace && <><a href={r.links.trace} target="_blank" rel="noreferrer">Trace</a>{" "}</>}
                    {!c && <button type="button" className="link" onClick={() => check(r.runId)}>Check integrity</button>}
                    {typeof c === "string" && <span className="error">{c}</span>}
                    {c && typeof c !== "string" && (
                      <span data-ok={String(Boolean(c.chain.ok && c.completeness.ok))}>
                        {c.chain.ok === null ? "unchained (older run)" : c.chain.ok && c.completeness.ok ? "Intact" : "BROKEN"}
                        {` (${c.chain.events} events)`}
                      </span>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
    </section>
  );
}
