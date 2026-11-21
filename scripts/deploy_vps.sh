#!/bin/bash
# Push the current code to GitHub and update the VPS to the same version.
#   ./scripts/deploy_vps.sh            (run on the Mac)
set -e
VPS="${VPS:-root@46.202.162.176}"
cd "$(dirname "$0")/.."
if [ -n "$(git status --porcelain)" ]; then
  echo "You have uncommitted changes — commit them first:  git add -A && git commit -m '...'"; exit 1
fi
git push
ssh "$VPS" 'set -e
  cd /opt/ai-story-shorts/src
  sudo -u studio git pull --ff-only
  /opt/ai-story-shorts/venv/bin/pip install -q -r requirements.txt
  systemctl restart ai-story-shorts
  sleep 3; systemctl is-active ai-story-shorts
  echo "VPS now at: $(sudo -u studio git log -1 --format="%h %s")"'
