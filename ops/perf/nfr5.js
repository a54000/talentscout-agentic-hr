// k6 load test for NFR-5 (TS-E6-07): the product API's non-AI endpoints, p95 < 300 ms.
// Run it with ops/perf/run_k6.sh, which refuses any host that is not this machine.
// Synthetic data only: log in as a synthetic user of the LOCAL stack, never a live account.
//
//   K6_BASE_URL=http://127.0.0.1:8080 K6_EMAIL=lead@example.com K6_PASSWORD=... k6 run ops/perf/nfr5.js
/* global __ENV */
import http from "k6/http";
import { check, fail } from "k6";

const BASE = __ENV.K6_BASE_URL || "http://127.0.0.1:8080";
const host = BASE.replace(/^https?:\/\//, "").split(/[:/]/)[0];
if (!["127.0.0.1", "localhost"].includes(host)) {
  throw new Error(`refusing ${host}: load tests run only against this machine`);
}

export const options = {
  scenarios: {
    api: { executor: "constant-vus", vus: 8, duration: __ENV.K6_DURATION || "60s" },
  },
  thresholds: {
    "http_req_duration{kind:non-ai}": ["p(95)<300"],
    http_req_failed: ["rate<0.01"],
  },
  // The API allows 120 requests a minute per client: start the local API with
  // API_RATE_LIMIT_PER_MINUTE=100000 for this run only (run_k6.sh checks), then restart without it.
};

export function setup() {
  const res = http.post(`${BASE}/api/v1/auth/login`, JSON.stringify({
    email: __ENV.K6_EMAIL, password: __ENV.K6_PASSWORD,
  }), { headers: { "Content-Type": "application/json" } });
  if (res.status !== 200) fail(`login failed (${res.status}); use a synthetic local user`);
  return { token: res.json("accessToken") };
}

const PATHS = [
  "/api/v1/health",
  "/api/v1/requirements",
  "/api/v1/runs?status=awaiting_approval",
  "/api/v1/audits/queue",
  "/api/v1/metrics/agents",
];

export default function (data) {
  const params = { headers: { Authorization: `Bearer ${data.token}` }, tags: { kind: "non-ai" } };
  for (const path of PATHS) {
    const res = http.get(`${BASE}${path}`, params);
    check(res, { [`${path} 200`]: (r) => r.status === 200 });
  }
}
