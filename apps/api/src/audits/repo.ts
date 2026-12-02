import type { Db, Document } from "mongodb";
import type { AuditDoc, AuditScope, Decision, SubmissionInfo } from "./types.js";

export interface AuditRepo {
  /** The latest audit version of every submission in scope. */
  latest(scope: AuditScope): Promise<AuditDoc[]>;
  get(submissionRef: string, scope: AuditScope): Promise<AuditDoc | null>;
  decisions(submissionRefs: string[]): Promise<Decision[]>;
  decide(decision: Decision): Promise<void>;
  info(submissionRefs: string[]): Promise<Map<string, SubmissionInfo>>;
  requirementRefsForClients(clientIds: string[]): Promise<string[]>;
}

function scopeFilter(scope: AuditScope): Document {
  const parts: Document[] = [];
  if (scope.requirementRefs) parts.push({ requirementRef: { $in: scope.requirementRefs } });
  if (scope.recruiterEmail !== undefined) {
    const uploaded = { recruiterEmail: { $eq: scope.recruiterEmail } };
    // TS-E7-09: what they sourced, plus what they uploaded with no sourcer recorded.
    parts.push(
      scope.teamMemberId
        ? { $or: [{ sourcerId: { $eq: scope.teamMemberId } }, { $and: [{ sourcerId: { $eq: null } }, uploaded] }] }
        : uploaded,
    );
  }
  return parts.length ? { $and: parts } : {};
}

export class MongoAuditRepo implements AuditRepo {
  constructor(private readonly db: Db) {}

  async latest(scope: AuditScope) {
    const rows = await this.db.collection("submission_audits").aggregate([
      { $match: scopeFilter(scope) },
      { $sort: { submissionRef: 1, version: -1 } },
      { $group: { _id: "$submissionRef", doc: { $first: "$$ROOT" } } },
      { $replaceRoot: { newRoot: "$doc" } },
      { $project: { _id: 0, auditKey: 0, cvFileSha256: 0 } },
    ]).toArray(); // prettier-ignore
    return rows as unknown as AuditDoc[];
  }

  async get(submissionRef: string, scope: AuditScope) {
    const doc = await this.db.collection("submission_audits").findOne(
      { $and: [{ submissionRef: { $eq: submissionRef } }, scopeFilter(scope)] },
      { sort: { version: -1 }, projection: { _id: 0, auditKey: 0, cvFileSha256: 0 } },
    );
    return doc as unknown as AuditDoc | null;
  }

  async decisions(submissionRefs: string[]) {
    const rows = await this.db.collection("audit_decisions")
      .find({ submissionRef: { $in: submissionRefs } }, { projection: { _id: 0 } }).toArray(); // prettier-ignore
    return rows as unknown as Decision[];
  }

  async decide(d: Decision) {
    // One decision per flag of an audit version; a new decision replaces the old one (the history
    // of who decided what stays in the audit trail of the API logs).
    // Built field by field from typed values, so a request can never add operators or other fields.
    const doc: Decision = {
      submissionRef: String(d.submissionRef), auditVersion: Number(d.auditVersion), flag: String(d.flag),
      decision: d.decision === "override" ? "override" : "accept", reason: String(d.reason), by: String(d.by),
      at: new Date(d.at),
    }; // prettier-ignore
    await this.db.collection("audit_decisions").updateOne(
      { submissionRef: { $eq: doc.submissionRef }, auditVersion: { $eq: doc.auditVersion }, flag: { $eq: doc.flag } },
      { $set: doc },
      { upsert: true },
    );
  }

  async info(submissionRefs: string[]) {
    const cands = await this.db.collection("candidates")
      .find({ externalRef: { $in: submissionRefs } }, { projection: { _id: 0, externalRef: 1, requirementRef: 1, currentTitle: 1, "pii.name": 1 } })
      .toArray(); // prettier-ignore
    const reqRefs = [...new Set(cands.map((c) => c.requirementRef).filter(Boolean))];
    const reqs = await this.db.collection("requirements")
      .find({ externalRef: { $in: reqRefs } }, { projection: { _id: 0, externalRef: 1, title: 1, client: 1 } }).toArray(); // prettier-ignore
    const byReq = new Map(reqs.map((r) => [r.externalRef as string, r]));
    return new Map(
      cands.map((c) => {
        const r = byReq.get(c.requirementRef) ?? {};
        return [c.externalRef as string, { candidateName: c.pii?.name ?? "", currentTitle: c.currentTitle ?? "",
          requirementTitle: (r as Document).title ?? "", client: (r as Document).client ?? "" }]; // prettier-ignore
      }),
    );
  }

  async requirementRefsForClients(clientIds: string[]) {
    const rows = await this.db.collection("requirements")
      .find({ client: { $in: clientIds } }, { projection: { _id: 0, externalRef: 1 } }).toArray(); // prettier-ignore
    return rows.map((r) => r.externalRef as string);
  }
}

/** For tests: the same behaviour over arrays. */
export class MemoryAuditRepo implements AuditRepo {
  audits: AuditDoc[] = [];
  saved: Decision[] = [];
  submissions = new Map<string, SubmissionInfo & { requirementRef: string }>();
  requirements = new Map<string, { client: string }>();

  private inScope(a: AuditDoc, scope: AuditScope) {
    return (!scope.requirementRefs || scope.requirementRefs.includes(a.requirementRef)) &&
      (scope.recruiterEmail === undefined ||
        (scope.teamMemberId && a.sourcerId === scope.teamMemberId) ||
        ((scope.teamMemberId ? a.sourcerId == null : true) && a.recruiterEmail === scope.recruiterEmail)); // prettier-ignore
  }
  async latest(scope: AuditScope) {
    const best = new Map<string, AuditDoc>();
    for (const a of this.audits) {
      if (!this.inScope(a, scope)) continue;
      const cur = best.get(a.submissionRef);
      if (!cur || a.version > cur.version) best.set(a.submissionRef, a);
    }
    return [...best.values()];
  }
  async get(ref: string, scope: AuditScope) {
    return (await this.latest(scope)).find((a) => a.submissionRef === ref) ?? null;
  }
  async decisions(refs: string[]) {
    return this.saved.filter((d) => refs.includes(d.submissionRef));
  }
  async decide(d: Decision) {
    this.saved = this.saved.filter((x) => !(x.submissionRef === d.submissionRef && x.auditVersion === d.auditVersion && x.flag === d.flag));
    this.saved.push(d);
  }
  async info(refs: string[]) {
    return new Map(refs.filter((r) => this.submissions.has(r)).map((r) => [r, this.submissions.get(r)!]));
  }
  async requirementRefsForClients(clientIds: string[]) {
    return [...this.requirements].filter(([, r]) => clientIds.includes(r.client)).map(([ref]) => ref);
  }
}
