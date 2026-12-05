/** API client. The access token lives only in memory; the refresh token is an HttpOnly cookie the
 * page cannot read. On a 401 the client refreshes once and retries. */

export interface User {
  id: string;
  email: string;
  role: "recruiter" | "delivery_lead" | "admin";
}
export type Status = "draft" | "analysed" | "needs_human";
/** TS-E1-11: a TalentScout login as the admin screen sees it. */
export interface ManagedUser extends User {
  clientIds: string[];
  atsTeamMemberId: number | null;
  disabled: boolean;
}
export type UserChanges = Partial<Pick<ManagedUser, "role" | "clientIds" | "atsTeamMemberId" | "disabled">> & { password?: string };
export interface RequirementRow {
  id: number;
  title: string;
  client: string;
  atsStatus: string;
  status: Status;
  candidateCount: number;
  hasConstraints: boolean;
  openQuestions: number; // TS-E1-09
}
export interface Reminder {
  id: number;
  title: string;
  client: string;
  openQuestions: number;
  openSince: string | null;
}
export interface Constraints {
  minExperienceYears: number | null;
  maxExperienceYears: number | null;
  locations: string[];
  workMode: "onsite" | "hybrid" | "remote" | null;
  budgetMaxLpa: number | null;
  noticeMaxDays: number | null;
  mandatorySkills: string[];
}
export interface Skill {
  name: string;
  evidence: string;
}
export interface Analysis {
  role_title: string;
  must_have: Skill[];
  nice_to_have: Skill[];
  seniority: string;
  ambiguities: string[];
  questions: { id: string; text: string }[];
  confidence: number;
}
export interface QuestionState {
  id: string;
  text: string;
  status: "open" | "answered" | "dismissed";
  answer: string | null;
}
export interface RequirementDetail extends Omit<RequirementRow, "hasConstraints"> {
  version: number;
  questions: QuestionState[];
  jdText: string;
  constraints: (Constraints & { mandatory: true }) | null;
  constraintsVersion: number;
  parser: { mustHave?: string[]; parserVersion?: string; warnings?: string[] } | null;
  analysis: Analysis | null;
  analysisMeta: { promptVersion: string; routes: string[]; attempts: number; removed: string[]; errors: string[]; analysedAt: string } | null;
  analysisStale: boolean;
}

/** TS-E7-05: submission audits. */
export interface AuditRow {
  id: number;
  status: "invalid_no_cv" | "incomplete" | "flagged" | "clean";
  score: number | null;
  flags: string[];
  openFlags: number;
  recruiter: string; // TS-E7-09: who it counts against: the sourcer, else the uploader
  attributedTo: "sourcer" | "uploader";
  uploadedBy: string;
  submittedAt: string | null;
  candidateName: string;
  currentTitle: string;
  requirementTitle: string;
  client: string;
}
export interface FieldResult {
  result: "consistent" | "mismatch" | "not_in_cv" | "not_entered";
  entered?: string | number;
  cv?: string | number;
  quote?: string;
  notInCv?: string[];
}
export interface AuditDecision {
  flag: string;
  decision: "accept" | "override";
  reason: string;
  by: string;
  at: string;
}
export interface AuditDetail extends Omit<AuditRow, "openFlags"> {
  version: number;
  historical?: boolean;
  cv: { result: string; reason?: string; fileLost?: boolean; action?: string };
  actions?: string[];
  deductions?: { check: string; points: number; why: string }[];
  pendingChecks?: string[];
  checks?: {
    detail_accuracy?: { fields: Record<string, FieldResult> };
    // inferred (TS-E7-08): the CV describes the skill in other words; shown as "met (inferred)"
    // openQuestion/why (TS-E1-10): held because the client has not clarified this point yet
    must_have?: { skills: { skill: string; verdict: "met" | "not_met" | "unknown"; quote: string; inferred?: boolean; openQuestion?: string; why?: string }[] };
    constraint_fit?: { items: Record<string, { result: string; entered?: unknown; limit?: unknown; why?: string; openQuestion?: string }> };
    duplicates?: { result: string; duplicateOf?: string; possibleDuplicateOf?: string };
  };
  decisions: AuditDecision[];
}
export interface DashboardRun {
  runId: string;
  requirementRef: string | null;
  status: string;
  replans: number;
  createdAt: string;
  durationSeconds: number | null;
  tokens: number;
  routes: Record<string, number>;
  notionalCostUsd: number;
  evidence: { claims: number; supported: number };
  escalated: boolean;
  links: { timeline: string; integrity: string; trace: string | null };
}
export interface DashboardSummary {
  from: string;
  to: string;
  runs: number;
  byStatus: Record<string, number>;
  completionRate: number | null;
  acceptanceRate: number | null;
  decisions: { approved: number; rejected: number };
  evidenceAccuracy: number | null;
  evidence: { claims: number; supported: number };
  escalations: number;
  guardrailBlocks: number;
  guardrailBlocksByReason: Record<string, number>;
  replans: number;
  tokens: number;
  notionalCostUsd: number;
  medianDurationSeconds: number | null;
  pitch: { exports: number; blocked: number };
}
export interface RunIntegrity {
  runId: string;
  chain: { ok: boolean | null; events: number; reason: string | null };
  completeness: { ok: boolean; expected: number; found: number };
}

export interface ScoreRow {
  recruiter: string;
  recruiterKey: string;
  attributedTo: "sourcer" | "uploader";
  period: string;
  submissions: number;
  averageScore: number | null;
  mismatchRate: number;
  duplicateRate: number;
  missingCvRate: number;
  confirmedFlags: number;
}

/** TS-E8-03: a week's verification emails, drafted for a lead to approve. */
export interface VerificationBatch {
  batchId: string;
  weekStart: string;
  status: string;
  createdAt: string;
  approvedAt?: string | null;
  counts: { messages: number; flagged: number; sample: number; leftOut: Record<string, number> };
  messages?: { messageId: string; submissionRef: string; reason: "flagged" | "sample"; to: string; subject: string; body: string; status: string }[];
}

/** TS-E8-07: one verification outcome: the email, the reply and the recruiter's entry side by side. */
export interface VerificationResult {
  messageId: string;
  batchId: string;
  submissionRef: string;
  requirementRef: string | null;
  ownerKey: string | null;
  reason: string;
  outcome: string;
  toLead: boolean;
  to: string;
  subject: string;
  body: string;
  entered: { role?: string | null; client?: string | null; ctcLpa?: number | null; ectcLpa?: number | null; noticeDays?: number | null; servingNotice?: boolean };
  sentAt: string | null;
  followUpSentAt: string | null;
  reply: { receivedAt: string; text: string; fromCandidate: boolean; mismatches: { field: string; entered: number; said: number; quote: string }[]; interested: string | null; confidence: string | null } | null;
  decision: { decision: string; reason: string; decidedBy: string; at: string } | null;
}

/** TS-E3-05 / TS-E3-06: supervisor runs. */
export interface RunView {
  runId: string;
  requirementRef: string;
  status: string;
  plan: { step: number; agent: string; goal: string }[] | null;
  // options: TS-E3-02 (FR-AGT-4b), the decisions an escalation puts to the recruiter
  pendingApproval: { kind: "shortlist" | "escalation"; escalation: string | null; qualified: number; options?: string[] } | null;
  createdAt: string;
  endedAt: string | null;
}
export interface RunEvent {
  seq: number;
  type: string;
  at: string;
  data: Record<string, unknown>;
}

/** Splits Server-Sent Events text into complete messages; returns the unfinished tail. */
export function parseSse(buffer: string): { messages: { id?: string; event: string; data: string }[]; rest: string } {
  const blocks = buffer.replace(/\r\n/g, "\n").split("\n\n");
  const rest = blocks.pop() ?? "";
  const messages = blocks.flatMap((block) => {
    const m: { id?: string; event: string; data: string } = { event: "message", data: "" };
    let any = false;
    for (const line of block.split("\n")) {
      if (!line || line.startsWith(":")) continue;
      const i = line.indexOf(":");
      const field = i < 0 ? line : line.slice(0, i);
      const value = i < 0 ? "" : line.slice(i + 1).replace(/^ /, "");
      if (field === "id") m.id = value;
      else if (field === "event") m.event = value;
      else if (field === "data") m.data = m.data ? `${m.data}\n${value}` : value;
      else continue;
      any = true;
    }
    return any ? [m] : [];
  });
  return { messages, rest };
}

/** TS-E5-06: the server wants the password again before this action. */
export const REAUTH_REQUIRED = "urn:talentscout:problem:reauth-required";

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
    readonly fields: { field: string; message: string }[] = [],
    readonly type?: string, // problem type, e.g. REAUTH_REQUIRED (TS-E5-06)
  ) {
    super(message);
  }
}

export class Api {
  private token: string | null = null;
  user: User | null = null;

  constructor(private readonly fetcher: typeof fetch = (...a) => fetch(...a)) {}

  private async raw(path: string, init: RequestInit = {}): Promise<Response> {
    const headers = new Headers(init.headers);
    if (this.token) headers.set("Authorization", `Bearer ${this.token}`);
    if (init.body) headers.set("Content-Type", "application/json");
    return this.fetcher(`/api/v1${path}`, { ...init, headers, credentials: "same-origin" });
  }

  private async call<T>(path: string, init: RequestInit = {}, retry = true): Promise<T> {
    const res = await this.raw(path, init);
    if (res.status === 401 && retry && (await this.refresh())) return this.call<T>(path, init, false);
    if (res.status === 204) return undefined as T;
    const body = await res.json().catch(() => ({}));
    if (!res.ok) throw new ApiError(res.status, body.detail ?? body.title ?? `Request failed (${res.status})`, body.errors, body.type);
    return body as T;
  }

  private accept(body: { accessToken: string; user: User }) {
    this.token = body.accessToken;
    this.user = body.user;
  }

  async login(email: string, password: string): Promise<User> {
    const res = await this.raw("/auth/login", { method: "POST", body: JSON.stringify({ email, password }) });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) throw new ApiError(res.status, body.title ?? "Login failed", body.errors);
    this.accept(body);
    return body.user;
  }

  private refreshing: Promise<boolean> | null = null;

  /** Uses the refresh cookie. Returns false when there is no valid session. Concurrent callers share
   * one request: the server treats a second use of the same refresh token as a concurrent refresh. */
  refresh(): Promise<boolean> {
    this.refreshing ??= this.doRefresh().finally(() => (this.refreshing = null));
    return this.refreshing;
  }

  private async doRefresh(retried = false): Promise<boolean> {
    const res = await this.raw("/auth/refresh", { method: "POST" });
    if (res.status === 409 && !retried) {
      // Another tab refreshed a moment ago; the browser now holds its new cookie.
      await new Promise((r) => setTimeout(r, 300));
      return this.doRefresh(true);
    }
    if (!res.ok) {
      this.token = null;
      this.user = null;
      return false;
    }
    this.accept(await res.json());
    return true;
  }

  /** TS-E5-06: enter the password again before an approval; the new access token counts as fresh. */
  async reauth(password: string): Promise<void> {
    const body = await this.call<{ accessToken: string }>("/auth/reauth", { method: "POST", body: JSON.stringify({ password }) });
    this.token = body.accessToken;
  }

  async logout(): Promise<void> {
    await this.raw("/auth/logout", { method: "POST" }).catch(() => undefined);
    this.token = null;
    this.user = null;
  }

  startRun(requirementId: number) {
    return this.call<RunView>("/runs", { method: "POST", body: JSON.stringify({ requirementId }) });
  }
  /** TS-E1-11: user management (admin only). */
  users() {
    return this.call<{ users: ManagedUser[] }>("/admin/users");
  }
  atsTeam() {
    return this.call<{ members: { id: number; name: string; role: string }[] }>("/admin/ats-team");
  }
  clients() {
    return this.call<{ clients: string[] }>("/admin/clients");
  }
  createUser(body: { email: string; password: string; role: User["role"]; clientIds: string[]; atsTeamMemberId: number | null }) {
    return this.call<{ user: ManagedUser }>("/admin/users", { method: "POST", body: JSON.stringify(body) });
  }
  updateUser(id: string, changes: UserChanges) {
    return this.call<{ user: ManagedUser }>(`/admin/users/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(changes) });
  }

  /** TS-E8-03: verification batches (delivery leads and admins). */
  batches() {
    return this.call<{ items: VerificationBatch[] }>("/verification/batches");
  }
  draftBatch(weekStart: string) {
    return this.call<VerificationBatch>("/verification/batches", { method: "POST", body: JSON.stringify({ weekStart }) });
  }
  batch(batchId: string) {
    return this.call<VerificationBatch>(`/verification/batches/${encodeURIComponent(batchId)}`);
  }
  /** TS-E8-07: outcomes for the lead (all = every outcome). */
  verificationResults(all = false) {
    return this.call<{ items: VerificationResult[] }>(`/verification/results${all ? "?all=true" : ""}`);
  }
  decideVerification(messageId: string, decision: "issue_confirmed" | "no_issue", reason: string) {
    return this.call<{ decision: string; reason: string; decidedBy: string; at: string }>(
      `/verification/messages/${encodeURIComponent(messageId)}/decision`,
      { method: "POST", body: JSON.stringify({ decision, reason }) },
    );
  }
  approveBatch(batchId: string) {
    return this.call<VerificationBatch>(`/verification/batches/${encodeURIComponent(batchId)}/approve`, { method: "POST" });
  }

  /** TS-E3-07: runs waiting for a decision in my scope, oldest first. */
  waitingRuns() {
    return this.call<{ items: (RunView & { requirement: { title: string; client: string } })[] }>("/runs?status=awaiting_approval");
  }
  decideRun(runId: string, decisions: { item: string; decision: "approve" | "reject"; reason: string }[]) {
    return this.call<RunView>(`/runs/${encodeURIComponent(runId)}/decisions`, { method: "POST", body: JSON.stringify({ decisions }) });
  }
  getRun(runId: string) {
    return this.call<RunView>(`/runs/${encodeURIComponent(runId)}`);
  }

  /**
   * TS-E3-05: follows a run's events over SSE until it finishes or `signal` aborts. fetch, not
   * EventSource, because the access token goes in a header. After a drop it reconnects with
   * Last-Event-ID, so the server replays exactly what was missed; `onEvent` sees each seq once.
   */
  async watchRun(
    runId: string,
    onEvent: (e: RunEvent) => void,
    onState: (s: "live" | "reconnecting" | "ended", detail?: string) => void,
    signal: AbortSignal,
    retryMs = 2000,
  ): Promise<void> {
    let last = 0;
    while (!signal.aborted) {
      let ended = false;
      try {
        const headers: Record<string, string> = { Accept: "text/event-stream" };
        if (last) headers["Last-Event-ID"] = String(last);
        let res = await this.raw(`/runs/${encodeURIComponent(runId)}/events`, { headers, signal });
        if (res.status === 401 && (await this.refresh())) res = await this.raw(`/runs/${encodeURIComponent(runId)}/events`, { headers, signal });
        if (!res.ok || !res.body) {
          const body = await res.json().catch(() => ({}));
          if (res.status === 404 || res.status === 403 || res.status === 401) {
            onState("ended", body.detail ?? body.title ?? `Run not available (${res.status})`);
            return;
          }
          throw new Error(`stream refused (${res.status})`);
        }
        onState("live");
        const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
        let buffer = "";
        for (;;) {
          const { value, done } = await reader.read();
          if (done) break;
          const parsed = parseSse(buffer + value);
          buffer = parsed.rest;
          for (const m of parsed.messages) {
            if (m.event === "end") ended = true;
            else if (m.event === "problem") onState("reconnecting", JSON.parse(m.data).message);
            else if (m.id && Number(m.id) > last) {
              last = Number(m.id);
              onEvent(JSON.parse(m.data) as RunEvent);
            }
          }
        }
      } catch (err) {
        if (signal.aborted) return;
        onState("reconnecting", (err as Error).message);
      }
      if (ended) {
        onState("ended");
        return;
      }
      if (signal.aborted) return;
      onState("reconnecting");
      await new Promise((r) => setTimeout(r, retryMs));
    }
  }

  auditQueue(state: "open" | "decided" | "all", page = 1) {
    return this.call<{ items: AuditRow[]; total: number; pageSize: number }>(`/audits/queue?state=${state}&page=${page}`);
  }
  getAudit(id: number) {
    return this.call<AuditDetail>(`/audits/${id}`);
  }
  decide(id: number, body: { flag: string; decision: "accept" | "override"; reason: string }) {
    return this.call<AuditDecision[]>(`/audits/${id}/decisions`, { method: "POST", body: JSON.stringify(body) });
  }
  /** TS-E6-03: the agent execution dashboard (delivery leads and admins). */
  agentMetrics(from: string, to: string) {
    const q = new URLSearchParams({ from, to });
    return this.call<{ summary: DashboardSummary; runs: DashboardRun[] }>(`/metrics/agents?${q}`);
  }
  runIntegrity(runId: string) {
    return this.call<RunIntegrity>(`/metrics/agents/runs/${encodeURIComponent(runId)}/integrity`);
  }
  scorecard(by: "week" | "month") {
    return this.call<{ by: string; rows: ScoreRow[] }>(`/audits/scorecard?by=${by}`);
  }
  cleanup() {
    return this.call<{ total: number; byReason: { file_lost: number; never_attached: number }; byRecruiter: Record<string, number> }>(
      `/audits/cleanup`,
    );
  }
  reminders() {
    return this.call<{ items: Reminder[] }>(`/requirements/reminders`);
  }
  listRequirements(params: { q?: string; status?: string; page?: number; openQuestions?: boolean }) {
    const qs = new URLSearchParams(Object.entries(params).filter(([, v]) => v).map(([k, v]) => [k, String(v)]));
    return this.call<{ items: RequirementRow[]; total: number; page: number; pageSize: number }>(`/requirements?${qs}`);
  }
  getRequirement(id: number) {
    return this.call<RequirementDetail>(`/requirements/${id}`);
  }
  saveConstraints(id: number, c: Constraints) {
    return this.call<{ constraintsVersion: number }>(`/requirements/${id}/constraints`, { method: "PUT", body: JSON.stringify(c) });
  }
  answerQuestion(id: number, qid: string, answer: string) {
    return this.call<{ version: number }>(`/requirements/${id}/questions/${qid}`, {
      method: "PATCH",
      body: JSON.stringify({ action: "answer", answer }),
    });
  }
  dismissQuestion(id: number, qid: string) {
    return this.call<{ version: number }>(`/requirements/${id}/questions/${qid}`, {
      method: "PATCH",
      body: JSON.stringify({ action: "dismiss" }),
    });
  }
  analyse(id: number) {
    return this.call<unknown>(`/requirements/${id}/analyse`, { method: "POST" });
  }
}
