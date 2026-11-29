#!/usr/bin/env bash
# TS-EA-17: one command to update the live ATS safely.
#
#   ops/deploy/deploy_ats.sh <commit>      # a commit on main (full or short SHA), or "main"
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
ENV_FILE="$ROOT/.env"
HEALTH_URL="${ATS_HEALTH_URL:-http://127.0.0.1:5001/healthz}"
LOGIN_URL="${ATS_LOGIN_URL:-${HEALTH_URL%/healthz}/login}"
BACKUP_CMD="${BACKUP_CMD:-$ROOT/ops/backup/backup_ats.sh}"
DEPLOY_LOG="${DEPLOY_LOG:-$HOME/HRGuruBackups/deploys.log}"
STABLE_SECONDS="${DEPLOY_STABLE_SECONDS:-30}"   # how long ats and ats-worker must stay up
USE_IMAGE="$ROOT/ops/deploy/use_ghcr_image.sh"

say() { echo "==> $*"; }

[ $# -eq 1 ] || { echo "usage: $0 <commit>|main" >&2; exit 2; }
REQUEST="$1"
STARTED="$(date '+%Y-%m-%d %H:%M:%S %z')"
BACKUP_FILE="-"
PREV_IMAGE=""
NEW_IMAGE="-"

log_deploy() {  # log_deploy RESULT REASON
  mkdir -p "$(dirname "$DEPLOY_LOG")"
  printf '%s\trequest=%s\tresult=%s\tbackup=%s\tprevious=%s\tnew=%s\treason=%s\n' \
    "$STARTED" "$REQUEST" "$1" "$BACKUP_FILE" "${PREV_IMAGE:-source-build}" "$NEW_IMAGE" "$2" >> "$DEPLOY_LOG"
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
  local s="ats ats-worker"
  if [ -n "$(docker compose ps -q ats-scheduler 2>/dev/null)" ]; then s="$s ats-scheduler"; fi
  echo "$s"
}

restarts() { docker inspect --format '{{.RestartCount}}' "$(docker compose ps -q "$1")" 2>/dev/null || echo "missing"; }
running() { [ "$(docker inspect --format '{{.State.Running}}' "$(docker compose ps -q "$1")" 2>/dev/null)" = "true" ]; }

smoke() {  # returns non-zero with a reason on stdout
  local code before_ats before_worker
  code="$(curl -s -o /dev/null -w '%{http_code}' "$LOGIN_URL" || true)"
  [ "$code" = "200" ] || { echo "login page returned HTTP $code"; return 1; }
  before_ats="$(restarts ats)"; before_worker="$(restarts ats-worker)"
  sleep "$STABLE_SECONDS"
  running ats || { echo "ats is not running ${STABLE_SECONDS}s after the deploy"; return 1; }
  running ats-worker || { echo "ats-worker is not running ${STABLE_SECONDS}s after the deploy"; return 1; }
  [ "$(restarts ats)" = "$before_ats" ] || { echo "ats restarted during the stability check"; return 1; }
  [ "$(restarts ats-worker)" = "$before_worker" ] || { echo "ats-worker restarted during the stability check"; return 1; }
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
log_deploy deployed "ok"
say "DEPLOYED $NEW_IMAGE"
say "Logged to $DEPLOY_LOG"
notify "Deployed $REQUEST"
