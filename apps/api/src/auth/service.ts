import { createHash, randomBytes, randomUUID } from "node:crypto";
import bcrypt from "bcryptjs";
import { jwtVerify, SignJWT } from "jose";
import type { AuthRepo } from "./repo.js";
import type { Role, User } from "./types.js";

export const ACCESS_TTL_SECONDS = 15 * 60; // FR-AUTH-1
/** TS-E5-06: approvals need the password entered within this many seconds. */
export const STEP_UP_MAX_AGE_SECONDS = 10 * 60;
export const REAUTH_REQUIRED = "urn:talentscout:problem:reauth-required";
export const REFRESH_TTL_SECONDS = 7 * 24 * 3600;
// A token presented again within this many seconds of its first use is a concurrent refresh from
// the same browser (two tabs, or React running an effect twice), not a stolen token.
export const REUSE_GRACE_SECONDS = 10;
const ISSUER = "talentscout-api";
const AUDIENCE = "talentscout";

export class AuthError extends Error {
  constructor(
    readonly status: 401 | 403 | 409,
    message: string,
  ) {
    super(message);
  }
}

export interface AccessClaims {
  sub: string;
  role: Role;
  ver: number;
  auth_time?: number; // seconds: when the password was last entered (TS-E5-06)
}

export interface Session {
  accessToken: string;
  expiresIn: number;
  refreshToken: string;
  user: User;
}

const sha256 = (value: string) => createHash("sha256").update(value).digest("hex");

export class AuthService {
  private readonly key: Uint8Array;
  // Compared against when the email is unknown, so a wrong email and a wrong password take the same time.
  private readonly dummyHash: string;

  constructor(
    private readonly repo: AuthRepo,
    secret: string,
    private readonly bcryptCost: number,
    private readonly now: () => Date = () => new Date(),
  ) {
    this.key = new TextEncoder().encode(secret);
    this.dummyHash = bcrypt.hashSync(randomUUID(), bcryptCost);
  }

  hashPassword(password: string) {
    return bcrypt.hash(password, this.bcryptCost);
  }

  async login(email: string, password: string): Promise<Session> {
    const user = await this.repo.findUserByEmail(email.trim().toLowerCase());
    const ok = await bcrypt.compare(password, user?.passwordHash ?? this.dummyHash);
    if (!user || !ok || user.disabled) throw new AuthError(401, "Invalid email or password");
    return this.issue(user, randomUUID(), this.now());
  }

  /** TS-E5-06 step-up: checks the password again and returns a fresh access token marked "just
   * authenticated". The refresh token is unchanged; a later refresh keeps the older time. */
  async reauthenticate(user: User, password: string): Promise<{ accessToken: string; expiresIn: number }> {
    const ok = await bcrypt.compare(password, user.passwordHash);
    if (!ok || user.disabled) throw new AuthError(403, "Wrong password");
    return { accessToken: await this.signAccess(user, this.now()), expiresIn: ACCESS_TTL_SECONDS };
  }

  /** Whether the password was entered within `maxAgeSeconds` (claims from `verify`). */
  recentlyAuthenticated(claims: AccessClaims, maxAgeSeconds = STEP_UP_MAX_AGE_SECONDS): boolean {
    return typeof claims.auth_time === "number" && Math.floor(this.now().getTime() / 1000) - claims.auth_time <= maxAgeSeconds;
  }

  /** Rotates the refresh token. A token used twice means it was stolen: every session of the user ends. */
  async refresh(refreshToken: string): Promise<Session> {
    const hash = sha256(refreshToken);
    const now = this.now();
    const consumed = await this.repo.consumeRefresh(hash, now);
    if (!consumed) {
      const known = await this.repo.findRefresh(hash);
      if (known?.usedAt && !known.revokedAt && now.getTime() - known.usedAt.getTime() < REUSE_GRACE_SECONDS * 1000) {
        // 409: the browser already has the new cookie from the first request; it should just retry.
        throw new AuthError(409, "Session was just refreshed by another request; retry");
      }
      if (known?.usedAt) {
        await this.repo.revokeAllRefresh(known.userId, now);
        await this.repo.bumpTokenVersion(known.userId);
        throw new AuthError(401, "Refresh token reuse detected; all sessions were signed out");
      }
      throw new AuthError(401, "Session expired");
    }
    const user = await this.repo.findUserById(consumed.userId);
    if (!user || user.disabled) throw new AuthError(401, "Session expired");
    // Tokens from before TS-E5-06 have no authAt: treated as long ago (the next approval asks again).
    return this.issue(user, consumed.familyId, consumed.authAt ?? new Date(0));
  }

  async logout(refreshToken: string | undefined): Promise<void> {
    if (!refreshToken) return;
    const known = await this.repo.findRefresh(sha256(refreshToken));
    if (known) await this.repo.revokeFamily(known.familyId, this.now());
  }

  /** Ends every session of a user (disable, role change, password reset). */
  async revokeUser(userId: string): Promise<void> {
    await this.repo.revokeAllRefresh(userId, this.now());
    await this.repo.bumpTokenVersion(userId);
  }

  /** Verifies the access token and that the user still exists, is enabled and was not signed out. */
  async authenticate(accessToken: string): Promise<User> {
    return (await this.verify(accessToken)).user;
  }

  /** As `authenticate`, also returning the token's claims (for step-up checks). */
  async verify(accessToken: string): Promise<{ user: User; claims: AccessClaims }> {
    let claims: AccessClaims;
    try {
      const { payload } = await jwtVerify(accessToken, this.key, {
        issuer: ISSUER,
        audience: AUDIENCE,
        algorithms: ["HS256"],
        currentDate: this.now(),
      });
      claims = payload as unknown as AccessClaims;
    } catch {
      throw new AuthError(401, "Invalid or expired access token");
    }
    const user = await this.repo.findUserById(claims.sub);
    if (!user || user.disabled || user.tokenVersion !== claims.ver) {
      throw new AuthError(401, "Invalid or expired access token");
    }
    return { user, claims };
  }

  private signAccess(user: User, authAt: Date): Promise<string> {
    const now = this.now();
    return new SignJWT({ role: user.role, ver: user.tokenVersion, auth_time: Math.floor(authAt.getTime() / 1000) })
      .setProtectedHeader({ alg: "HS256", typ: "JWT" })
      .setSubject(user.id)
      .setIssuer(ISSUER)
      .setAudience(AUDIENCE)
      .setIssuedAt(Math.floor(now.getTime() / 1000))
      .setExpirationTime(Math.floor(now.getTime() / 1000) + ACCESS_TTL_SECONDS)
      .sign(this.key);
  }

  private async issue(user: User, familyId: string, authAt: Date): Promise<Session> {
    const now = this.now();
    const accessToken = await this.signAccess(user, authAt);
    const refreshToken = randomBytes(32).toString("base64url");
    await this.repo.insertRefresh({
      hash: sha256(refreshToken),
      userId: user.id,
      familyId,
      expiresAt: new Date(now.getTime() + REFRESH_TTL_SECONDS * 1000),
      usedAt: null,
      revokedAt: null,
      authAt,
    });
    return { accessToken, expiresIn: ACCESS_TTL_SECONDS, refreshToken, user };
  }
}
