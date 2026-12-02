import type { Db } from "mongodb";

/** TS-E1-11: what the admin picks from when creating a login. Names and roles only: the connector
 * syncs ATS team members as id, name and role (no email or phone; TS-E7-09). */
export interface TeamMember {
  id: number;
  name: string;
  role: string;
}

export interface AtsDirectory {
  team(): Promise<TeamMember[]>;
  /** Client names that have requirements in TalentScout (what a delivery lead's scope matches). */
  clients(): Promise<string[]>;
}

export class MongoAtsDirectory implements AtsDirectory {
  constructor(private readonly db: Db) {}

  async team() {
    const rows = await this.db
      .collection("team_members")
      .find({}, { projection: { _id: 0, atsId: 1, name: 1, role: 1 } })
      .sort({ name: 1 })
      .toArray();
    return rows.map((r) => ({ id: Number(r.atsId), name: String(r.name ?? ""), role: String(r.role ?? "") }));
  }

  async clients() {
    const names = (await this.db.collection("requirements").distinct("client")) as unknown[];
    return names.filter((n): n is string => typeof n === "string" && n.trim() !== "").sort((a, b) => a.localeCompare(b));
  }
}

export class MemoryAtsDirectory implements AtsDirectory {
  constructor(
    public members: TeamMember[] = [],
    public clientNames: string[] = [],
  ) {}
  async team() {
    return [...this.members].sort((a, b) => a.name.localeCompare(b.name));
  }
  async clients() {
    return [...this.clientNames].sort((a, b) => a.localeCompare(b));
  }
}
