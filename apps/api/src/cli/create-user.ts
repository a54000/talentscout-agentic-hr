/**
 * Create a recruiter or delivery lead (or update one: role, scope and password; signs them out).
 * Settings come from the environment, so the password never appears on a command line:
 *   USER_EMAIL, USER_PASSWORD, USER_ROLE (recruiter | delivery_lead),
 *   USER_TEAM_MEMBER_ID (recruiter: ATS team member id), USER_CLIENTS (lead: "Client A;Client B").
 * Ids and client names come from ops/dev/ats_team_list.sh. Runbook K.
 */
import { randomUUID } from "node:crypto";
import { MongoAuthRepo } from "../auth/repo.js";
import { AuthService } from "../auth/service.js";
import { loadConfig } from "../config.js";
import { userFromEnv } from "./user-env.js";

const settings = userFromEnv(process.env);
if ("error" in settings) {
  console.error(settings.error);
  process.exit(2);
}
const config = loadConfig();
const repo = await MongoAuthRepo.connect(config.MONGODB_URI, config.MONGODB_DB);
const auth = new AuthService(repo, config.JWT_SECRET, config.BCRYPT_COST);
const passwordHash = await auth.hashPassword(settings.password);
const scope = { role: settings.role, atsTeamMemberId: settings.atsTeamMemberId, clientIds: settings.clientIds };
const existing = await repo.findUserByEmail(settings.email);
if (existing?.role === "admin") {
  console.error("That email is an admin; change admins with create-admin.");
  await repo.close();
  process.exit(2);
}
if (existing) {
  await repo.updateUser(existing.id, { passwordHash, ...scope, disabled: false });
  await auth.revokeUser(existing.id);
  console.log(`${settings.role} updated`);
} else {
  await repo.insertUser({ id: randomUUID(), email: settings.email, passwordHash, ...scope, disabled: false, tokenVersion: 0,
    createdAt: new Date() }); // prettier-ignore
  console.log(`${settings.role} created`);
}
await repo.close();
