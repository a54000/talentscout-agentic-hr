/** The agents service's run endpoints (TS-E3-06), called with the shared service token. */
export interface RunDecision {
  item: string;
  decision: "approve" | "reject";
  reason: string;
}

export interface RunView {
  runId: string;
  requirementRef: string;
  startedBy: string;
  status: string;
  plan: { step: number; agent: string; goal: string; success_criterion: string }[] | null;
  pendingApproval: { kind: "shortlist" | "escalation"; escalation: string | null; qualified: number } | null;
  escalation: string | null;
  decision: Record<string, unknown> | null;
  createdAt: string;
  endedAt: string | null;
}

export interface RunClient {
  start(requirementRef: string, constraints: Record<string, unknown>, startedBy: string): Promise<RunView>;
  get(runId: string): Promise<RunView | null>;
  decide(runId: string, decidedBy: string, decisions: RunDecision[]): Promise<RunView>;
}

export class RunServiceError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

export class HttpRunClient implements RunClient {
  constructor(
    private readonly baseUrl: string,
    private readonly token: string,
    private readonly timeoutMs = 300_000,
  ) {}

  private async call(path: string, init: RequestInit = {}): Promise<Response> {
    try {
      return await fetch(new URL(path, this.baseUrl), {
        ...init,
        headers: { "Content-Type": "application/json", "X-Service-Token": this.token },
        signal: AbortSignal.timeout(this.timeoutMs),
      });
    } catch {
      throw new RunServiceError(503, "The agent service is not reachable. Try again later.");
    }
  }

  private async parse(res: Response): Promise<RunView> {
    if (res.ok) return (await res.json()) as RunView;
    const body = (await res.json().catch(() => ({}))) as { detail?: unknown };
    const detail = typeof body.detail === "string" ? body.detail : `Run request refused (${res.status})`;
    // 409 (not waiting) and 422 (invalid decisions) are the caller's to fix; anything else is ours.
    throw new RunServiceError(res.status === 409 || res.status === 422 ? res.status : 502, detail);
  }

  async start(requirementRef: string, constraints: Record<string, unknown>, startedBy: string) {
    return this.parse(await this.call("/v1/runs", { method: "POST", body: JSON.stringify({ requirementRef, constraints, startedBy }) }));
  }

  async get(runId: string) {
    const res = await this.call(`/v1/runs/${encodeURIComponent(runId)}`);
    return res.status === 404 ? null : this.parse(res);
  }

  async decide(runId: string, decidedBy: string, decisions: RunDecision[]) {
    const res = await this.call(`/v1/runs/${encodeURIComponent(runId)}/decisions`, {
      method: "POST",
      body: JSON.stringify({ decidedBy, decisions }),
    });
    return this.parse(res);
  }
}
