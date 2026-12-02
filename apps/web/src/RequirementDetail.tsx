import { type FormEvent, useCallback, useEffect, useState } from "react";
import { type Api, ApiError, type Constraints, type RequirementDetail as Detail } from "./api";
import { Questions } from "./Questions";
import { StatusBadge } from "./StatusBadge";

const EMPTY: Constraints = {
  minExperienceYears: null,
  maxExperienceYears: null,
  locations: [],
  workMode: null,
  budgetMaxLpa: null,
  noticeMaxDays: null,
  mandatorySkills: [],
};
const num = (v: string) => (v.trim() === "" ? null : Number(v));
const list = (v: string) => v.split(",").map((s) => s.trim()).filter(Boolean);
const text = (v: number | null) => (v === null ? "" : String(v));

export function RequirementDetail({ api, id, back }: { api: Api; id: number; back: () => void }) {
  const [r, setR] = useState<Detail | null>(null);
  const [form, setForm] = useState({ min: "", max: "", locations: "", workMode: "", budget: "", notice: "", skills: "" });
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState<"" | "save" | "analyse" | "run">("");

  const apply = useCallback((d: Detail) => {
    setR(d);
    const c = d.constraints ?? EMPTY;
    setForm({
      min: text(c.minExperienceYears), max: text(c.maxExperienceYears), locations: c.locations.join(", "),
      workMode: c.workMode ?? "", budget: text(c.budgetMaxLpa), notice: text(c.noticeMaxDays), skills: c.mandatorySkills.join(", "),
    }); // prettier-ignore
  }, []);
  const load = async () => apply(await api.getRequirement(id));

  useEffect(() => {
    let cancelled = false;
    api
      .getRequirement(id)
      .then((d) => !cancelled && apply(d))
      .catch((e: Error) => !cancelled && setError(e.message));
    return () => {
      cancelled = true;
    };
  }, [api, id, apply]);

  async function save(e: FormEvent) {
    e.preventDefault();
    setBusy("save");
    setFieldErrors({});
    setMessage("");
    setError("");
    try {
      const out = await api.saveConstraints(id, {
        minExperienceYears: num(form.min),
        maxExperienceYears: num(form.max),
        locations: list(form.locations),
        workMode: (form.workMode || null) as Constraints["workMode"],
        budgetMaxLpa: num(form.budget),
        noticeMaxDays: num(form.notice),
        mandatorySkills: list(form.skills),
      });
      setMessage(`Constraints saved (version ${out.constraintsVersion}). They are all mandatory for the agents.`);
      await load();
    } catch (err) {
      if (err instanceof ApiError && err.fields.length) setFieldErrors(Object.fromEntries(err.fields.map((f) => [f.field, f.message])));
      else setError((err as Error).message);
    } finally {
      setBusy("");
    }
  }

  async function analyse() {
    setBusy("analyse");
    setMessage("");
    setError("");
    try {
      await api.analyse(id);
      await load();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy("");
    }
  }

  if (!r) return <section className="card">{error ? <p role="alert" className="error">{error}</p> : <p>Loading…</p>}</section>;
  const field = (name: keyof typeof form, label: string, key: string, type = "text", hint = "") => (
    <label>
      {label}
      <input type={type} step="any" value={form[name]} aria-invalid={Boolean(fieldErrors[key])}
        onChange={(e) => setForm({ ...form, [name]: e.target.value })} placeholder={hint} />
      {fieldErrors[key] && <span className="error">{fieldErrors[key]}</span>}
    </label>
  ); // prettier-ignore

  async function startRun() {
    setBusy("run");
    setError("");
    try {
      const run = await api.startRun(id);
      window.location.hash = `#/runs/${run.runId}`;
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  }

  return (
    <>
      <button type="button" className="link" onClick={back}>← All requirements</button>
      <section className="card" aria-labelledby="detail-heading">
        <h2 id="detail-heading">{r.title}</h2>
        <p className="note">
          {r.client} · ATS status {r.atsStatus} · {r.candidateCount} candidates · <StatusBadge status={r.status} />
        </p>
        <details>
          <summary>Job description (from the ATS, read-only)</summary>
          <pre className="jd">{r.jdText || "No JD text in the ATS."}</pre>
        </details>
        {(api.user?.role === "recruiter" || api.user?.role === "admin") && (
          <p>
            {/* TS-E3-05: start a sourcing run and watch it live. */}
            <button type="button" onClick={startRun} disabled={busy !== "" || !r.constraints}
              title={r.constraints ? undefined : "Save the hiring constraints first"}>
              {busy === "run" ? "Starting…" : "Start sourcing run"}
            </button>
          </p>
        )}
      </section>

      <form className="card" onSubmit={save} aria-labelledby="constraints-heading">
        <h3 id="constraints-heading">Hiring constraints (mandatory)</h3>
        <div className="grid">
          {field("min", "Min experience (years)", "minExperienceYears", "number")}
          {field("max", "Max experience (years)", "maxExperienceYears", "number")}
          {field("budget", "Budget max (LPA)", "budgetMaxLpa", "number")}
          {field("notice", "Notice max (days)", "noticeMaxDays", "number")}
          {field("locations", "Locations", "locations", "text", "Gurgaon, Noida")}
          <label>
            Work mode
            <select value={form.workMode} onChange={(e) => setForm({ ...form, workMode: e.target.value })}>
              <option value="">Any</option>
              <option value="onsite">Onsite</option>
              <option value="hybrid">Hybrid</option>
              <option value="remote">Remote</option>
            </select>
          </label>
        </div>
        {field("skills", "Mandatory skills", "mandatorySkills", "text", "AWS, Terraform, Kubernetes")}
        {fieldErrors["(body)"] && <p className="error">{fieldErrors["(body)"]}</p>}
        <button type="submit" disabled={busy !== ""}>{busy === "save" ? "Saving…" : "Save constraints"}</button>
      </form>

      <section className="card" aria-labelledby="analysis-heading">
        <h3 id="analysis-heading">Requirement agent</h3>
        {message && <p role="status" className="ok">{message}</p>}
        {error && <p role="alert" className="error">{error}</p>}
        {r.analysisStale && (
          <p className="warn">The JD, the constraints or your answers changed after this analysis. Run it again to use them.</p>
        )}
        {r.status === "needs_human" && (
          <p className="warn">The agent could not produce a valid analysis after 3 attempts. Review the JD and try again.</p>
        )}
        <button type="button" onClick={analyse} disabled={busy !== "" || !r.jdText.trim()}>
          {busy === "analyse" ? "Analysing… (a local model can take a minute)" : r.analysis ? "Analyse again" : "Analyse JD"}
        </button>
        {r.analysis && (
          <div className="analysis">
            <h4>Must-have skills</h4>
            <ul>{r.analysis.must_have.map((s) => <li key={s.name}><strong>{s.name}</strong>{s.evidence && <span className="hint"> — “{s.evidence}”</span>}</li>)}</ul>
            {r.analysis.nice_to_have.length > 0 && (
              <>
                <h4>Nice to have</h4>
                <ul>{r.analysis.nice_to_have.map((s) => <li key={s.name}>{s.name}</li>)}</ul>
              </>
            )}
            <p>Seniority: {r.analysis.seniority} · confidence {Math.round(r.analysis.confidence * 100)}%</p>
            {r.analysis.ambiguities.length > 0 && (
              <>
                <h4>Ambiguities</h4>
                <ul>{r.analysis.ambiguities.map((a) => <li key={a}>{a}</li>)}</ul>
              </>
            )}
            <Questions api={api} id={id} questions={r.questions ?? []} onChange={load} locked={busy === "analyse"} />
          </div>
        )}
        {r.parser && (
          <details>
            <summary>ATS parser output ({r.parser.parserVersion})</summary>
            <p>Must-haves found by the parser: {(r.parser.mustHave ?? []).join(", ") || "none"}</p>
          </details>
        )}
        {r.analysisMeta && (
          <p className="hint">
            {r.analysisMeta.promptVersion} · model route {r.analysisMeta.routes.join(" → ")} · {r.analysisMeta.attempts} attempt(s)
          </p>
        )}
      </section>
    </>
  );
}
