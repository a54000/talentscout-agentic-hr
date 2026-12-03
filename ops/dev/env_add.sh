#!/usr/bin/env bash
# Add one setting to the git-ignored .env file, safely (lesson from 2026-12-01: a line appended to a
# file without a final newline was glued onto the tunnel token, and the ATS went offline).
#   ops/dev/env_add.sh NAME VALUE          # e.g. ops/dev/env_add.sh MONGO_HOSTNAME 1a2b3c4d5e6f
#   ops/dev/env_add.sh NAME --random N     # a random secret of N bytes (hex), never shown
#   ops/dev/env_add.sh NAME                # asks for the value without echoing it (passwords: kept out of shell history)
# Always starts on a new line, refuses a NAME that is already set, and never prints the value.
set -euo pipefail
cd "$(dirname "$0")/../.."
ENV_FILE=".env"

name="${1:-}"
if [[ ! "$name" =~ ^[A-Z][A-Z0-9_]*$ ]]; then
  echo "usage: ops/dev/env_add.sh NAME [VALUE | --random BYTES]" >&2
  exit 2
fi
if [ $# -lt 2 ]; then
  read -r -s -p "value for $name (not shown): " value
  echo
  if [ -z "$value" ]; then echo "no value given: nothing changed" >&2; exit 2; fi
elif [ "$2" = "--random" ]; then
  value="$(openssl rand -hex "${3:-24}")"
else
  value="$2"
fi
case "$value" in
  *$'\n'*) echo "the value must be on one line" >&2; exit 2 ;;
esac

touch "$ENV_FILE"
if grep -q "^${name}=" "$ENV_FILE"; then
  echo "$name is already set in $ENV_FILE: not changed (edit it by hand if you mean to replace it)" >&2
  exit 1
fi
# Make sure the file ends with a newline before appending.
if [ -s "$ENV_FILE" ] && [ "$(tail -c1 "$ENV_FILE" | od -An -c | tr -d ' ')" != '\n' ]; then
  printf '\n' >> "$ENV_FILE"
fi
printf '%s=%s\n' "$name" "$value" >> "$ENV_FILE"
echo "added $name to $ENV_FILE"
