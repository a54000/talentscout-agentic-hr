import { MemoryAtsDirectory } from "../src/admin/directory.js";
import { MemoryAuditRepo } from "../src/audits/repo.js";
import { MemoryAuthRepo } from "../src/auth/repo.js";
import type { AgentClient } from "../src/requirements/agent-client.js";
import type { RunClient } from "../src/runs/client.js";
import { MemoryRequirementRepo } from "../src/requirements/repo.js";

export const noAgents: AgentClient = {
  analyse: () => Promise.reject(Object.assign(new Error("not in this test"), { status: 503 })),
};

export const noRuns: RunClient = {
  start: () => Promise.reject(Object.assign(new Error("not in this test"), { status: 503 })),
  get: async () => null,
  list: async () => [],
  decide: () => Promise.reject(Object.assign(new Error("not in this test"), { status: 503 })),
  events: async () => null,
};

export function memoryDeps(extra: { now?: () => Date; repo?: MemoryAuthRepo; directory?: MemoryAtsDirectory } = {}) {
  return { directory: extra.directory, repo: extra.repo ?? new MemoryAuthRepo(), requirements: new MemoryRequirementRepo(), agents: noAgents, audits: new MemoryAuditRepo(), runs: noRuns, now: extra.now };
}
