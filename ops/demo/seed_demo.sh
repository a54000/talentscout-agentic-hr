#!/usr/bin/env bash
# TS-E6-05: first-time data for the demo (synthetic only). Run once after the first deploy_demo.sh;
# --reset replaces the synthetic candidates (the demo's own databases only).
#
#   ops/demo/seed_demo.sh [--reset]
#
#   ops/demo/seed_demo.sh --if-empty      (deploy_demo.sh: only when the demo has no candidates yet)
#
# 1. Creates the ATS schema in the demo's empty PostgreSQL (hrguru_ats_dev) and its admin
#    ("admin", password DEMO_ADMIN_PASSWORD).
# 2. Writes the synthetic candidates (2,000 fictional people, the UC-001 set among them) and their
#    CVs into the demo ATS with app.synthetic.generate, which refuses any database not named *_dev.
# 3. Creates the TalentScout logins: demo-admin@example.com (admin) and demo-lead@example.com
#    (delivery lead for the synthetic clients), password DEMO_ADMIN_PASSWORD.
# The demo connector then syncs, parses and embeds the CVs every minute (Ollama on this Mac): allow
# about 15 minutes before searches find everyone. Prints counts only.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
ENV_FILE="${DEMO_ENV_FILE:-$ROOT/.env}"
DC=(docker compose -f "$ROOT/ops/demo/compose.demo.yml" --env-file "$ENV_FILE")
RESET=""
IF_EMPTY=""
case "${1:-}" in
  --reset) RESET="--reset" ;;
  --if-empty) IF_EMPTY=1 ;;   # deploy_demo.sh: seed a new demo, leave a seeded one alone
esac
log() { echo "$(date '+%H:%M:%S') $*"; }
die() { log "DEMO SEED FAILED: $*"; exit 1; }

[ -f "$ENV_FILE" ] || die "no $ENV_FILE; add the DEMO_* values first (docs/runbooks/demo.md)"
set -a
# shellcheck disable=SC1090
. "$ENV_FILE"
set +a
[ -n "${DEMO_ADMIN_PASSWORD:-}" ] || die "DEMO_ADMIN_PASSWORD is not set: ops/dev/env_add.sh DEMO_ADMIN_PASSWORD"
[ "${#DEMO_ADMIN_PASSWORD}" -ge 12 ] || die "DEMO_ADMIN_PASSWORD needs at least 12 characters"

"${DC[@]}" up -d ats-db >/dev/null 2>&1
for _ in $(seq 1 30); do "${DC[@]}" exec -T ats-db pg_isready -U hrguru -d hrguru_ats_dev >/dev/null 2>&1 && break; sleep 2; done

has_schema="$("${DC[@]}" exec -T ats-db psql -X -tA -U hrguru -d hrguru_ats_dev -c "select to_regclass('public.candidates') is not null")"
if [ "$has_schema" != "t" ]; then
  log "Creating the ATS schema"
  ADMIN_PASSWORD="$DEMO_ADMIN_PASSWORD" "${DC[@]}" run --rm --no-deps -T -e ADMIN_PASSWORD ats \
    sh -c 'PYTHON=python scripts/bootstrap_empty_postgres.sh' >/dev/null || die "ATS schema"
fi

if [ -n "$IF_EMPTY" ]; then
  n="$("${DC[@]}" exec -T ats-db psql -X -tA -U hrguru -d hrguru_ats_dev -c "select count(*) from candidates" 2>/dev/null || echo 0)"
  [ "${n:-0}" -gt 0 ] && exit 0
fi

log "Writing synthetic candidates into the demo ATS"
# As the ATS user (uid 10002), so the CV files in the uploads volume belong to it. Secrets go in
# through the environment (-e NAME), never on a command line.
export DSN="postgresql://hrguru:${DEMO_ATS_DB_PASSWORD}@ats-db:5432/hrguru_ats_dev"
"${DC[@]}" run --rm --no-deps -T --user 10002 --entrypoint python -e DSN \
  -v talentscout-demo_demo-ats-uploads:/seed-uploads ats-connector \
  -c "import os, sys; from app.synthetic.generate import main; sys.exit(main(['--seed', '42', '--out', '/tmp/synthetic', '--ats-db', os.environ['DSN'], '--uploads', '/seed-uploads'] + sys.argv[1:]))" $RESET \
  | grep -E "^(Generated|UC-001|Wrote)" || die "synthetic data (already there? use --reset)"

log "Creating the TalentScout logins"
"${DC[@]}" up -d mongo-setup >/dev/null 2>&1
CLIENTS="$("${DC[@]}" run --rm --no-deps -T --entrypoint python ats-connector -c \
  "from app.synthetic.funnel import UC001; print('Fictional client;' + UC001['client'])")"
export ADMIN_PASSWORD="$DEMO_ADMIN_PASSWORD" USER_PASSWORD="$DEMO_ADMIN_PASSWORD"
"${DC[@]}" run --rm --no-deps -T -e ADMIN_EMAIL=demo-admin@example.com -e ADMIN_PASSWORD \
  api node apps/api/dist/cli/create-admin.js
"${DC[@]}" run --rm --no-deps -T -e USER_EMAIL=demo-lead@example.com -e USER_PASSWORD \
  -e USER_ROLE=delivery_lead -e USER_CLIENTS="$CLIENTS" api node apps/api/dist/cli/create-user.js

log "Done. The connector syncs, parses and embeds the CVs every minute; allow about 15 minutes."
log "TalentScout: http://127.0.0.1:8090 (demo-admin@example.com / demo-lead@example.com)"
log "HR Guru ATS (synthetic): http://127.0.0.1:5003 (admin)"
