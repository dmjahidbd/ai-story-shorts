#!/usr/bin/env python3
"""Google Drive backup — saves generated videos to Drive organized by date."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DRIVE_TOKEN_FILE = ROOT / "drive_token.json"
DRIVE_SCOPES = [
    "https://www.googleapis.com/auth/drive.file",  # create & manage own files only
]
ROOT_FOLDER_NAME = "AI Story Shorts"


def get_service():
    """Return a Google Drive API service object using stored credentials."""
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build

    if not DRIVE_TOKEN_FILE.exists():
        raise RuntimeError("Google Drive not connected")

    creds = Credentials.from_authorized_user_file(str(DRIVE_TOKEN_FILE), DRIVE_SCOPES)
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
        DRIVE_TOKEN_FILE.write_text(creds.to_json())
    return build("drive", "v3", credentials=creds)


def ensure_root_folder(service):
    """Create (or find) the root 'AI Story Shorts' folder. Returns its ID."""
    try:
        results = service.files().list(
            q=f"name='{ROOT_FOLDER_NAME}' and mimeType='application/vnd.google-apps.folder' and trashed=false",
            spaces="drive", fields="files(id, name)").execute()
        files = results.get("files", [])
        if files:
            return files[0]["id"]
        # Create root folder
        file_metadata = {"name": ROOT_FOLDER_NAME, "mimeType": "application/vnd.google-apps.folder"}
        folder = service.files().create(body=file_metadata, fields="id").execute()
        return folder["id"]
    except Exception:
        return None


def ensure_date_folder(service, root_folder_id, year, month, day):
    """Create (or find) the date folder: Root/Year/Month/Day. Returns its ID."""
    # Find or create year folder
    year_folder_id = None
    try:
        results = service.files().list(
            q=f"name='{year}' and mimeType='application/vnd.google-apps.folder' and '{root_folder_id}' in parents and trashed=false",
            spaces="drive", fields="files(id, name)").execute()
        files = results.get("files", [])
        if files:
            year_folder_id = files[0]["id"]
        else:
            file_metadata = {"name": str(year), "mimeType": "application/vnd.google-apps.folder",
                             "parents": [root_folder_id]}
            folder = service.files().create(body=file_metadata, fields="id").execute()
            year_folder_id = folder["id"]
    except Exception:
        return None

    # Find or create month folder
    month_folder_id = None
    try:
        results = service.files().list(
            q=f"name='{month}' and mimeType='application/vnd.google-apps.folder' and '{year_folder_id}' in parents and trashed=false",
            spaces="drive", fields="files(id, name)").execute()
        files = results.get("files", [])
        if files:
            month_folder_id = files[0]["id"]
        else:
            file_metadata = {"name": str(month), "mimeType": "application/vnd.google-apps.folder",
                             "parents": [year_folder_id]}
            folder = service.files().create(body=file_metadata, fields="id").execute()
            month_folder_id = folder["id"]
    except Exception:
        return None

    # Find or create day folder
    try:
        results = service.files().list(
            q=f"name='{day}' and mimeType='application/vnd.google-apps.folder' and '{month_folder_id}' in parents and trashed=false",
            spaces="drive", fields="files(id, name)").execute()
        files = results.get("files", [])
        if files:
            return files[0]["id"]
        file_metadata = {"name": str(day), "mimeType": "application/vnd.google-apps.folder",
                         "parents": [month_folder_id]}
        folder = service.files().create(body=file_metadata, fields="id").execute()
        return folder["id"]
    except Exception:
        return None


def upload_video(service, video_path, title, folder_id):
    """Upload a video file to a specific Drive folder. Returns the file ID and web URL."""
    from googleapiclient.http import MediaFileUpload

    file_metadata = {
        "name": f"{title}.mp4",
        "parents": [folder_id],
    }
    media = MediaFileUpload(str(video_path), mimetype="video/mp4", resumable=True, chunksize=1024 * 1024)
    file = service.files().create(
        body=file_metadata, media_body=media, fields="id, webViewLink").execute()
    return file.get("id"), file.get("webViewLink")


def backup_to_drive(video_path, title, log_fn):
    """Upload a video to Google Drive organized by date. Returns (file_id, web_url) or None."""
    if not DRIVE_TOKEN_FILE.exists():
        return None
    if not Path(video_path).exists():
        return None

    from datetime import datetime
    now = datetime.now()
    year = str(now.year)
    month = str(now.month)
    day = str(now.day)

    try:
        service = get_service()
        root_id = ensure_root_folder(service)
        if not root_id:
            log_fn("Drive backup: could not find root folder")
            return None
        date_folder_id = ensure_date_folder(service, root_id, year, month, day)
        if not date_folder_id:
            log_fn("Drive backup: could not create date folder")
            return None
        file_id, web_url = upload_video(service, video_path, title, date_folder_id)
        log_fn(f"Drive backup: '{title}' → {year}/{month}/{day} ({web_url})")
        return file_id, web_url
    except Exception as e:
        log_fn(f"Drive backup error: {e}")
        return None


def is_connected():
    """Check whether Drive OAuth token exists."""
    return DRIVE_TOKEN_FILE.exists()
