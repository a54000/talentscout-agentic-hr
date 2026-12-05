#!/usr/bin/env bash
# Tests deploy_demo.sh (TS-E6-05) with stand-ins for docker and curl: nothing real is pulled or
# started. A fake registry maps each image tag to the commit it was built from.
#   ops/demo/test_deploy_demo.sh
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
mkdir -p "$T/bin" "$T/reg"

# $T/reg/<image>:<tag> holds the commit; $T/running holds the DEMO_TAG last started.
cat > "$T/bin/docker" <<S
#!/usr/bin/env bash
REG="$T/reg"
case "\$*" in
  "pull -q "*) ref="\${3##*/}"; [ -f "\$REG/\$ref" ] || exit 1 ;;
  "image inspect "*) ref="\${!#}"; ref="\${ref##*/}"; [ -f "\$REG/\$ref" ] && cat "\$REG/\$ref" ;;
  "compose "*" pull "*) : ;;
  "compose "*" up "*)
    [ "\${FAKE_UNHEALTHY:-}" = "\$DEMO_TAG" ] && echo bad > "$T/health" || echo ok > "$T/health"
    echo "\$DEMO_TAG" > "$T/running" ;;
  "compose "*" ps -q "*) echo "cid-\${!#}" ;;
  "inspect --format {{.Image}} "*) svc="\${!#}"; echo "talentscout-\${svc#cid-}:\$(cat "$T/running")" ;;
  "inspect "*) [ "\$(cat "$T/health")" = ok ] && echo healthy || echo unhealthy ;;
  *) : ;;
esac
S
cat > "$T/bin/curl" <<'S'
#!/usr/bin/env bash
case "$*" in *healthz*) echo '{"ok":true}' ;; *api/v1/health*) echo '{"status":"ok"}' ;; *) : ;; esac
S
chmod +x "$T/bin/"*
publish() {  # publish <tag> <commit> [images...]
  local tag="$1" sha="$2"; shift 2
  for img in "${@:-agents api web ats}"; do for i in $img; do echo "$sha" > "$T/reg/talentscout-$i:$tag"; done; done
}
printf '#!/usr/bin/env bash\necho seeded >> "%s/seeded"\n' "$T" > "$T/seed"; chmod +x "$T/seed"
export PATH="$T/bin:$PATH" DEMO_SEED="$T/seed" DEMO_REGISTRY=ghcr.io/x DEMO_STATE_DIR="$T/state" DEMO_WAIT_SECONDS=0 DEMO_ENV_FILE=/dev/null
D="$ROOT/ops/demo/deploy_demo.sh"
fail() { echo "FAIL: $1"; cat "$T/state/demo-deploys.log" 2>/dev/null; exit 1; }
SHA1=1111111111111111111111111111111111111111
SHA2=2222222222222222222222222222222222222222
SHA3=3333333333333333333333333333333333333333

# 1. main deploys the newest commit; state and log record it
publish main $SHA1; publish $SHA1 $SHA1
"$D" >/dev/null || fail "first deploy"
[ "$(cat "$T/state/demo-current")" = $SHA1 ] || fail "state not recorded"
grep -q "commit=$SHA1 result=ok" "$T/state/demo-deploys.log" || fail "deploy not logged"
"$D" --check >/dev/null || fail "--check on a healthy demo"
[ -s "$T/seeded" ] || fail "a new demo was not seeded"

# 2. --if-new with nothing new does nothing
"$D" --if-new >/dev/null || fail "--if-new with nothing new"
[ "$(grep -c result= "$T/state/demo-deploys.log")" = 1 ] || fail "--if-new deployed again"

# 3. CD half-way (api published for a newer commit, the rest not yet): wait, change nothing
publish main $SHA2 api
"$D" --if-new >/dev/null || fail "--if-new should wait while CD publishes"
[ "$(cat "$T/running")" = $SHA1 ] || fail "a half-published commit was started"

# 4. all four published: --if-new deploys it
publish main $SHA2; publish $SHA2 $SHA2
"$D" --if-new >/dev/null || fail "--if-new deploy"
[ "$(cat "$T/state/demo-current")" = $SHA2 ] || fail "new commit not recorded"

# 5. an unhealthy release rolls back to the last good one
publish main $SHA3; publish $SHA3 $SHA3
if FAKE_UNHEALTHY=$SHA3 "$D" >/dev/null; then fail "an unhealthy release passed"; fi
[ "$(cat "$T/running")" = $SHA2 ] || fail "not rolled back"
[ "$(cat "$T/state/demo-current")" = $SHA2 ] || fail "state moved to the failed commit"
grep -q "commit=$SHA3 result=rolled_back" "$T/state/demo-deploys.log" || fail "rollback not logged"

# 6. a commit with no images is refused
if "$D" 4444444 >/dev/null 2>&1; then fail "a commit without images was deployed"; fi
grep -q "commit=4444444 result=refused" "$T/state/demo-deploys.log" || fail "refusal not logged"

echo "deploy_demo.sh: 6 checks passed"
