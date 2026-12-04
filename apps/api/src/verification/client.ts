/** The agents service's verification-batch endpoints (TS-E8-03), with the shared service token. */
export interface BatchMessage {
  messageId: string;
  submissionRef: string;
  requirementRef: string;
  ownerKey: string | null;
  reason: "flagged" | "sample";
  to: string;
  subject: string;
  body: string;
  status: string;
}

export interface Batch {
  batchId: string;
  weekStart: string;
  status: "draft" | "approved" | string;
  createdBy: string;
  createdAt: string;
  approvedBy?: string | null;
  approvedAt?: string | null;
  approvalId?: string | null;
  templateVersion: string;
  counts: {
    messages: number;
    flagged: number;
    sample: number;
    leftOut: Record<string, number>;
  };
  requirementRefs: string[] | null; // null: an admin's batch over every requirement
  messages?: BatchMessage[];
}

/** TS-E8-07: one outcome for the lead: the email, the reply and the recruiter's entry side by side. */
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
  entered: Record<string, unknown>;
  sentAt: string | null;
  followUpSentAt: string | null;
  reply: {
    receivedAt: string;
    text: string;
    fromCandidate: boolean;
    mismatches: {
      field: string;
      entered: number;
      said: number;
      quote: string;
    }[];
    interested: string | null;
    confidence: string | null;
  } | null;
  decision: {
    decision: string;
    reason: string;
    decidedBy: string;
    at: string;
  } | null;
}

export interface VerificationClient {
  create(
    weekStart: string,
    createdBy: string,
    requirementRefs: string[] | null,
  ): Promise<Batch>;
  list(): Promise<Batch[]>;
  get(batchId: string): Promise<Batch | null>;
  approve(batchId: string, decidedBy: string): Promise<Batch>;
  /** TS-E8-07: outcomes (all = every outcome, otherwise those for the lead). */
  results?(all: boolean): Promise<VerificationResult[]>;
  decide?(
    messageId: string,
    decision: "issue_confirmed" | "no_issue",
    reason: string,
    decidedBy: string,
  ): Promise<{
    decision: string;
    reason: string;
    decidedBy: string;
    at: string;
  }>;
  /** TS-E8-09: the candidate's unsubscribe link. null = the link is not recognised. */
  unsubscribe?(
    messageId: string,
    token: string,
  ): Promise<"opted_out" | "already_opted_out" | null>;
}

export class VerificationError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

export class HttpVerificationClient implements VerificationClient {
  constructor(
    private readonly baseUrl: string,
    private readonly token: string,
  ) {}

  private async call<T>(path: string, init: RequestInit = {}): Promise<T> {
    let res: Response;
    try {
      res = await fetch(new URL(path, this.baseUrl), {
        ...init,
        headers: {
          "Content-Type": "application/json",
          "X-Service-Token": this.token,
        },
        signal: AbortSignal.timeout(60_000),
      });
    } catch {
      throw new VerificationError(
        503,
        "The agent service is not reachable. Try again later.",
      );
    }
    const body = (await res.json().catch(() => ({}))) as { detail?: unknown };
    if (!res.ok) {
      const detail =
        typeof body.detail === "string"
          ? body.detail
          : `Request refused (${res.status})`;
      throw new VerificationError(
        [404, 409, 422].includes(res.status) ? res.status : 502,
        detail,
      );
    }
    return body as T;
  }

  create(
    weekStart: string,
    createdBy: string,
    requirementRefs: string[] | null,
  ) {
    return this.call<Batch>("/v1/verification/batches", {
      method: "POST",
      body: JSON.stringify({ weekStart, createdBy, requirementRefs }),
    });
  }
  async list() {
    return (await this.call<{ items: Batch[] }>("/v1/verification/batches"))
      .items;
  }
  async get(batchId: string) {
    try {
      return await this.call<Batch>(
        `/v1/verification/batches/${encodeURIComponent(batchId)}`,
      );
    } catch (err) {
      if (err instanceof VerificationError && err.status === 404) return null;
      throw err;
    }
  }
  approve(batchId: string, decidedBy: string) {
    return this.call<Batch>(
      `/v1/verification/batches/${encodeURIComponent(batchId)}/approve`,
      { method: "POST", body: JSON.stringify({ decidedBy }) },
    );
  }
  async results(all: boolean) {
    return (
      await this.call<{ items: VerificationResult[] }>(
        `/v1/verification/results${all ? "?all=true" : ""}`,
      )
    ).items;
  }
  decide(
    messageId: string,
    decision: "issue_confirmed" | "no_issue",
    reason: string,
    decidedBy: string,
  ) {
    return this.call<{
      decision: string;
      reason: string;
      decidedBy: string;
      at: string;
    }>(`/v1/verification/messages/${encodeURIComponent(messageId)}/decision`, {
      method: "POST",
      body: JSON.stringify({ decision, reason, decidedBy }),
    });
  }
  async unsubscribe(messageId: string, token: string) {
    try {
      const out = await this.call<{
        status: "opted_out" | "already_opted_out";
      }>("/v1/verification/unsubscribe", {
        method: "POST",
        body: JSON.stringify({ messageId, token }),
      });
      return out.status;
    } catch (err) {
      if (err instanceof VerificationError && [404, 422].includes(err.status))
        return null;
      throw err;
    }
  }
}

export const noVerification: VerificationClient = {
  create: () =>
    Promise.reject(new VerificationError(503, "Verification is not available")),
  list: async () => [],
  get: async () => null,
  approve: () =>
    Promise.reject(new VerificationError(503, "Verification is not available")),
};
