#!/usr/bin/env bash
# Tests the staging-first gate of deploy_ats.sh (TS-EA-18) with stand-ins for docker, curl, the
# backup and use_ghcr_image.sh: nothing real is pulled, restarted or backed up.
#   ops/deploy/test_deploy_gate.sh
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
mkdir -p "$T/bin"
IMG="ghcr.io/x/talentscout-ats@sha256:aaaa"

cat > "$T/bin/docker" <<'S'
#!/usr/bin/env bash
case "$*" in
  *" ps -q "*) echo cid ;;
  *"{{.RestartCount}}"*) echo 0 ;;
  *"{{.State.Running}}"*) echo true ;;
  *) : ;;
esac
S
cat > "$T/bin/curl" <<'S'
#!/usr/bin/env bash
case "$*" in *"%{http_code}"*) echo 200 ;; *) echo '{"ok":true,"database":"ok"}' ;; esac
S
cat > "$T/use_image" <<S
#!/usr/bin/env bash
[ "\${FAKE_PULL_FAIL:-}" = 1 ] && { echo "ERROR: cannot pull"; exit 1; }
echo "==> Image $IMG was built from commit abc"
case "\$1" in
  --prepare) echo "==> Prepared" ;;
  --staging) printf 'ATS_STAGING_IMAGE=%s\n' "$IMG" >> "\$DEPLOY_ENV_FILE" ;;
  *) printf 'ATS_IMAGE=%s\n' "$IMG" >> "\$DEPLOY_ENV_FILE" ;;
esac
S
cat > "$T/backup" <<S
#!/usr/bin/env bash
echo "x Backing up database to $T/db.dump"
S
chmod +x "$T/bin/"* "$T/use_image" "$T/backup"
export PATH="$T/bin:$PATH" USE_IMAGE="$T/use_image" BACKUP_CMD="$T/backup" DEPLOY_LOG="$T/deploys.log" \
  DEPLOY_ENV_FILE="$T/.env" DEPLOY_STABLE_SECONDS=0
touch "$T/.env"
D="$ROOT/ops/deploy/deploy_ats.sh"
fail() { echo "FAIL: $1"; cat "$DEPLOY_LOG" 2>/dev/null; exit 1; }

# 1. live before staging: refused, nothing deployed, logged
if "$D" abc >/dev/null 2>&1; then fail "live deploy ran without a staging pass"; fi
grep -q "result=not_deployed.*reason=not passed on staging.*target=live" "$DEPLOY_LOG" || fail "refusal not logged"
grep -q '^ATS_IMAGE=' "$T/.env" && fail "ATS_IMAGE changed by a refused deploy"

# 2. staging passes and is logged with the exact image
"$D" --staging abc >/dev/null || fail "staging deploy failed"
grep -q "result=staging_passed.*new=$IMG	.*target=staging" "$DEPLOY_LOG" || fail "staging pass not logged"

# 3. now live goes ahead
"$D" abc >/dev/null || fail "live deploy refused after a staging pass"
grep -q "result=deployed.*target=live" "$DEPLOY_LOG" || fail "live deploy not logged"

# 4. a different image that never passed staging is refused
IMG2="ghcr.io/x/talentscout-ats@sha256:bbbb"
sed -i.bak "s|$IMG|$IMG2|" "$T/use_image"
if "$D" def >/dev/null 2>&1; then fail "a new image went live on another image's staging pass"; fi

# 5. --skip-staging needs a reason and is logged with it
if "$D" --skip-staging >/dev/null 2>&1; then fail "--skip-staging without a reason"; fi
"$D" --skip-staging "hotfix for login outage" def >/dev/null || fail "--skip-staging did not deploy"
grep -q "result=deployed.*reason=staging skipped: hotfix for login outage" "$DEPLOY_LOG" || fail "skip reason not logged"

# 6. a failure on staging is logged as staging_failed
if FAKE_PULL_FAIL=1 "$D" --staging abc >/dev/null 2>&1; then fail "a failing staging deploy passed"; fi
grep -q "result=staging_failed" "$DEPLOY_LOG" || fail "staging failure not logged"
echo "Deploy staging gate: 6 checks passed"
