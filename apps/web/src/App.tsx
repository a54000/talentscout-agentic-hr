import { useEffect, useMemo, useState } from "react";
import { Api } from "./api";
import { Login } from "./Login";
import { RequirementDetail } from "./RequirementDetail";
import { RequirementList } from "./RequirementList";
import { type ServiceStatus, useHealth } from "./useHealth";

const label: Record<ServiceStatus, string> = { checking: "Checking…", ok: "Online", down: "Offline" };

/** Hash routes: #/requirements and #/requirements/<atsId>. */
function useRoute(): [number | null, (id: number | null) => void] {
  const read = () => {
    const m = /^#\/requirements\/(\d+)$/.exec(window.location.hash);
    return m ? Number(m[1]) : null;
  };
  const [id, setId] = useState<number | null>(read);
  useEffect(() => {
    const on = () => setId(read());
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return [id, (next) => (window.location.hash = next === null ? "#/requirements" : `#/requirements/${next}`)];
}

export function App({ fetcher }: { fetcher?: typeof fetch }) {
  const api = useMemo(() => new Api(fetcher), [fetcher]);
  const health = useHealth("/api/v1/health", fetcher);
  const [session, setSession] = useState<"checking" | "in" | "out">("checking");
  const [id, go] = useRoute();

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
      {session === "in" &&
        (id === null ? <RequirementList api={api} open={(n) => go(n)} /> : <RequirementDetail api={api} id={id} back={() => go(null)} />)}
    </main>
  );
}
