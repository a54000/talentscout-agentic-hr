/** The agents service's dashboard endpoints (TS-E6-03), called with the shared service token. */
export interface RunRow {
  runId: string;
  requirementRef: string | null;
  status: string;
  replans: number;
  iterations: number;
  createdAt: string;
  endedAt: string | null;
  durationSeconds: number | null;
  tokens: number;
  routes: Record<string, number>;
  usage: Record<string, { calls: number; tokensIn: number; tokensOut: number }>;
  notionalCostUsd: number;
  evidence: { claims: number; supported: number };
  escalated: boolean;
  links: { timeline: string; integrity: string; trace: string | null };
}

export interface Period {
  from: string;
  to: string;
}

export type Summary = Period & Record<string, unknown>;

export interface MetricsClient {
  runs(period: Partial<Period>, limit: number): Promise<Period & { items: RunRow[] }>;
  summary(period: Partial<Period>): Promise<Summary>;
  integrity(runId: string): Promise<Record<string, unknown> | null>;
}

const err = (status: number, message: string) =>
  Object.assign(new Error(message), { status });

export class HttpMetricsClient implements MetricsClient {
  constructor(
    private readonly baseUrl: string,
    private readonly token: string,
    private readonly timeoutMs = 30_000,
  ) {}

  private async get(path: string, query: Record<string, string | undefined> = {}) {
    const url = new URL(path, this.baseUrl);
    for (const [k, v] of Object.entries(query)) if (v) url.searchParams.set(k, v);
    let res: Response;
    try {
      res = await fetch(url, {
        headers: { "X-Service-Token": this.token },
        signal: AbortSignal.timeout(this.timeoutMs),
      });
    } catch {
      throw err(503, "The agent service is not reachable. Try again later.");
    }
    if (res.status === 404) return null;
    if (res.status === 422) throw err(422, "The period must be positive and at most a year");
    if (!res.ok) throw err(502, `Dashboard request refused (${res.status})`);
    return (await res.json()) as Record<string, unknown>;
  }

  async runs(period: Partial<Period>, limit: number) {
    return (await this.get("/v1/dashboard/runs", { ...period, limit: String(limit) })) as unknown as Period & {
      items: RunRow[];
    };
  }

  async summary(period: Partial<Period>) {
    return (await this.get("/v1/dashboard/summary", period)) as Summary;
  }

  async integrity(runId: string) {
    return this.get(`/v1/runs/${encodeURIComponent(runId)}/integrity`);
  }
}

export const noMetrics: MetricsClient = {
  runs: () => Promise.reject(err(503, "The dashboard is not configured")),
  summary: () => Promise.reject(err(503, "The dashboard is not configured")),
  integrity: async () => null,
};
