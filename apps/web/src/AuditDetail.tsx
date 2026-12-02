import { useEffect, useState } from "react";
import type { Api, AuditDetail as Detail } from "./api";

const FIELD: Record<string, string> = {
  experience: "Experience (years)", current_company: "Current company", current_role: "Current role", location: "Location",
  notice: "Notice (days)", current_ctc: "Current CTC (LPA)", key_skills: "Key skills",
}; // prettier-ignore
const RESULT: Record<string, string> = { consistent: "Matches", mismatch: "Mismatch", not_in_cv: "Not in CV", not_entered: "Not entered" };

function DecisionForm({ api, id, flag, done }: { api: Api; id: number; flag: string; done: () => void }) {
  const [reason, setReason] = useState("");
  const [error, setError] = useState("");
  const send = (decision: "accept" | "override") =>
    api.decide(id, { flag, decision, reason }).then(done, (e: Error) => setError(e.message));
  return (
    <div className="decision">
      <input aria-label={`Reason for ${flag}`} placeholder="Reason (required)" value={reason} onChange={(e) => setReason(e.target.value)} />
      <button type="button" onClick={() => send("accept")} disabled={reason.trim().length < 5}>Accept flag</button>
      <button type="button" onClick={() => send("override")} disabled={reason.trim().length < 5}>Override</button>
      {error && <span role="alert" className="error">{error}</span>}
    </div>
  );
}

/** TS-E7-05: one audit with its evidence; leads decide each flag. */
const FIT_LABEL: Record<string, string> = { ctc: "Expected CTC", notice: "Notice", location: "Location" };

export function AuditDetail({ api, id, back }: { api: Api; id: number; back: () => void }) {
  const [a, setA] = useState<Detail | null>(null);
  const [error, setError] = useState("");
  const load = () => api.getAudit(id).then(setA, (e: Error) => setError(e.message));
  useEffect(() => {
    load();
  }, [api, id]); // eslint-disable-line react-hooks/exhaustive-deps
  const isLead = api.user?.role !== "recruiter";
  if (error) return <section className="card"><p role="alert" className="error">{error}</p><button type="button" className="link" onClick={back}>Back</button></section>;
  if (!a) return <p>Loading…</p>;
  const fields = a.checks?.detail_accuracy?.fields ?? {};
  const skills = a.checks?.must_have?.skills ?? [];
  const fitItems = Object.entries(a.checks?.constraint_fit?.items ?? {});
  return (
    <section className="card" aria-labelledby="audit-heading">
      <button type="button" className="link" onClick={back}>← Review queue</button>
      <h2 id="audit-heading">{a.candidateName || `Submission ${a.id}`}</h2>
      <p className="note">{a.requirementTitle} · {a.client} · counts against {a.recruiter} ({a.attributedTo === "sourcer" ? "sourcer" : "uploader, no sourcer in the ATS"})
        {a.uploadedBy && a.attributedTo === "sourcer" ? ` · uploaded by ${a.uploadedBy}` : ""} · audit v{a.version}</p>
      <p><strong>Score:</strong> {a.score ?? "not scored"} · <strong>Status:</strong> {a.status.replace(/_/g, " ")}</p>
      {a.status === "invalid_no_cv" && (
        <p className="error">
          No CV file{a.cv.fileLost ? " (lost with the old server)" : ""}: every submission needs a CV (BR-13).
          {a.historical && " Submitted before the audit went live, so it is not counted against the recruiter."}
        </p>
      )}
      {(a.actions ?? []).includes("readable_cv_needed") && <p className="note">The CV could not be read: ask the recruiter for a readable copy.</p>}

      {Object.keys(fields).length > 0 && (
        <>
          <h3>Recruiter entry vs CV</h3>
          <table>
            <thead><tr><th>Field</th><th>Recruiter entered</th><th>CV says</th><th>Result</th><th>CV quote</th></tr></thead>
            <tbody>
              {Object.entries(fields).map(([k, f]) => (
                <tr key={k} className={f.result === "mismatch" ? "bad" : undefined}>
                  <td>{FIELD[k] ?? k}</td>
                  <td>{f.entered ?? "–"}</td>
                  <td>{f.cv ?? (f.notInCv?.length ? `missing: ${f.notInCv.join(", ")}` : "–")}</td>
                  <td>{RESULT[f.result]}</td>
                  <td>{f.quote ? <q>{f.quote}</q> : ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}

      {skills.length > 0 && (
        <>
          <h3>Mandatory skills</h3>
          <ul>{skills.map((s) => <li key={s.skill}><strong>{s.skill}</strong>: {s.verdict.replace("_", " ")}{s.inferred && <span className="hint" title="The CV describes this skill in other words; check the quote"> (inferred)</span>}{s.quote && <> — <q>{s.quote}</q></>}{s.openQuestion && <span className="hint"> — {s.why}</span>}</li>)}</ul>
        </>
      )}

      {fitItems.length > 0 && (
        <>
          <h3>Hiring constraints</h3>
          <ul>{fitItems.map(([k, v]) => <li key={k}><strong>{FIT_LABEL[k] ?? k}</strong>: {v.result}{v.why && <span className="hint"> — {v.why}</span>}</li>)}</ul>
        </>
      )}

      {(a.deductions ?? []).length > 0 && (
        <>
          <h3>Deductions</h3>
          <ul>{a.deductions!.map((d) => <li key={d.check}>{d.check.replace(/_/g, " ")}: −{d.points} ({d.why})</li>)}</ul>
        </>
      )}
      {(a.pendingChecks ?? []).length > 0 && <p className="hint">Not checked yet: {a.pendingChecks!.join(", ").replace(/_/g, " ")}</p>}

      <h3>Flags</h3>
      {a.flags.length === 0 && <p className="note">No flags.</p>}
      <ul>
        {a.flags.map((f) => {
          const d = a.decisions.find((x) => x.flag === f);
          return (
            <li key={f}>
              <strong>{f}</strong>
              {d ? <span> — {d.decision === "accept" ? "accepted" : "overridden"}: {d.reason}</span>
                : isLead ? <DecisionForm api={api} id={a.id} flag={f} done={load} /> : <span className="hint"> — awaiting the lead</span>}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
