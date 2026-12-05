import { z } from "zod";

// Fail fast on bad configuration: the process never starts half-configured.
const EnvSchema = z
  .object({
    NODE_ENV: z.enum(["development", "test", "production"]).default("development"),
    PORT: z.coerce.number().int().positive().default(4000),
    CORS_ORIGINS: z.string().default("http://localhost:5173"),
    AGENTS_URL: z.url().default("http://localhost:8000"),
    LOG_LEVEL: z.enum(["fatal", "error", "warn", "info", "debug", "trace", "silent"]).default("info"),
    MONGODB_URI: z.string().default("mongodb://localhost:27017/?directConnection=true"),
    MONGODB_DB: z.string().default("talentscout"),
    // HS256 signing key for access tokens. Required (32+ chars) outside development and test.
    JWT_SECRET: z.string().min(32).optional(),
    BCRYPT_COST: z.coerce.number().int().min(4).max(15).default(12),
    // Shared secret for calls to the internal agent service. Required (32+ chars) in production.
    AGENTS_SERVICE_TOKEN: z.string().min(1).default("dev-only-change-me"),
    // Requests per client per minute on /api (TS-E6-07: raised on the local stack only for a k6 run).
    API_RATE_LIMIT_PER_MINUTE: z.coerce.number().int().min(10).max(100_000).default(120),
  })
  .superRefine((env, ctx) => {
    if (env.NODE_ENV === "production") {
      if (!env.JWT_SECRET) ctx.addIssue({ code: "custom", path: ["JWT_SECRET"], message: "required in production" });
      if (env.BCRYPT_COST < 12) ctx.addIssue({ code: "custom", path: ["BCRYPT_COST"], message: "must be >= 12" });
      if (env.AGENTS_SERVICE_TOKEN.length < 32 || env.AGENTS_SERVICE_TOKEN === "dev-only-change-me") {
        ctx.addIssue({ code: "custom", path: ["AGENTS_SERVICE_TOKEN"], message: "set a random value of 32+ characters" });
      }
    }
  });

export type Config = z.infer<typeof EnvSchema> & { JWT_SECRET: string };

export function loadConfig(env: NodeJS.ProcessEnv = process.env): Config {
  const parsed = EnvSchema.parse(env);
  // Development/test without a secret: a random per-process key (tokens die on restart).
  const secret = parsed.JWT_SECRET ?? crypto.randomUUID() + crypto.randomUUID();
  return { ...parsed, JWT_SECRET: secret };
}
