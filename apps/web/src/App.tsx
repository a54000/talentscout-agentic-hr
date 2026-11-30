import { useEffect, useMemo, useState } from "react";
import { Api } from "./api";
import { AuditDetail } from "./AuditDetail";
import { AuditQueue } from "./AuditQueue";
import { Login } from "./Login";
import { RequirementDetail } from "./RequirementDetail";
import { RequirementList } from "./RequirementList";
import { Scorecard } from "./Scorecard";
import { type ServiceStatus, useHealth } from "./useHealth";

const label: Record<ServiceStatus, string> = { checking: "Checking…", ok: "Online", down: "Offline" };

type View = "requirements" | "audits" | "scorecard";
interface Route {
  view: View;
  id: number | null;
}

/** Hash routes: #/requirements[/<atsId>], #/audits[/<candidate atsId>], #/scorecard. */
function useRoute(): [Route, (view: View, id?: number | null) => void] {
  const read = (): Route => {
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

const TABS: [View, string][] = [["requirements", "Requirements"], ["audits", "Review queue"], ["scorecard", "Scorecard"]];

export function App({ fetcher }: { fetcher?: typeof fetch }) {
  const api = useMemo(() => new Api(fetcher), [fetcher]);
  const health = useHealth("/api/v1/health", fetcher);
  const [session, setSession] = useState<"checking" | "in" | "out">("checking");
  const [{ view, id }, go] = useRoute();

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
            {TABS.map(([v, text]) => (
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
        </>
      )}
    </main>
  );
}
