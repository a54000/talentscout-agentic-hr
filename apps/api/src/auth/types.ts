export const ROLES = ["recruiter", "delivery_lead", "admin"] as const;
export type Role = (typeof ROLES)[number];

export interface User {
  id: string;
  email: string; // lowercased, unique
  passwordHash: string;
  role: Role;
  clientIds: string[]; // ATS client names a delivery lead covers (FR-AUTH-3)
  atsTeamMemberId: number | null; // links a recruiter to ATS requirement assignments
  disabled: boolean;
  tokenVersion: number; // bumped to kill every access token of the user at once
  createdAt: Date;
}

export type PublicUser = Omit<User, "passwordHash" | "tokenVersion">;

export interface RefreshToken {
  hash: string; // sha256 of the token; the token itself is never stored
  userId: string;
  familyId: string; // one login = one family; rotation keeps the family
  expiresAt: Date;
  usedAt: Date | null;
  revokedAt: Date | null;
  authAt?: Date; // TS-E5-06: when the password was last entered in this login (kept across rotation)
}

export function toPublic(user: User): PublicUser {
  const { passwordHash: _h, tokenVersion: _v, ...rest } = user;
  return rest;
}
