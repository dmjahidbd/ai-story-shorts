#!/bin/bash
# Is ffmpeg ready to make videos on this Mac?   Run:  bash check_ffmpeg.sh
# Add  --watch  to re-check every 30 seconds until it's ready (Ctrl+C to stop).

check() {
  echo "=== ffmpeg check — $(date '+%H:%M:%S') ==="
  local ready=""
  for f in /usr/local/opt/ffmpeg-full/bin/ffmpeg /opt/homebrew/opt/ffmpeg-full/bin/ffmpeg \
           /usr/local/bin/ffmpeg /opt/homebrew/bin/ffmpeg; do
    [ -x "$f" ] || continue
    if "$f" -hide_banner -filters 2>/dev/null | grep -q " ass "; then
      echo "✅ $f — CAN render captions"
      ready="$f"
    else
      echo "❌ $f — no caption support (plain Homebrew ffmpeg, no libass)"
    fi
  done
  if [ -n "$ready" ]; then
    echo
    echo "READY — the studio will use $ready automatically. Nothing else to do."
    return 0
  fi

  echo
  local brewpid
  brewpid=$(pgrep -f "brew.rb install" | head -1)
  if [ -n "$brewpid" ]; then
    local latest
    latest=$(ls -t ~/Library/Logs/Homebrew 2>/dev/null | head -1)
    echo "⏳ NOT READY YET — Homebrew is still installing (running for $(ps -o etime= -p "$brewpid" | xargs))."
    echo "   Currently building: ${latest:-unknown}"
    if [ -d /usr/local/opt/libass ] || [ -d /opt/homebrew/opt/libass ]; then
      echo "   libass (the caption library) is already installed — getting close."
    else
      echo "   libass (the caption library) is not built yet."
    fi
    echo "   Keep waiting. Live log:  tail -f ~/Library/Logs/Homebrew/${latest}/*"
  else
    echo "🛑 NOT INSTALLED and no install is running."
    echo "   Start it in Terminal (takes hours on this Mac):  brew install ffmpeg-full"
    echo "   Meanwhile videos can render via Rendi or your VPS (panel → AI providers → Video rendering)."
  fi
  return 1
}

if [ "$1" = "--watch" ]; then
  until check; do sleep 30; clear; done
else
  check
fi
