import { MemoryAuditRepo } from "../src/audits/repo.js";
import { MemoryAuthRepo } from "../src/auth/repo.js";
import type { AgentClient } from "../src/requirements/agent-client.js";
import { MemoryRequirementRepo } from "../src/requirements/repo.js";

export const noAgents: AgentClient = {
  analyse: () => Promise.reject(Object.assign(new Error("not in this test"), { status: 503 })),
};

export function memoryDeps(extra: { now?: () => Date; repo?: MemoryAuthRepo } = {}) {
  return { repo: extra.repo ?? new MemoryAuthRepo(), requirements: new MemoryRequirementRepo(), agents: noAgents, audits: new MemoryAuditRepo(), now: extra.now };
}
