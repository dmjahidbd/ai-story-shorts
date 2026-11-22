#!/bin/bash
# Installs a LaunchAgent so the studio runs automatically at login.
set -e
cd "$(dirname "$0")"
APP_DIR="$(pwd)"
PLIST=~/Library/LaunchAgents/com.aistoryshorts.studio.plist

mkdir -p ~/Library/LaunchAgents
cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.aistoryshorts.studio</string>
  <key>ProgramArguments</key>
  <array>
    <string>${APP_DIR}/.venv/bin/python</string>
    <string>${APP_DIR}/app/server.py</string>
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>/usr/local/bin:/opt/homebrew/bin:/usr/local/sbin:/opt/homebrew/sbin:/usr/bin:/bin:/usr/sbin:/sbin</string>
  </dict>
  <key>StandardOutPath</key>
  <string>${APP_DIR}/studio.log</string>
  <key>StandardErrorPath</key>
  <string>${APP_DIR}/studio.log</string>
</dict>
</plist>
EOF

launchctl bootout "gui/$(id -u)" "$PLIST" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "Auto-start installed. The studio now runs at login and restarts if it crashes."
echo "Open the panel at: http://localhost:8000"
echo ""
echo "TIP — so your Mac wakes up before the daily run, run once in Terminal:"
echo "  sudo pmset repeat wakeorpoweron MTWRFSU 08:50:00"
echo "(System Settings > Battery > Schedule Wake can do the same.)"
