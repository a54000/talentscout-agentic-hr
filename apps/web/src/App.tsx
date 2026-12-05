import { useEffect, useMemo, useState } from "react";
import { Api } from "./api";
import { AuditDetail } from "./AuditDetail";
import { AuditQueue } from "./AuditQueue";
import { Login } from "./Login";
import { RequirementDetail } from "./RequirementDetail";
import { RequirementList } from "./RequirementList";
import { RunLive } from "./RunLive";
import { RunsWaiting } from "./RunsWaiting";
import { AdminUsers } from "./AdminUsers";
import { VerificationBatchView, VerificationList, VerificationResults } from "./Verification";
import { Scorecard } from "./Scorecard";
import { Dashboard } from "./Dashboard";
import { type ServiceStatus, useHealth } from "./useHealth";

const label: Record<ServiceStatus, string> = { checking: "Checking…", ok: "Online", down: "Offline" };

type View = "requirements" | "audits" | "scorecard" | "runs" | "users" | "verification" | "dashboard";
interface Route {
  view: View;
  id: number | null;
  runId?: string;
  batchId?: string;
}

/** Hash routes: #/requirements[/<atsId>], #/audits[/<candidate atsId>], #/scorecard, #/runs[/<runId>]. */
function useRoute(): [Route, (view: View, id?: number | null) => void] {
  const read = (): Route => {
    const run = /^#\/runs\/(run_\d{14}_[0-9a-f]{8})$/.exec(window.location.hash);
    if (run) return { view: "runs", id: null, runId: run[1] };
    if (window.location.hash === "#/runs") return { view: "runs", id: null };
    if (window.location.hash === "#/users") return { view: "users", id: null };
    if (window.location.hash === "#/dashboard") return { view: "dashboard", id: null };
    const vb = /^#\/verification(?:\/(vb_\d{8}_[0-9a-f]{8}))?$/.exec(window.location.hash);
    if (vb) return { view: "verification", id: null, batchId: vb[1] };
    const m = /^#\/(requirements|audits|scorecard)(?:\/(\d+))?$/.exec(window.location.hash);
    return m ? { view: m[1] as View, id: m[2] ? Number(m[2]) : null } : { view: "requirements", id: null };
  };
  const [route, setRoute] = useState<Route>(read);
  useEffect(() => {
    const on = () => setRoute(read());
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return [route, (view, id = null) => (window.location.hash = id === null ? `#/${view}` : `#/${view}/${id}`)];
}

const TABS: [View, string][] = [["requirements", "Requirements"], ["audits", "Review queue"], ["scorecard", "Scorecard"], ["runs", "Runs"]];

export function App({ fetcher }: { fetcher?: typeof fetch }) {
  const api = useMemo(() => new Api(fetcher), [fetcher]);
  const health = useHealth("/api/v1/health", fetcher);
  const [session, setSession] = useState<"checking" | "in" | "out">("checking");
  const [{ view, id, runId, batchId }, go] = useRoute();

  useEffect(() => {
    api.refresh().then((ok) => setSession(ok ? "in" : "out"));
  }, [api]);

  return (
    <main className="shell">
      <header className="top">
        <div>
          <h1>TalentScout</h1>
          <p className="tagline">Agentic Recruitment Command Centre</p>
        </div>
        <div className="who">
          <span className="hint" data-status={health}>API {label[health]}</span>
          {session === "in" && api.user && (
            <>
              <span>{api.user.email} ({api.user.role.replace("_", " ")})</span>
              <button type="button" className="link" onClick={() => api.logout().then(() => setSession("out"))}>Sign out</button>
            </>
          )}
        </div>
      </header>
      {session === "checking" && <p>Loading…</p>}
      {session === "out" && <Login api={api} onLogin={() => setSession("in")} />}
      {session === "in" && (
        <>
          <nav className="tabs" aria-label="Sections">
            {[
              ...TABS,
              ...(api.user?.role === "admin" || api.user?.role === "delivery_lead"
                ? ([["verification", "Verification"], ["dashboard", "Agent dashboard"]] as [View, string][]) : []),
              ...(api.user?.role === "admin" ? ([["users", "Users"]] as [View, string][]) : []),
            ].map(([v, text]) => (
              <button key={v} type="button" className={v === view ? "tab active" : "tab"} aria-current={v === view ? "page" : undefined}
                onClick={() => go(v)}>{text}</button>
            ))}
          </nav>
          {view === "requirements" &&
            (id === null ? <RequirementList api={api} open={(n) => go("requirements", n)} />
              : <RequirementDetail api={api} id={id} back={() => go("requirements")} />)}
          {view === "audits" &&
            (id === null ? <AuditQueue api={api} open={(n) => go("audits", n)} />
              : <AuditDetail api={api} id={id} back={() => go("audits")} />)}
          {view === "scorecard" && <Scorecard api={api} />}
          {view === "runs" && runId && <RunLive key={runId} api={api} runId={runId} back={() => go("runs")} />}
          {view === "users" && api.user?.role === "admin" && <AdminUsers api={api} />}
          {view === "dashboard" && (api.user?.role === "admin" || api.user?.role === "delivery_lead") &&
            <Dashboard api={api} open={(r) => (window.location.hash = `#/runs/${r}`)} />}
          {view === "verification" && (api.user?.role === "admin" || api.user?.role === "delivery_lead") &&
            (batchId ? <VerificationBatchView key={batchId} api={api} batchId={batchId} back={() => go("verification")} />
              : <><VerificationResults api={api} /><VerificationList api={api} open={(b) => (window.location.hash = `#/verification/${b}`)} /></>)}
          {view === "runs" && !runId && <RunsWaiting api={api} open={(r) => (window.location.hash = `#/runs/${r}`)} />}
        </>
      )}
    </main>
  );
}
