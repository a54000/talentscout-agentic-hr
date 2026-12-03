import type { AgentAnalysis, ConstraintsInput } from "./types.js";

export interface AnsweredQuestion {
  question: string;
  answer: string;
}

export interface AgentClient {
  analyse(
    jdText: string,
    atsTitle: string,
    constraints: ConstraintsInput | undefined,
    clarifications?: AnsweredQuestion[],
  ): Promise<AgentAnalysis>;
  /** TS-E5-10 (DPDP): delete every TalentScout copy of one candidate. */
  erase?(
    candidateRef: string,
    requestedBy: string,
  ): Promise<{
    candidateRef: string;
    at: string;
    counts: Record<string, number>;
  }>;
}

export class AgentUnavailable extends Error {
  readonly status = 503;
}

/** Calls the internal agent service with the shared service token (HLD §5). */
export class HttpAgentClient implements AgentClient {
  constructor(
    private readonly baseUrl: string,
    private readonly token: string,
    private readonly timeoutMs = 300_000, // a local 8B model can take minutes on the Mac
  ) {}

  async analyse(
    jdText: string,
    atsTitle: string,
    c: ConstraintsInput | undefined,
    clarifications: AnsweredQuestion[] = [],
  ): Promise<AgentAnalysis> {
    const constraints = c && {
      min_experience_years: c.minExperienceYears,
      max_experience_years: c.maxExperienceYears,
      locations: c.locations.length ? c.locations : null,
      work_mode: c.workMode,
      budget_max_lpa: c.budgetMaxLpa,
      notice_max_days: c.noticeMaxDays,
    };
    let res: Response;
    try {
      res = await fetch(new URL("/v1/requirements/analyse", this.baseUrl), {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Service-Token": this.token,
        },
        body: JSON.stringify({ jdText, atsTitle, constraints, clarifications }),
        signal: AbortSignal.timeout(this.timeoutMs),
      });
    } catch {
      throw new AgentUnavailable(
        "The analysis service is not reachable. Try again later.",
      );
    }
    if (res.status === 503 || res.status >= 500)
      throw new AgentUnavailable(
        "No model is available right now. Try again later.",
      );
    if (!res.ok)
      throw Object.assign(new Error(`Analysis was refused (${res.status})`), {
        status: 502,
      });
    return (await res.json()) as AgentAnalysis;
  }

  async erase(candidateRef: string, requestedBy: string) {
    let res: Response;
    try {
      res = await fetch(new URL("/v1/privacy/erasures", this.baseUrl), {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Service-Token": this.token,
        },
        body: JSON.stringify({ candidateRef, requestedBy }),
        signal: AbortSignal.timeout(30_000),
      });
    } catch {
      throw new AgentUnavailable(
        "The agent service is not reachable. Nothing was erased; try again.",
      );
    }
    if (!res.ok)
      throw new AgentUnavailable(
        `Erasure refused (${res.status}); nothing was erased. Try again.`,
      );
    return (await res.json()) as {
      candidateRef: string;
      at: string;
      counts: Record<string, number>;
    };
  }
}
