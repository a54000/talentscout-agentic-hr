import { createApp } from "./app.js";
import { MongoAuthRepo } from "./auth/repo.js";
import { loadConfig } from "./config.js";

const config = loadConfig();
const repo = await MongoAuthRepo.connect(config.MONGODB_URI, config.MONGODB_DB);
const app = createApp(config, { repo });

const server = app.listen(config.PORT, () => {
  // Do not log configuration values (they come from the environment): CodeQL js/clear-text-logging.
  console.log("api listening");
});

for (const signal of ["SIGINT", "SIGTERM"] as const) {
  process.on(signal, () => server.close(() => repo.close().then(() => process.exit(0))));
}
