import { useEffect, useState } from "react";
import type { Api, Reminder, RequirementRow } from "./api";
import { StatusBadge } from "./StatusBadge";

export function RequirementList({ api, open }: { api: Api; open: (id: number) => void }) {
  const [q, setQ] = useState("");
  const [status, setStatus] = useState("");
  const [page, setPage] = useState(1);
  const [openOnly, setOpenOnly] = useState(false);
  const [reminders, setReminders] = useState<Reminder[]>([]);
  const isLead = api.user?.role !== "recruiter";
  const [data, setData] = useState<{ items: RequirementRow[]; total: number; pageSize: number } | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let cancelled = false;
    const t = setTimeout(() => {
      api
        .listRequirements({ q, status, page, openQuestions: openOnly })
        .then((d) => !cancelled && (setData(d), setError("")))
        .catch((e: Error) => !cancelled && setError(e.message));
    }, 250); // wait for typing to pause
    return () => {
      cancelled = true;
      clearTimeout(t);
    };
  }, [api, q, status, page, openOnly]);
  useEffect(() => {
    if (isLead) api.reminders().then((d) => setReminders(d.items), () => setReminders([]));
  }, [api, isLead]);

  const pages = data ? Math.max(1, Math.ceil(data.total / data.pageSize)) : 1;
  return (
    <section className="card" aria-labelledby="req-heading">
      <h2 id="req-heading">Requirements</h2>
      <p className="note">From the ATS. Add hiring constraints and run the Requirement agent on each one.</p>
      {isLead && reminders.length > 0 && (
        <div className="reminders" role="region" aria-label="Open client questions">
          <strong>Client questions open for more than 2 working days</strong>
          <ul>
            {reminders.map((r) => (
              <li key={r.id}>
                <button type="button" className="link" onClick={() => open(r.id)}>{r.title}</button>
                <span className="hint"> · {r.client} · {r.openQuestions} open since {r.openSince?.slice(0, 10)}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
      <div className="filters">
        <input aria-label="Search title or client" placeholder="Search title or client" value={q}
          onChange={(e) => (setQ(e.target.value), setPage(1))} />
        <select aria-label="Status" value={status} onChange={(e) => (setStatus(e.target.value), setPage(1))}>
          <option value="">All statuses</option>
          <option value="draft">Draft</option>
          <option value="analysed">Analysed</option>
          <option value="needs_human">Needs review</option>
        </select>
        <label className="check">
          <input type="checkbox" checked={openOnly} onChange={(e) => (setOpenOnly(e.target.checked), setPage(1))} /> Open questions only
        </label>
      </div>
      {error && <p role="alert" className="error">{error}</p>}
      {data && data.items.length === 0 && <p className="note">No requirements match.</p>}
      {data && data.items.length > 0 && (
        <table>
          <thead>
            <tr><th>Title</th><th>Client</th><th>ATS status</th><th>Status</th><th className="num">Candidates</th></tr>
          </thead>
          <tbody>
            {data.items.map((r) => (
              <tr key={r.id}>
                <td><button type="button" className="link" onClick={() => open(r.id)}>{r.title}</button></td>
                <td>{r.client}</td>
                <td>{r.atsStatus}</td>
                <td><StatusBadge status={r.status} />{!r.hasConstraints && <span className="hint"> · no constraints</span>}
                  {r.openQuestions > 0 && <span className="badge">{r.openQuestions} open question{r.openQuestions > 1 ? "s" : ""}</span>}</td>
                <td className="num">{r.candidateCount}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {data && pages > 1 && (
        <nav className="pager" aria-label="Pages">
          <button type="button" disabled={page <= 1} onClick={() => setPage(page - 1)}>Previous</button>
          <span>Page {page} of {pages}</span>
          <button type="button" disabled={page >= pages} onClick={() => setPage(page + 1)}>Next</button>
        </nav>
      )}
    </section>
  );
}
