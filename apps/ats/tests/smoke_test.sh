#!/usr/bin/env bash
# ATS smoke test: boots the app with waitress and checks health, admin login and core APIs.
# Usage: apps/ats/tests/smoke_test.sh [python-bin]
# Uses SQLite unless DATABASE_URL is set. Runs in a temporary copy so no state is left behind.
set -euo pipefail
PY="${1:-python3}"
SRC="$(cd "$(dirname "$0")/.." && pwd)"
WORK="$(mktemp -d)"; JAR="$WORK/cookies"; PORT="${ATS_SMOKE_PORT:-5099}"
cp -r "$SRC/." "$WORK/app"; cd "$WORK/app"
export SECRET_KEY="smoke-test-only" ADMIN_PASSWORD="smoke-admin-pw"
if [ "${ATS_SMOKE_SERVER:-waitress}" = gunicorn ]; then
  "$(dirname "$PY")/gunicorn" --bind 127.0.0.1:"$PORT" --workers 3 --worker-class gthread --threads 4 app:app >"$WORK/ats.log" 2>&1 &
else
  "$(dirname "$PY")/waitress-serve" --host=127.0.0.1 --port="$PORT" app:app >"$WORK/ats.log" 2>&1 &
fi
PID=$!; trap 'kill $PID 2>/dev/null || true; for _ in $(seq 1 40); do kill -0 $PID 2>/dev/null || break; sleep 0.5; done; rm -rf "$WORK"' EXIT
for _ in $(seq 1 40); do curl -fsS "http://127.0.0.1:$PORT/healthz" 2>/dev/null | grep -q '"ok":true' && break; sleep 1; done
fail() { echo "FAIL: $1"; tail -40 "$WORK/ats.log"; exit 1; }
curl -fsS "http://127.0.0.1:$PORT/healthz" | grep -q '"database":"ok"' || fail "healthz"
curl -fsS "http://127.0.0.1:$PORT/healthz" | grep -q '"version":{"commit":"source","image":"local-build"}' \
  || fail "healthz version (TS-EA-16)"
if grep -qiE "Traceback|initialization error" "$WORK/ats.log"; then fail "startup errors in log"; fi
code=$(curl -s -o /dev/null -w '%{http_code}' -c "$JAR" -b "$JAR" -d "username=admin&password=$ADMIN_PASSWORD" "http://127.0.0.1:$PORT/login")
[ "$code" = "302" ] || fail "admin login returned $code"
for path in /app /api/candidates /api/requirements; do
  code=$(curl -s -o /dev/null -w '%{http_code}' -b "$JAR" "http://127.0.0.1:$PORT$path")
  [ "$code" = "200" ] || fail "$path returned $code"
done
# Only admins may add team members: a team member can sign in with Google in the role given here
U="http://127.0.0.1:$PORT"; RJAR="$WORK/recruiter-cookies"; RU="smoke-recruiter-$$-$RANDOM"   # unique: CI reuses one database
code=$(curl -s -o /dev/null -w '%{http_code}' -b "$JAR" -H 'Content-Type: application/json' \
  -d '{"username":"'"$RU"'","password":"smoke-recruiter-pw","role":"Recruiter","name":"Smoke Recruiter"}' "$U/api/users")
[ "$code" = "200" ] || fail "admin could not create a recruiter login ($code)"
code=$(curl -s -o /dev/null -w '%{http_code}' -c "$RJAR" -b "$RJAR" -d "username=$RU&password=smoke-recruiter-pw" "$U/login")
[ "$code" = "302" ] || fail "recruiter login returned $code"
code=$(curl -s -o /dev/null -w '%{http_code}' -b "$RJAR" -H 'Content-Type: application/json' \
  -d '{"name":"Not Allowed","email":"not-allowed@example.com","role":"Admin"}' "$U/api/team")
[ "$code" = "403" ] || fail "a recruiter could add a team member ($code)"
printf 'Name,Email,Role\nNot Allowed,not-allowed@example.com,Admin\n' > "$WORK/team.csv"
code=$(curl -s -o /dev/null -w '%{http_code}' -b "$RJAR" -F "file=@$WORK/team.csv" "$U/api/team/bulk")
[ "$code" = "403" ] || fail "a recruiter could bulk-add team members ($code)"
curl -fsS -b "$JAR" "$U/api/team" | grep -q 'not-allowed@example.com' && fail "the recruiter's team member was saved"
code=$(curl -s -o /dev/null -w '%{http_code}' -b "$JAR" -H 'Content-Type: application/json' \
  -d '{"name":"Smoke Member","email":"smoke-member@example.com","role":"Recruiter"}' "$U/api/team")
[ "$code" = "200" ] || fail "admin could not add a team member ($code)"
# AI screening was removed from the ATS (2026-11-28): routes return 410 and the menu is gone
code=$(curl -s -o /dev/null -w '%{http_code}' -b "$JAR" -X POST "http://127.0.0.1:$PORT/api/jd_match")
[ "$code" = "410" ] || fail "/api/jd_match returned $code, expected 410"
if curl -fsS -b "$JAR" "http://127.0.0.1:$PORT/app" | grep -q 'data-top-tab="ai-screening"'; then fail "AI Screening menu still on /app"; fi
# JD parsing for new requirements still works after the AI code was removed (TS-EA-15)
curl -fsS -b "$JAR" -H 'Content-Type: application/json' -d '{"jd_text":"Senior Java Developer. 5-8 years. Must have Java, Spring Boot, SQL. Location: Pune."}' \
  "http://127.0.0.1:$PORT/api/parse_jd" | grep -qi '"java"' || fail "/api/parse_jd did not return Java as a skill"
# Deleting a requirement and changing its screening checks follow the edit rules
"$PY" tests/requirement_permissions_check.py "http://127.0.0.1:$PORT" "$ADMIN_PASSWORD" || fail "requirement permissions check"
# The add-candidate requirement search finds a requirement as soon as it is added
"$PY" tests/requirement_search_check.py "http://127.0.0.1:$PORT" "$ADMIN_PASSWORD" || fail "requirement search check"
# Candidate particulars: fixed ones and those each requirement lists
"$PY" tests/particulars_check.py "http://127.0.0.1:$PORT" "$ADMIN_PASSWORD" || fail "particulars check"
# Stored CVs and JDs open only for users who may see them (no public /uploads)
"$PY" tests/file_access_check.py "http://127.0.0.1:$PORT" "$ADMIN_PASSWORD" || fail "file access check"
# Lists, reports and filters show only what each user may see
"$PY" tests/read_scoping_check.py "http://127.0.0.1:$PORT" "$ADMIN_PASSWORD" || fail "read scoping check"
# Any team member may add a client; a recruiter limited to mapped clients is mapped to one they create
"$PY" tests/client_add_check.py "http://127.0.0.1:$PORT" "$ADMIN_PASSWORD" || fail "client add check"
# Setup screens are admin-only; tags and submissions only for visible candidates; client viewers read-only
"$PY" tests/write_permissions_check.py "http://127.0.0.1:$PORT" "$ADMIN_PASSWORD" || fail "write permissions check"
# Background bulk upload (TS-EA-12); ATS_SMOKE_RESUME=1 also tests resume after a crash (PostgreSQL)
"$PY" tests/bulk_upload_check.py "http://127.0.0.1:$PORT" "$ADMIN_PASSWORD" ${ATS_SMOKE_RESUME:+--resume} || fail "bulk upload check"
# The upload worker's own health check (heartbeat file; the image's check calls a web page it does not serve)
if [ "${ATS_UPLOAD_WORKER:-}" = external ]; then
  export ATS_UPLOAD_WORKER_HEARTBEAT="$WORK/worker.alive"
  "$PY" upload_worker.py --healthcheck >/dev/null && fail "worker health check passed before the worker started"
  "$PY" upload_worker.py >"$WORK/worker.log" 2>&1 &
  WPID=$!
  for _ in $(seq 1 30); do "$PY" upload_worker.py --healthcheck >/dev/null && break; sleep 1; done
  "$PY" upload_worker.py --healthcheck >/dev/null || { kill "$WPID" 2>/dev/null; cat "$WORK/worker.log"; fail "worker health check"; }
  kill "$WPID"; wait "$WPID" 2>/dev/null || true
  touch -d '-10 minutes' "$ATS_UPLOAD_WORKER_HEARTBEAT"
  "$PY" upload_worker.py --healthcheck >/dev/null && fail "a stale worker heartbeat passed the health check"
  echo "worker health check ok"
fi
if [ -n "${DATABASE_URL:-}" ]; then MODE=postgres; else MODE=sqlite; fi
echo "ATS smoke test passed ($MODE, ${ATS_SMOKE_SERVER:-waitress})"
