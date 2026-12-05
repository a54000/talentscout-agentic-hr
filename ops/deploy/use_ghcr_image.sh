#!/usr/bin/env bash
# TS-EA-16: run the live ATS from the image CD built and scanned, pinned by digest.
#
#   ops/deploy/use_ghcr_image.sh <commit>        # a commit on main (full or short SHA), or "main"
#   ops/deploy/use_ghcr_image.sh --check         # only verify what is running now
#   ops/deploy/use_ghcr_image.sh --prepare <commit>  # only pull and verify the image (used by deploy_ats.sh)
#   ops/deploy/use_ghcr_image.sh --staging <commit>  # the same, on the staging ATS (TS-EA-18): writes
#                                                    # ATS_STAGING_IMAGE and restarts ats-staging, port 5002
#
# Steps: pull ghcr.io/<owner>/talentscout-ats:<commit>, confirm the image was built from that commit
# (OCI revision label), write ATS_IMAGE=<repo>@sha256:<digest> into .env, restart ats and ats-worker
# (and ats-scheduler if it is running) without building, then check /healthz and the running
# container against the digest. No backup or automatic rollback yet: that is TS-EA-17.
# Fallback when GHCR is unreachable: runbook section L.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
OWNER="${GHCR_OWNER:-a54000}"
REPO="${ATS_IMAGE_REPO:-ghcr.io/${OWNER}/talentscout-ats}"   # overridable for testing with a local registry
HEALTH_URL="${ATS_HEALTH_URL:-http://127.0.0.1:5001/healthz}"
ENV_FILE="$ROOT/.env"
SERVICE=ats
DC=(docker compose)

die() { echo "ERROR: $*" >&2; exit 1; }
say() { echo "==> $*"; }

running_ref() {
  local cid
  cid="$("${DC[@]}" ps -q "$SERVICE")"
  [ -n "$cid" ] || die "the $SERVICE container is not running"
  docker inspect --format '{{.Config.Image}}' "$cid"
}

check() {
  local want_ref="$1" want_commit="$2" body ok=""
  for _ in $(seq 1 60); do
    if body="$(curl -fsS "$HEALTH_URL" 2>/dev/null)" && echo "$body" | grep -q '"ok":true'; then ok=1; break; fi
    sleep 2
  done
  [ -n "$ok" ] || die "/healthz did not report ok within 2 minutes (see: docker compose logs --tail 50 ats)"
  local got_ref got_commit
  got_ref="$(echo "$body" | python3 -c 'import json,sys; print(json.load(sys.stdin)["version"]["image"])')"
  got_commit="$(echo "$body" | python3 -c 'import json,sys; print(json.load(sys.stdin)["version"]["commit"])')"
  [ "$(running_ref)" = "$want_ref" ] || die "the $SERVICE container runs $(running_ref), expected $want_ref"
  [ "$got_ref" = "$want_ref" ] || die "/healthz reports image $got_ref, expected $want_ref"
  case "$want_commit" in "$got_commit"*) ;; *) die "/healthz reports commit $got_commit, expected $want_commit" ;; esac
  say "OK: $SERVICE runs $want_ref (commit $got_commit), /healthz ok"
}

set_env() {  # set_env KEY VALUE: replace or append in .env without sed -i (differs on macOS)
  local key="$1" value="$2" tmp
  touch "$ENV_FILE"
  tmp="$(mktemp)"
  awk -v k="$key" -v v="$value" 'BEGIN{done=0} $0 ~ "^"k"=" {print k"="v; done=1; next} {print} END{if(!done) print k"="v}' \
    "$ENV_FILE" > "$tmp"
  cat "$tmp" > "$ENV_FILE"   # keep the file's permissions
  rm -f "$tmp"
}

PREPARE=""
STAGING=""
if [ "${1:-}" = "--prepare" ]; then PREPARE=1; shift; fi
if [ "${1:-}" = "--staging" ]; then
  STAGING=1; shift
  SERVICE=ats-staging
  DC=(docker compose --profile staging)
  HEALTH_URL="${ATS_STAGING_HEALTH_URL:-http://127.0.0.1:5002/healthz}"
fi
[ $# -eq 1 ] || die "usage: $0 [--prepare|--staging] <commit>|main  |  $0 --check"

if [ "$1" = "--check" ]; then
  ref="$(running_ref)"
  case "$ref" in *@sha256:*) ;; *) die "ats runs $ref, not a digest-pinned GHCR image (built from source?)" ;; esac
  commit="$(docker image inspect --format '{{ index .Config.Labels "org.opencontainers.image.revision" }}' "$ref")"
  check "$ref" "${commit:0:12}"
  exit 0
fi

tag="$1"
case "$tag" in main|[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]*) ;; *) die "not a commit SHA or 'main': $tag" ;; esac
if [ "$tag" != main ] && [ ${#tag} -lt 40 ]; then
  full="$(git rev-parse --verify --quiet "${tag}^{commit}" || true)"
  [ -n "$full" ] || die "commit $tag is not in this checkout; run git fetch first, or give the full SHA"
  tag="$full"
fi

say "Pulling $REPO:$tag"
docker pull "$REPO:$tag" >/dev/null || die "cannot pull $REPO:$tag. Logged in to ghcr.io? Is CD finished for this commit? Fallback: runbook section L"
digest_ref="$(docker image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' "$REPO:$tag" | grep "^$REPO@sha256:" | head -1)"
[ -n "$digest_ref" ] || die "no registry digest for $REPO:$tag"
revision="$(docker image inspect --format '{{ index .Config.Labels "org.opencontainers.image.revision" }}' "$REPO:$tag")"
[ -n "$revision" ] || die "image has no revision label: not built by CD"
if [ "$tag" != main ] && [ "$revision" != "$tag" ]; then die "image revision $revision does not match commit $tag"; fi
say "Image $digest_ref was built from commit $revision"
if [ -n "$PREPARE" ]; then
  say "Prepared (pulled and verified; nothing restarted)"
  exit 0
fi

if [ -n "$STAGING" ]; then
  set_env ATS_STAGING_IMAGE "$digest_ref"
  say "Saved ATS_STAGING_IMAGE in .env; restarting ats-staging and ats-worker-staging (no build)"
  "${DC[@]}" up -d --no-build ats-staging ats-worker-staging
  check "$digest_ref" "${revision:0:12}"
  exit 0
fi

previous="$(grep -E '^ATS_IMAGE=' "$ENV_FILE" 2>/dev/null | cut -d= -f2- || true)"
set_env ATS_IMAGE "$digest_ref"
say "Saved ATS_IMAGE in .env (previous: ${previous:-built from source})"

services="ats ats-worker"
if [ -n "$(docker compose ps -q ats-scheduler 2>/dev/null)" ]; then services="$services ats-scheduler"; fi
say "Restarting $services from the pulled image (no build)"
# shellcheck disable=SC2086
docker compose up -d --no-build $services

check "$digest_ref" "${revision:0:12}"
echo "To go back: ops/deploy/use_ghcr_image.sh <previous commit>, or remove ATS_IMAGE from .env and follow runbook section L."
