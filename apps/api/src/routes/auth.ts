import { Router } from "express";
import rateLimit from "express-rate-limit";
import { z } from "zod";
import { REFRESH_TTL_SECONDS, type AuthService } from "../auth/service.js";
import { toPublic } from "../auth/types.js";
import { readCookie, requireAuth, sameOrigin } from "../middleware/auth.js";

export const REFRESH_COOKIE = "ts_refresh";
const COOKIE_PATH = "/api/v1/auth";

const LoginBody = z.object({ email: z.email().max(254), password: z.string().min(1).max(200) });

export function authRouter(auth: AuthService, opts: { secureCookies: boolean; origins: string[] }) {
  const router = Router();
  const cookie = (value: string, maxAge: number) =>
    [
      `${REFRESH_COOKIE}=${encodeURIComponent(value)}`,
      `Path=${COOKIE_PATH}`,
      `Max-Age=${maxAge}`,
      "HttpOnly",
      "SameSite=Strict",
      ...(opts.secureCookies ? ["Secure"] : []),
    ].join("; ");

  // Brute-force protection: 10 attempts per 15 minutes per IP.
  const loginLimit = rateLimit({ windowMs: 15 * 60_000, limit: 10, standardHeaders: "draft-8", legacyHeaders: false });

  router.post("/login", loginLimit, async (req, res) => {
    const { email, password } = LoginBody.parse(req.body);
    const session = await auth.login(email, password);
    req.log?.info({ userId: session.user.id }, "login");
    res.setHeader("Set-Cookie", cookie(session.refreshToken, REFRESH_TTL_SECONDS));
    res.json({ accessToken: session.accessToken, expiresIn: session.expiresIn, user: toPublic(session.user) });
  });

  router.post("/refresh", sameOrigin(opts.origins), async (req, res) => {
    const token = readCookie(req, REFRESH_COOKIE);
    try {
      const session = await auth.refresh(token ?? "");
      res.setHeader("Set-Cookie", cookie(session.refreshToken, REFRESH_TTL_SECONDS));
      res.json({ accessToken: session.accessToken, expiresIn: session.expiresIn, user: toPublic(session.user) });
    } catch (err) {
      // Keep the cookie on a concurrent refresh (409): it may already be the new one.
      if ((err as { status?: number }).status !== 409) res.setHeader("Set-Cookie", cookie("", 0));
      throw err;
    }
  });

  // TS-E5-06: step-up before approvals. Same rate limit as login (password guessing).
  router.post("/reauth", loginLimit, requireAuth(auth), async (req, res) => {
    const { password } = z.object({ password: z.string().min(1).max(200) }).strict().parse(req.body);
    const fresh = await auth.reauthenticate(req.user!, password);
    req.log?.info({ userId: req.user!.id }, "re-authenticated");
    res.json(fresh);
  });

  router.post("/logout", sameOrigin(opts.origins), async (req, res) => {
    await auth.logout(readCookie(req, REFRESH_COOKIE));
    res.setHeader("Set-Cookie", cookie("", 0));
    res.status(204).end();
  });

  router.get("/me", requireAuth(auth), (req, res) => {
    res.json({ user: toPublic(req.user!) });
  });

  return router;
}
