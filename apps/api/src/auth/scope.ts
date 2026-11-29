import type { User } from "./types.js";

/**
 * FR-AUTH-3: which requirements (synced from the ATS by the connector) a user may see, as a
 * MongoDB filter. Recruiters: those assigned to them in the ATS. Delivery leads: their clients.
 * Admins: all. A recruiter not linked to an ATS team member sees nothing.
 */
export function requirementScope(user: User): Record<string, unknown> {
  switch (user.role) {
    case "admin":
      return {};
    case "delivery_lead":
      return { client: { $in: user.clientIds } };
    case "recruiter":
      if (user.atsTeamMemberId === null) return { _id: { $in: [] } };
      return { $or: [{ assignedRecruiterId: user.atsTeamMemberId }, { assignedSourcerId: user.atsTeamMemberId }] };
  }
}
