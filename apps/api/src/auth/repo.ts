import { type Db, MongoClient } from "mongodb";
import type { RefreshToken, User } from "./types.js";

/** Storage for users and refresh tokens. Mongo in the app, in-memory in unit tests. */
export interface AuthRepo {
  findUserByEmail(email: string): Promise<User | null>;
  findUserById(id: string): Promise<User | null>;
  listUsers(): Promise<User[]>;
  insertUser(user: User): Promise<void>; // throws DuplicateEmail
  updateUser(id: string, patch: Partial<Omit<User, "id">>): Promise<User | null>;
  bumpTokenVersion(userId: string): Promise<void>;
  insertRefresh(token: RefreshToken): Promise<void>;
  /** Atomically marks an unused, unrevoked, unexpired token as used. Null if that is not possible. */
  consumeRefresh(hash: string, now: Date): Promise<RefreshToken | null>;
  findRefresh(hash: string): Promise<RefreshToken | null>;
  revokeAllRefresh(userId: string, now: Date): Promise<number>;
  revokeFamily(familyId: string, now: Date): Promise<void>;
  /** TS-E1-11: append-only record of admin changes to users (never a password or hash). */
  recordAdminAction(entry: AdminAction): Promise<void>;
}

export interface AdminAction {
  action: "user_created" | "user_updated" | "candidate_erased";
  userId: string;
  fields: string[];
  by: string;
  at: Date;
}

export class DuplicateEmail extends Error {}

export class MemoryAuthRepo implements AuthRepo {
  users = new Map<string, User>();
  tokens = new Map<string, RefreshToken>();
  adminActions: AdminAction[] = [];

  async recordAdminAction(entry: AdminAction) {
    this.adminActions.push({ ...entry });
  }

  async findUserByEmail(email: string) {
    return [...this.users.values()].find((u) => u.email === email) ?? null;
  }
  async findUserById(id: string) {
    return this.users.get(id) ?? null;
  }
  async listUsers() {
    return [...this.users.values()];
  }
  async insertUser(user: User) {
    if (await this.findUserByEmail(user.email)) throw new DuplicateEmail(user.email);
    this.users.set(user.id, { ...user });
  }
  async updateUser(id: string, patch: Partial<Omit<User, "id">>) {
    const user = this.users.get(id);
    if (!user) return null;
    Object.assign(user, patch);
    return { ...user };
  }
  async bumpTokenVersion(userId: string) {
    const user = this.users.get(userId);
    if (user) user.tokenVersion += 1;
  }
  async insertRefresh(token: RefreshToken) {
    this.tokens.set(token.hash, { ...token });
  }
  async consumeRefresh(hash: string, now: Date) {
    const t = this.tokens.get(hash);
    if (!t || t.usedAt || t.revokedAt || t.expiresAt <= now) return null;
    t.usedAt = now;
    return { ...t };
  }
  async findRefresh(hash: string) {
    const t = this.tokens.get(hash);
    return t ? { ...t } : null;
  }
  async revokeAllRefresh(userId: string, now: Date) {
    let n = 0;
    for (const t of this.tokens.values()) {
      if (t.userId === userId && !t.revokedAt) {
        t.revokedAt = now;
        n += 1;
      }
    }
    return n;
  }
  async revokeFamily(familyId: string, now: Date) {
    for (const t of this.tokens.values()) if (t.familyId === familyId && !t.revokedAt) t.revokedAt = now;
  }
}

/**
 * Values used in MongoDB filters must be plain strings, compared with $eq: an object such as
 * {"$ne": ""} coming from a request can then never become a query operator (NoSQL injection).
 * Request bodies are validated with zod first; this is the second layer.
 */
function eq(value: unknown): { $eq: string } {
  if (typeof value !== "string") throw new TypeError("expected a string");
  return { $eq: value };
}

const USER_FIELDS = [
  "email", "passwordHash", "role", "clientIds", "atsTeamMemberId", "disabled", "tokenVersion", "createdAt",
] as const; // prettier-ignore

/** Copies only known user fields into $set, so a request can never add operators or other fields. */
function userSet(patch: Partial<Omit<User, "id">>): Partial<Omit<User, "id">> {
  const out: Record<string, unknown> = {};
  for (const key of USER_FIELDS) if (key in patch) out[key] = patch[key];
  return out as Partial<Omit<User, "id">>;
}

type UserDoc = Omit<User, "id"> & { _id: string };
type TokenDoc = Omit<RefreshToken, "hash"> & { _id: string };

const fromUserDoc = ({ _id, ...rest }: UserDoc): User => ({ id: _id, ...rest });
const fromTokenDoc = ({ _id, ...rest }: TokenDoc): RefreshToken => ({ hash: _id, ...rest });

export class MongoAuthRepo implements AuthRepo {
  private constructor(
    private readonly client: MongoClient,
    private readonly db: Db,
  ) {}

  async recordAdminAction(entry: AdminAction) {
    await this.db.collection("admin_actions").insertOne({ ...entry });
  }

  static async connect(uri: string, dbName: string): Promise<MongoAuthRepo> {
    const client = new MongoClient(uri, { serverSelectionTimeoutMS: 10_000 });
    await client.connect();
    const repo = new MongoAuthRepo(client, client.db(dbName));
    await repo.users.createIndex({ email: 1 }, { unique: true });
    await repo.tokens.createIndex({ userId: 1 });
    await repo.tokens.createIndex({ familyId: 1 });
    // Expired refresh tokens are removed by MongoDB a day after they expire.
    await repo.tokens.createIndex({ expiresAt: 1 }, { expireAfterSeconds: 86_400 });
    return repo;
  }

  close() {
    return this.client.close();
  }
  /** The same database, for the other repositories (one connection pool per process). */
  get database(): Db {
    return this.db;
  }
  private get users() {
    return this.db.collection<UserDoc>("users");
  }
  private get tokens() {
    return this.db.collection<TokenDoc>("refresh_tokens");
  }

  async findUserByEmail(email: string) {
    const d = await this.users.findOne({ email: eq(email) });
    return d ? fromUserDoc(d) : null;
  }
  async findUserById(id: string) {
    const d = await this.users.findOne({ _id: eq(id) });
    return d ? fromUserDoc(d) : null;
  }
  async listUsers() {
    return (await this.users.find({}).sort({ email: 1 }).toArray()).map(fromUserDoc);
  }
  async insertUser({ id, ...rest }: User) {
    try {
      await this.users.insertOne({ _id: id, ...rest });
    } catch (err) {
      if ((err as { code?: number }).code === 11000) throw new DuplicateEmail(rest.email);
      throw err;
    }
  }
  async updateUser(id: string, patch: Partial<Omit<User, "id">>) {
    const d = await this.users.findOneAndUpdate({ _id: eq(id) }, { $set: userSet(patch) }, { returnDocument: "after" });
    return d ? fromUserDoc(d) : null;
  }
  async bumpTokenVersion(userId: string) {
    await this.users.updateOne({ _id: eq(userId) }, { $inc: { tokenVersion: 1 } });
  }
  async insertRefresh({ hash, ...rest }: RefreshToken) {
    await this.tokens.insertOne({ _id: hash, ...rest });
  }
  async consumeRefresh(hash: string, now: Date) {
    const d = await this.tokens.findOneAndUpdate(
      { _id: eq(hash), usedAt: null, revokedAt: null, expiresAt: { $gt: now } },
      { $set: { usedAt: now } },
      { returnDocument: "after" },
    );
    return d ? fromTokenDoc(d) : null;
  }
  async findRefresh(hash: string) {
    const d = await this.tokens.findOne({ _id: eq(hash) });
    return d ? fromTokenDoc(d) : null;
  }
  async revokeAllRefresh(userId: string, now: Date) {
    return (await this.tokens.updateMany({ userId: eq(userId), revokedAt: null }, { $set: { revokedAt: now } })).modifiedCount;
  }
  async revokeFamily(familyId: string, now: Date) {
    await this.tokens.updateMany({ familyId: eq(familyId), revokedAt: null }, { $set: { revokedAt: now } });
  }
}
