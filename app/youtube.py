#!/usr/bin/env python3
"""YouTube upload helpers (your own Google OAuth, no third-party connector)."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CLIENT_SECRET = ROOT / "client_secret.json"
TOKEN_FILE = ROOT / "token.json"
SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]


def get_service(token_file="token.json"):
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build

    token = ROOT / token_file
    if not token.exists():
        raise RuntimeError(
            "This channel isn't connected yet — run: python3 youtube_auth.py")
    creds = Credentials.from_authorized_user_file(token, SCOPES)
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
        token.write_text(creds.to_json())
    return build("youtube", "v3", credentials=creds)


def upload_video(path, title, description, tags, token_file="token.json"):
    """Upload a video file to a channel (public). Returns the YouTube video id."""
    from googleapiclient.http import MediaFileUpload

    service = get_service(token_file)
    body = {
        "snippet": {
            "title": title[:100],
            "description": description[:5000],
            "tags": [t[:100] for t in (tags or [])],
            "categoryId": "27",
        },
        "status": {"privacyStatus": "public", "selfDeclaredMadeForKids": False},
    }
    media = MediaFileUpload(str(path), mimetype="video/mp4",
                            resumable=True, chunksize=1024 * 1024)
    request = service.videos().insert(part="snippet,status", body=body, media_body=media)
    response = None
    while response is None:
        status, response = request.next_chunk(num_retries=5)
        if status:
            print(f"      upload {int(status.progress() * 100)}%")
    return response["id"]
