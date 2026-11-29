/** API client. The access token lives only in memory; the refresh token is an HttpOnly cookie the
 * page cannot read. On a 401 the client refreshes once and retries. */

export interface User {
  id: string;
  email: string;
  role: "recruiter" | "delivery_lead" | "admin";
}
export type Status = "draft" | "analysed" | "needs_human";
export interface RequirementRow {
  id: number;
  title: string;
  client: string;
  atsStatus: string;
  status: Status;
  candidateCount: number;
  hasConstraints: boolean;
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

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
    readonly fields: { field: string; message: string }[] = [],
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
    if (!res.ok) throw new ApiError(res.status, body.detail ?? body.title ?? `Request failed (${res.status})`, body.errors);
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

  async logout(): Promise<void> {
    await this.raw("/auth/logout", { method: "POST" }).catch(() => undefined);
    this.token = null;
    this.user = null;
  }

  listRequirements(params: { q?: string; status?: string; page?: number }) {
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
