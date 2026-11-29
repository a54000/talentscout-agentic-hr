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
  })
  .superRefine((env, ctx) => {
    if (env.NODE_ENV === "production") {
      if (!env.JWT_SECRET) ctx.addIssue({ code: "custom", path: ["JWT_SECRET"], message: "required in production" });
      if (env.BCRYPT_COST < 12) ctx.addIssue({ code: "custom", path: ["BCRYPT_COST"], message: "must be >= 12" });
    }
  });

export type Config = z.infer<typeof EnvSchema> & { JWT_SECRET: string };

export function loadConfig(env: NodeJS.ProcessEnv = process.env): Config {
  const parsed = EnvSchema.parse(env);
  // Development/test without a secret: a random per-process key (tokens die on restart).
  const secret = parsed.JWT_SECRET ?? crypto.randomUUID() + crypto.randomUUID();
  return { ...parsed, JWT_SECRET: secret };
}
