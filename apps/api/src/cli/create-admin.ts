/**
 * Create the first admin (or reset an admin's password). Reads the password from the environment
 * so it never appears on a command line or in shell history:
 *   ADMIN_EMAIL=you@hrgp.in ADMIN_PASSWORD=... node apps/api/dist/cli/create-admin.js
 */
import { randomUUID } from "node:crypto";
import { MongoAuthRepo } from "../auth/repo.js";
import { AuthService } from "../auth/service.js";
import { loadConfig } from "../config.js";

const config = loadConfig();
const email = (process.env.ADMIN_EMAIL ?? "").trim().toLowerCase();
const password = process.env.ADMIN_PASSWORD ?? "";
if (!email.includes("@") || password.length < 12) {
  console.error("Set ADMIN_EMAIL and ADMIN_PASSWORD (at least 12 characters).");
  process.exit(2);
}
const repo = await MongoAuthRepo.connect(config.MONGODB_URI, config.MONGODB_DB);
const auth = new AuthService(repo, config.JWT_SECRET, config.BCRYPT_COST);
const passwordHash = await auth.hashPassword(password);
const existing = await repo.findUserByEmail(email);
if (existing) {
  await repo.updateUser(existing.id, { passwordHash, role: "admin", disabled: false });
  await auth.revokeUser(existing.id);
  console.log("admin updated");
} else {
  await repo.insertUser({
    id: randomUUID(),
    email,
    passwordHash,
    role: "admin",
    clientIds: [],
    atsTeamMemberId: null,
    disabled: false,
    tokenVersion: 0,
    createdAt: new Date(),
  });
  console.log("admin created");
}
await repo.close();
