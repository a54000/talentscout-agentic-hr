#!/usr/bin/env bash
# TS-E6-05: install (or update) the launchd job that keeps the demo on the newest commit on main.
# Every 10 minutes it runs deploy_demo.sh --if-new: nothing happens unless CD has published new
# images for all four services. Log: ~/Library/Logs/talentscout-demo-deploy.log (no secrets).
# Usage: ops/demo/install_demo_schedule.sh        Remove: ops/demo/install_demo_schedule.sh --remove
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
LABEL=in.hrgp.talentscout-demo-deploy
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG="$HOME/Library/Logs/talentscout-demo-deploy.log"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
if [ "${1:-}" = "--remove" ]; then rm -f "$PLIST"; echo "Removed $LABEL"; exit 0; fi
mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"
cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>/bin/bash</string><string>$HERE/deploy_demo.sh</string><string>--if-new</string></array>
  <key>StartInterval</key><integer>600</integer>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>/usr/local/bin:/opt/homebrew/bin:/Applications/Docker.app/Contents/Resources/bin:/usr/bin:/bin:/usr/sbin:/sbin</string></dict>
  <key>StandardOutPath</key><string>$LOG</string>
  <key>StandardErrorPath</key><string>$LOG</string>
</dict>
</plist>
PLIST
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "Installed $LABEL: every 10 minutes. Log: $LOG"
