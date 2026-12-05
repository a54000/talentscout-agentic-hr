import { createApp } from "./app.js";
import { MongoAtsDirectory } from "./admin/directory.js";
import { MongoAuditRepo } from "./audits/repo.js";
import { HttpMetricsClient } from "./metrics/client.js";
import { HttpRunClient } from "./runs/client.js";
import { HttpVerificationClient } from "./verification/client.js";
import { MongoAuthRepo } from "./auth/repo.js";
import { loadConfig } from "./config.js";
import { HttpAgentClient } from "./requirements/agent-client.js";
import { MongoRequirementRepo } from "./requirements/repo.js";

const config = loadConfig();
const repo = await MongoAuthRepo.connect(config.MONGODB_URI, config.MONGODB_DB);
const app = createApp(config, {
  repo,
  requirements: new MongoRequirementRepo(repo.database),
  agents: new HttpAgentClient(config.AGENTS_URL, config.AGENTS_SERVICE_TOKEN),
  audits: new MongoAuditRepo(repo.database),
  directory: new MongoAtsDirectory(repo.database),
  runs: new HttpRunClient(config.AGENTS_URL, config.AGENTS_SERVICE_TOKEN),
  verification: new HttpVerificationClient(config.AGENTS_URL, config.AGENTS_SERVICE_TOKEN),
  metrics: new HttpMetricsClient(config.AGENTS_URL, config.AGENTS_SERVICE_TOKEN),
});

const server = app.listen(config.PORT, () => {
  // Do not log configuration values (they come from the environment): CodeQL js/clear-text-logging.
  console.log("api listening");
});

for (const signal of ["SIGINT", "SIGTERM"] as const) {
  process.on(signal, () => server.close(() => repo.close().then(() => process.exit(0))));
}
