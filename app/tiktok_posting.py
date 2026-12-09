"""TikTok Content Posting API helper.

Uses the TikTok Content Posting API to upload videos as TikToks.
OAuth flow: https://developers.tiktok.com/doc/content-posting-api-v1/
"""

import time
import requests

BASE = "https://open.tiktokapis.com/v2"
TOKEN_URL = "https://open.tiktokapis.com/v2/oauth/token/"

# Scopes required for Content Posting API
SCOPES = "video.publish"


def get_oauth_url(client_key: str, redirect_uri: str, state: str) -> str:
    """Build the TikTok authorization URL."""
    params = {
        "client_key": client_key,
        "redirect_uri": redirect_uri,
        "state": state,
        "scope": SCOPES,
        "response_type": "code",
    }
    from urllib.parse import urlencode
    return f"https://www.tiktok.com/v2/auth/authorize/?{urlencode(params)}"


def exchange_code(client_key: str, client_secret: str, code: str,
                  redirect_uri: str) -> dict | None:
    """Exchange an authorization code for an access token.

    Returns dict with access_token, refresh_token, scope, expires_in, open_id.
    """
    data = {
        "grant_type": "authorization_code",
        "client_key": client_key,
        "client_secret": client_secret,
        "code": code,
        "redirect_uri": redirect_uri,
    }
    try:
        resp = requests.post(TOKEN_URL, data=data, timeout=15)
        resp.raise_for_status()
        result = resp.json()
        tk = result.get("data", {}).get("access_token")
        if not tk:
            return None
        return {
            "access_token": tk,
            "refresh_token": result["data"].get("refresh_token", ""),
            "scope": result["data"].get("scope", ""),
            "expires_in": result["data"].get("expires_in", 0),
            "open_id": result["data"].get("open_id", ""),
            "expires_at": time.time() + result["data"].get("expires_in", 0),
        }
    except Exception as e:
        raise RuntimeError(f"TikTok token exchange failed: {e}")


def refresh_token(client_key: str, client_secret: str,
                  refresh_token: str) -> dict | None:
    """Refresh an expired TikTok access token."""
    data = {
        "grant_type": "refresh_token",
        "client_key": client_key,
        "client_secret": client_secret,
        "refresh_token": refresh_token,
    }
    try:
        resp = requests.post(TOKEN_URL, data=data, timeout=15)
        resp.raise_for_status()
        result = resp.json()
        tk = result.get("data", {}).get("access_token")
        if not tk:
            return None
        return {
            "access_token": tk,
            "refresh_token": result["data"].get("refresh_token", refresh_token),
            "scope": result["data"].get("scope", ""),
            "expires_in": result["data"].get("expires_in", 0),
            "expires_at": time.time() + result["data"].get("expires_in", 0),
        }
    except Exception:
        return None


def post_to_tiktok(video_path: str, caption: str, access_token: str,
                   client_key: str) -> dict | None:
    """Upload a video to TikTok.

    Two-step process:
    1. Create a draft (POST /post/video/create)
    2. Publish the draft (POST /post/video/publish)

    Returns dict with publish_id or None on failure.
    """
    # Step 1: Create draft
    try:
        with open(video_path, "rb") as f:
            files = {"media": (video_path, f, "video/mp4")}
            data = {"title": caption[:150] if caption else ""}
            resp = requests.post(
                f"{BASE}/post/video/create/",
                headers={"Authorization": f"Bearer {access_token}"},
                data=data,
                files=files,
                timeout=120,
            )
            resp.raise_for_status()
            result = resp.json()
            publish_id = result.get("data", {}).get("publish_id")
            if not publish_id:
                return None

            # Step 2: Publish
            resp2 = requests.post(
                f"{BASE}/post/video/publish/",
                headers={"Authorization": f"Bearer {access_token}"},
                data={"publish_id": publish_id},
                timeout=30,
            )
            resp2.raise_for_status()
            result2 = resp2.json()
            return {"publish_id": publish_id, "status": result2.get("data", {}).get("status", "unknown")}
    except Exception as e:
        raise RuntimeError(f"TikTok upload failed: {e}")


def get_user_info(access_token: str) -> dict | None:
    """Get the TikTok user's display name and avatar."""
    try:
        resp = requests.get(
            f"{BASE}/user/info/",
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=15,
        )
        resp.raise_for_status()
        return resp.json().get("data", {}).get("user")
    except Exception:
        return None
