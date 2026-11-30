#!/usr/bin/env bash
# TS-E0-05: is the local TalentScout stack up and able to work?
#   ops/dev/stack_check.sh            # after: docker compose up -d --build web
# Checks every TalentScout container's health, then asks the agents service whether it reaches
# Ollama on this Mac (with llama3.1:8b and nomic-embed-text pulled) and MongoDB.
# Read-only: starts, stops and changes nothing. Exit 0 = all good.
set -euo pipefail
cd "$(dirname "$0")/../.."

SERVICES=(mongo redis agents api web)
fail=0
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
