#!/usr/bin/env bash
# TS-E0-05: is the local TalentScout stack up and able to work?
#   ops/dev/stack_check.sh            # after: docker compose up -d --build web
# Checks every TalentScout container's health, then asks the agents service whether it reaches
# Ollama on this Mac (with llama3.1:8b and nomic-embed-text pulled) and MongoDB.
# Read-only: starts, stops and changes nothing. Exit 0 = all good.
set -euo pipefail
cd "$(dirname "$0")/../.."

fail=0
# .env sanity (names only, never values): one setting per line, no name twice, tunnel token readable.
if [ -f .env ]; then
  env_ok=1
  # A second NAME= inside a line, where NAME looks like a setting (underscore + a known ending).
  glued=$(grep -nE '^[A-Z][A-Z0-9_]*=.*[A-Z][A-Z0-9]*_[A-Z0-9_]*(PASSWORD|TOKEN|SECRET|KEY|URL|URI|HOSTNAME|MODEL|ID|DB|EMAIL|FROM|BELOW|LIMIT)=' .env \
    | cut -d: -f1 | tr '\n' ' ' || true)
  if [ -n "$glued" ]; then echo ".env     two settings glued on one line: line(s) $glued"; env_ok=0; fi
  dupes=$(grep -oE '^[A-Z][A-Z0-9_]*=' .env | sort | uniq -d | tr -d '=' | tr '\n' ' ')
  if [ -n "$dupes" ]; then echo ".env     set more than once: $dupes"; env_ok=0; fi
  if [ -s .env ] && [ "$(tail -c1 .env | od -An -c | tr -d ' ')" != '\n' ]; then
    echo ".env     does not end with a newline (the next appended line would be glued on)"; env_ok=0
  fi
  if grep -q '^CLOUDFLARE_TUNNEL_TOKEN=' .env; then
    if ! grep '^CLOUDFLARE_TUNNEL_TOKEN=' .env | cut -d= -f2- | base64 -d 2>/dev/null \
      | python3 -c 'import json,sys; d=json.load(sys.stdin); sys.exit(0 if {"a","s","t"} <= set(d) else 1)' 2>/dev/null; then
      echo ".env     CLOUDFLARE_TUNNEL_TOKEN is not a valid tunnel token"; env_ok=0
    fi
  fi
  if [ "$env_ok" -eq 1 ]; then echo ".env     ok"; else fail=1; fi
fi

SERVICES=(mongo redis mcp-tools agents api web)
for svc in "${SERVICES[@]}"; do
  id=$(docker compose ps -q "$svc" 2>/dev/null || true)
  if [ -z "$id" ]; then
    printf '%-8s not running\n' "$svc"; fail=1; continue
  fi
  state=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$id")
  printf '%-8s %s\n' "$svc" "$state"
  [ "$state" = "healthy" ] || fail=1
done

setup=$(docker compose ps -a -q mongo-setup 2>/dev/null || true)
if [ -n "$setup" ]; then
  code=$(docker inspect -f '{{.State.ExitCode}}' "$setup")
  printf '%-8s exited %s\n' "setup" "$code"
  [ "$code" = "0" ] || fail=1
fi

if ready=$(curl -fsS --max-time 10 http://127.0.0.1:8000/ready 2>/dev/null); then
  echo "ready    ok: $ready"
else
  echo "ready    NOT ready: $(curl -sS --max-time 10 http://127.0.0.1:8000/ready 2>&1 || true)"
  echo "         Ollama down? Start the Ollama app. Model missing? ollama pull <name>"
  fail=1
fi

if curl -fsS --max-time 5 http://127.0.0.1:8080/api/v1/health >/dev/null 2>&1; then
  echo "web->api ok (http://localhost:8080)"
else
  echo "web->api FAILED"; fail=1
fi

if [ "$fail" -eq 0 ]; then echo "Stack OK"; else echo "Stack NOT OK"; fi
exit "$fail"
