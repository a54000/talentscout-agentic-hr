#!/usr/bin/env bash
# TS-E6-05: deploy the demo (synthetic data, this Mac) from the images CD published for a commit.
#
#   ops/demo/deploy_demo.sh [main|<commit>]     deploy that commit (default: the newest on main)
#   ops/demo/deploy_demo.sh --if-new            only if main has moved on (the launchd job, every 10 min)
#   ops/demo/deploy_demo.sh --check             health of what is running now
#
# CD builds, scans and publishes the images on every merge to main (.github/workflows/cd.yml); this
# Mac is not reachable from GitHub, so it pulls instead:
#   1. Pull agents, api, web and ats for the commit and confirm all four were built from the same
#      commit (OCI revision label). If CD is still publishing (they differ), wait for the next run.
#   2. Start the demo stack on those images (ops/demo/compose.demo.yml, DEMO_TAG=<commit>).
#   3. A new demo (no candidates yet) is seeded with synthetic data (seed_demo.sh --if-empty).
#   4. Health checks: every service healthy, the web page and the API answer through the web
#      server, the ATS /healthz is ok, and every container runs the commit's image.
#   5. If a check fails: back to the last good commit, checked again, and the failure is reported.
#   6. One line in the deploy log: time, commit, result.
# Never touches the live stack (project talentscout) or its .env values: only DEMO_* settings.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
OWNER="${GHCR_OWNER:-a54000}"
REGISTRY="${DEMO_REGISTRY:-ghcr.io/$OWNER}"
export DEMO_REGISTRY="$REGISTRY"   # compose.demo.yml reads it
DOCKER="${DOCKER:-docker}"
CURL="${CURL:-curl}"
STATE_DIR="${DEMO_STATE_DIR:-$HOME/HRGuruBackups}"
STATE="$STATE_DIR/demo-current"
LOG="$STATE_DIR/demo-deploys.log"
WAIT_SECONDS="${DEMO_WAIT_SECONDS:-300}"
WEB="${DEMO_WEB_URL:-http://127.0.0.1:8090}"
ATS="${DEMO_ATS_URL:-http://127.0.0.1:5003}"
IMAGES=(agents api web ats)
SERVICES=(mongo ats-db ats ats-connector mcp-tools agents api web)
DC=("$DOCKER" compose -f "$ROOT/ops/demo/compose.demo.yml" --env-file "${DEMO_ENV_FILE:-$ROOT/.env}")
say() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*"; }
record() { mkdir -p "$STATE_DIR"; echo "$(date '+%Y-%m-%dT%H:%M:%S%z') commit=$1 result=$2${3:+ reason=\"$3\"}" >> "$LOG"; }

revision() {  # the commit an image was built from
  "$DOCKER" image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$1" 2>/dev/null
}

# 1. Which commit, and are all four images there for it?
resolve() {
  local ref="$1" img rev want=""
  for img in "${IMAGES[@]}"; do
    "$DOCKER" pull -q "$REGISTRY/talentscout-$img:$ref" >/dev/null 2>&1 || { echo "no $img image for $ref" >&2; return 1; }
    rev="$(revision "$REGISTRY/talentscout-$img:$ref")"
    [ -n "$rev" ] || { echo "the $img image has no revision label" >&2; return 1; }
    if [ -z "$want" ]; then want="$rev"
    elif [ "$rev" != "$want" ]; then echo "images for $ref come from different commits (CD still publishing?)" >&2; return 2
    fi
  done
  case "$ref" in main) ;; *) [[ "$want" == "$ref"* ]] || { echo "the images for $ref were built from $want" >&2; return 1; } ;; esac
  echo "$want"
}

# 3. Health: services healthy, pages answer, containers run the commit's images.
healthy() {
  local sha="$1" deadline=$((SECONDS + WAIT_SECONDS)) svc status bad cid
  while :; do
    bad=""
    for svc in "${SERVICES[@]}"; do
      cid="$("${DC[@]}" ps -q "$svc" 2>/dev/null || true)"
      if [ -z "$cid" ]; then bad="$svc not running"; break; fi
      status="$("$DOCKER" inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$cid" 2>/dev/null || true)"
      case "$status" in healthy|running) ;; *) bad="$svc is ${status:-unknown}"; break ;; esac
    done
    if [ -z "$bad" ]; then
      "$CURL" -fsS -o /dev/null "$WEB/" 2>/dev/null || bad="the web page does not answer"
    fi
    if [ -z "$bad" ]; then
      "$CURL" -fsS "$WEB/api/v1/health" 2>/dev/null | grep -q '"status":"ok"' || bad="the API does not answer through the web server"
    fi
    if [ -z "$bad" ]; then
      "$CURL" -fsS "$ATS/healthz" 2>/dev/null | grep -q '"ok":true' || bad="the demo ATS /healthz is not ok"
    fi
    if [ -z "$bad" ]; then
      for svc in agents api web ats; do
        cid="$("${DC[@]}" ps -q "$svc")"
        [ "$(revision "$("$DOCKER" inspect --format '{{.Image}}' "$cid")")" = "$sha" ] || { bad="$svc is not running $sha"; break; }
      done
    fi
    [ -z "$bad" ] && return 0
    if [ "$SECONDS" -ge "$deadline" ]; then echo "$bad"; return 1; fi
    sleep 5
  done
}

start() {  # 2.
  DEMO_TAG="$1" "${DC[@]}" up -d --remove-orphans >/dev/null 2>&1
}

MODE=deploy
REQUEST=main
case "${1:-}" in
  --if-new) MODE=if-new ;;
  --check) MODE=check ;;
  "") ;;
  -*) echo "usage: $0 [main|<commit>|--if-new|--check]" >&2; exit 2 ;;
  *) REQUEST="$1" ;;
esac
CURRENT="$(cat "$STATE" 2>/dev/null || true)"

if [ "$MODE" = check ]; then
  [ -n "$CURRENT" ] || { say "No demo deployed yet"; exit 1; }
  WAIT_SECONDS=0
  if why="$(healthy "$CURRENT")"; then say "Demo healthy on $CURRENT ($WEB)"; exit 0; fi
  say "Demo NOT healthy on $CURRENT: $why"; exit 1
fi

set +e
SHA="$(resolve "$REQUEST")"; rc=$?
set -e
if [ "$rc" -ne 0 ]; then
  if [ "$MODE" = if-new ] && [ "$rc" -eq 2 ]; then say "CD is still publishing; next run"; exit 0; fi
  say "DEMO DEPLOY REFUSED: could not resolve $REQUEST"; record "$REQUEST" refused "images"; exit 1
fi
if [ "$MODE" = if-new ] && [ "$SHA" = "$CURRENT" ]; then exit 0; fi

say "Deploying the demo on $SHA"
DEMO_TAG="$SHA" "${DC[@]}" pull -q >/dev/null 2>&1 || { say "DEMO DEPLOY FAILED: pull"; record "$SHA" failed "pull"; exit 1; }
start "$SHA" || true
# A new demo has no data yet: seed it (synthetic only), or the connector can never be healthy.
SEED="${DEMO_SEED:-$ROOT/ops/demo/seed_demo.sh}"
DEMO_ENV_FILE="${DEMO_ENV_FILE:-$ROOT/.env}" "$SEED" --if-empty || say "Seeding failed; see above"
if why="$(healthy "$SHA")"; then
  mkdir -p "$STATE_DIR"; echo "$SHA" > "$STATE"
  record "$SHA" ok
  say "Demo up on $SHA: $WEB (ATS $ATS)"
  exit 0
fi
say "DEMO DEPLOY FAILED on $SHA: $why"
if [ -n "$CURRENT" ] && [ "$CURRENT" != "$SHA" ]; then
  say "Rolling back to $CURRENT"
  start "$CURRENT" || true
  if back="$(healthy "$CURRENT")"; then record "$SHA" rolled_back "$why"; say "Rolled back to $CURRENT"
  else record "$SHA" rollback_failed "$why; then $back"; say "ROLLBACK FAILED: $back"
  fi
else
  record "$SHA" failed "$why"
fi
exit 1
