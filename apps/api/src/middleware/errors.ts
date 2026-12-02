import type { ErrorRequestHandler, RequestHandler } from "express";
import { ZodError } from "zod";

/** RFC 9457 problem details. Never leaks stack traces to clients. */
export const notFound: RequestHandler = (req, res) => {
  res.status(404).type("application/problem+json").json({
    type: "about:blank",
    title: "Not Found",
    status: 404,
    instance: req.originalUrl,
  });
};

export const errorHandler: ErrorRequestHandler = (err, req, res, _next) => {
  if (err instanceof ZodError) {
    // 400 naming each invalid field; the submitted values are never echoed back or logged.
    const fields = err.issues.map((i) => ({ field: i.path.join(".") || "(body)", message: i.message }));
    res.status(400).type("application/problem+json").json({
      type: "about:blank",
      title: "Invalid request",
      status: 400,
      detail: fields.map((f) => `${f.field}: ${f.message}`).join("; "),
      errors: fields,
      instance: req.originalUrl,
    });
    return;
  }
  const status = typeof err?.status === "number" && err.status >= 400 && err.status < 600 ? err.status : 500;
  if (status >= 500) req.log?.error({ err }, "request failed");
  res.status(status).type("application/problem+json").json({
    // A machine-readable type when the client must act (e.g. step-up re-authentication, TS-E5-06).
    type: status < 500 && typeof err?.type === "string" ? err.type : "about:blank",
    title: status === 500 ? "Internal Server Error" : String(err?.message ?? "Error"),
    status,
    instance: req.originalUrl,
  });
};
