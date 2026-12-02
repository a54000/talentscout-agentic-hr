/** Reads and checks the settings for create-user (no database access, so it can be unit-tested). */
export interface NewUserSettings {
  email: string;
  password: string;
  role: "recruiter" | "delivery_lead";
  atsTeamMemberId: number | null;
  clientIds: string[];
}

export function userFromEnv(env: Record<string, string | undefined>): NewUserSettings | { error: string } {
  const email = (env.USER_EMAIL ?? "").trim().toLowerCase();
  const password = env.USER_PASSWORD ?? "";
  const role = (env.USER_ROLE ?? "").trim();
  if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) return { error: "Set USER_EMAIL to the person's email." };
  if (password.length < 12) return { error: "Set USER_PASSWORD (at least 12 characters)." };
  if (role !== "recruiter" && role !== "delivery_lead") return { error: "Set USER_ROLE to recruiter or delivery_lead (admins: create-admin)." };
  const team = (env.USER_TEAM_MEMBER_ID ?? "").trim();
  const atsTeamMemberId = team ? Number(team) : null;
  if (atsTeamMemberId !== null && (!Number.isInteger(atsTeamMemberId) || atsTeamMemberId <= 0)) {
    return { error: "USER_TEAM_MEMBER_ID must be the ATS team member id (a whole number) from ops/dev/ats_team_list.sh." };
  }
  // Client names can contain commas, so they are separated by semicolons.
  const clientIds = (env.USER_CLIENTS ?? "").split(";").map((c) => c.trim()).filter(Boolean);
  if (role === "recruiter" && atsTeamMemberId === null) return { error: "A recruiter needs USER_TEAM_MEMBER_ID." };
  if (role === "delivery_lead" && clientIds.length === 0) return { error: 'A delivery lead needs USER_CLIENTS, e.g. "Client A;Client B".' };
  return { email, password, role, atsTeamMemberId, clientIds };
}
