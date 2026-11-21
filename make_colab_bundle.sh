#!/bin/bash
# Pack the studio code + your settings/keys/YouTube tokens into colab_bundle.zip
# so the Colab notebook can run the same pipeline in Google's cloud.
# The zip contains your API keys and YouTube tokens — only upload it to your
# own Google Drive / Colab.
cd "$(dirname "$0")/app" || exit 1
rm -f ../colab_bundle.zip
files=(pipeline.py claude_provider.py render_backends.py youtube.py config.json keys.json channels.json)
for f in state.json state_*.json client_secret.json token*.json; do
  [ -f "$f" ] && files+=("$f")
done
zip -q ../colab_bundle.zip "${files[@]}" || exit 1
echo "Created $(cd .. && pwd)/colab_bundle.zip with: ${files[*]}"
echo "Next: open colab/ai_story_shorts_colab.ipynb in Google Colab and run the cells."
