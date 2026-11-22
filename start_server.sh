#!/bin/bash
# Start the control panel in this Terminal window.
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
  echo "Run 'bash setup.sh' first."
  exit 1
fi
./.venv/bin/python app/server.py
