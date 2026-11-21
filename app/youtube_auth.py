#!/usr/bin/env python3
"""One-time YouTube channel connection: opens your browser to authorize uploads.

Requires client_secret.json in this folder (README step 4).
Run with a channel id to connect an additional channel:
    python3 youtube_auth.py            # default channel (token.json)
    python3 youtube_auth.py ch2        # channel 2 (token_ch2.json)
"""
import sys
from pathlib import Path

from google_auth_oauthlib.flow import InstalledAppFlow

ROOT = Path(__file__).resolve().parent
SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]

if not (ROOT / "client_secret.json").exists():
    raise SystemExit(
        "client_secret.json not found.\n"
        "Download it from Google Cloud Console (OAuth client, Desktop app)\n"
        "and put it in this folder — see README step 4.")

channel = sys.argv[1] if len(sys.argv) > 1 else "default"
token_name = "token.json" if channel == "default" else f"token_{channel}.json"

print(f"Connecting YouTube channel '{channel}'...")
print("In the browser, sign in with the Google account that owns this channel.")

flow = InstalledAppFlow.from_client_secrets_file(
    str(ROOT / "client_secret.json"), SCOPES)
creds = flow.run_local_server(port=0, prompt="consent")
(ROOT / token_name).write_text(creds.to_json())
print(f"YouTube connected. {token_name} saved — uploads for this channel are enabled.")
