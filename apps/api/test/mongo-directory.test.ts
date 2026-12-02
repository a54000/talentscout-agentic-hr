import { randomUUID } from "node:crypto";
import { MongoClient } from "mongodb";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { MongoAtsDirectory } from "../src/admin/directory.js";

const uri = process.env.TEST_MONGODB_URI;

/** TS-E1-11: the admin screen's pickers, read from what the connector syncs. */
describe.skipIf(!uri)("MongoAtsDirectory", () => {
  const dbName = `ts_dir_${randomUUID().slice(0, 8)}`;
  let client: MongoClient;
  let dir: MongoAtsDirectory;
  beforeAll(async () => {
    client = await new MongoClient(uri!).connect();
    const db = client.db(dbName);
    await db.collection("team_members").insertMany([
      { externalRef: "ats:13", source: "ats", atsId: 13, name: "Ravi (synthetic)", role: "Recruiter" },
      { externalRef: "ats:12", source: "ats", atsId: 12, name: "Asha (synthetic)", role: "Lead" },
    ]);
    await db.collection("requirements").insertMany([
      { externalRef: "ats:1", client: "Other" },
      { externalRef: "ats:2", client: "Fictional Bank" },
      { externalRef: "ats:3", client: "Fictional Bank" },
      { externalRef: "ats:4", client: "" },
    ]);
    dir = new MongoAtsDirectory(db);
  });
  afterAll(async () => {
    await client?.db(dbName).dropDatabase();
    await client?.close();
  });

  it("lists team members by name and distinct client names", async () => {
    expect(await dir.team()).toEqual([
      { id: 12, name: "Asha (synthetic)", role: "Lead" },
      { id: 13, name: "Ravi (synthetic)", role: "Recruiter" },
    ]);
    expect(await dir.clients()).toEqual(["Fictional Bank", "Other"]);
  });
});
