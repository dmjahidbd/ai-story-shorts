# Social Media Posting — Implementation Plan

## Overview

Add automatic video posting to Instagram Reels, Facebook Reels, and TikTok from the AI Story Shorts dashboard. Each platform has its own OAuth flow, API endpoints, and requirements.

---

## API Comparison

| Feature | Instagram Reels | Facebook Reels | TikTok |
|---------|----------------|----------------|--------|
| **API** | Meta Graph API | Meta Graph API (same) | TikTok Content Posting API |
| **OAuth** | Meta OAuth 2.0 | Meta OAuth 2.0 (same) | TikTok OAuth 2.0 |
| **Scopes** | `instagram_basic`, `instagram_content_publish`, `pages_show_list` | `pages_read_engagement`, `pages_manage_posts`, `publish_to_groups` | `video.publish`, `user.info.basic` |
| **Token expiry** | 60 days (long-lived) | 60 days (long-lived) | 24 hours (needs auto-refresh) |
| **Upload flow** | 2-step: create container → publish | 3-step: init session → upload → publish | 3-step: init → upload → publish |
| **Video format** | MP4/MOV, ≤1GB, 9:16 aspect | MP4, ≤4GB, 9:16 aspect | MP4, ≤4GB, 9:16 aspect |
| **Max duration** | 15 minutes | 90 minutes | 10 minutes (Reels) |
| **Rate limits** | 50 posts/day per account | 50 posts/day per page | Varies by account |
| **Account type** | Business or Creator | Facebook Page | TikTok Pro account |
| **Developer approval** | Yes (Meta app review) | Yes (Meta app review) | Yes (TikTok app audit) |
| **Video source** | Public URL or local file upload | Local file upload (resumable) | Local file upload (chunked) |
| **Complexity** | Medium | Medium | High |

---

## Prerequisites (User must set up)

### Meta (Instagram + Facebook)
1. **Meta Developer account** at https://developers.facebook.com
2. **Create a Business app** with Instagram Graph API + Facebook Pages products
3. **Instagram Business/Creator account** linked to a **Facebook Page**
4. **App review** for `instagram_content_publish` and `pages_manage_posts` scopes
5. **OAuth redirect URI**: `https://studio.dhakaexpressbd.net/meta/oauth2callback`

### TikTok
1. **TikTok Developer account** at https://developers.tiktok.com
2. **Create a Content Posting app**
3. **App audit** for `video.publish` scope
4. **OAuth redirect URI**: `https://studio.dhakaexpressbd.net/tiktok/oauth2callback`

---

## Architecture

### Pattern (follows existing YouTube/Drive OAuth)

```
User clicks "Connect Instagram" 
  → Server starts Meta OAuth flow
  → Browser redirects to Meta login
  → User approves scopes
  → Meta redirects back to /meta/oauth2callback
  → Server exchanges code for access token
  → Token saved in channels.json under instagram_token
  → Dashboard shows "Connected" status
```

### Data Model Changes

**`channels.json`** — add per-channel social media tokens:

```json
{
  "id": "abc123",
  "name": "My Channel",
  "type": "shorts",
  "youtube": { "token_file": "token_abc123.json" },
  "instagram": {
    "connected": true,
    "access_token": "EAAB...",
    "ig_user_id": "17841400123456789",
    "fb_page_id": "1234567890",
    "fb_page_token": "EAAB...",
    "token_expires_at": 1737600000
  },
  "tiktok": {
    "connected": true,
    "access_token": "act.xxx...",
    "refresh_token": "ref.xxx...",
    "open_id": "xxxxx",
    "token_expires_at": 1735200000
  },
  "post_to_instagram": true,
  "post_to_facebook": true,
  "post_to_tiktok": true
}
```

**`uploads.json`** — add social media upload records:

```json
{
  "2026_11_23_001": {
    "youtube_id": "abc123",
    "instagram_id": "17841400...",
    "facebook_id": "1234567890",
    "tiktok_id": "7345678901234567890",
    "uploaded_at": "2026-11-23T10:30:00"
  }
}
```

---

## Code Changes

### New Files

1. **`app/meta_posting.py`** — Meta Graph API helper
   - OAuth flow (start, callback, token exchange)
   - Instagram Reels upload (container create → publish)
   - Facebook Reels upload (init session → upload → publish)
   - Token refresh (60-day long-lived tokens)
   - Account info retrieval (IG user ID, FB page ID)

2. **`app/tiktok_posting.py`** — TikTok Content Posting API helper
   - OAuth flow (start, callback, token exchange)
   - Video upload (init → upload chunks → publish)
   - Token refresh (24-hour tokens, auto-refresh via background task)
   - Account info retrieval

### Modified Files

3. **`app/server.py`** — Add endpoints
   - `POST /api/channels/{cid}/instagram/connect` — start Instagram OAuth
   - `GET /meta/oauth2callback` — Instagram OAuth callback
   - `POST /api/channels/{cid}/instagram/disconnect` — remove Instagram token
   - `POST /api/channels/{cid}/facebook/connect` — start Facebook OAuth
   - `POST /api/channels/{cid}/facebook/disconnect` — remove Facebook token
   - `POST /api/channels/{cid}/tiktok/connect` — start TikTok OAuth
   - `GET /tiktok/oauth2callback` — TikTok OAuth callback
   - `POST /api/channels/{cid}/tiktok/disconnect` — remove TikTok token
   - Update `upload_one()` to also post to connected social platforms
   - Update `/api/status` to include social media connection status
   - Add middleware allowlist for `/meta/oauth2callback` and `/tiktok/oauth2callback`

4. **`app/static/index.html`** — Add social media cards
   - In channel cards: Instagram/Facebook/TikTok connect buttons
   - In channel cards: checkboxes for "Post to Instagram/Facebook/TikTok"
   - In Settings: Meta App ID/Secret fields
   - In Settings: TikTok Client Key/Secret fields

5. **`app/static/app.js`** — Add social media handlers
   - OAuth popup flow for Meta and TikTok (same pattern as YouTube)
   - Connect/disconnect buttons
   - Status indicators (connected/disconnected)
   - Post-to-social checkboxes per channel

6. **`app/static/style.css`** — Add styles
   - Social media status badges
   - Connect button variants (Instagram gradient, TikTok black)

7. **`app/config.defaults.json`** — Add defaults
   - `post_to_instagram: false`
   - `post_to_facebook: false`
   - `post_to_tiktok: false`

---

## Implementation Order

### Phase 1: Instagram Reels (Highest Priority)
- **Why:** Same API as Facebook, large audience, Reels format matches Shorts
- **Estimated effort:** 2-3 days
- **Files:** `meta_posting.py`, `server.py`, `index.html`, `app.js`

### Phase 2: Facebook Reels
- **Why:** Shares the same Meta OAuth and codebase as Instagram
- **Estimated effort:** 0.5 day (mostly adding the Facebook publish step to existing Meta code)
- **Files:** `meta_posting.py`, `server.py`, `index.html`, `app.js`

### Phase 3: TikTok
- **Why:** Separate OAuth, separate API, 24-hour token refresh needed
- **Estimated effort:** 2-3 days
- **Files:** `tiktok_posting.py`, `server.py`, `index.html`, `app.js`

---

## Upload Flow Integration

After a video is generated and uploaded to YouTube, the system checks each channel's social media settings:

```python
def upload_one(date_dir, force_channel=None):
    # ... existing YouTube upload ...
    
    # After YouTube upload succeeds, post to social media
    ch = get_channel(cid)
    if ch and ch.get("post_to_instagram") and ch.get("instagram", {}).get("connected"):
        post_to_instagram(date_dir / "final.mp4", meta, ch["instagram"])
    if ch and ch.get("post_to_facebook") and ch.get("instagram", {}).get("connected"):
        post_to_facebook(date_dir / "final.mp4", meta, ch["instagram"])
    if ch and ch.get("post_to_tiktok") and ch.get("tiktok", {}).get("connected"):
        post_to_tiktok(date_dir / "final.mp4", meta, ch["tiktok"])
```

---

## Token Refresh Strategy

| Platform | Token Life | Refresh Strategy |
|----------|-----------|------------------|
| Instagram | 60 days | Refresh on each upload attempt; auto-refresh if < 5 days remaining |
| Facebook | 60 days | Same as Instagram (shared token) |
| TikTok | 24 hours | Background task checks every hour; refreshes via refresh_token (365-day life) |

---

## Known Challenges

1. **Meta App Review:** Instagram/Facebook require app review for `instagram_content_publish` scope. This can take days to weeks. During review, only test users can connect.

2. **TikTok App Audit:** TikTok requires a demo video showing the posting flow. The app must be approved before `video.publish` works for non-test users.

3. **TikTok Token Refresh:** 24-hour access tokens mean a background task must run to refresh tokens. If the server restarts and tokens expire, posting fails until the next refresh cycle.

4. **Video Format Differences:**
   - Instagram: 9:16 aspect ratio, max 15 min, MP4/MOV
   - Facebook: 9:16 for Reels, max 90 min, MP4
   - TikTok: 9:16, max 10 min for Reels, MP4
   - Long videos may need trimming for TikTok (10 min limit)

5. **Caption/Hashtag Differences:** Each platform has different character limits and hashtag conventions. The system should adapt captions per platform.

6. **Instagram requires public URL or resumable upload:** For local files, the resumable upload flow via `rupload.facebook.com` is needed.

---

## Google Cloud Console Redirect URIs

Add these to the Meta/TikTok developer consoles:

| Platform | Redirect URI |
|----------|-------------|
| Meta | `https://studio.dhakaexpressbd.net/meta/oauth2callback` |
| TikTok | `https://studio.dhakaexpressbd.net/tiktok/oauth2callback` |

---

## Dependencies

No new Python packages needed for Meta (uses `requests`). For TikTok, may need `requests` (already installed).

---

## Testing Strategy

1. **Localhost testing:** Use Meta/TikTok sandbox mode with test users
2. **VPS testing:** Add redirect URIs for `studio.dhakaexpressbd.net`
3. **End-to-end:** Generate a video → upload to YouTube → auto-post to Instagram/Facebook/TikTok
4. **Token refresh:** Simulate token expiry and verify auto-refresh works
