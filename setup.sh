#!/bin/bash
# AI Story Shorts — one-time Mac setup.
# Run:  bash setup.sh
set -e
cd "$(dirname "$0")"

echo "== AI Story Shorts — setup =="

# ---- 1. Homebrew (needed only for ffmpeg) ----
# Needs an ffmpeg with libass (the "ass" caption filter); Homebrew's plain
# "ffmpeg" no longer has it, so install "ffmpeg-full".
if ! ffmpeg -hide_banner -filters 2>/dev/null | grep -q " ass " \
   && [ ! -x /usr/local/opt/ffmpeg-full/bin/ffmpeg ] && [ ! -x /opt/homebrew/opt/ffmpeg-full/bin/ffmpeg ]; then
  if ! command -v brew >/dev/null 2>&1; then
    echo "Installing Homebrew (needed for ffmpeg)..."
    /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
    # make brew visible in this shell
    if [ -x /opt/homebrew/bin/brew ]; then eval "$(/opt/homebrew/bin/brew shellenv)"; fi
    if [ -x /usr/local/bin/brew ]; then eval "$(/usr/local/bin/brew shellenv)"; fi
  fi
  echo "Installing ffmpeg-full (this can take a few minutes)..."
  brew install ffmpeg-full
else
  echo "ffmpeg: OK"
fi

# ---- 2. Python venv + dependencies ----
echo "Creating Python environment..."
python3 -m venv .venv
./.venv/bin/pip install --upgrade pip --quiet
./.venv/bin/pip install --quiet -r requirements.txt
echo "Dependencies installed."

if ! command -v deno >/dev/null 2>&1; then
  if command -v brew >/dev/null 2>&1; then
    echo "Installing Deno for YouTube clipping support..."
    brew install deno
  else
    echo "Warning: install Deno 2.3+ to enable YouTube clipping downloads."
  fi
fi

# ---- 3. sanity checks ----
./.venv/bin/python -c "import fastapi, edge_tts, PIL, googleapiclient, nudenet; print('imports OK')"

echo ""
echo "== Setup complete =="
echo "Next steps:"
echo "  1. Get a Gemini API key: https://aistudio.google.com/apikey"
echo "     (AI Pro subscribers: claim your monthly API credits at"
echo "      https://aistudio.google.com/learn/claim-google-ai-plan-credits-in-ai-studio )"
echo "  2. Connect YouTube (README step 4), then add the key in the panel."
echo "  3. Double-click 'Start Panel.command' to open the control panel."
echo "     Or run:  bash start_server.sh"
