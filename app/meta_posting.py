"""Meta Graph API helper for Instagram Reels and Facebook Reels posting."""

import json
import os
import time
import requests
from pathlib import Path

BASE = "https://graph.facebook.com/v18.0"
TOKEN_EXTEND = "https://graph.facebook.com/v18.0/oauth/access_token"

# Meta OAuth scopes for Instagram posting (Facebook Login for Business flow)
# These scopes work with the standard 'Instagram Graph API' product in Meta Developer Console
# Note: instagram_basic is NOT deprecated — it is the correct scope for Facebook Login for Business
# The instagram_business_* scopes are for 'Instagram Login' product (different flow)
SCOPES = [
    "instagram_basic",
    "instagram_content_publish",
    "pages_show_list",
    "pages_read_engagement",
    "pages_manage_posts",
]


def _get_meta_credentials():
    """Read Meta App ID and Secret from environment or config."""
    app_id = os.environ.get("META_APP_ID") or ""
    app_secret = os.environ.get("META_APP_SECRET") or ""
    if not app_id:
        # Try reading from config.json
        config_path = Path(__file__).parent / "config.json"
        if config_path.exists():
            try:
                cfg = json.loads(config_path.read_text())
                app_id = cfg.get("meta_app_id", "")
                app_secret = cfg.get("meta_app_secret", "")
            except Exception:
                pass
    return app_id, app_secret


def start_oauth_redirect_uri():
    """Return the OAuth authorization URL for Meta."""
    app_id, _ = _get_meta_credentials()
    redirect_uri = os.environ.get("META_REDIRECT_URI", "https://studio.dhakaexpressbd.net/meta/oauth2callback")
    params = {
        "client_id": app_id,
        "redirect_uri": redirect_uri,
        "scope": ",".join(SCOPES),
        "response_type": "code",
        "state": str(time.time()),
    }
    return f"https://www.facebook.com/v18.0/dialog/oauth?{requests.compat.urlencode(params)}"


def exchange_code_for_token(code: str, redirect_uri: str) -> dict | None:
    """Exchange authorization code for a long-lived access token.

    Returns dict with access_token, ig_user_id, fb_pages, or None on failure.
    """
    app_id, app_secret = _get_meta_credentials()
    if not app_id or not app_secret:
        print("       meta: no App ID/Secret configured")
        return None

    # Step 1: Exchange code for short-lived token
    try:
        resp = requests.post(TOKEN_EXTEND, params={
            "client_id": app_id,
            "client_secret": app_secret,
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri,
            "code": code,
        }, timeout=30)
        data = resp.json()
        if "access_token" not in data:
            print(f"       meta token exchange failed: {data}")
            return None
        short_token = data["access_token"]
    except Exception as e:
        print(f"       meta token exchange error: {e}")
        return None

    # Step 2: Extend to long-lived token (60 days)
    try:
        resp = requests.get(TOKEN_EXTEND, params={
            "grant_type": "fb_exchange_token",
            "client_id": app_id,
            "client_secret": app_secret,
            "fb_exchange_token": short_token,
        }, timeout=30)
        data = resp.json()
        if "access_token" not in data:
            print(f"       meta token extend failed: {data}")
            return None
        long_token = data["access_token"]
    except Exception as e:
        print(f"       meta token extend error: {e}")
        return None

    # Step 3: Get Facebook user ID (Facebook Login for Business flow)
    ig_user_id = None
    ig_account_name = None
    try:
        resp = requests.get(f"{BASE}/me", params={
            "access_token": long_token,
            "fields": "id,name",
        }, timeout=30)
        fb_data = resp.json()
        if "id" in fb_data:
            ig_user_id = fb_data["id"]
            ig_account_name = fb_data.get("name", "Facebook Account")
            print(f"       meta Facebook user: {ig_user_id} ({ig_account_name})")
    except Exception as e:
        print(f"       meta FB user lookup error: {e}")

    # Step 4: Get Facebook pages (optional — only if pages scopes are granted)
    # Note: Instagram Business Login flow doesn't require Facebook Pages scopes
    fb_pages = []
    try:
        resp = requests.get(f"{BASE}/me/accounts", params={
            "access_token": long_token,
        }, timeout=30)
        pages_data = resp.json()
        if "data" in pages_data:
            fb_pages = pages_data["data"]
            print(f"       meta Facebook pages: {len(fb_pages)}")
    except Exception as e:
        print(f"       meta pages lookup error: {e}")

    # Pick the first page as default (if available)
    fb_page_id = fb_pages[0]["id"] if fb_pages else None
    fb_page_token = fb_pages[0]["access_token"] if fb_pages else long_token

    # Build account name from Facebook user info
    account_name = ig_account_name or f"Facebook ({ig_user_id})" if ig_user_id else "Meta Account"

    return {
        "access_token": long_token,
        "ig_user_id": ig_user_id,
        "fb_page_id": fb_page_id,
        "fb_page_token": fb_page_token,
        "fb_pages": fb_pages,
        "account_name": account_name,
        "token_expires_at": int(time.time()) + (60 * 24 * 3600),  # 60 days
    }


def refresh_token(access_token: str) -> str | None:
    """Refresh a Meta long-lived token. Returns new token or None."""
    _, app_secret = _get_meta_credentials()
    if not app_secret:
        return None
    try:
        resp = requests.get(TOKEN_EXTEND, params={
            "grant_type": "fb_exchange_token",
            "client_id": "",  # not needed for refresh
            "client_secret": app_secret,
            "fb_exchange_token": access_token,
        }, timeout=30)
        data = resp.json()
        return data.get("access_token")
    except Exception as e:
        print(f"       meta token refresh error: {e}")
        return None


def post_to_instagram(video_path: str, caption: str, ig_user_id: str, access_token: str) -> dict | None:
    """Upload a video to Instagram Reels.

    Returns dict with media_id and status, or None on failure.
    """
    if not Path(video_path).exists():
        print(f"       instagram: video not found: {video_path}")
        return None

    # Truncate caption for Instagram (2200 char limit)
    caption = (caption or "")[:2200]

    # Step 1: Create a media container
    try:
        with open(video_path, "rb") as f:
            files = {
                "file": (Path(video_path).name, f, "video/mp4"),
            }
            data = {
                "creation_name": "REELS",
                "caption": caption,
                "access_token": f"{access_token}",
            }
            resp = requests.post(
                f"{BASE}/{ig_user_id}/media",
                data=data,
                files=files,
                timeout=120,
            )
        result = resp.json()
        if "id" not in result:
            print(f"       instagram container create failed: {result}")
            return None
        media_id = result["id"]
        print(f"       instagram container created: {media_id}")
    except Exception as e:
        print(f"       instagram container error: {e}")
        return None

    # Step 2: Check status and publish
    status = _wait_for_media_processing(media_id, access_token)
    if status != "FINISHED":
        print(f"       instagram media processing status: {status}")
        return None

    try:
        resp = requests.post(
            f"{BASE}/{ig_user_id}/media_publish",
            params={"access_token": access_token, "creation_id": media_id},
            timeout=30,
        )
        result = resp.json()
        print(f"       instagram published: {result}")
        return {"media_id": media_id, "status": "published"}
    except Exception as e:
        print(f"       instagram publish error: {e}")
        return None


def post_to_facebook(video_path: str, caption: str, fb_page_id: str, fb_page_token: str) -> dict | None:
    """Upload a video to Facebook as a Reel.

    Returns dict with video_id and status, or None on failure.
    """
    if not Path(video_path).exists():
        print(f"       facebook: video not found: {video_path}")
        return None

    # Truncate caption for Facebook (63206 char limit, but keep it short)
    caption = (caption or "")[:2000]

    try:
        with open(video_path, "rb") as f:
            files = {
                "source": (Path(video_path).name, f, "video/mp4"),
            }
            data = {
                "description": caption,
                "published": True,
                "access_token": fb_page_token,
            }
            resp = requests.post(
                f"{BASE}/{fb_page_id}/videos",
                data=data,
                files=files,
                timeout=120,
            )
        result = resp.json()
        if "id" not in result:
            print(f"       facebook upload failed: {result}")
            return None
        video_id = result["id"]
        print(f"       facebook video uploaded: {video_id}")
        return {"video_id": video_id, "status": "published"}
    except Exception as e:
        print(f"       facebook upload error: {e}")
        return None


def _wait_for_media_processing(media_id: str, access_token: str, max_wait: int = 120) -> str:
    """Poll Instagram media status until FINISHED or FAILED."""
    start = time.time()
    while time.time() - start < max_wait:
        try:
            resp = requests.get(
                f"{BASE}/{media_id}",
                params={"access_token": access_token, "fields": "status_code"},
                timeout=10,
            )
            data = resp.json()
            status = data.get("status_code", "UNKNOWN")
            print(f"       instagram media status: {status}")
            if status in ("FINISHED", "FAILED", "ERROR"):
                return status
            time.sleep(3)
        except Exception as e:
            print(f"       instagram status poll error: {e}")
            time.sleep(3)
    return "TIMEOUT"
