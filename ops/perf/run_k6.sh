#!/usr/bin/env bash
# NFR-5 load test with k6 (TS-E6-07), against the LOCAL stack only.
#
#   ops/perf/run_k6.sh [http://127.0.0.1:8080]
#
# Needs k6 (brew install k6) and a synthetic user on the local stack; its password goes in the
# repository .env as K6_PASSWORD (ops/dev/env_add.sh K6_PASSWORD), never in chat.
#   K6_EMAIL   the synthetic user's e-mail (default lead@example.com)
# Refuses any host that is not this machine: never the live ATS, never the tunnel.
# The agents service's search and resilience drills: services/agents/scripts/drill_resilience.py.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BASE="${1:-http://127.0.0.1:8080}"
HOST="$(printf '%s' "$BASE" | sed -E 's#^https?://##; s#[:/].*$##')"
case "$HOST" in
  127.0.0.1|localhost) ;;
  *) echo "REFUSED: load tests run only against this machine, not $HOST" >&2; exit 2 ;;
esac
command -v k6 >/dev/null || { echo "k6 is not installed (brew install k6)" >&2; exit 1; }
if [ -f "$ROOT/.env" ]; then set -a; . "$ROOT/.env"; set +a; fi
[ -n "${K6_PASSWORD:-}" ] || { echo "K6_PASSWORD is not set; add it with: ops/dev/env_add.sh K6_PASSWORD" >&2; exit 1; }
# The API allows 120 requests a minute per client; a load test needs the local API restarted with
# API_RATE_LIMIT_PER_MINUTE=100000 (for this run only). Check before spending a minute on 429s.
LIMIT="$(curl -fsS -o /dev/null -D - "$BASE/api/v1/health" | tr -d '\r' | sed -nE 's/^ratelimit-policy:.*q=([0-9]+).*/\1/Ip' | head -1)"
if [ -n "$LIMIT" ] && [ "$LIMIT" -lt 10000 ]; then
  echo "The API allows $LIMIT requests a minute; restart the local API with API_RATE_LIMIT_PER_MINUTE=100000 first" >&2
  exit 1
fi
mkdir -p "$ROOT/ops/perf/results"
OUT="$ROOT/ops/perf/results/k6-$(date +%Y%m%d-%H%M%S).json"
K6_BASE_URL="$BASE" K6_EMAIL="${K6_EMAIL:-lead@example.com}" K6_PASSWORD="$K6_PASSWORD" \
  k6 run --summary-export "$OUT" "$ROOT/ops/perf/nfr5.js"
echo "Summary written to $OUT (timings only)"
