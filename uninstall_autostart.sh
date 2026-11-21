#!/bin/bash
PLIST=~/Library/LaunchAgents/com.aistoryshorts.studio.plist
launchctl bootout "gui/$(id -u)" "$PLIST" 2>/dev/null || true
rm -f "$PLIST"
echo "Auto-start removed."
