import { useEffect, useState } from "react";
import type { Api, RunEvent, RunView } from "./api";
import { RunDecision } from "./RunDecision";

const LABEL: Record<string, string> = {
  plan: "Plan",
  tool_call: "Agent working",
  observation: "Result",
  replan: "Replan",
  escalation: "Escalation",
  awaiting_approval: "Waiting for a person",
  decision: "Decision",
  status: "Run status",
  limit: "Limit reached",
  memory: "Past feedback",
  memory_saved: "Feedback remembered",
};

/** One line per event, in words a recruiter can follow. Agent names, goals and counts only. */
function describe(e: RunEvent): string {
  const d = e.data as Record<string, unknown>;
  switch (e.type) {
    case "plan": {
      const steps =
        (d.steps as
          | { step: number; agent: string; goal: string }[]
          | undefined) ?? [];
      return `${steps.length} steps: ${steps.map((s) => `${s.step}. ${s.agent} – ${s.goal}`).join("; ")}`;
    }
    case "tool_call":
      return `Step ${d.step}: the ${d.agent} agent is working`;
    case "observation":
      return `${d.agent}: ${d.summary ?? "done"}${typeof d.qualified === "number" ? ` (${d.qualified} qualified)` : ""}`;
    case "replan": // TS-E3-02: the bottleneck and the strategy the supervisor added
      return d.reason
        ? `Objective not met yet: replanning (attempt ${d.replans}). ${d.reason}`
        : `Objective not met yet: replanning (attempt ${d.replans})`;
    case "escalation": {
      const options = (d.options as string[] | undefined) ?? [];
      const tried = (d.strategiesTried as string[] | undefined) ?? [];
      return [
        String(d.reason ?? "Escalated"),
        tried.length
          ? `Strategies tried: ${tried.join(", ").replaceAll("_", " ")}`
          : "",
        options.length ? `Options: ${options.join(" ")}` : "",
      ]
        .filter(Boolean)
        .join(". ");
    }
    case "awaiting_approval":
      return d.kind === "escalation"
        ? "The run needs a recruiter's decision on the escalation"
        : `Shortlist of ${d.qualified} ready for approval`;
    case "decision":
      return `${d.kind}: ${d.approved} approved, ${d.rejected} rejected`;
    case "limit": // TS-E5-04 (FR-AGT-5)
      return `${d.reason}. Stopped after ${d.steps} steps with ${d.qualified} qualified so far`;
    case "memory": {
      // TS-E4-05 (FR-MEM-3): what the plan took from earlier recruiter feedback
      const notes = (d.notes as { text: string }[] | undefined) ?? [];
      return notes.length
        ? `${notes.length} note${notes.length > 1 ? "s" : ""} from earlier ${d.roleFamily} searches: ${notes.map((n) => `"${n.text}"`).join("; ")}`
        : `No earlier feedback for ${d.roleFamily} roles`;
    }
    case "memory_saved":
      return `${d.saved} rejection reason${d.saved === 1 ? "" : "s"} saved for future searches${d.failed ? ` (${d.failed} could not be saved)` : ""}`;
    case "status":
      return `Run ${String(d.status).replace("_", " ")}${d.error ? ` (${d.error})` : ""}`;
    default:
      return e.type;
  }
}

/** TS-E3-05: watch a run plan, act and replan as it happens (FR-AGT-10, FR-DASH-3). */
export function RunLive({
  api,
  runId,
  back,
}: {
  api: Api;
  runId: string;
  back: () => void;
}) {
  const [run, setRun] = useState<RunView | null>(null);
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [conn, setConn] = useState<{
    state: "connecting" | "live" | "reconnecting" | "ended";
    detail?: string;
  }>({ state: "connecting" });
  const [error, setError] = useState("");

  useEffect(() => {
    const ctrl = new AbortController(); // a new runId remounts this view (key), so state starts empty
    api.getRun(runId).then(setRun, (e: Error) => setError(e.message));
    api.watchRun(
      runId,
      (e) => {
        setEvents((prev) =>
          prev.some((p) => p.seq === e.seq) ? prev : [...prev, e],
        );
        if (e.type === "status" || e.type === "awaiting_approval")
          api.getRun(runId).then(setRun, () => undefined);
      },
      (state, detail) => setConn({ state, detail }),
      ctrl.signal,
    );
    return () => ctrl.abort();
  }, [api, runId]);

  return (
    <>
      <button type="button" className="link" onClick={back}>
        ← Back
      </button>
      <section className="card" aria-labelledby="run-heading">
        <h2 id="run-heading">Run {runId}</h2>
        {error && (
          <p role="alert" className="error">
            {error}
          </p>
        )}
        {run && (
          <p className="note">
            Requirement {run.requirementRef} · status{" "}
            <strong data-testid="run-status">
              {run.status.replace("_", " ")}
            </strong>
          </p>
        )}
        <p className="hint" role="status" data-conn={conn.state}>
          {conn.state === "connecting" && "Connecting…"}
          {conn.state === "live" && "Live"}
          {conn.state === "reconnecting" &&
            `Connection lost, reconnecting…${conn.detail ? ` (${conn.detail})` : ""}`}
          {conn.state === "ended" && (conn.detail ?? "Run finished")}
        </p>
        {run?.status === "awaiting_approval" && (
          <p className="warn">
            Waiting for a recruiter's decision ({run.pendingApproval?.kind}).
          </p>
        )}
      </section>
      {run?.status === "awaiting_approval" &&
        (api.user?.role === "recruiter" || api.user?.role === "admin") && (
          <RunDecision api={api} run={run} onDecided={setRun} />
        )}
      <section className="card" aria-labelledby="events-heading">
        <h3 id="events-heading">What the agents are doing</h3>
        {events.length === 0 ? (
          <p className="hint">No events yet.</p>
        ) : (
          <ol className="run-events">
            {events.map((e) => (
              <li key={e.seq} data-type={e.type}>
                <span className="run-event-type">
                  {LABEL[e.type] ?? e.type}
                </span>{" "}
                <time dateTime={e.at} className="hint">
                  {new Date(e.at).toLocaleTimeString()}
                </time>
                <div>{describe(e)}</div>
              </li>
            ))}
          </ol>
        )}
      </section>
    </>
  );
}
