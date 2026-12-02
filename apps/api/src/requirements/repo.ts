import type { Db, Document, Filter } from "mongodb";
import type { RequirementDoc } from "./types.js";

export interface ListQuery {
  scope: Record<string, unknown>; // from requirementScope(user)
  status?: string;
  q?: string;
  openQuestions?: boolean; // TS-E1-09: only requirements with unanswered client questions
  page: number;
  pageSize: number;
}

export interface RequirementRepo {
  list(query: ListQuery): Promise<{ items: RequirementDoc[]; total: number }>;
  get(atsId: number, scope: Record<string, unknown>): Promise<RequirementDoc | null>;
  candidateCounts(refs: string[]): Promise<Map<string, number>>;
  /** Sets only TalentScout-owned fields; synced ATS fields are never written here. */
  update(atsId: number, fields: Partial<RequirementDoc>): Promise<void>;
  /** TS-E1-09: requirements in scope with open questions raised before `before`, oldest first. */
  reminders(scope: Record<string, unknown>, before: Date): Promise<RequirementDoc[]>;
}

const escapeRegex = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

/** Only TalentScout-owned fields may be written by the API (the ATS stays the source of truth). */
const OWNED = ["status", "constraints", "constraintsVersion", "constraintsUpdatedBy", "constraintsUpdatedAt",
  "analysis", "parser", "analysisMeta", "version", "clarifications", "openQuestions", "openQuestionsSince", "openQuestionList"] as const; // prettier-ignore

export function ownedOnly(fields: Partial<RequirementDoc>): Partial<RequirementDoc> {
  const out: Record<string, unknown> = {};
  for (const key of OWNED) if (key in fields) out[key] = fields[key];
  return out as Partial<RequirementDoc>;
}

function statusFilter(status: string | undefined): Filter<Document> {
  if (!status) return {};
  // Requirements never analysed have no status field yet: they count as draft.
  return status === "draft" ? { $or: [{ status: { $eq: "draft" } }, { status: { $exists: false } }] } : { status: { $eq: status } };
}

export class MongoRequirementRepo implements RequirementRepo {
  constructor(private readonly db: Db) {}
  private get col() {
    return this.db.collection<RequirementDoc & Document>("requirements");
  }

  async list({ scope, status, q, openQuestions, page, pageSize }: ListQuery) {
    const parts: Filter<Document>[] = [scope as Filter<Document>, { source: { $eq: "ats" } }, statusFilter(status)];
    if (openQuestions) parts.push({ openQuestions: { $gt: 0 } });
    if (q) {
      // Escaped to a literal and matched inside MongoDB: no regex is built in this process.
      const contains = { $regex: escapeRegex(q), $options: "i" };
      parts.push({ $or: [{ title: contains }, { client: contains }] });
    }
    const filter = { $and: parts };
    const [items, total] = await Promise.all([
      this.col.find(filter, { projection: { _id: 0, jdText: 0, analysis: 0, parser: 0 } })
        .sort({ atsId: -1 }).skip((page - 1) * pageSize).limit(pageSize).toArray(), // prettier-ignore
      this.col.countDocuments(filter),
    ]);
    return { items: items as RequirementDoc[], total };
  }

  async reminders(scope: Record<string, unknown>, before: Date) {
    const filter = { $and: [scope as Filter<Document>, { openQuestions: { $gt: 0 } }, { openQuestionsSince: { $lt: before } }] };
    const rows = await this.col.find(filter, { projection: { _id: 0, jdText: 0, analysis: 0, parser: 0, clarifications: 0 } })
      .sort({ openQuestionsSince: 1 }).limit(100).toArray(); // prettier-ignore
    return rows as RequirementDoc[];
  }

  async get(atsId: number, scope: Record<string, unknown>) {
    const doc = await this.col.findOne({ $and: [scope as Filter<Document>, { atsId: { $eq: atsId } }] }, { projection: { _id: 0 } });
    return (doc as RequirementDoc | null) ?? null;
  }

  async candidateCounts(refs: string[]) {
    const rows = await this.db
      .collection("candidates")
      .aggregate<{ _id: string; n: number }>([
        { $match: { requirementRef: { $in: refs.filter((r) => typeof r === "string") } } },
        { $group: { _id: "$requirementRef", n: { $sum: 1 } } },
      ])
      .toArray();
    return new Map(rows.map((r) => [r._id, r.n]));
  }

  async update(atsId: number, fields: Partial<RequirementDoc>) {
    await this.col.updateOne({ atsId: { $eq: atsId } }, { $set: ownedOnly(fields) });
  }
}

/** In-memory version for tests. Understands the filter shapes requirementScope() produces. */
export class MemoryRequirementRepo implements RequirementRepo {
  docs = new Map<number, RequirementDoc>();
  candidates: { requirementRef: string }[] = [];

  private inScope(doc: RequirementDoc, scope: Record<string, unknown>): boolean {
    if (Object.keys(scope).length === 0) return true;
    if ("client" in scope) return (scope.client as { $in: string[] }).$in.includes(doc.client);
    if ("$or" in scope) {
      const id = (scope.$or as { assignedRecruiterId: number }[])[0]!.assignedRecruiterId;
      return doc.assignedRecruiterId === id || doc.assignedSourcerId === id;
    }
    return false; // { _id: { $in: [] } }: nothing
  }

  async list({ scope, status, q, openQuestions, page, pageSize }: ListQuery) {
    const all = [...this.docs.values()]
      .filter((d) => this.inScope(d, scope))
      .filter((d) => !openQuestions || (d.openQuestions ?? 0) > 0)
      .filter((d) => !status || (d.status ?? "draft") === status)
      .filter((d) => !q || `${d.title} ${d.client}`.toLowerCase().includes(q.toLowerCase()))
      .sort((a, b) => b.atsId - a.atsId);
    return { items: all.slice((page - 1) * pageSize, page * pageSize), total: all.length };
  }
  async get(atsId: number, scope: Record<string, unknown>) {
    const d = this.docs.get(atsId);
    return d && this.inScope(d, scope) ? structuredClone(d) : null;
  }
  async reminders(scope: Record<string, unknown>, before: Date) {
    return [...this.docs.values()]
      .filter((d) => this.inScope(d, scope) && (d.openQuestions ?? 0) > 0 && d.openQuestionsSince && d.openQuestionsSince < before)
      .sort((a, b) => a.openQuestionsSince!.getTime() - b.openQuestionsSince!.getTime())
      .map((d) => structuredClone(d));
  }
  async candidateCounts(refs: string[]) {
    const m = new Map<string, number>();
    for (const c of this.candidates) if (refs.includes(c.requirementRef)) m.set(c.requirementRef, (m.get(c.requirementRef) ?? 0) + 1);
    return m;
  }
  async update(atsId: number, fields: Partial<RequirementDoc>) {
    const d = this.docs.get(atsId);
    if (d) Object.assign(d, ownedOnly(fields));
  }
}
