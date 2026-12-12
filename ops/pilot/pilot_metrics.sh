#!/usr/bin/env bash
# TS-E6-06: the pilot's numbers for the results report, in one file (counts only, no candidate data).
#
#   ops/pilot/pilot_metrics.sh <pilot start YYYY-MM-DD> [weeks, default 2]
#
# Run it after week 1 and again after week 2. It writes
# ~/HRGuruBackups/pilot/pilot-metrics-<today>.md with:
#   1. TalentScout: agent runs, recruiter acceptance, evidence accuracy, guardrail blocks, audits,
#      verification replies, per week and for the whole pilot (app.pilot_metrics in agents).
#   2. ATS: the baseline numbers (scripts/baseline_ats_metrics.py) for each pilot week.
# Copy the tables into docs/00-discovery/pilot-report.md. Read-only: it changes nothing.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
START="${1:-}"
WEEKS="${2:-2}"
[[ "$START" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || { echo "usage: $0 <pilot start YYYY-MM-DD> [weeks]" >&2; exit 2; }
[[ "$WEEKS" =~ ^[1-9]$ ]] || { echo "weeks must be 1-9" >&2; exit 2; }
OUT_DIR="${PILOT_OUT_DIR:-$HOME/HRGuruBackups/pilot}"
mkdir -p "$OUT_DIR"
OUT="$OUT_DIR/pilot-metrics-$(date +%Y-%m-%d).md"
DC=(docker compose -f "$ROOT/docker-compose.yml")

{
  echo "# Pilot metrics ($(date '+%Y-%m-%d %H:%M'))"
  echo
  echo "Pilot start $START, $WEEKS weeks. Counts only."
  echo
  echo "## TalentScout"
  echo
  "${DC[@]}" exec -T agents python -m app.pilot_metrics --start "$START" --weeks "$WEEKS"
  echo "## ATS, per pilot week"
  echo
  # The last day of each week that has started (ATS dates are inclusive)
  ENDS="$("${DC[@]}" exec -T ats python -c "
import datetime as d, sys
s = d.date.fromisoformat(sys.argv[1]); today = d.date.today()
for w in range(int(sys.argv[2])):
    if s + d.timedelta(weeks=w) <= today:
        print(min(s + d.timedelta(weeks=w, days=6), today))
" "$START" "$WEEKS")"
  n=0
  for end in $ENDS; do
    n=$((n + 1))
    echo "### Week $n (to $end)"
    echo
    # Keep only the table: the ATS prints start-up lines before it
    "${DC[@]}" exec -T ats python scripts/baseline_ats_metrics.py --days 7 --end "$end" \
      | sed -n '/^### ATS baseline/,$p' | sed '1d'
    echo
  done
} > "$OUT"
echo "Saved $OUT"
