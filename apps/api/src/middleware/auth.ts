import type { NextFunction, Request, RequestHandler, Response } from "express";
import { type AccessClaims, AuthError, type AuthService, REAUTH_REQUIRED } from "../auth/service.js";
import type { Role, User } from "../auth/types.js";

declare module "express-serve-static-core" {
  interface Request {
    user?: User;
    claims?: AccessClaims;
  }
}

/** Requires `Authorization: Bearer <access token>`; puts the user on req.user. */
export function requireAuth(auth: AuthService): RequestHandler {
  return async (req: Request, _res: Response, next: NextFunction) => {
    const header = req.get("authorization") ?? "";
    const token = /^Bearer ([A-Za-z0-9._-]+)$/.exec(header)?.[1];
    if (!token) return next(new AuthError(401, "Missing access token"));
    const { user, claims } = await auth.verify(token);
    req.user = user;
    req.claims = claims;
    next();
  };
}

/** TS-E5-06: approvals need the password entered in the last 10 minutes. Otherwise 403 with the
 * problem type REAUTH_REQUIRED; the client asks for the password (POST /auth/reauth) and retries. */
export function requireRecentAuth(auth: AuthService): RequestHandler {
  return (req, _res, next) => {
    if (!req.claims) return next(new AuthError(401, "Missing access token"));
    if (auth.recentlyAuthenticated(req.claims)) return next();
    next(Object.assign(new AuthError(403, "Enter your password again to approve"), { type: REAUTH_REQUIRED }));
  };
}

/** FR-AUTH-2: each route declares the roles allowed to call it. Use after requireAuth. */
export function requireRole(...roles: Role[]): RequestHandler {
  return (req, _res, next) => {
    if (!req.user) return next(new AuthError(401, "Missing access token"));
    if (!roles.includes(req.user.role)) return next(new AuthError(403, "Your role cannot do this"));
    next();
  };
}

/**
 * Cookie-authenticated routes (refresh, logout): reject cross-site browser requests. The cookie
 * is SameSite=Strict as well; this is a second check.
 */
export function sameOrigin(allowed: string[]): RequestHandler {
  return (req, _res, next) => {
    const origin = req.get("origin");
    if (origin && !allowed.includes(origin)) return next(new AuthError(403, "Cross-site request refused"));
    next();
  };
}

export function readCookie(req: Request, name: string): string | undefined {
  for (const part of (req.get("cookie") ?? "").split(";")) {
    const [key, ...value] = part.trim().split("=");
    if (key === name) return decodeURIComponent(value.join("="));
  }
  return undefined;
}
