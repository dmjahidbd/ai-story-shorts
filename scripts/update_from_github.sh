#!/bin/bash
# Pull the latest version from GitHub on this machine (Mac or VPS).
set -e
cd "$(dirname "$0")/.."
git pull --ff-only
[ -x .venv/bin/pip ] && .venv/bin/pip install -q -r requirements.txt || true
echo "Now at: $(git log -1 --format='%h %s') — restart the studio to use it."
