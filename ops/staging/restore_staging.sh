#!/usr/bin/env bash
# Load a masked copy of the live ATS into staging (TS-EA-18).
#
#   ops/staging/restore_staging.sh [path/to/hrguru_ats-*.dump]     (default: the newest backup)
#
# 1. Starts the staging database (the staging ATS keeps running until step 4).
# 2. Restores the backup into a SCRATCH database inside ats-db-staging (never the live one).
# 3. Masks it with ops/staging/mask.sql. Its final check fails the run if any e-mail address or
#    phone number is left, or a name/e-mail/phone column holds an unmasked value; the scratch copy
#    is then dropped and staging keeps what it had.
# 4. Only after that, swaps the masked copy in as the staging database, adds one staging admin
#    (user "staging_admin", password from ATS_STAGING_ADMIN_PASSWORD) and starts the staging ATS on
#    http://127.0.0.1:5002 (this Mac only; no tunnel). CV/JD files are not copied: they hold names.
#
# Needs, in the repository .env (add each with ops/dev/env_add.sh NAME, never in chat):
#   ATS_STAGING_SECRET_KEY, ATS_STAGING_ADMIN_PASSWORD   (and optionally ATS_STAGING_DB_PASSWORD)
# Prints counts only, never candidate data.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
[ -f "$ROOT/ops/backup/backup.env" ] && . "$ROOT/ops/backup/backup.env"
BACKUP_DIR="${BACKUP_DIR:-$HOME/HRGuruBackups/ats}"
PORT=5002
DC=(docker compose -f "$ROOT/docker-compose.yml" --profile staging)
SCRATCH=hrguru_restore
log() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*"; }
die() { log "STAGING RESTORE FAILED: $*"; exit 1; }

if [ -f "$ROOT/.env" ]; then set -a; . "$ROOT/.env"; set +a; fi
for v in ATS_STAGING_SECRET_KEY ATS_STAGING_ADMIN_PASSWORD; do
  [ -n "${!v:-}" ] || die "$v is not set; add it with: ops/dev/env_add.sh $v"
done

DUMP="${1:-$(ls -t "$BACKUP_DIR"/hrguru_ats-*.dump 2>/dev/null | head -1)}"
[ -n "$DUMP" ] && [ -f "$DUMP" ] || die "no backup found in $BACKUP_DIR (run ops/backup/backup_ats.sh first)"
log "Using backup $(basename "$DUMP")"

psql_s() { "${DC[@]}" exec -T ats-db-staging psql -X -q -U hrguru -v ON_ERROR_STOP=1 "$@"; }
drop_scratch() { psql_s -d postgres -c "DROP DATABASE IF EXISTS $SCRATCH WITH (FORCE)" >/dev/null 2>&1 || true; }

log "Starting the staging database"
"${DC[@]}" up -d ats-db-staging >/dev/null 2>&1
for _ in $(seq 1 30); do psql_s -d postgres -c "select 1" >/dev/null 2>&1 && break; sleep 2; done
psql_s -d postgres -c "select 1" >/dev/null || die "the staging database did not start"

trap 'drop_scratch' EXIT
drop_scratch
psql_s -d postgres -c "CREATE DATABASE $SCRATCH" >/dev/null
log "Restoring into a scratch database"
"${DC[@]}" exec -T ats-db-staging pg_restore -U hrguru -d "$SCRATCH" --no-owner --no-privileges < "$DUMP" \
  || die "pg_restore failed"

log "Masking names, e-mails and phones"
if ! psql_s -d "$SCRATCH" -f - < "$HERE/mask.sql" 2> >(grep -E "mask check|ERROR" >&2); then
  die "masking or its check failed; the scratch copy is dropped and staging is unchanged"
fi

log "Swapping the masked copy in (the staging ATS stops for this)"
"${DC[@]}" stop ats-staging ats-worker-staging >/dev/null 2>&1 || true
psql_s -d postgres -c "DROP DATABASE IF EXISTS hrguru_ats WITH (FORCE)" >/dev/null
psql_s -d postgres -c "ALTER DATABASE $SCRATCH RENAME TO hrguru_ats" >/dev/null
trap - EXIT

log "Adding the staging admin"
HASH="$("${DC[@]}" run --rm -T --no-deps -e ATS_STAGING_ADMIN_PASSWORD ats-staging 2>/dev/null python -c \
  "import os; from werkzeug.security import generate_password_hash as g; print(g(os.environ['ATS_STAGING_ADMIN_PASSWORD'], method='pbkdf2:sha256:260000', salt_length=16))")"
[ -n "$HASH" ] || die "could not hash the staging admin password"
psql_s -d hrguru_ats -v h="$HASH" >/dev/null <<'SQL'
DELETE FROM app_users WHERE username = 'staging_admin';
INSERT INTO app_users (username, password, is_admin, is_active) VALUES ('staging_admin', :'h', 1, 1);
SQL

log "Starting the staging ATS on http://127.0.0.1:$PORT"
"${DC[@]}" up -d ats-staging ats-worker-staging >/dev/null 2>&1
for _ in $(seq 1 40); do curl -fsS "http://127.0.0.1:$PORT/healthz" 2>/dev/null | grep -q '"ok":true' && break; sleep 2; done
curl -fsS "http://127.0.0.1:$PORT/healthz" | grep -q '"database":"ok"' || die "staging /healthz is not ok"

count() { psql_s -d hrguru_ats -tAc "select count(*) from $1" 2>/dev/null || echo "-"; }
log "Staging ready: candidates $(count candidates), requirements $(count requirements), users $(count app_users)"
log "Log in at http://127.0.0.1:$PORT as staging_admin"
