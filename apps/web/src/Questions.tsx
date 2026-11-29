import { useState } from "react";
import type { Api, QuestionState } from "./api";

/** TS-E1-05: answer or dismiss the agent's questions for the client. Answers refine the next analysis. */
export function Questions({ api, id, questions, onChange, locked = false }: {
  api: Api;
  id: number;
  questions: QuestionState[];
  onChange: () => Promise<void>;
  locked?: boolean; // an analysis is running: these questions are about to be replaced
}) {
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [editing, setEditing] = useState<Record<string, boolean>>({});
  const [showDismissed, setShowDismissed] = useState(false);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");

  const run = async (qid: string, action: () => Promise<unknown>) => {
    setBusy(qid);
    setError("");
    try {
      await action();
      setEditing({ ...editing, [qid]: false });
      await onChange();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy("");
    }
  };

  const dismissed = questions.filter((q) => q.status === "dismissed");
  const visible = questions.filter((q) => q.status !== "dismissed" || showDismissed);
  if (questions.length === 0) return null;
  return (
    <fieldset className="questions" disabled={locked} aria-busy={locked}>
      <h4>Questions for the client</h4>
      <p className="hint">Answer what you know from the client; answers are used in the next analysis. Dismiss questions that do not apply.</p>
      {error && <p role="alert" className="error">{error}</p>}
      <ol>
        {visible.map((q) => (
          <li key={q.id} data-status={q.status}>
            <p>{q.text}</p>
            {q.status === "answered" && !editing[q.id] && (
              <p className="answer">
                <strong>Answer:</strong> {q.answer}{" "}
                <button type="button" className="link" onClick={() => (setDrafts({ ...drafts, [q.id]: q.answer ?? "" }), setEditing({ ...editing, [q.id]: true }))}>
                  Change
                </button>
              </p>
            )}
            {q.status === "dismissed" && <p className="hint">Dismissed</p>}
            {(q.status === "open" || editing[q.id]) && (
              <div className="answer-form">
                <label>
                  <span className="visually-hidden">Answer to: {q.text}</span>
                  <textarea rows={2} maxLength={1000} value={drafts[q.id] ?? ""} placeholder="The client's answer"
                    onChange={(e) => setDrafts({ ...drafts, [q.id]: e.target.value })} />
                </label>
                <button type="button" disabled={busy !== "" || !(drafts[q.id] ?? "").trim()}
                  onClick={() => run(q.id, () => api.answerQuestion(id, q.id, drafts[q.id]!.trim()))}>
                  {busy === q.id ? "Saving…" : "Save answer"}
                </button>{" "}
                {q.status === "open" && (
                  <button type="button" disabled={busy !== ""} onClick={() => run(q.id, () => api.dismissQuestion(id, q.id))}>
                    Dismiss
                  </button>
                )}
              </div>
            )}
          </li>
        ))}
      </ol>
      {dismissed.length > 0 && (
        <button type="button" className="link" onClick={() => setShowDismissed(!showDismissed)}>
          {showDismissed ? "Hide dismissed" : `Show dismissed (${dismissed.length})`}
        </button>
      )}
    </fieldset>
  );
}
