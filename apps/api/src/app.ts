import cors from "cors";
import express from "express";
import rateLimit from "express-rate-limit";
import helmet from "helmet";
import { pinoHttp } from "pino-http";
import type { AuthRepo } from "./auth/repo.js";
import { AuthService } from "./auth/service.js";
import type { Config } from "./config.js";
import { errorHandler, notFound } from "./middleware/errors.js";
import type { AuditRepo } from "./audits/repo.js";
import { adminRouter } from "./routes/admin.js";
import { auditsRouter } from "./routes/audits.js";
import { metricsRouter } from "./routes/metrics.js";
import { type MetricsClient, noMetrics } from "./metrics/client.js";
import { runsRouter } from "./routes/runs.js";
import { unsubscribeRouter } from "./routes/unsubscribe.js";
import { verificationRouter } from "./routes/verification.js";
import {
  noVerification,
  type VerificationClient,
} from "./verification/client.js";
import type { RunClient } from "./runs/client.js";
import { authRouter } from "./routes/auth.js";
import { healthRouter } from "./routes/health.js";
import { type AtsDirectory, MemoryAtsDirectory } from "./admin/directory.js";
import { requirementsRouter } from "./routes/requirements.js";
import type { AgentClient } from "./requirements/agent-client.js";
import type { RequirementRepo } from "./requirements/repo.js";

export interface Deps {
  verification?: VerificationClient; // TS-E8-03
  metrics?: MetricsClient; // TS-E6-03
  directory?: AtsDirectory; // TS-E1-11: team members and clients for the admin screen
  repo: AuthRepo;
  requirements: RequirementRepo;
  agents: AgentClient;
  audits: AuditRepo;
  runs: RunClient;
  now?: () => Date;
}

export function createApp(config: Config, deps: Deps) {
  const origins = config.CORS_ORIGINS.split(",").map((o) => o.trim());
  const auth = new AuthService(
    deps.repo,
    config.JWT_SECRET,
    config.BCRYPT_COST,
    deps.now,
  );
  const app = express();
  app.disable("x-powered-by");
  app.set("trust proxy", 1); // behind one proxy (nginx / tunnel): rate limits use the client IP
  app.use(helmet());
  app.use(cors({ origin: origins, credentials: true }));
  app.use(express.json({ limit: "200kb" }));
  app.use(
    pinoHttp({
      level: config.LOG_LEVEL,
      redact: [
        "req.headers.authorization",
        "req.headers.cookie",
        'res.headers["set-cookie"]',
      ],
    }),
  );
  app.use(
    "/api",
    rateLimit({
      windowMs: 60_000,
      limit: config.API_RATE_LIMIT_PER_MINUTE,
      standardHeaders: "draft-8",
      legacyHeaders: false,
    }),
  );

  app.use("/api/v1/health", healthRouter);
  app.use(
    "/api/v1/auth",
    authRouter(auth, {
      secureCookies: config.NODE_ENV === "production",
      origins,
    }),
  );
  app.use(
    "/api/v1/admin",
    adminRouter(
      auth,
      deps.repo,
      deps.directory ?? new MemoryAtsDirectory(),
      deps.agents,
    ),
  );
  app.use(
    "/api/v1/requirements",
    requirementsRouter(auth, deps.requirements, deps.agents),
  );
  app.use("/api/v1/audits", auditsRouter(auth, deps.audits));
  app.use("/api/v1/runs", runsRouter(auth, deps.requirements, deps.runs));
  app.use("/api/v1/metrics", metricsRouter(auth, deps.metrics ?? noMetrics)); // TS-E6-03
  app.use(
    "/api/v1/unsubscribe",
    unsubscribeRouter(deps.verification ?? noVerification),
  ); // TS-E8-09: public
  app.use(
    "/api/v1/verification",
    verificationRouter(auth, deps.audits, deps.verification ?? noVerification),
  );

  app.use(notFound);
  app.use(errorHandler);
  return app;
}
