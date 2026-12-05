#!/usr/bin/env bash
# TS-EA-17: one command to update the live ATS safely.
#
#   ops/deploy/deploy_ats.sh <commit>      # a commit on main (full or short SHA), or "main"
#   ops/deploy/deploy_ats.sh --staging <commit>   # TS-EA-18: the same image on the staging ATS first
#   ops/deploy/deploy_ats.sh --skip-staging "<reason>" <commit>   # live without staging (logged)
#
#   Staging first (TS-EA-18): a live deploy is refused unless the deploy log shows that exact image
#   (by digest) passed on staging: `--staging` pulls and verifies it, runs it on the staging ATS
#   (port 5002, masked data), and passes if /healthz, the login page and 30 s of stability pass.
#   `--skip-staging` is for emergencies; its reason goes into the log.
#
#   1. Pull and verify the commit's image first, so a missing or wrong image is refused before
#      any backup is taken.
#   2. Back up the database and uploads (ops/backup/backup_ats.sh). If the backup fails, stop:
#      nothing is restarted. The image running now is remembered for the rollback.
#   3. Deploy the commit's scanned GHCR image (ops/deploy/use_ghcr_image.sh: pull, verify the
#      revision, pin the digest, restart ats + ats-worker without building, check /healthz).
#   4. Smoke checks: the login page answers, ats and ats-worker stay up and do not restart.
#   5. If step 3 or 4 fails: switch back to the remembered image, verify it, and report why.
#   6. Append one line to the deploy log: time, commit, result, backup file, images, reason.
#
# Schema changes: the ATS only adds columns and indexes at start-up (ADD COLUMN IF NOT EXISTS),
# so the previous image still runs on the newer schema and rollback does not need a restore.
# If a release ever needs a destructive migration, restore from the backup taken in step 1
# (runbook section F).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
ENV_FILE="${DEPLOY_ENV_FILE:-$ROOT/.env}"
HEALTH_URL="${ATS_HEALTH_URL:-http://127.0.0.1:5001/healthz}"
LOGIN_URL="${ATS_LOGIN_URL:-${HEALTH_URL%/healthz}/login}"
BACKUP_CMD="${BACKUP_CMD:-$ROOT/ops/backup/backup_ats.sh}"
DEPLOY_LOG="${DEPLOY_LOG:-$HOME/HRGuruBackups/deploys.log}"
STABLE_SECONDS="${DEPLOY_STABLE_SECONDS:-30}"   # how long ats and ats-worker must stay up
USE_IMAGE="${USE_IMAGE:-$ROOT/ops/deploy/use_ghcr_image.sh}"

say() { echo "==> $*"; }

TARGET=live
SKIP_REASON=""
case "${1:-}" in
  --staging) TARGET=staging; shift ;;
  --skip-staging) SKIP_REASON="${2:-}"; [ -n "$SKIP_REASON" ] || { echo "--skip-staging needs a reason" >&2; exit 2; }; shift 2 ;;
esac
[ $# -eq 1 ] || { echo "usage: $0 [--staging | --skip-staging \"<reason>\"] <commit>|main" >&2; exit 2; }
REQUEST="$1"
if [ "$TARGET" = staging ]; then
  HEALTH_URL="${ATS_STAGING_HEALTH_URL:-http://127.0.0.1:5002/healthz}"
  LOGIN_URL="${HEALTH_URL%/healthz}/login"
fi
STARTED="$(date '+%Y-%m-%d %H:%M:%S %z')"
BACKUP_FILE="-"
PREV_IMAGE=""
NEW_IMAGE="-"

log_deploy() {  # log_deploy RESULT REASON
  mkdir -p "$(dirname "$DEPLOY_LOG")"
  printf '%s\trequest=%s\tresult=%s\tbackup=%s\tprevious=%s\tnew=%s\treason=%s\ttarget=%s\n' \
    "$STARTED" "$REQUEST" "$1" "$BACKUP_FILE" "${PREV_IMAGE:-source-build}" "$NEW_IMAGE" "$2" "$TARGET" >> "$DEPLOY_LOG"
}

notify() {  # macOS notification when available; never fails the script
  command -v osascript >/dev/null 2>&1 && osascript -e "display notification \"$1\" with title \"HR Guru ATS deploy\"" || true
}

env_image() { grep -E '^ATS_IMAGE=' "$ENV_FILE" 2>/dev/null | tail -1 | cut -d= -f2- || true; }

set_env() {  # set_env KEY VALUE (empty VALUE removes the line); no sed -i (differs on macOS)
  local key="$1" value="$2" tmp
  touch "$ENV_FILE"
  tmp="$(mktemp)"
  awk -v k="$key" -v v="$value" 'BEGIN{done=0}
    $0 ~ "^"k"=" { if (!done && v != "") print k"="v; done=1; next } {print}
    END{ if (!done && v != "") print k"="v }' "$ENV_FILE" > "$tmp"
  cat "$tmp" > "$ENV_FILE"
  rm -f "$tmp"
}

services() {
  if [ "$TARGET" = staging ]; then echo "ats-staging ats-worker-staging"; return; fi
  local s="ats ats-worker"
  if [ -n "$(docker compose ps -q ats-scheduler 2>/dev/null)" ]; then s="$s ats-scheduler"; fi
  echo "$s"
}

DC=(docker compose --profile staging)   # the profile only adds the staging services; live ones are unaffected
restarts() { docker inspect --format '{{.RestartCount}}' "$("${DC[@]}" ps -q "$1")" 2>/dev/null || echo "missing"; }
running() { [ "$(docker inspect --format '{{.State.Running}}' "$("${DC[@]}" ps -q "$1")" 2>/dev/null)" = "true" ]; }

passed_staging() {  # passed_staging IMAGE_REF: the deploy log has this exact image passing on staging
  [ -f "$DEPLOY_LOG" ] && grep -F "result=staging_passed" "$DEPLOY_LOG" | grep -qF "new=$1	"
}

smoke() {  # returns non-zero with a reason on stdout
  local code before_ats before_worker web worker
  read -r web worker <<< "$(services)"
  code="$(curl -s -o /dev/null -w '%{http_code}' "$LOGIN_URL" || true)"
  [ "$code" = "200" ] || { echo "login page returned HTTP $code"; return 1; }
  before_ats="$(restarts "$web")"; before_worker="$(restarts "$worker")"
  sleep "$STABLE_SECONDS"
  running "$web" || { echo "$web is not running ${STABLE_SECONDS}s after the deploy"; return 1; }
  running "$worker" || { echo "$worker is not running ${STABLE_SECONDS}s after the deploy"; return 1; }
  [ "$(restarts "$web")" = "$before_ats" ] || { echo "$web restarted during the stability check"; return 1; }
  [ "$(restarts "$worker")" = "$before_worker" ] || { echo "$worker restarted during the stability check"; return 1; }
  curl -fsS "$HEALTH_URL" 2>/dev/null | grep -q '"ok":true' || { echo "/healthz not ok after the stability check"; return 1; }
}

rollback() {  # rollback REASON
  local reason="$1" body ok=""
  say "ROLLING BACK: $reason"
  set_env ATS_IMAGE "$PREV_IMAGE"   # empty = back to the source-built image (talentscout-ats:local)
  # shellcheck disable=SC2046
  docker compose up -d --no-build $(services)
  for _ in $(seq 1 60); do
    if body="$(curl -fsS "$HEALTH_URL" 2>/dev/null)" && echo "$body" | grep -q '"ok":true'; then ok=1; break; fi
    sleep 2
  done
  if [ -n "$ok" ]; then
    say "Rolled back to ${PREV_IMAGE:-the source-built image}; /healthz ok"
    log_deploy rolled_back "$reason"
    notify "Deploy of $REQUEST failed and was rolled back: $reason"
    exit 1
  fi
  log_deploy rollback_failed "$reason; the previous image did not become healthy either"
  notify "DEPLOY AND ROLLBACK FAILED for $REQUEST. Check the ATS now."
  echo "ERROR: rollback did not bring the ATS back. Check 'docker compose logs --tail 100 ats'; restore from $BACKUP_FILE if needed (runbook F)." >&2
  exit 3
}

# --- 0. Preconditions ---------------------------------------------------------------------------
[ -x "$USE_IMAGE" ] || { echo "missing $USE_IMAGE" >&2; exit 2; }
if [ "$TARGET" = staging ]; then
  [ -n "$("${DC[@]}" ps -q ats-db-staging 2>/dev/null)" ] \
    || { echo "staging is not set up; load it first: ops/staging/restore_staging.sh" >&2; exit 2; }
  PREV_IMAGE="$(grep -E '^ATS_STAGING_IMAGE=' "$ENV_FILE" 2>/dev/null | tail -1 | cut -d= -f2- || true)"
  if ! out="$("$USE_IMAGE" --staging "$REQUEST" 2>&1)"; then
    echo "$out" | tail -8
    NEW_IMAGE="$(grep -E '^ATS_STAGING_IMAGE=' "$ENV_FILE" 2>/dev/null | tail -1 | cut -d= -f2- || echo -)"
    log_deploy staging_failed "$(echo "$out" | grep '^ERROR' | tail -1 | sed 's/^ERROR: //')"
    echo "ERROR: failed on staging; do not deploy it live." >&2
    exit 1
  fi
  echo "$out" | grep '^==>' || true
  NEW_IMAGE="$(grep -E '^ATS_STAGING_IMAGE=' "$ENV_FILE" | tail -1 | cut -d= -f2-)"
  say "Smoke checks on staging (login page, ats-staging and ats-worker-staging stable for ${STABLE_SECONDS}s)"
  if ! reason="$(smoke)"; then
    log_deploy staging_failed "$reason"
    echo "ERROR: failed on staging ($reason); do not deploy it live." >&2
    exit 1
  fi
  log_deploy staging_passed "ok"
  say "PASSED ON STAGING: $NEW_IMAGE. Live next: ops/deploy/deploy_ats.sh $REQUEST"
  exit 0
fi

[ -n "$(docker compose ps -q ats 2>/dev/null)" ] || { echo "the ats container is not running; start it first (runbook)" >&2; exit 2; }
PREV_IMAGE="$(env_image)"
say "Running now: ${PREV_IMAGE:-image built from source}"

# --- 1. Pull and verify the image before anything else ---------------------------------------------
if ! prep_out="$("$USE_IMAGE" --prepare "$REQUEST" 2>&1)"; then
  reason="$(echo "$prep_out" | grep '^ERROR' | tail -1 | sed 's/^ERROR: //')"
  log_deploy not_deployed "${reason:-image could not be pulled or verified}"
  echo "ERROR: not deployed (${reason:-see above}). No backup taken; the ATS was not touched." >&2
  exit 1
fi
echo "$prep_out" | grep '^==>' || true

# --- 1b. Staging first (TS-EA-18) ----------------------------------------------------------------
CANDIDATE="$(echo "$prep_out" | sed -n 's/^==> Image \([^ ]*\) was built from commit.*/\1/p' | tail -1)"
if [ -n "$SKIP_REASON" ]; then
  say "Staging skipped: $SKIP_REASON"
elif [ -z "$CANDIDATE" ] || ! passed_staging "$CANDIDATE"; then
  NEW_IMAGE="${CANDIDATE:--}"
  log_deploy not_deployed "not passed on staging"
  echo "ERROR: not deployed: ${CANDIDATE:-this image} has not passed on staging." >&2
  echo "       Run: ops/deploy/deploy_ats.sh --staging $REQUEST   (or --skip-staging \"<reason>\" in an emergency)" >&2
  exit 1
fi

# --- 2. Backup (stop if it fails) ---------------------------------------------------------------
say "Backing up before the deploy"
if ! backup_out="$("$BACKUP_CMD" 2>&1)"; then
  echo "$backup_out" | tail -5
  log_deploy backup_failed "$(echo "$backup_out" | grep 'BACKUP FAILED' | tail -1 | sed 's/.*BACKUP FAILED: //')"
  notify "Deploy of $REQUEST stopped: the backup failed. Nothing was changed."
  echo "ERROR: backup failed, deploy stopped. The ATS was not touched." >&2
  exit 1
fi
BACKUP_FILE="$(echo "$backup_out" | sed -n 's/.*Backing up database to //p' | tail -1)"
BACKUP_FILE="${BACKUP_FILE:-unknown}"
say "Backup OK: $BACKUP_FILE"

# --- 3. Deploy (the image is already pulled) ------------------------------------------------------
if ! deploy_out="$("$USE_IMAGE" "$REQUEST" 2>&1)"; then
  echo "$deploy_out" | tail -8
  NEW_IMAGE="$(env_image)"
  if [ "$NEW_IMAGE" = "$PREV_IMAGE" ]; then  # refused before switching (bad commit, pull failed)
    reason="$(echo "$deploy_out" | grep '^ERROR' | tail -1 | sed 's/^ERROR: //')"
    log_deploy not_deployed "${reason:-deploy script failed before switching}"
    echo "ERROR: not deployed (${reason:-see above}). The ATS was not touched." >&2
    exit 1
  fi
  rollback "$(echo "$deploy_out" | grep '^ERROR' | tail -1 | sed 's/^ERROR: //')"
fi
echo "$deploy_out" | grep '^==>' || true
NEW_IMAGE="$(env_image)"

# --- 4. Smoke checks -----------------------------------------------------------------------------
say "Smoke checks (login page, ats and ats-worker stable for ${STABLE_SECONDS}s)"
if ! reason="$(smoke)"; then
  rollback "$reason"
fi

# --- 6. Log ----------------------------------------------------------------------------------------
log_deploy deployed "${SKIP_REASON:+staging skipped: $SKIP_REASON}${SKIP_REASON:-ok}"
say "DEPLOYED $NEW_IMAGE"
say "Logged to $DEPLOY_LOG"
notify "Deployed $REQUEST"
