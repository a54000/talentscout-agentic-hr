import { randomUUID } from "node:crypto";
import { Router } from "express";
import { z } from "zod";
import { DuplicateEmail, type AuthRepo } from "../auth/repo.js";
import type { AuthService } from "../auth/service.js";
import { ROLES, toPublic, type User } from "../auth/types.js";
import { requireAuth, requireRole } from "../middleware/auth.js";
import type { AtsDirectory } from "../admin/directory.js";

const Password = z.string().min(12, "at least 12 characters").max(200);
const NewUser = z.object({
  email: z.email().max(254),
  password: Password,
  role: z.enum(ROLES),
  clientIds: z.array(z.string().min(1).max(120)).max(100).default([]),
  atsTeamMemberId: z.number().int().positive().nullable().default(null),
});
const UserPatch = z
  .object({
    role: z.enum(ROLES),
    clientIds: z.array(z.string().min(1).max(120)).max(100),
    atsTeamMemberId: z.number().int().positive().nullable(),
    disabled: z.boolean(),
    password: Password,
  })
  .partial()
  .strict();

class HttpError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

/** User management. Admin only (FR-AUTH-2). */
export function adminRouter(auth: AuthService, repo: AuthRepo, directory: AtsDirectory) {
  const router = Router();
  router.use(requireAuth(auth), requireRole("admin"));

  // TS-E1-11: what the admin screen picks from (ATS team members by name and role; client names).
  router.get("/ats-team", async (_req, res) => {
    res.json({ members: await directory.team() });
  });
  router.get("/clients", async (_req, res) => {
    res.json({ clients: await directory.clients() });
  });

  router.get("/users", async (_req, res) => {
    res.json({ users: (await repo.listUsers()).map(toPublic) });
  });

  router.post("/users", async (req, res) => {
    const body = NewUser.parse(req.body);
    const user: User = {
      id: randomUUID(),
      email: body.email.toLowerCase(),
      passwordHash: await auth.hashPassword(body.password),
      role: body.role,
      clientIds: body.clientIds,
      atsTeamMemberId: body.atsTeamMemberId,
      disabled: false,
      tokenVersion: 0,
      createdAt: new Date(),
    };
    try {
      await repo.insertUser(user);
    } catch (err) {
      if (err instanceof DuplicateEmail) throw new HttpError(409, "A user with this email already exists");
      throw err;
    }
    req.log?.info({ userId: user.id, role: user.role, by: req.user!.id }, "user created");
    await repo.recordAdminAction({ action: "user_created", userId: user.id, by: req.user!.id, at: new Date(),
      fields: ["email", "role", ...(body.clientIds.length ? ["clientIds"] : []), ...(body.atsTeamMemberId ? ["atsTeamMemberId"] : [])] }); // prettier-ignore
    res.status(201).json({ user: toPublic(user) });
  });

  router.patch("/users/:id", async (req, res) => {
    const { password, ...rest } = UserPatch.parse(req.body);
    if (req.params.id === req.user!.id && (rest.disabled || (rest.role && rest.role !== "admin"))) {
      throw new HttpError(400, "You cannot disable yourself or remove your own admin role");
    }
    const patch: Partial<User> = { ...rest, ...(password ? { passwordHash: await auth.hashPassword(password) } : {}) };
    const user = await repo.updateUser(req.params.id, patch);
    if (!user) throw new HttpError(404, "User not found");
    // Role, access or password changes take effect now: every session of that user ends.
    if (password || rest.disabled || rest.role || rest.clientIds || rest.atsTeamMemberId !== undefined) {
      await auth.revokeUser(user.id);
    }
    const fields = Object.keys(patch).map((k) => (k === "passwordHash" ? "password" : k));
    req.log?.info({ userId: user.id, fields, by: req.user!.id }, "user updated");
    await repo.recordAdminAction({ action: "user_updated", userId: user.id, fields, by: req.user!.id, at: new Date() });
    res.json({ user: toPublic(user) });
  });

  return router;
}
