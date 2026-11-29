import { createHash, randomBytes, randomUUID } from "node:crypto";
import bcrypt from "bcryptjs";
import { jwtVerify, SignJWT } from "jose";
import type { AuthRepo } from "./repo.js";
import type { Role, User } from "./types.js";

export const ACCESS_TTL_SECONDS = 15 * 60; // FR-AUTH-1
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
    return this.issue(user, randomUUID());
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
    return this.issue(user, consumed.familyId);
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
    return user;
  }

  private async issue(user: User, familyId: string): Promise<Session> {
    const now = this.now();
    const accessToken = await new SignJWT({ role: user.role, ver: user.tokenVersion })
      .setProtectedHeader({ alg: "HS256", typ: "JWT" })
      .setSubject(user.id)
      .setIssuer(ISSUER)
      .setAudience(AUDIENCE)
      .setIssuedAt(Math.floor(now.getTime() / 1000))
      .setExpirationTime(Math.floor(now.getTime() / 1000) + ACCESS_TTL_SECONDS)
      .sign(this.key);
    const refreshToken = randomBytes(32).toString("base64url");
    await this.repo.insertRefresh({
      hash: sha256(refreshToken),
      userId: user.id,
      familyId,
      expiresAt: new Date(now.getTime() + REFRESH_TTL_SECONDS * 1000),
      usedAt: null,
      revokedAt: null,
    });
    return { accessToken, expiresIn: ACCESS_TTL_SECONDS, refreshToken, user };
  }
}
