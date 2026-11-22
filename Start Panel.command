#!/bin/bash
# Double-clickable: starts the control panel and opens it in your browser.
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
  echo "First run setup first: bash setup.sh"
  read -p "Press Enter to close..."
  exit 1
fi
echo "Starting AI Story Shorts panel..."
echo "Close this window to stop it (or use install_autostart.sh to keep it always on)."
./.venv/bin/python app/server.py &
PID=$!
sleep 2
open "http://localhost:8000"
wait $PID
