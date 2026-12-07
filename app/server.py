#!/usr/bin/env python3
"""AI Story Shorts — Mac control panel backend.

Serves the web UI at http://localhost:8000, runs the video pipeline per
channel on its own schedule, and uploads finished videos to the YouTube
channel they were made for.
"""
import json
import hashlib
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path


def _fix_path():
    extra_paths = ["/usr/local/bin", "/opt/homebrew/bin", "/usr/local/sbin", "/opt/homebrew/sbin"]
    current_path = os.environ.get("PATH", "")
    path_dirs = current_path.split(os.pathsep) if current_path else []
    for p in extra_paths:
        if p not in path_dirs:
            path_dirs.insert(0, p)
    os.environ["PATH"] = os.pathsep.join(path_dirs)


_fix_path()

from fastapi import FastAPI, File, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parent          # .../ai-story-shorts/app
sys.path.insert(0, str(ROOT))
from pipeline import (LANG_NAMES, VOICE_OPTIONS, VOICE_ALIASES, VOICE_STYLE_FILTERS, DEFAULT_MODELS,
                      DEFAULT_IMAGE_MODELS, FFMPEG, load_config)  # noqa: E402
import content_safety  # noqa: E402
import render_backends  # noqa: E402
import notifications  # noqa: E402
from freemodel_api import DEFAULT_FREEMODEL_MODEL, chat_completion as freemodel_chat_completion
from nvidia_api import DEFAULT_NVIDIA_MODEL, chat_completion as nvidia_chat_completion

OUT = ROOT / "output"
CONFIG_FILE = ROOT / "config.json"
KEYS_FILE = ROOT / "keys.json"
UPLOADS_FILE = ROOT / "uploads.json"
CHANNELS_FILE = ROOT / "channels.json"
SCHEDULE_FILE = ROOT / "schedule.json"
STATIC = ROOT / "static"
CLIENT_SECRET = ROOT / "client_secret.json"
# optional Google "Web application" OAuth client: lets the VPS sign in fully automatically
CLIENT_SECRET_WEB = ROOT / "client_secret_web.json"
NVIDIA_KEY_FILE = ROOT / "nvidia_api_key.json"
FREEMODEL_KEY_FILE = ROOT / "freemodel_api_key.json"
NOTIFICATIONS_FILE = ROOT / "notifications.json"
NOTIFICATION_STATE_FILE = ROOT / "notification_state.json"
PIPELINE_ATTEMPTS = 3
PIPELINE_RETRY_DELAY_SECONDS = 5

INTERVAL_OPTIONS = [15, 30, 60, 120, 180, 360, 720, 1440, 2880, 10080]
PROVIDERS = {
    "gemini": {"label": "Google Gemini", "uses": ["script", "image"],
               "url": "https://aistudio.google.com/apikey"},
    "openai": {"label": "OpenAI", "uses": ["script", "image"],
               "url": "https://platform.openai.com/api-keys"},
    "anthropic": {"label": "Anthropic Claude", "uses": ["script"],
                  "url": "https://console.anthropic.com/settings/keys"},
    "nvidia": {"label": "NVIDIA NIM", "uses": ["script", "image"],
               "url": "https://build.nvidia.com/"},
    "freemodel": {"label": "FreeModel", "uses": ["script"],
                  "url": "https://freemodel.in/"},
    "pexels": {"label": "Pexels (stock photos)", "uses": ["image"],
               "url": "https://www.pexels.com/api/"},
    "rendi": {"label": "Rendi (cloud FFmpeg)", "uses": ["video rendering"],
              "url": "https://app.rendi.dev/"},
    "groq": {"label": "Groq (free tier, Llama)", "uses": ["script"],
             "url": "https://console.groq.com/keys"},
    "openrouter": {"label": "OpenRouter (free models)", "uses": ["script"],
                   "url": "https://openrouter.ai/settings/keys"},
    "pollinations": {"label": "Pollinations (free; key optional, removes image limit)",
                     "uses": ["script", "image"], "url": "https://enter.pollinations.ai/"},
    "meta": {"label": "Meta (Instagram + Facebook)", "uses": ["social posting"],
             "url": "https://developers.facebook.com"},
}
RENDER_BACKENDS = {
    "auto": "Auto — this computer if its ffmpeg can, else Rendi, else my server",
    "local": "This computer (Mac or VPS ffmpeg — free)",
    "rendi": "Rendi cloud FFmpeg (Rendi key)",
    "remote": "My own server / VPS",
}
SCRIPT_PROVIDERS = ["gemini", "pollinations", "groq", "openrouter", "openai", "anthropic",
                    "nvidia", "freemodel"]
KEYLESS = {"pollinations"}   # works with no key at all
IMAGE_PROVIDERS = {
    "stock": "Stock photos (Pexels if key added, else Openverse) — free",
    "pollinations": "AI images · Pollinations — free (no key: ~1 image/45 s; add free key = faster)",
    "gemini": "AI images · Gemini — needs paid Gemini plan",
    "openai": "AI images · OpenAI — paid OpenAI key",
    "nvidia": "AI images · NVIDIA NIM — uses the NVIDIA API key",
}


def load_json(p, default):
    try:
        return json.loads(Path(p).read_text())
    except Exception:
        return default


def save_json(p, obj):
    Path(p).write_text(json.dumps(obj, indent=2))


def cfg():
    return load_config()      # defaults (git) + this machine's config.json


def mask(k):
    return k[:6] + "..." + k[-4:] if len(k) > 12 else "***"


# ---------------------------------------------------------------- keys
def all_keys():
    keys = load_json(KEYS_FILE, [])
    if not isinstance(keys, list):
        keys = []
    for k in keys:
        k.setdefault("provider", "gemini")
    for provider, path in (("nvidia", NVIDIA_KEY_FILE), ("freemodel", FREEMODEL_KEY_FILE)):
        legacy_key = load_json(path, {}).get("key", "")
        if legacy_key and not any(item.get("key") == legacy_key for item in keys):
            keys.append({"id": f"legacy-{provider}", "provider": provider,
                         "label": f"Saved {provider} key", "key": legacy_key})
    return keys


def keys_for(provider):
    return [k for k in all_keys() if k["provider"] == provider]


def has_script_key():
    return True   # Pollinations needs no key, so script writing always has a free fallback


def curl_json(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    try:
        return json.loads(r.stdout), None
    except json.JSONDecodeError:
        return None, (r.stdout or r.stderr or "no response")[:200]


def test_provider_key(provider, key):
    """Live-check a key with a cheap request. For Gemini, try multiple models so a
    temporary 'high demand' spike on one model doesn't reject a valid key.
    Returns (ok, error)."""
    if provider == "gemini":
        test_models = [
            "gemini-3.5-flash-lite",
            "gemini-flash-latest",
            "gemini-2.5-flash",
        ]
        last_err = ""
        for model in test_models:
            data, err = curl_json([
                "curl", "-sS", "--max-time", "60", "-X", "POST",
                f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                "-H", "Content-Type: application/json", "-H", f"x-goog-api-key: {key}",
                "-d", json.dumps({"contents": [{"parts": [{"text": "Reply with the word OK only."}]}]})])
            if err:
                last_err = err
                continue
            if data.get("error"):
                msg = data["error"].get("message", "")[:200]
                if "high demand" in msg.lower() or "overloaded" in msg.lower() or "try again later" in msg.lower():
                    last_err = msg
                    continue
                return False, msg
            return True, ""
        return False, last_err or "all models unavailable"
    if provider == "openai":
        data, err = curl_json(["curl", "-sS", "--max-time", "30", "https://api.openai.com/v1/models",
                               "-H", f"Authorization: Bearer {key}"])
        if err:
            return False, err
        return (False, data["error"].get("message", "")[:200]) if data.get("error") else (True, "")
    if provider == "anthropic":
        import claude_provider
        return claude_provider.test_key(key)
    if provider == "nvidia":
        try:
            nvidia_chat_completion(key, DEFAULT_NVIDIA_MODEL,
                                   [{"role": "user", "content": "Reply with OK only."}],
                                   max_tokens=16, timeout=30)
            return True, ""
        except Exception as exc:
            return False, str(exc)[:200]
    if provider == "freemodel":
        try:
            freemodel_chat_completion(key, DEFAULT_FREEMODEL_MODEL,
                                      [{"role": "user", "content": "Reply with OK only."}],
                                      max_tokens=16, timeout=30)
            return True, ""
        except Exception as exc:
            return False, str(exc)[:200]
    if provider == "rendi":
        return render_backends.rendi_test_key(key)
    if provider in ("groq", "openrouter"):
        url = {"groq": "https://api.groq.com/openai/v1/models",
               "openrouter": "https://openrouter.ai/api/v1/key"}[provider]
        data, err = curl_json(["curl", "-sS", "--max-time", "30", url, "-H", f"Authorization: Bearer {key}"])
        if err:
            return False, err
        return (False, str(data["error"])[:200]) if data.get("error") else (True, "")
    if provider == "pollinations":
        return True, ""
    if provider == "pexels":
        data, err = curl_json(["curl", "-sS", "--max-time", "30", "-H", f"Authorization: {key}",
                               "https://api.pexels.com/v1/search?query=ocean&per_page=1"])
        if err:
            return False, "invalid Pexels key"
        return (True, "") if "photos" in data else (False, str(data.get("error", data))[:200])
    return False, "unknown provider"


# ---------------------------------------------------------------- channels
CHANNEL_DEFAULTS = {
    "youtube": True, "enabled": True, "niche": "mixed", "custom_niche": "",
    "language": "en", "interval_minutes": 1440, "privacy": "public",
    "voice": "", "voice_style": "original",
    "made_for_kids": False, "script_provider": "", "image_provider": "", "length": "long",
    "daily_video_count": 1,    # how many videos to generate per day
    "clip_duration": 60,
    "clip_uploads_per_day": 5,
    "clip_sources": [],
    "watermark_text": "",      # text watermark on videos
    "thumbnail_file": "",      # custom thumbnail filename
    "intro_file": "",          # intro clip filename
    "outro_file": "",          # outro clip filename
    "type": "shorts",          # "shorts" or "long_video" — determines which page shows this channel
}
LENGTH_OPTIONS = {"short": "Short · ~30 s (6 scenes)", "medium": "Medium · ~45 s (9 scenes)",
                  "long": "Long · ~60 s (12 scenes)"}
MUSIC_MODES = {"auto": "My music if uploaded, else soft ambient pad", "library": "Only my uploaded music",
               "ambient": "Generated ambient pad", "off": "No background music"}
MUSIC_DIR = ROOT / "music"


def load_channels():
    chs = load_json(CHANNELS_FILE, [])
    for ch in chs:
        if ch.get("type") == "clipping" and "clip_uploads_per_day" not in ch:
            ch["clip_uploads_per_day"] = ch.get("daily_video_count", 5)
        for k, v in CHANNEL_DEFAULTS.items():
            ch.setdefault(k, v)
        if ch.get("youtube") and not ch.get("token_file"):
            ch["token_file"] = f"token_{ch['id']}.json"
    return chs


def save_channels(chs):
    clean = [{k: v for k, v in ch.items() if k not in ("connected", "next_run")} for ch in chs]
    save_json(CHANNELS_FILE, clean)


def get_channel(cid):
    return next((c for c in load_channels() if c["id"] == cid), None)


def normalize_clip_sources(sources):
    normalized = []
    for index, source in enumerate(sources or []):
        if not isinstance(source, dict):
            continue
        url = str(source.get("url") or "").strip()
        source_file_id = str(source.get("source_file_id") or "").strip()
        if not re.fullmatch(r"[a-f0-9]{32}", source_file_id):
            source_file_id = ""
        source_file_name = str(source.get("source_file_name") or "").replace("\\", "/").rsplit("/", 1)[-1][:200]
        source_id = source.get("id") or hashlib.sha256(f"{index}\0{url}".encode("utf-8")).hexdigest()[:12]
        try:
            num_clips = int(source.get("num_clips", 5))
        except (TypeError, ValueError):
            num_clips = 5
        normalized.append({
            "id": str(source_id),
            "url": url,
            "source_file_id": source_file_id,
            "source_file_name": source_file_name,
            "num_clips": max(1, min(20, num_clips)),
            "auto_reframe": source.get("auto_reframe") is True,
            "voice_style": source.get("voice_style") if source.get("voice_style") in ("original", "clear", "warm", "deeper") else "original",
            "music_track": str(source.get("music_track") or "").replace("\\", "/").rsplit("/", 1)[-1],
            "transition_effect": source.get("transition_effect") if source.get("transition_effect") in ("none", "fade", "flash") else "none",
            "queued_key": str(source.get("queued_key") or ""),
        })
    return normalized


def is_connected(ch):
    return bool(ch.get("youtube") and ch.get("token_file") and (ROOT / ch["token_file"]).exists())


def migrate():
    """One-time upgrade from the single-channel layout: give every channel its
    own settings (copied from the old global ones) and ensure one profile exists."""
    c = cfg()
    chs = load_channels()
    raw = load_json(CHANNELS_FILE, [])
    changed = False
    mode = c.get("upload_mode", "offline")
    for ch, r in zip(chs, raw):
        if "niche" not in r:   # pre-upgrade channel
            ch.update(niche=c.get("channel_niche", "mixed"), language=c.get("language", "en"),
                      interval_minutes=c.get("interval_minutes", 1440),
                      enabled=(mode == ch["id"]))
            changed = True
    pre_upgrade = bool(raw) and all("niche" not in r for r in raw)
    if not chs or (pre_upgrade and mode == "offline"):   # was saving videos offline
        chs.append(dict(CHANNEL_DEFAULTS, id=uuid.uuid4().hex[:6], name="My Mac (no upload)",
                        youtube=False, token_file=None, niche=c.get("channel_niche", "mixed"),
                        language=c.get("language", "en"),
                        interval_minutes=c.get("interval_minutes", 1440)))
        changed = True
    if changed:
        save_channels(chs)


# ---------------------------------------------------------------- state & queue
class State:
    def __init__(self):
        self.lock = threading.Lock()
        self.running = None        # channel id being generated
        self.proc = None
        self.cancelled = False
        self.queue = []            # [(channel_id, trigger)]
        self.paused = False        # global pause flag
        self.pause_reason = ""     # why generation was paused
        self.last_run = None
        self.last_outcome = None
        self.last_upload_error = ""
        self.next_upload_retry = 0
        self.logs = []

    def log(self, line):
        stamp = datetime.now().strftime("%H:%M:%S")
        with self.lock:
            self.logs.append(f"[{stamp}] {line}")
            self.logs = self.logs[-400:]


S = State()


def _configured_notification_settings():
    return notifications.load_settings(NOTIFICATIONS_FILE)


def _safe_log_text(text):
    secrets = [item.get("key", "") for item in all_keys()]
    settings = _configured_notification_settings()
    for channel in settings.values():
        secrets.extend(value for name, value in channel.items()
                       if name in ("password", "bot_token", "auth_token") and value)
    for secret in secrets:
        if secret:
            text = text.replace(secret, "[redacted]")
    return text


def notify_failure(event_id, subject, body):
    """Send a rate-limited terminal failure alert without exposing credentials."""
    settings = _configured_notification_settings()
    if not any(item.get("enabled") for item in settings.values()):
        S.log("critical failure notification not sent — configure a notification channel in Settings")
        return []
    sent = load_json(NOTIFICATION_STATE_FILE, {})
    now = time.time()
    if isinstance(sent, dict) and now - sent.get(event_id, 0) < 6 * 60 * 60:
        S.log("failure alert already sent recently; suppressing duplicate notification")
        return []
    results = notifications.send_alert(settings, subject, _safe_log_text(body)[:1500])
    successes = [result["channel"] for result in results if result.get("ok")]
    for result in results:
        if result.get("ok"):
            S.log(f"failure notification sent via {result['channel']}")
        else:
            S.log(f"failure notification via {result['channel']} failed: {result.get('error', 'unknown error')}")
    if successes:
        if not isinstance(sent, dict):
            sent = {}
        sent[event_id] = now
        save_json(NOTIFICATION_STATE_FILE, sent)
    return results


def _clear_notification(event_id):
    sent = load_json(NOTIFICATION_STATE_FILE, {})
    if isinstance(sent, dict) and event_id in sent:
        sent.pop(event_id, None)
        save_json(NOTIFICATION_STATE_FILE, sent)


def next_runs():
    return load_json(SCHEDULE_FILE, {})


def set_next_run(cid, ts):
    nr = next_runs()
    nr[cid] = ts
    save_json(SCHEDULE_FILE, nr)


# Track daily video counts: { "channelId:YYYY-MM-DD": count }
daily_counts = {}

# Pending uploads: { "folder_name": { "channel_id": cid, "upload_at": unix_ts, "created_at": unix_ts } }
PENDING_UPLOADS_FILE = ROOT / "pending_uploads.json"

def load_pending_uploads():
    return load_json(PENDING_UPLOADS_FILE, {})

def save_pending_uploads(data):
    save_json(PENDING_UPLOADS_FILE, data)


# Queue persistence: survive server restarts
QUEUE_FILE = ROOT / "queue.json"

def save_queue():
    """Persist the current queue order to disk."""
    save_json(QUEUE_FILE, [[q[0], q[1]] for q in S.queue])

def load_queue():
    """Load persisted queue from disk."""
    data = load_json(QUEUE_FILE, [])
    return [(item[0], item[1]) for item in data if isinstance(item, (list, tuple)) and len(item) == 2]


def _today_key(cid):
    return f"{cid}:{datetime.now().strftime('%Y-%m-%d')}"


def _get_today_count(cid):
    return daily_counts.get(_today_key(cid), 0)


def _inc_today_count(cid):
    key = _today_key(cid)
    daily_counts[key] = daily_counts.get(key, 0) + 1


def _get_pending_for_channel(cid):
    """Count how many videos are pending upload for a channel."""
    pending = load_pending_uploads()
    return sum(1 for v in pending.values() if v.get("channel_id") == cid)


def _estimate_gen_minutes(ch):
    """Estimate how long one video generation takes for this channel."""
    length = ch.get("length", "long")
    # short=30s ~10min, medium=45s ~15min, long=60s ~20min (includes API calls + render)
    return {"short": 10, "medium": 15, "long": 20}.get(length, 20)


def _calc_next_run_time(ch):
    """Calculate the next scheduled upload time based on daily quota.

    Returns a unix timestamp for when the next video should be uploaded.
    Spreads uploads evenly across waking hours (06:00-23:00 UTC).
    Generation happens ahead of time so the video is ready when upload time arrives.
    """
    daily = max(1, ch.get("daily_video_count", 1))
    today = datetime.now()
    key = _today_key(ch["id"])
    # Count = already uploaded + pending upload (pre-generated and waiting)
    uploaded = daily_counts.get(key, 0)
    pending = _get_pending_for_channel(ch["id"])
    count = uploaded + pending

    # If we've hit the daily quota (uploaded + pending), schedule for tomorrow
    if count >= daily:
        tomorrow = today.replace(hour=6, minute=0, second=0, microsecond=0) + __import__('datetime').timedelta(days=1)
        tomorrow_key = f"{ch['id']}:{tomorrow.strftime('%Y-%m-%d')}"
        daily_counts[tomorrow_key] = 0
        return tomorrow.timestamp()

    # Spread uploads evenly across 06:00-23:00 (17 hours = 1020 minutes)
    window_start = today.replace(hour=6, minute=0, second=0, microsecond=0)
    window_end = today.replace(hour=23, minute=0, second=0, microsecond=0)
    window_minutes = (window_end - window_start).total_seconds() / 60  # 1020 min

    # Each slot size
    slot_size = window_minutes / daily

    # Calculate start time for the next upload
    next_slot = count * slot_size
    next_dt = window_start + __import__('datetime').timedelta(minutes=next_slot)

    # If we're already past this slot, push to next available slot
    if next_dt < today:
        next_slot = (count + 1) * slot_size
        next_dt = window_start + __import__('datetime').timedelta(minutes=next_slot)
        if next_dt < today:
            # All slots for today are past, schedule for tomorrow
            tomorrow = today.replace(hour=6, minute=0, second=0, microsecond=0) + __import__('datetime').timedelta(days=1)
            tomorrow_key = f"{ch['id']}:{tomorrow.strftime('%Y-%m-%d')}"
            daily_counts[tomorrow_key] = 0
            return tomorrow.timestamp()

    return next_dt.timestamp()


def enqueue(cid, trigger, priority=False):
    """Add a channel to the generation queue.
    If priority=True, insert at the front (runs next after current video).
    If priority=False, append at the end (fair round-robin order).
    """
    with S.lock:
        if S.running == cid or any(q[0] == cid for q in S.queue):
            return False
        if priority:
            S.queue.insert(0, (cid, trigger))
        else:
            S.queue.append((cid, trigger))
        save_queue()
    return True


def find_unfinished_run_date(channel_id=None):
    if not OUT.exists():
        return None
    for date_dir in sorted((path for path in OUT.iterdir() if path.is_dir()), key=lambda path: path.name):
        if channel_id and not date_dir.name.endswith(f"_{channel_id}"):
            continue
        run_state = load_json(date_dir / "run_state.json", {})
        if isinstance(run_state, dict) and run_state and not run_state.get("completed"):
            return date_dir.name
        if not run_state:
            metadata = load_json(date_dir / "metadata.json", {})
            complete = ((date_dir / "final.mp4").is_file() and isinstance(metadata, dict)
                        and metadata.get("title") and metadata.get("duration_sec"))
            if not complete and (date_dir / "script.json").is_file():
                return date_dir.name
    return None


def run_pipeline(cid, trigger):
    """Generate a video for a channel. The generated video is queued for
    scheduled upload rather than uploaded immediately."""
    ch = get_channel(cid)
    if not ch:
        return
    S.running, S.cancelled, S.last_run = cid, False, time.time()
    folder = None
    try:
        if not has_script_key():
            S.log("no AI key for script writing — add a Gemini, OpenAI or Claude key in the panel")
            S.last_outcome = "failed: no API key"
            return
        unfinished = None if trigger.startswith("topic:") else find_unfinished_run_date(cid)
        folder = unfinished or f"{datetime.now():%Y-%m-%d_%H%M}_{cid}"
        S.log(f"generation started for '{ch['name']}' ({trigger})")
        if unfinished:
            S.log(f"resuming unfinished run {folder} before starting a new video")
        env = os.environ.copy()
        env.pop("GEMINI_KEYS", None)   # pipeline reads keys.json itself
        # Build pipeline command args
        cmd = [sys.executable, "-u", str(ROOT / "pipeline.py"), "--channel", cid, "--date", folder]
        # Check if this is a custom topic trigger
        custom_topic = ""
        if trigger.startswith("topic:"):
            custom_topic = trigger[6:]  # extract topic after "topic:"
            cmd.append("--topic")
            cmd.append(custom_topic)
            S.log(f"      custom topic: {custom_topic!r}")
        last_error = "pipeline exited unsuccessfully"
        rc = 1
        for attempt in range(1, PIPELINE_ATTEMPTS + 1):
            S.proc = subprocess.Popen(cmd, cwd=str(ROOT), env=env, stdout=subprocess.PIPE,
                                      stderr=subprocess.STDOUT, text=True)
            for line in S.proc.stdout:
                line = line.rstrip()
                if line and "HTTPS proxies" not in line:
                    S.log(line)
                    if any(kw in line for kw in ["FAILED", "error", "RuntimeError", "failed:",
                                                  "pollinations", "gemini failed"]):
                        last_error = line
                        sys.stderr.write(f"[pipeline {cid}] {line}\n")
                        sys.stderr.flush()
            rc = S.proc.wait()
            if rc == 0 or S.cancelled:
                break
            if attempt < PIPELINE_ATTEMPTS:
                S.log(f"generation attempt {attempt}/{PIPELINE_ATTEMPTS} failed; retrying same run in "
                      f"{PIPELINE_RETRY_DELAY_SECONDS}s")
                time.sleep(PIPELINE_RETRY_DELAY_SECONDS)
        if S.cancelled:
            S.log(f"generation for '{ch['name']}' cancelled")
            S.last_outcome = "cancelled"
        elif rc == 0:
            S.log(f"generation finished OK ({ch['name']}) — video ready for scheduled upload")
            S.last_outcome = "ok"
            # Backup to Google Drive immediately after generation
            date_dir = OUT / folder
            final_video = date_dir / "final.mp4"
            if final_video.exists():
                meta = load_json(date_dir / "metadata.json", {})
                title = meta.get("title", folder)
                result = drive_backup.backup_to_drive(str(final_video), title, S.log)
                if result:
                    file_id, web_url = result
                    # Store Drive info in uploads tracking
                    uploads = load_json(UPLOADS_FILE, {})
                    uploads.setdefault(folder, {})["drive_file_id"] = file_id
                    uploads.setdefault(folder, {})["drive_url"] = web_url
                    save_json(UPLOADS_FILE, uploads)
            # Queue this video for scheduled upload instead of uploading immediately
            upload_at = _calc_next_run_time(ch)
            pending = load_pending_uploads()
            pending[folder] = {
                "channel_id": cid,
                "upload_at": upload_at,
                "created_at": time.time()
            }
            save_pending_uploads(pending)
            S.log(f"video '{folder}' queued for upload at {datetime.fromtimestamp(upload_at)}")
            S.last_upload_error = ""
            _clear_notification(f"generation:{folder}")
        else:
            run_state_path = OUT / folder / "run_state.json"
            run_state = load_json(run_state_path, {})
            if isinstance(run_state, dict):
                run_state["last_error"] = _safe_log_text(last_error)
                save_json(run_state_path, run_state)
            message = f"Generation for channel '{ch['name']}' failed after {PIPELINE_ATTEMPTS} attempts. " \
                      f"Run {folder}; last error: {last_error}"
            S.log(f"generation FAILED (exit {rc}) after {PIPELINE_ATTEMPTS} attempts")
            S.last_outcome = f"failed ({ch['name']})"
            notify_failure(f"generation:{folder}", "Shorts generation failed", message)
    except Exception as e:
        message = _safe_log_text(str(e))
        S.log(f"generation error: {message}")
        S.last_outcome = f"failed: {message}"
        if folder:
            notify_failure(f"generation:{folder}", "Shorts generation failed",
                           f"Generation for channel '{ch['name']}' failed: {message}")
    finally:
        S.proc = None
        S.running = None
        ch = get_channel(cid)
        if ch:
            # Schedule next generation immediately so we always have videos ready
            set_next_run(cid, time.time() + _estimate_gen_minutes(ch) * 60)


def worker_loop():
    while True:
        job = None
        with S.lock:
            if S.paused:
                # Skip picking jobs while paused
                time.sleep(2)
                continue
            if S.running is None and S.queue:
                job = S.queue.pop(0)
                save_queue()
        if job:
            channel = get_channel(job[0])
            if channel and channel.get("type") == "clipping":
                S.log(f"skipping stale regular-queue job for clipping channel '{channel.get('name', job[0])}'")
            else:
                run_pipeline(*job)
        time.sleep(2)


def scheduler_loop():
    """Two-stage scheduler:
    1. Pre-generation: always keep generating videos ahead of schedule time
    2. Upload: when a pending video's upload time arrives, upload it to YouTube
    """
    while True:
        try:
            # Skip pre-generation when paused (but still do uploads)
            if S.paused:
                time.sleep(20)
                continue
            nr = next_runs()
            now = time.time()
            today_str = datetime.now().strftime('%Y-%m-%d')
            sys.stderr.write(f"[scheduler] tick at {datetime.now().isoformat()}, paused={S.paused}, running={S.running}, queue={len(S.queue)}\n")
            sys.stderr.flush()

            # --- Stage 1: Upload pending videos whose time has arrived ---
            pending = load_pending_uploads()
            still_pending = {}
            pending_items = list(pending.items())
            if now < S.next_upload_retry:
                still_pending.update(pending)
            else:
                for index, (folder, info) in enumerate(pending_items):
                    upload_at = info.get("upload_at", 0)
                    cid = info.get("channel_id")
                    if now >= upload_at and cid:
                        ch = get_channel(cid)
                        if ch and ch.get("enabled"):
                            S.log(f"upload time reached for '{folder}' → '{ch['name']}'")
                            result = upload_one(OUT / folder, force_channel=cid)
                            if result and result != "failed":
                                _inc_today_count(cid)
                                S.log(f"uploaded '{folder}' to YouTube: https://youtu.be/{result}")
                            else:
                                still_pending[folder] = info
                                if result == "failed":
                                    S.next_upload_retry = now + 900
                                    still_pending.update(pending_items[index + 1:])
                                    break
                        else:
                            still_pending[folder] = info
                    else:
                        still_pending[folder] = info
            save_pending_uploads(still_pending)

            # --- Stage 2: Fair round-robin pre-generation ---
            # Rule: Every channel gets 1 ready video before any channel gets a 2nd.
            # This ensures no channel is delayed while another gets extra videos.
            enabled_channels = [ch for ch in load_channels()
                                if ch.get("enabled") and ch.get("type") != "clipping"]
            if not enabled_channels:
                pass
            else:
                # Build a priority list: channels sorted by their pending count (ascending)
                # Channels with fewer pending videos get priority
                channel_priorities = []
                for ch in enabled_channels:
                    cid = ch["id"]
                    daily = max(1, ch.get("daily_video_count", 1))
                    key = f"{cid}:{today_str}"
                    uploaded = daily_counts.get(key, 0)
                    pending_count = sum(1 for v in still_pending.values() if v.get("channel_id") == cid)
                    total = uploaded + pending_count

                    # Skip if daily quota reached
                    if total >= daily:
                        due = nr.get(cid)
                        if due is None or due < now:
                            midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0) + __import__('datetime').timedelta(days=1)
                            gen_time = midnight.timestamp() - _estimate_gen_minutes(ch) * 60
                            set_next_run(cid, gen_time)
                        continue

                    # Skip if already generating or queued
                    is_running = S.running == cid
                    is_queued = any(q[0] == cid for q in S.queue)
                    if is_running or is_queued:
                        continue

                    # Calculate "fairness score": lower = more urgent
                    # pending_count is the key: channels with 0 pending get highest priority
                    channel_priorities.append((pending_count, cid, ch, daily, total))

                # Sort by pending count ascending — channels with fewer pending go first
                channel_priorities.sort(key=lambda x: x[0])

                # Enqueue the channel with the fewest pending videos
                if channel_priorities:
                    pending_count, cid, ch, daily, total = channel_priorities[0]
                    if enqueue(cid, "pre-generate"):
                        set_next_run(cid, now + _estimate_gen_minutes(ch) * 60)
                        S.log(f"pre-generating video for '{ch['name']}' (slot {total+1}/{daily}, {pending_count} pending)")
        except Exception as e:
            S.log(f"scheduler error: {e}")
        time.sleep(20)


# ---------------------------------------------------------------- youtube
def upload_one(date_dir: Path, force_channel=None):
    uploads = load_json(UPLOADS_FILE, {})
    day = date_dir.name
    if not (date_dir / "final.mp4").exists():
        return None
    if day in uploads and (uploads[day].get("youtube_id") or not force_channel):
        return None
    meta = load_json(date_dir / "metadata.json", {})
    if not meta:
        return None

    cid = force_channel or meta.get("channel_id")
    if not cid:   # video made before channels had their own settings
        cid = cfg().get("upload_mode", "offline")
    ch = get_channel(cid) if cid != "offline" else None
    if not ch or not ch.get("youtube"):
        uploads[day] = {"offline": True, "channel": ch["name"] if ch else None,
                        "saved_at": datetime.now().isoformat()}
        save_json(UPLOADS_FILE, uploads)
        S.log(f"{day}: saved on this Mac (no YouTube upload for this channel)")
        return "offline"
    S.log(f"{day}: nudity check started before upload")
    try:
        safety_report = content_safety.inspect_scene_images(date_dir, expected_count=meta.get("scene_count"))
    except content_safety.ContentSafetyError as exc:
        detail = _safe_log_text(str(exc))[:240]
        error = f"{day}: visual safety check could not run ({detail})"
        S.last_upload_error = error
        S.next_upload_retry = time.time() + 900
        S.log(f"upload blocked: {error}; video remains pending")
        notify_failure(
            f"upload-safety:{day}:{cid}", "Shorts Studio: visual safety check blocked upload",
            f"Video {day} was not uploaded because its scene images could not be verified. "
            "Repair the nudity scanner or scene images, then retry. The video remains pending.\n\n"
            f"Details: {detail}",
        )
        return "failed"
    if not safety_report["safe"]:
        detections = ", ".join(
            f"{finding['image']}:{finding['label']}"
            for finding in safety_report["findings"]
        )
        error = f"{day}: nudity detected in {detections}"
        S.last_upload_error = error
        S.next_upload_retry = time.time() + 900
        S.log(f"upload blocked: {error}; video remains pending")
        notify_failure(
            f"upload-safety:{day}:{cid}", "Shorts Studio: unsafe video held from upload",
            f"Video {day} was not uploaded because the visual safety scan detected possible "
            f"nudity in {detections}. Review or replace the flagged scene images, then retry.",
        )
        return "failed"
    S.log(f"{day}: nudity check passed ({safety_report['image_count']} scene images); upload may proceed")
    if not is_connected(ch):
        error = f"{day}: channel '{ch['name']}' is not signed in. Reconnect this specific YouTube channel."
        S.last_upload_error = error
        S.next_upload_retry = time.time() + 900
        S.log(f"upload failed: {error}")
        notify_failure(f"upload:{day}:{cid}", "YouTube channel needs reconnection", error)
        return "failed"

    desc = meta.get("description", "")
    hashtags = " ".join(f"#{t.replace(' ', '')}" for t in meta.get("tags", [])[:3])
    S.log(f"uploading {day} to '{ch['name']}' ({ch.get('privacy', 'public')}) ...")
    try:
        from youtube import upload_video
        vid = upload_video(
            date_dir / "final.mp4", meta.get("title", day), f"{desc}\n\n#shorts {hashtags}",
            meta.get("tags", [])[:15], token_file=ch["token_file"],
            privacy=ch.get("privacy", "public"), made_for_kids=ch.get("made_for_kids", False))
        uploads[day] = {"youtube_id": vid, "channel": ch["name"], "channel_id": ch["id"],
                        "uploaded_at": datetime.now().isoformat()}
        save_json(UPLOADS_FILE, uploads)
        # Remove from pending uploads after successful upload
        pending = load_pending_uploads()
        pending.pop(day, None)
        save_pending_uploads(pending)
        S.log(f"uploaded {day} to {ch['name']}: https://youtu.be/{vid}")
        S.last_upload_error = ""
        S.next_upload_retry = 0
        _clear_notification(f"upload:{day}:{cid}")
        # After YouTube upload, post to connected social media
        _post_to_social_media(date_dir, ch, meta)
        return vid
    except Exception as e:
        detail = _safe_log_text(str(e))[:240]
        reconnect = " Reconnect this specific YouTube channel in Settings." if "invalid_grant" in detail.lower() else ""
        error = f"{day} → {ch['name']}: {detail}{reconnect}"
        S.last_upload_error = error
        S.next_upload_retry = time.time() + 900
        S.log(f"upload failed: {error}")
        notify_failure(f"upload:{day}:{cid}", "YouTube upload failed", error)
        return "failed"


def _post_to_social_media(date_dir: Path, ch, meta):
    """Post a video to Instagram, Facebook, and TikTok if connected."""
    video_path = date_dir / "final.mp4"
    if not video_path.exists():
        return
    caption = meta.get("title", "")
    tags = meta.get("tags", [])
    if tags:
        caption = f"{caption}\n\n{' '.join(f'#{t.replace(chr(32), chr(35))}' for t in tags[:5])}"

    # Instagram
    ig = ch.get("meta", {}).get("instagram")
    if ch.get("post_to_instagram") and ig and ig.get("connected") and ig.get("ig_user_id"):
        try:
            result = meta_posting.post_to_instagram(
                str(video_path), caption,
                ig["ig_user_id"], ig["access_token"])
            if result:
                S.log(f"posted to Instagram: {result.get('media_id')}")
                # Save Instagram ID in uploads.json
                uploads = load_json(UPLOADS_FILE, {})
                day = date_dir.name
                if day in uploads:
                    uploads[day]["instagram_id"] = result.get("media_id")
                    save_json(UPLOADS_FILE, uploads)
        except Exception as e:
            S.log(f"Instagram post failed: {e}")

    # Facebook — use channel's selected page, or fall back to channel meta
    fb_page_id = ch.get("fb_page_id")  # per-channel selected page
    fb_page_token = ""
    if not fb_page_id:
        fb = ch.get("meta", {}).get("facebook")
        if fb and fb.get("connected") and fb.get("fb_page_id"):
            fb_page_id = fb["fb_page_id"]
            fb_page_token = fb.get("fb_page_token", "")
    if ch.get("post_to_facebook") and fb_page_id:
        # If no per-page token, get from social_media accounts
        if not fb_page_token:
            sm = get_social_media_accounts()
            for acc in sm.get("facebook", []):
                if acc.get("id") == fb_page_id:
                    fb_page_token = acc.get("access_token", "")
                    break
            if not fb_page_token:
                fb_page_token = ig.get("access_token", "") if ig else ""
        try:
            result = meta_posting.post_to_facebook(
                str(video_path), caption,
                fb_page_id, fb_page_token)
            if result:
                S.log(f"posted to Facebook: {result.get('video_id')}")
                # Save Facebook ID in uploads.json
                uploads = load_json(UPLOADS_FILE, {})
                day = date_dir.name
                if day in uploads:
                    uploads[day]["facebook_id"] = result.get("video_id")
                    save_json(UPLOADS_FILE, uploads)
        except Exception as e:
            S.log(f"Facebook post failed: {e}")

    # TikTok
    tk = ch.get("tiktok")
    if tk and tk.get("connected") and tk.get("access_token"):
        try:
            import tiktok_posting
            # Refresh token if expired
            if tk.get("expires_at", 0) < time.time():
                tk_key = cfg().get("tiktok_client_key", "")
                tk_secret = cfg().get("tiktok_client_secret", "")
                if tk_key and tk_secret and tk.get("refresh_token"):
                    refreshed = tiktok_posting.refresh_token(tk_key, tk_secret, tk["refresh_token"])
                    if refreshed:
                        tk.update(refreshed)
                        chs = load_channels()
                        for c in chs:
                            if c["id"] == ch["id"]:
                                c["tiktok"] = tk
                                break
                        save_channels(chs)
            result = tiktok_posting.post_to_tiktok(
                str(video_path), caption,
                tk["access_token"], cfg().get("tiktok_client_key", ""))
            if result:
                S.log(f"posted to TikTok: {result.get('publish_id')}")
                uploads = load_json(UPLOADS_FILE, {})
                day = date_dir.name
                if day in uploads:
                    uploads[day]["tiktok_id"] = result.get("publish_id")
                    save_json(UPLOADS_FILE, uploads)
        except Exception as e:
            S.log(f"TikTok post failed: {e}")


def upload_pending():
    n = 0
    if OUT.exists():
        for d in sorted(OUT.iterdir()):
            if d.name != "clips" and d.is_dir():
                result = upload_one(d)
                if result in (False, "failed"):
                    break
                if result not in (None, "offline"):
                    n += 1
    if n == 0:
        S.log("no pending uploads")
    return n


# YouTube sign-in that works from any browser (VPS has no screen to open one on).
# The OAuth client is a Google "Desktop app", which only allows http://localhost
# redirects. On the Mac (panel opened via localhost) Google redirects straight back
# here; on the VPS the browser lands on a localhost page that doesn't load and the
# user pastes that address into the panel, which finishes the sign-in.
YT_SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]
PASTE_REDIRECT = "http://localhost:8799/"
_oauth = {}   # state -> (channel id, flow, started)

# Google Drive OAuth (separate from YouTube)
import drive_backup
_DRIVE_OAUTH = {}   # state -> (flow, started)

# Meta OAuth (Instagram + Facebook)
import meta_posting
_META_OAUTH = {}   # state -> (channel_id, started)

# TikTok OAuth
import tiktok_posting
_TIKTOK_OAUTH = {}   # state -> (channel_id, started)


def start_oauth(cid, request, secret_file=None):
    from google_auth_oauthlib.flow import Flow
    host = (request.headers.get("host") or "").split(":")[0]
    local = host in ("localhost", "127.0.0.1")
    # Priority: channel-specific secret > global web secret > global desktop secret
    if secret_file and (ROOT / secret_file).exists():
        secret, auto = ROOT / secret_file, True
    elif CLIENT_SECRET_WEB.exists():
        secret, auto = CLIENT_SECRET_WEB, True
    else:
        secret, auto = CLIENT_SECRET, local
    if local:
        redirect = f"http://{host}:{request.url.port or 80}/oauth2callback"
    elif auto:
        redirect = f"https://{host}/oauth2callback"
    else:
        redirect = PASTE_REDIRECT
    flow = Flow.from_client_secrets_file(str(secret), scopes=YT_SCOPES, redirect_uri=redirect,
                                         autogenerate_code_verifier=True)
    url, state = flow.authorization_url(access_type="offline", prompt="consent")
    now = time.time()
    for k in [k for k, v in _oauth.items() if now - v[2] > 1800]:
        _oauth.pop(k, None)
    _oauth[state] = (cid, flow, now)
    return {"ok": True, "auth_url": url, "mode": "auto" if auto else "paste",
            "callback": f"https://{host}/oauth2callback"}


def finish_oauth(text, cid=None):
    from urllib.parse import urlparse, parse_qs
    text = (text or "").strip()
    is_url = "://" in text or text.startswith("localhost")
    q = parse_qs(urlparse(text).query) if is_url else {}
    if q.get("error"):
        return {"ok": False, "error": f"Google said: {q['error'][0]}"}
    code = (q.get("code") or [text if not is_url else ""])[0]
    state = (q.get("state") or [None])[0]
    entry = _oauth.get(state) if state else None
    if not entry and cid:   # pasted only the code: use this channel's latest sign-in
        cands = sorted((v for v in _oauth.values() if v[0] == cid), key=lambda v: v[2])
        entry = cands[-1] if cands else None
    if not entry:
        # Debug: list available states for troubleshooting
        available = list(_oauth.keys())
        return {"ok": False, "error": f"sign-in expired (state={state!r}, available={len(available)} states) — click Sign in to YouTube again"}
    if not code:
        return {"ok": False, "error": "no code found — paste the whole address from the browser"}
    ch_id, flow, _ = entry
    try:
        # Use authorization_response (full URL) so the library handles redirect_uri + state + PKCE
        if is_url:
            flow.fetch_token(authorization_response=text)
        else:
            flow.fetch_token(code=code)
    except Exception as e:
        return {"ok": False, "error": f"Google rejected the code: {str(e)[:200]}"}
    chs = load_channels()
    ch = next((c for c in chs if c["id"] == ch_id), None)
    if not ch:
        return {"ok": False, "error": "unknown channel"}
    ch["youtube"] = True
    ch["token_file"] = ch.get("token_file") or f"token_{ch_id}.json"
    (ROOT / ch["token_file"]).write_text(flow.credentials.to_json())
    os.chmod(ROOT / ch["token_file"], 0o600)
    save_channels(chs)
    for k in [k for k, v in _oauth.items() if v[0] == ch_id]:
        _oauth.pop(k, None)
    S.log(f"YouTube connected for '{ch['name']}'")
    return {"ok": True, "channel": ch["name"]}


def music_tracks():
    if not MUSIC_DIR.exists():
        return []
    return sorted(p.name for p in MUSIC_DIR.iterdir()
                  if p.suffix.lower() in (".mp3", ".m4a", ".wav", ".ogg", ".aac", ".flac"))


def _clip_music_path(track_name):
    name = str(track_name or "").replace("\\", "/").rsplit("/", 1)[-1]
    if not name or name not in music_tracks():
        return None
    return str(MUSIC_DIR / name)


# ---------------------------------------------------------------- login
# Enabled when STUDIO_PASSWORD_HASH is set (VPS). Format: "pbkdf2$<iters>$<salt_hex>$<hash_hex>";
# make one with:  python3 server.py --hash-password
# Without it (the Mac, bound to 127.0.0.1) the panel stays open as before.
import hashlib  # noqa: E402
import hmac  # noqa: E402
import secrets  # noqa: E402
from fastapi import Request  # noqa: E402
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse  # noqa: E402

AUTH_USER = os.environ.get("STUDIO_USER", "admin")
AUTH_HASH = os.environ.get("STUDIO_PASSWORD_HASH", "")
# Keep AUTH_SECRET persistent across restarts so session cookies survive restarts.
# If STUDIO_SECRET is not set, generate one and persist it to the env file.
_auth_secret_raw = os.environ.get("STUDIO_SECRET")
if not _auth_secret_raw:
    _auth_secret_raw = secrets.token_hex(32)
    try:
        _update_env_file("STUDIO_SECRET", _auth_secret_raw)
    except Exception:
        pass  # best-effort; will regenerate next time if it fails
AUTH_SECRET = _auth_secret_raw.encode()
SESSION_DAYS = 14
COOKIE = "studio_session"
_fails = {}   # ip -> [count, first_fail_ts]

# ---------------------------------------------------------------- password reset via email
# Master email that receives reset credentials
MASTER_EMAIL = os.environ.get("STUDIO_MASTER_EMAIL", "dmjahid.zhsust@gmail.com")
# SMTP settings (Gmail App Password recommended; set via env vars on VPS)
SMTP_HOST = os.environ.get("STUDIO_SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = int(os.environ.get("STUDIO_SMTP_PORT", "587"))
SMTP_USER = os.environ.get("STUDIO_SMTP_USER", "")
SMTP_PASS = os.environ.get("STUDIO_SMTP_PASS", "")
_reset_cooldown = {}  # ip -> last_reset_timestamp


def hash_password(pw, iters=310000):
    salt = secrets.token_bytes(16)
    h = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, iters)
    return f"pbkdf2${iters}${salt.hex()}${h.hex()}"


def check_password(pw, stored):
    try:
        _, iters, salt, h = stored.split("$")
        calc = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), int(iters))
        return hmac.compare_digest(calc.hex(), h)
    except Exception:
        return False


def make_session(user):
    exp = str(int(time.time()) + SESSION_DAYS * 86400)
    sig = hmac.new(AUTH_SECRET, f"{user}|{exp}".encode(), hashlib.sha256).hexdigest()
    return f"{user}|{exp}|{sig}"


def valid_session(tok):
    try:
        user, exp, sig = (tok or "").split("|")
        good = hmac.new(AUTH_SECRET, f"{user}|{exp}".encode(), hashlib.sha256).hexdigest()
        return hmac.compare_digest(sig, good) and int(exp) > time.time() and user == AUTH_USER
    except ValueError:
        return False


def client_ip(request):
    return request.headers.get("x-real-ip") or (request.client.host if request.client else "?")


LOGIN_PAGE = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Studio login</title>
<style>body{font-family:system-ui,sans-serif;background:#0f1115;color:#e8e8e8;display:flex;
align-items:center;justify-content:center;height:100vh;margin:0}
form{background:#181b22;padding:32px;border-radius:12px;width:320px;box-shadow:0 8px 30px #0006}
h1{font-size:20px;margin:0 0 20px}input{width:100%;box-sizing:border-box;padding:10px;margin:6px 0 14px;
border-radius:8px;border:1px solid #333;background:#0f1115;color:#eee;font-size:15px}
button{width:100%;padding:11px;border:0;border-radius:8px;background:#4f7cff;color:#fff;font-size:15px;
cursor:pointer}.err{color:#ff6b6b;font-size:14px;margin-bottom:10px}
.success{color:#6bffa8;font-size:14px;margin-bottom:10px;text-align:center}
a.forgot{display:block;text-align:center;margin-top:14px;color:#4f7cff;font-size:14px;
text-decoration:none;cursor:pointer}a.forgot:hover{text-decoration:underline}
#resetModal{display:none;position:fixed;top:0;left:0;width:100%;height:100%;
background:rgba(0,0,0,0.7);align-items:center;justify-content:center;z-index:10}
#resetModal.show{display:flex}
#resetBox{background:#181b22;padding:32px;border-radius:12px;width:340px;text-align:center}
#resetBox p{font-size:14px;color:#aaa;margin-bottom:16px}
#resetBox button{margin-top:8px}</style></head><body>
<form method="post" action="/login"><h1>AI Story Shorts Studio</h1>__ERR__
<label>Username<input name="username" autocomplete="username" required autofocus></label>
<label>Password<input name="password" type="password" autocomplete="current-password" required></label>
<button>Log in</button>
<a class="forgot" id="forgotLink">Forgot username or password?</a>
</form>
<div id="resetModal"><div id="resetBox">
<h2 style="font-size:18px;margin:0 0 10px">Reset Credentials</h2>
<p id="resetMsg">This will generate a <strong>new random password</strong> and email it to the master address. Your current login will be invalidated. Only use this if you've forgotten your credentials.</p>
<div id="resetErr" class="err"></div>
<div id="resetOk" class="success" style="display:none"></div>
<button id="resetBtn" style="margin-top:12px">Send reset email</button>
<button id="resetCancel" style="background:#333;margin-top:8px">Cancel</button>
</div></div>
<script>
document.getElementById('forgotLink').onclick = function(e){
  e.preventDefault(); document.getElementById('resetModal').classList.add('show');
  document.getElementById('resetErr').textContent='';
  document.getElementById('resetOk').style.display='none';
};
document.getElementById('resetCancel').onclick = function(){
  document.getElementById('resetModal').classList.remove('show');
};
document.getElementById('resetBtn').onclick = function(){
  if(!confirm('This will CHANGE your password to a random one. Your current password will stop working. Continue?')) return;
  var btn = document.getElementById('resetBtn');
  btn.disabled = true; btn.textContent = 'Sending...';
  fetch('/api/reset-credentials', {method:'POST'})
    .then(function(r){ return r.json().then(function(d){ return {ok:r.ok, data:d}; }); })
    .then(function(res){
      if(res.data && res.data.ok){
        document.getElementById('resetOk').innerHTML = '✓ New credentials sent to your email!<br><small style="color:#aaa">Your old password no longer works. Use the new one from your email.</small>';
        document.getElementById('resetOk').style.display = 'block';
        document.getElementById('resetMsg').style.display = 'none';
        btn.style.display = 'none';
        document.getElementById('resetCancel').textContent = 'Close';
      } else {
        document.getElementById('resetErr').textContent = (res.data&&res.data.error)||'Failed';
      }
    })
    .catch(function(){ document.getElementById('resetErr').textContent='Network error'; })
    .finally(function(){ btn.disabled = false; btn.textContent = 'Send reset email'; });
};
</script>
</body></html>"""


def login_page(err=""):
    msg = f'<div class="err">{err}</div>' if err else ""
    return HTMLResponse(LOGIN_PAGE.replace("__ERR__", msg), status_code=401 if err else 200)


# ---------------------------------------------------------------- api
app = FastAPI()


@app.middleware("http")
async def no_stale_ui(request: Request, call_next):
    resp = await call_next(request)
    if not request.url.path.startswith("/api/video"):
        resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.middleware("http")
async def require_login(request: Request, call_next):
    # Allow static assets, login page, and public endpoints without auth
    if not AUTH_HASH or request.url.path in ("/login", "/favicon.ico", "/api/reset-credentials", "/oauth2callback", "/drive/oauth2callback", "/meta/oauth2callback", "/tiktok/oauth2callback"):
        return await call_next(request)
    # Allow static files (JS, CSS, images, fonts, etc.) so the dashboard can load
    if any(request.url.path.endswith(ext) for ext in (".js", ".css", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".woff", ".woff2", ".ttf", ".eot")):
        return await call_next(request)
    if valid_session(request.cookies.get(COOKIE)):
        return await call_next(request)
    if request.url.path.startswith("/api/"):
        return JSONResponse({"ok": False, "error": "not logged in"}, status_code=401)
    return RedirectResponse("/login", status_code=303)


@app.get("/")
def dashboard(request: Request):
    """Serve the main dashboard for authenticated users, or redirect to login."""
    if not AUTH_HASH or valid_session(request.cookies.get(COOKIE)):
        return FileResponse(STATIC / "index.html")
    return RedirectResponse("/login", status_code=303)


@app.get("/login")
def login_form(request: Request):
    if not AUTH_HASH or valid_session(request.cookies.get(COOKIE)):
        return RedirectResponse("/", status_code=303)
    return login_page()


@app.post("/login")
async def login_submit(request: Request):
    if not AUTH_HASH:
        return RedirectResponse("/", status_code=303)
    ip = client_ip(request)
    cnt, first = _fails.get(ip, [0, time.time()])
    if time.time() - first > 900:
        cnt, first = 0, time.time()
    if cnt >= 8:
        return login_page("Too many failed attempts — try again in 15 minutes.")
    from urllib.parse import parse_qs
    form = parse_qs((await request.body()).decode(errors="replace"))
    user = (form.get("username") or [""])[0].strip()
    pw = (form.get("password") or [""])[0]
    if hmac.compare_digest(user, AUTH_USER) and check_password(pw, AUTH_HASH):
        _fails.pop(ip, None)
        resp = RedirectResponse("/", status_code=303)
        resp.set_cookie(COOKIE, make_session(user), max_age=SESSION_DAYS * 86400, httponly=True,
                        secure=request.headers.get("x-forwarded-proto") == "https", samesite="strict")
        S.log(f"login from {ip}")
        return resp
    _fails[ip] = [cnt + 1, first]
    time.sleep(1)
    S.log(f"failed login from {ip}")
    return login_page("Wrong username or password.")


@app.get("/logout")
def logout():
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(COOKIE)
    return resp


# ---------------------------------------------------------------- password reset
def _update_env_file(key, value):
    """Update a key=value pair in /etc/ai-story-shorts.env (or local env file)."""
    env_file = os.environ.get("STUDIO_ENV_FILE", "/etc/ai-story-shorts.env")
    p = Path(env_file)
    if not p.exists():
        # Try local fallback
        p = ROOT / ".." / ".env"
    if p.exists():
        lines = p.read_text().splitlines()
        new_lines = []
        found = False
        for line in lines:
            if line.startswith(key + "="):
                new_lines.append(f"{key}={value}")
                found = True
            else:
                new_lines.append(line)
        if not found:
            new_lines.append(f"{key}={value}")
        p.write_text("\n".join(new_lines) + "\n")
        return True
    return False


def _send_reset_email(to_addr, username, password):
    """Send credentials via SMTP (Gmail App Password recommended)."""
    import smtplib
    from email.mime.text import MIMEText
    from email.mime.multipart import MIMEMultipart

    if not SMTP_USER or not SMTP_PASS:
        raise RuntimeError("SMTP not configured — set STUDIO_SMTP_USER and STUDIO_SMTP_PASS environment variables")

    msg = MIMEMultipart()
    msg["From"] = SMTP_USER
    msg["To"] = to_addr
    msg["Subject"] = "AI Story Shorts Studio — Login Credentials Reset"
    body = f"""Your AI Story Shorts Studio has been reset.

Username: {username}
Password: {password}

Use these credentials to log in at the studio panel.
For security, change the password after logging in.

If you did not request this, please ignore this email."""
    msg.attach(MIMEText(body, "plain"))

    with smtplib.SMTP(SMTP_HOST, SMTP_PORT) as server:
        server.starttls()
        server.login(SMTP_USER, SMTP_PASS)
        server.send_message(msg)


@app.post("/api/reset-credentials")
def reset_credentials(request: Request):
    """Generate random username/password, update the server config, and email them."""
    ip = client_ip(request)

    # Cooldown: 5 minutes between resets from the same IP
    last = _reset_cooldown.get(ip)
    if last and time.time() - last < 300:
        remaining = int(300 - (time.time() - last)) // 60
        return JSONResponse({"ok": False, "error": f"Please wait {remaining} minute(s) before requesting again."},
                            status_code=429)

    # Generate random credentials
    new_user = "admin"
    chars = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    new_pw = "".join(secrets.choice(chars) for _ in range(16))
    new_hash = hash_password(new_pw)

    # Update in-memory auth
    global AUTH_USER, AUTH_HASH
    AUTH_USER = new_user
    AUTH_HASH = new_hash

    # Persist to env file so restarts keep the new credentials
    try:
        _update_env_file("STUDIO_USER", new_user)
        _update_env_file("STUDIO_PASSWORD_HASH", new_hash)
    except Exception as e:
        S.log(f"warning: could not persist reset credentials to env file: {e}")

    # Invalidate all existing sessions
    # (old cookies will fail validation because AUTH_SECRET-based sessions
    #  still work, but the username check will fail for old usernames)

    # Send email
    try:
        _send_reset_email(MASTER_EMAIL, new_user, new_pw)
        _reset_cooldown[ip] = time.time()
        S.log(f"credentials reset — new credentials emailed to {MASTER_EMAIL} (request from {ip})")
        return {"ok": True, "message": "Credentials sent to your email"}
    except Exception as e:
        S.log(f"password reset email failed: {e}")
        # If SMTP fails, show the credentials on screen as a fallback
        # (only works if the user is at the machine with console access)
        return JSONResponse(
            {"ok": False, "error": f"Email failed: {str(e)[:120]}. "
             "If you have server access, use these credentials directly: "
             f"Username: {new_user}, Password: {new_pw}"},
            status_code=500)


def channel_view(ch, nr):
    if ch.get("type") == "clipping":
        today = _get_clip_uploaded_count(ch["id"], datetime.now().date())
        clip_pending = load_clip_pending_uploads()
        channel_pending = [item for item in clip_pending.values() if item.get("channel_id") == ch["id"]]
        pending = len(channel_pending)
        next_ts = min((item.get("upload_at", 0) for item in channel_pending), default=None)
        daily = max(1, ch.get("clip_uploads_per_day", 5))
    else:
        today = _get_today_count(ch["id"])
        pending = _get_pending_for_channel(ch["id"])
        daily = max(1, ch.get("daily_video_count", 1))
        next_ts = nr.get(ch["id"]) if ch.get("enabled") else None
    # Include next_run_iso for UI display (exact date/time)
    next_iso = datetime.fromtimestamp(next_ts).isoformat() if next_ts else None
    return dict(ch, connected=is_connected(ch),
                next_run=next_ts, next_run_iso=next_iso,
                queued=(False if ch.get("type") == "clipping" else any(q[0] == ch["id"] for q in S.queue)),
                running=(False if ch.get("type") == "clipping" else S.running == ch["id"]),
                today_count=today, pending_count=pending, daily_quota=daily)


# Progress stages for the dashboard (order matters for step display)
PROGRESS_STAGES = ["topic", "script", "voiceover", "images", "video", "metadata"]


def load_running_progress(channel_id):
    """Load the step-by-step progress file written by pipeline.py for a running channel."""
    if not channel_id:
        return None
    try:
        pf = ROOT / f"progress_{channel_id}.json"
        if pf.exists():
            return load_json(pf, None)
    except Exception:
        pass
    return None


@app.get("/api/status")
def status():
    c = cfg()
    nr = next_runs()
    chs = load_channels()
    pending = load_pending_uploads()
    # Load step-by-step progress for the currently running channel
    progress = load_running_progress(S.running)
    # Build detailed pending list with video info
    pending_list = []
    for folder, info in pending.items():
        meta_file = OUT / folder / "metadata.json"
        meta = load_json(meta_file, {})
        ch = get_channel(info.get("channel_id"))
        pending_list.append({
            "folder": folder,
            "channel_id": info.get("channel_id"),
            "channel_name": ch["name"] if ch else "Unknown",
            "upload_at": info.get("upload_at", 0),
            "title": meta.get("title", folder),
            "duration_sec": meta.get("duration_sec", 0),
        })
    return {
        "running": S.running is not None,
        "running_channel": (get_channel(S.running) or {}).get("name") if S.running else None,
        "running_channel_id": S.running,
        "running_progress": progress,
        "queue": [{"channel_id": q[0], "trigger": q[1]} for q in S.queue],
        "pending_uploads": len(pending),
        "pending_list": pending_list,
        "paused": S.paused,
        "pause_reason": S.pause_reason,
        "last_run": S.last_run,
        "last_outcome": S.last_outcome,
        "last_upload_error": S.last_upload_error,
        "notifications": notifications.public_status(_configured_notification_settings()),
        "channels": [channel_view(ch, nr) for ch in chs],
        "settings": {
            "script_provider": c.get("script_provider", "gemini"),
            "script_fallback": c.get("script_fallback", True),
            "script_models": {**DEFAULT_MODELS, **c.get("script_models", {})},
            "image_provider": c.get("image_provider", "stock"),
            "image_models": {**DEFAULT_IMAGE_MODELS, **c.get("image_models", {})},
            "render_backend": c.get("render_backend", "auto"),
            "remote_render_url": c.get("remote_render_url", ""),
            "remote_render_token_set": bool(c.get("remote_render_token")),
            "music_mode": c.get("music", {}).get("mode", "auto"),
            "music_volume": c.get("music", {}).get("volume", 0.18),
        },
        "length_options": LENGTH_OPTIONS,
        "music_modes": MUSIC_MODES,
        "music_tracks": music_tracks(),
        "keyless": sorted(KEYLESS),
        "render_backends": RENDER_BACKENDS,
        "render_available": render_backends.available_backends(
            c, FFMPEG, [k["key"] for k in keys_for("rendi")]),
        "local_ffmpeg": {"path": FFMPEG, "captions": render_backends.ffmpeg_has_ass(FFMPEG)},
        "keys": [{"id": k["id"], "label": k["label"], "provider": k["provider"],
                  "masked": mask(k["key"])} for k in all_keys()],
        "providers": PROVIDERS,
        "script_providers": SCRIPT_PROVIDERS,
        "image_providers": IMAGE_PROVIDERS,
        "languages": LANG_NAMES,
        "voice_options": VOICE_OPTIONS,
        "voice_styles": {
            "original": "Original (no effect)",
            "clear": "Clear speech",
            "warm": "Warm",
            "deeper": "Deeper",
            "radio": "Radio",
            "bright": "Bright",
            "soft": "Soft",
        },
        "niches": {"mixed": "Mixed rotation", **{k: k.replace("_", " ").title()
                                                  for k in c.get("niche_prompts", {})},
                   "custom": "Custom (describe it)"},
        "interval_options": INTERVAL_OPTIONS,
        "daily_video_options": {str(i): f"{i} video{'s' if i > 1 else ''}/day" for i in range(1, 21)},
        "youtube_secret": CLIENT_SECRET.exists(),
        "drive_connected": drive_backup.is_connected(),
        "meta_app_id_set": bool(os.environ.get("META_APP_ID") or cfg().get("meta_app_id")),
        "tiktok_client_key_set": bool(cfg().get("tiktok_client_key")),
        "batch_jobs": load_batch_jobs(),
        "social_media": get_social_media_accounts(),
    }


class GlobalSettings(BaseModel):
    script_provider: str = "gemini"
    script_fallback: bool = True
    script_models: dict = {}
    image_provider: str = "stock"
    image_models: dict = {}
    render_backend: str = "auto"
    remote_render_url: str = ""
    remote_render_token: str = ""    # empty = keep the saved token
    music_mode: str = "auto"
    music_volume: float = 0.18


@app.post("/api/settings")
def set_settings(s: GlobalSettings):
    if s.script_provider not in SCRIPT_PROVIDERS or s.image_provider not in IMAGE_PROVIDERS:
        return {"ok": False, "error": "unknown provider"}
    c = load_json(CONFIG_FILE, {})     # write only this machine's overrides
    c["script_provider"] = s.script_provider
    c["script_fallback"] = s.script_fallback
    c["script_models"] = {k: v.strip() for k, v in s.script_models.items() if v.strip()}
    c["image_provider"] = s.image_provider
    c["image_models"] = {k: v.strip() for k, v in s.image_models.items() if v.strip()}
    if s.render_backend not in RENDER_BACKENDS:
        return {"ok": False, "error": "unknown render backend"}
    c["render_backend"] = s.render_backend
    c["remote_render_url"] = s.remote_render_url.strip()
    if s.remote_render_token.strip():
        c["remote_render_token"] = s.remote_render_token.strip()
    if s.music_mode in MUSIC_MODES:
        c["music"] = {"mode": s.music_mode, "volume": max(0.0, min(0.6, float(s.music_volume)))}
    save_json(CONFIG_FILE, c)
    S.log(f"settings saved: script={s.script_provider} images={s.image_provider} "
          f"render={s.render_backend}")
    return {"ok": True}


class KeyIn(BaseModel):
    key: str
    label: str = ""
    provider: str = "gemini"
    test: bool = True


class EmailNotificationIn(BaseModel):
    enabled: bool = False
    smtp_host: str = ""
    smtp_port: int = 587
    username: str = ""
    password: str = ""
    sender: str = ""
    recipient: str = ""
    use_ssl: bool = False


class TelegramNotificationIn(BaseModel):
    enabled: bool = False
    bot_token: str = ""
    chat_id: str = ""


class WhatsAppNotificationIn(BaseModel):
    enabled: bool = False
    account_sid: str = ""
    auth_token: str = ""
    from_number: str = ""
    to_number: str = ""


class NotificationSettingsIn(BaseModel):
    email: EmailNotificationIn = Field(default_factory=EmailNotificationIn)
    telegram: TelegramNotificationIn = Field(default_factory=TelegramNotificationIn)
    whatsapp: WhatsAppNotificationIn = Field(default_factory=WhatsAppNotificationIn)


@app.post("/api/notifications")
def set_notification_settings(settings: NotificationSettingsIn):
    updated = settings.model_dump() if hasattr(settings, "model_dump") else settings.dict()
    existing = _configured_notification_settings()
    secret_fields = {"email": ("password",), "telegram": ("bot_token",),
                     "whatsapp": ("account_sid", "auth_token")}
    for channel, fields in secret_fields.items():
        for field in fields:
            if not updated[channel].get(field):
                updated[channel][field] = existing[channel].get(field, "")

    email = updated["email"]
    if email["enabled"] and not all(email.get(field) for field in ("smtp_host", "sender", "recipient")):
        return {"ok": False, "error": "Email requires an SMTP host, sender, and recipient"}
    if not 1 <= email["smtp_port"] <= 65535:
        return {"ok": False, "error": "SMTP port must be between 1 and 65535"}
    telegram = updated["telegram"]
    if telegram["enabled"] and not all(telegram.get(field) for field in ("bot_token", "chat_id")):
        return {"ok": False, "error": "Telegram requires a bot token and chat ID"}
    whatsapp = updated["whatsapp"]
    if whatsapp["enabled"] and not all(whatsapp.get(field) for field in
                                       ("account_sid", "auth_token", "from_number", "to_number")):
        return {"ok": False, "error": "WhatsApp requires Twilio credentials and both phone numbers"}

    notifications.save_settings(NOTIFICATIONS_FILE, updated)
    S.log("failure notification settings saved")
    return {"ok": True, "notifications": notifications.public_status(updated)}


@app.post("/api/notifications/test")
def test_notification_settings():
    results = notifications.send_alert(
        _configured_notification_settings(),
        "Shorts Studio notification test",
        "This is a test alert from Shorts Studio. Failure notifications are configured.",
    )
    sent = [result["channel"] for result in results if result.get("ok")]
    errors = [f"{result['channel']}: {result.get('error', 'failed')}"
              for result in results if not result.get("ok")]
    if sent:
        S.log(f"notification test delivered via {', '.join(sent)}")
        return {"ok": True, "sent": sent, "errors": errors}
    if not results:
        return {"ok": False, "error": "Enable and configure at least one notification channel"}
    return {"ok": False, "error": "; ".join(errors)}


@app.post("/api/render/test")
def render_test():
    c = cfg()
    if not c.get("remote_render_url"):
        return {"ok": False, "error": "save a server URL first"}
    ok, err = render_backends.remote_health(c["remote_render_url"], c.get("remote_render_token", ""))
    return {"ok": ok, "error": err}


@app.post("/api/test_key")
def test_key(k: KeyIn):
    if not k.key.strip():
        return {"ok": False, "error": "empty key"}
    ok, err = test_provider_key(k.provider, k.key.strip())
    return {"ok": ok, "error": err}


@app.post("/api/keys")
def add_key(k: KeyIn):
    key = k.key.strip()
    if not key:
        return {"ok": False, "error": "empty key"}
    if k.provider not in PROVIDERS:
        return {"ok": False, "error": "unknown provider"}
    keys = load_json(KEYS_FILE, [])
    if any(x["key"] == key for x in all_keys()):
        return {"ok": False, "error": "key already added"}
    if k.test:
        ok, err = test_provider_key(k.provider, key)
        if not ok:
            return {"ok": False, "error": f"key test failed: {err}"}
    n = sum(1 for x in keys if x.get("provider", "gemini") == k.provider) + 1
    keys.append({"id": uuid.uuid4().hex[:8], "provider": k.provider,
                 "label": k.label.strip() or f"{k.provider} key {n}", "key": key})
    save_json(KEYS_FILE, keys)
    os.chmod(KEYS_FILE, 0o600)
    S.log(f"{PROVIDERS[k.provider]['label']} key added ({n} for this provider)")
    return {"ok": True}


@app.delete("/api/keys/{key_id}")
def del_key(key_id: str):
    legacy_files = {"legacy-nvidia": NVIDIA_KEY_FILE, "legacy-freemodel": FREEMODEL_KEY_FILE}
    if key_id in legacy_files:
        legacy_files[key_id].unlink(missing_ok=True)
        return {"ok": True}
    keys = [k for k in load_json(KEYS_FILE, []) if k["id"] != key_id]
    save_json(KEYS_FILE, keys)
    os.chmod(KEYS_FILE, 0o600)
    return {"ok": True}


class ChannelIn(BaseModel):
    name: str
    youtube: bool = True
    is_long_video: bool = False
    is_clipping: bool = False


class ChannelSettings(BaseModel):
    name: str = ""
    enabled: bool = True
    niche: str = "mixed"
    custom_niche: str = ""
    language: str = "en"
    voice: str = ""
    voice_style: str = "original"
    interval_minutes: int = 1440
    privacy: str = "public"
    made_for_kids: bool = False
    script_provider: str = ""
    image_provider: str = ""
    length: str = "long"
    daily_video_count: int = 1
    clip_duration: int = 60
    clip_uploads_per_day: int = 5
    clip_sources: list[dict] = []
    watermark_text: str = ""
    thumbnail_file: str = ""
    intro_file: str = ""
    outro_file: str = ""
    fb_page_id: str = ""
    post_to_facebook: bool = False


@app.get("/api/channels")
def get_channels():
    nr = next_runs()
    return {"channels": [channel_view(ch, nr) for ch in load_channels()]}


@app.post("/api/channels")
def add_channel(c: ChannelIn, request: Request):
    if c.youtube and not CLIENT_SECRET.exists():
        return {"ok": False, "error": "upload client_secret.json first (Setup → YouTube)"}
    chs = load_channels()
    cid = uuid.uuid4().hex[:6]
    if c.is_clipping:
        ch_type = "clipping"
    elif c.is_long_video:
        ch_type = "long_video"
    else:
        ch_type = "shorts"
    base = dict(CHANNEL_DEFAULTS, **{k: v for k, v in (chs[0] if chs else {}).items()
                                     if k in ("language", "niche", "interval_minutes")})
    chs.append(dict(base, id=cid, name=c.name.strip() or f"Channel {len(chs) + 1}",
                    youtube=c.youtube, token_file=f"token_{cid}.json" if c.youtube else None,
                    type=ch_type))
    save_channels(chs)
    if c.youtube:
        S.log(f"adding channel '{c.name}' ({ch_type}) — finish the Google sign-in in your browser")
        return dict(start_oauth(cid, request), id=cid)
    S.log(f"added local channel '{c.name}' ({ch_type}) (videos stay on this computer)")
    return {"ok": True, "id": cid}


@app.post("/api/channels/{cid}")
def update_channel(cid: str, s: ChannelSettings):
    chs = load_channels()
    ch = next((c for c in chs if c["id"] == cid), None)
    if not ch:
        return {"ok": False, "error": "unknown channel"}
    updates = s.model_dump(exclude_unset=True)
    length = updates.get("length", ch.get("length", "long"))
    daily_count = updates.get("daily_video_count", ch.get("daily_video_count", 1))
    if length not in LENGTH_OPTIONS:
        return {"ok": False, "error": "unknown video length"}
    if daily_count < 1:
        return {"ok": False, "error": "daily video count must be at least 1"}
    if daily_count > 20:
        return {"ok": False, "error": "daily video count must be at most 20"}
    if updates.get("voice") and updates["voice"] not in VOICE_OPTIONS and updates["voice"] not in VOICE_ALIASES:
        return {"ok": False, "error": "unknown text-to-speech voice"}
    if updates.get("voice_style", ch.get("voice_style", "original")) not in VOICE_STYLE_FILTERS:
        return {"ok": False, "error": "unknown voice audio style"}
    clip_duration = updates.get("clip_duration", ch.get("clip_duration", 60))
    if clip_duration < 5 or clip_duration > 600:
        return {"ok": False, "error": "clip length must be between 5 and 600 seconds"}
    if "clip_uploads_per_day" in updates:
        if updates["clip_uploads_per_day"] < 1 or updates["clip_uploads_per_day"] > 100:
            return {"ok": False, "error": "clipping upload quota must be between 1 and 100 per day"}
    if "clip_sources" in updates:
        normalized_sources = normalize_clip_sources(updates["clip_sources"])
        old_source_keys = {source.get("id"): source.get("queued_key", "")
                           for source in normalize_clip_sources(ch.get("clip_sources", []))}
        for source in normalized_sources:
            if not source.get("queued_key"):
                source["queued_key"] = old_source_keys.get(source["id"], "")
        updates["clip_sources"] = normalized_sources
    was_enabled = ch.get("enabled", True)
    ch.update(updates)
    ch["name"] = ch["name"].strip() or "Channel"
    save_channels(chs)
    if ch.get("enabled") and not was_enabled:
        set_next_run(cid, _calc_next_run_time(ch))
    S.log(f"channel '{ch['name']}' saved ({ch.get('type', 'shorts')}), "
          f"{ch.get('daily_video_count', 1)} video(s)/day, {'on' if ch.get('enabled') else 'paused'}")
    return {"ok": True}


@app.post("/api/channels/{cid}/connect")
def connect_channel(cid: str, request: Request):
    ch = get_channel(cid)
    if not ch:
        return {"ok": False, "error": "unknown channel"}
    # Allow connecting even without global secret if channel has its own
    secret_file = ch.get("client_secret_file")
    if not CLIENT_SECRET.exists() and not (secret_file and (ROOT / secret_file).exists()):
        return {"ok": False, "error": "upload client_secret.json first (Setup → YouTube or in channel settings)"}
    chs = load_channels()
    for c in chs:
        if c["id"] == cid:
            c["youtube"] = True
            c["token_file"] = c.get("token_file") or f"token_{cid}.json"
    save_channels(chs)
    S.log(f"YouTube sign-in started for '{ch['name']}' — finish it in the new browser tab")
    return start_oauth(cid, request, secret_file=secret_file)


class OAuthIn(BaseModel):
    url: str


@app.post("/api/channels/{cid}/oauth")
def oauth_paste(cid: str, o: OAuthIn):
    return finish_oauth(o.url, cid)


class ClientSecretIn(BaseModel):
    content: str


class FbPageIn(BaseModel):
    fb_page_id: str


@app.post("/api/channels/{cid}/fb-page")
def set_channel_fb_page(cid: str, req: FbPageIn):
    """Set which Facebook Page this channel posts to."""
    ch = get_channel(cid)
    if not ch:
        return {"ok": False, "error": "Channel not found"}
    chs = load_channels()
    for c in chs:
        if c["id"] == cid:
            c["fb_page_id"] = req.fb_page_id
            c["post_to_facebook"] = bool(req.fb_page_id)
            break
    save_channels(chs)
    S.log(f"Facebook Page selection saved for channel '{ch.get('name', cid)}': {req.fb_page_id or 'cleared'}")
    return {"ok": True, "fb_page_id": req.fb_page_id, "post_to_facebook": bool(req.fb_page_id)}


@app.post("/api/channels/{cid}/client-secret")
def upload_channel_client_secret(cid: str, s: ClientSecretIn):
    """Upload a per-channel Google OAuth client_secret.json file."""
    ch = get_channel(cid)
    if not ch:
        return {"ok": False, "error": "unknown channel"}
    try:
        data = json.loads(s.content)
    except json.JSONDecodeError:
        return {"ok": False, "error": "that file isn't valid JSON"}
    if "installed" not in data and "web" not in data:
        return {"ok": False, "error": "that doesn't look like a Google OAuth client_secret.json"}
    chs = load_channels()
    for c in chs:
        if c["id"] == cid:
            secret_name = f"client_secret_{cid}.json"
            c["client_secret_file"] = secret_name
            (ROOT / secret_name).write_text(s.content)
            os.chmod(ROOT / secret_name, 0o600)
            break
    save_channels(chs)
    S.log(f"client_secret.json uploaded for channel '{ch['name']}'")
    return {"ok": True}


@app.delete("/api/channels/{cid}/client-secret")
def delete_channel_client_secret(cid: str):
    """Remove the per-channel client_secret.json file."""
    ch = get_channel(cid)
    if not ch:
        return {"ok": False, "error": "unknown channel"}
    secret_file = ch.get("client_secret_file")
    if secret_file and (ROOT / secret_file).exists():
        (ROOT / secret_file).unlink()
    chs = load_channels()
    for c in chs:
        if c["id"] == cid:
            c.pop("client_secret_file", None)
            break
    save_channels(chs)
    S.log(f"client_secret.json removed for channel '{ch['name']}'")
    return {"ok": True}


# ---------------------------------------------------------------- video editing uploads
ASSETS_DIR = ROOT / "assets"


class VideoEditIn(BaseModel):
    watermark_text: str = ""


@app.post("/api/channels/{cid}/video-edit")
def update_video_edit(cid: str, e: VideoEditIn):
    """Update watermark text for a channel."""
    ch = get_channel(cid)
    if not ch:
        return {"ok": False, "error": "unknown channel"}
    chs = load_channels()
    for c in chs:
        if c["id"] == cid:
            c["watermark_text"] = e.watermark_text
    save_channels(chs)
    return {"ok": True}


@app.post("/api/channels/{cid}/upload-asset")
async def upload_channel_asset(cid: str, request: Request):
    """Upload a thumbnail, intro clip, or outro clip for a channel."""
    from fastapi import UploadFile
    ch = get_channel(cid)
    if not ch:
        return {"ok": False, "error": "unknown channel"}
    form = await request.form()
    asset_type = form.get("type", "")
    file: UploadFile = form.get("file")
    if not file or not asset_type:
        return {"ok": False, "error": "missing file or type"}
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    ext = Path(file.filename).suffix or ".png"
    if asset_type == "thumbnail":
        filename = f"thumbnail_{cid}{ext}"
    elif asset_type in ("intro", "outro"):
        ext = ".mp4"
        filename = f"{asset_type}_{cid}.mp4"
    else:
        return {"ok": False, "error": "invalid asset type"}
    filepath = ASSETS_DIR / filename
    content = await file.read()
    filepath.write_bytes(content)
    chs = load_channels()
    for c in chs:
        if c["id"] == cid:
            key = f"{asset_type}_file"
            c[key] = filename
    save_channels(chs)
    return {"ok": True, "filename": filename}


@app.delete("/api/channels/{cid}/asset/{asset_type}")
def delete_channel_asset(cid: str, asset_type: str):
    """Remove a thumbnail, intro, or outro asset from a channel."""
    if asset_type not in ("thumbnail", "intro", "outro"):
        return {"ok": False, "error": "invalid asset type"}
    ch = get_channel(cid)
    if not ch:
        return {"ok": False, "error": "unknown channel"}
    chs = load_channels()
    for c in chs:
        if c["id"] == cid:
            key = f"{asset_type}_file"
            filename = c.pop(key, "")
            if filename and (ASSETS_DIR / filename).exists():
                (ASSETS_DIR / filename).unlink()
    save_channels(chs)
    return {"ok": True}


# ---------------------------------------------------------------- Google Drive OAuth

@app.post("/api/drive/connect")
def drive_connect(request: Request):
    """Start Google Drive OAuth flow. Returns auth_url for the user to open."""
    from google_auth_oauthlib.flow import Flow
    host = (request.headers.get("host") or "").split(":")[0]
    local = host in ("localhost", "127.0.0.1")
    if local:
        redirect = f"http://{host}:{request.url.port or 80}/drive/oauth2callback"
    elif CLIENT_SECRET_WEB.exists():
        redirect = f"https://{host}/drive/oauth2callback"
    else:
        redirect = PASTE_REDIRECT
    flow = Flow.from_client_secrets_file(
        str(CLIENT_SECRET_WEB if CLIENT_SECRET_WEB.exists() else CLIENT_SECRET),
        scopes=drive_backup.DRIVE_SCOPES, redirect_uri=redirect,
        autogenerate_code_verifier=True)
    url, state = flow.authorization_url(access_type="offline", prompt="consent")
    now = time.time()
    for k in [k for k, v in _DRIVE_OAUTH.items() if now - v[1] > 1800]:
        _DRIVE_OAUTH.pop(k, None)
    _DRIVE_OAUTH[state] = (flow, now)
    return {"ok": True, "auth_url": url, "mode": "auto" if local or CLIENT_SECRET_WEB.exists() else "paste",
            "callback": f"https://{host}/drive/oauth2callback"}


@app.get("/drive/oauth2callback")
def drive_oauth_callback(request: Request):
    """Handle Google Drive OAuth callback."""
    from urllib.parse import urlparse, parse_qs
    text = str(request.url)
    is_url = "://" in text or text.startswith("localhost")
    q = parse_qs(urlparse(text).query) if is_url else {}
    if q.get("error"):
        msg = f"✗ Google said: {q['error'][0]}"
    else:
        code = (q.get("code") or [""])[0]
        state = (q.get("state") or [None])[0]
        entry = _DRIVE_OAUTH.get(state) if state else None
        if not entry:
            msg = "✗ Sign-in expired — click Connect Drive again"
        elif not code:
            msg = "✗ No code found"
        else:
            try:
                flow, _ = entry
                if is_url:
                    flow.fetch_token(authorization_response=text)
                else:
                    flow.fetch_token(code=code)
                drive_backup.DRIVE_TOKEN_FILE.write_text(flow.credentials.to_json())
                os.chmod(str(drive_backup.DRIVE_TOKEN_FILE), 0o600)
                for k in list(_DRIVE_OAUTH.keys()):
                    _DRIVE_OAUTH.pop(k, None)
                S.log("Google Drive connected for video backup")
                msg = "✓ Google Drive connected"
            except Exception as e:
                msg = f"✗ Google rejected the code: {str(e)[:200]}"
    payload = json.dumps({"type": "drive-signin", "ok": msg.startswith("✓"), "message": msg})
    return HTMLResponse(f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Drive Sign In</title></head><body style="font-family:system-ui;padding:40px;text-align:center">
<h2>{msg}</h2>
<p id="status">Please wait…</p>
<script>
(function(){{
  var payload = {payload};
  var statusEl = document.getElementById('status');
  if (window.opener && !window.opener.closed) {{
    try {{ window.opener.postMessage(payload, '*'); }} catch(e) {{}}
  }}
  try {{ localStorage.setItem('drive_oauth_callback', JSON.stringify(payload));
    setTimeout(function() {{ localStorage.removeItem('drive_oauth_callback'); }}, 5000); }} catch(e) {{}}
  statusEl.textContent = '✓ You can close this window now.';
  setTimeout(function() {{ window.close(); }}, 2000);
}})();
</script></body></html>""")


@app.post("/api/drive/disconnect")
def drive_disconnect():
    """Remove Google Drive OAuth token."""
    if drive_backup.DRIVE_TOKEN_FILE.exists():
        drive_backup.DRIVE_TOKEN_FILE.unlink()
    S.log("Google Drive disconnected")
    return {"ok": True}


# ---------------------------------------------------------------- Meta OAuth (Instagram + Facebook)

@app.post("/api/channels/{cid}/meta/connect")
def meta_connect(cid: str, request: Request):
    """Start Meta OAuth flow. Returns auth_url for the user to open."""
    ch = get_channel(cid)
    if not ch:
        return {"ok": False, "error": "unknown channel"}
    app_id, app_secret = meta_posting._get_meta_credentials()
    if not app_id or not app_secret:
        return {"ok": False, "error": "Meta App ID/Secret not configured in Settings"}
    host = (request.headers.get("host") or "").split(":")[0]
    local = host in ("localhost", "127.0.0.1")
    if local:
        redirect = f"http://{host}:{request.url.port or 80}/meta/oauth2callback"
    else:
        redirect = f"https://{host}/meta/oauth2callback"
    auth_url = f"https://www.facebook.com/v18.0/dialog/oauth?client_id={app_id}&redirect_uri={redirect}&scope={','.join(meta_posting.SCOPES)}&response_type=code&state={time.time()}"
    now = time.time()
    for k in [k for k, v in _META_OAUTH.items() if now - v[1] > 1800]:
        _META_OAUTH.pop(k, None)
    state_key = str(now)
    _META_OAUTH[state_key] = (cid, now)
    return {"ok": True, "auth_url": auth_url, "state": state_key,
            "callback": f"https://{host}/meta/oauth2callback"}


@app.get("/meta/oauth2callback")
def meta_oauth_callback(request: Request):
    """Handle Meta OAuth callback — saves to both channel (old flow) and social_media.json (new Social Media page)."""
    from urllib.parse import urlparse, parse_qs
    text = str(request.url)
    is_url = "://" in text or text.startswith("localhost")
    q = parse_qs(urlparse(text).query) if is_url else {}
    if q.get("error"):
        msg = f"✗ Meta said: {q['error'][0]}"
    else:
        code = (q.get("code") or [""])[0]
        state = (q.get("state") or [None])[0]
        entry = _META_OAUTH.get(state) if state else None
        # Check if this is from the Social Media page (no channel entry)
        is_social_media_page = getattr(S, "_meta_platform", None) is not None and not entry
        if not entry and not is_social_media_page:
            msg = "✗ Sign-in expired — click Connect again"
        elif not code:
            msg = "✗ No code found"
        else:
            try:
                host = (request.headers.get("host") or "").split(":")[0]
                local = host in ("localhost", "127.0.0.1")
                if local:
                    redirect = f"http://{host}:{request.url.port or 80}/meta/oauth2callback"
                else:
                    redirect = f"https://{host}/meta/oauth2callback"
                token_data = meta_posting.exchange_code_for_token(code, redirect)
                if not token_data:
                    msg = "✗ Meta rejected the code"
                else:
                    # Save to social_media.json (Social Media page accounts)
                    sm = get_social_media_accounts()
                    
                    # Instagram account
                    ig_user_id = token_data.get("ig_user_id", "")
                    ig_name = token_data.get("ig_username", "Instagram")
                    if ig_user_id:
                        # Check if already exists
                        existing = [a for a in sm["instagram"] if a["id"] == ig_user_id]
                        if existing:
                            existing[0].update({
                                "name": ig_name,
                                "username": token_data.get("ig_username", ""),
                                "access_token": token_data["access_token"],
                                "token_expires_at": token_data.get("token_expires_at"),
                            })
                        else:
                            sm["instagram"].append({
                                "id": ig_user_id,
                                "name": ig_name,
                                "username": token_data.get("ig_username", ""),
                                "access_token": token_data["access_token"],
                                "token_expires_at": token_data.get("token_expires_at"),
                            })
                    
                    # Facebook pages
                    fb_pages = token_data.get("fb_pages", [])
                    for page in fb_pages:
                        page_id = page.get("id", "")
                        page_name = page.get("name", "Facebook Page")
                        if page_id:
                            existing = [a for a in sm["facebook"] if a["id"] == page_id]
                            if existing:
                                existing[0].update({
                                    "name": page_name,
                                    "page_id": page_id,
                                    "page_token": page.get("access_token", token_data.get("access_token", "")),
                                })
                            else:
                                sm["facebook"].append({
                                    "id": page_id,
                                    "name": page_name,
                                    "page_id": page_id,
                                    "page_token": page.get("access_token", token_data.get("access_token", "")),
                                })
                    
                    save_social_media_accounts(sm)
                    
                    # Also save to channel if from old flow
                    if entry:
                        cid, _ = entry
                        ch = get_channel(cid)
                        if ch:
                            chs = load_channels()
                            for c in chs:
                                if c["id"] == cid:
                                    c.setdefault("meta", {})
                                    c["meta"]["instagram"] = {
                                        "connected": True,
                                        "access_token": token_data["access_token"],
                                        "ig_user_id": ig_user_id,
                                        "token_expires_at": token_data.get("token_expires_at"),
                                    }
                                    c["meta"]["facebook"] = {
                                        "connected": True,
                                        "fb_page_id": token_data.get("fb_page_id"),
                                        "fb_page_token": token_data.get("fb_page_token"),
                                        "fb_pages": fb_pages,
                                    }
                            save_channels(chs)
                            for k in list(_META_OAUTH.keys()):
                                _META_OAUTH.pop(k, None)
                            S.log(f"Meta connected for channel '{ch['name']}'")
                            msg = "✓ Instagram & Facebook connected"
                        else:
                            msg = "✗ Channel not found"
                    else:
                        # Social Media page flow
                        platform = getattr(S, "_meta_platform", "instagram")
                        setattr(S, "_meta_platform", None)
                        S.log(f"Social media account connected: {platform}")
                        msg = f"✓ {platform.title()} connected"
            except Exception as e:
                msg = f"✗ Meta error: {str(e)[:200]}"
    payload = json.dumps({"type": "meta-signin", "ok": msg.startswith("✓"), "message": msg})
    return HTMLResponse(f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Meta Sign In</title></head><body style="font-family:system-ui;padding:40px;text-align:center">
<h2>{msg}</h2>
<p id="status">Please wait…</p>
<script>
(function(){{
  var payload = {payload};
  var statusEl = document.getElementById('status');
  if (window.opener && !window.opener.closed) {{
    try {{ window.opener.postMessage(payload, '*'); }} catch(e) {{}}
  }}
  try {{ localStorage.setItem('meta_oauth_callback', JSON.stringify(payload));
    setTimeout(function() {{ localStorage.removeItem('meta_oauth_callback'); }}, 5000); }} catch(e) {{}}
  statusEl.textContent = '✓ You can close this window now.';
  setTimeout(function() {{ window.close(); }}, 2000);
}})();
</script></body></html>""")


@app.post("/api/channels/{cid}/meta/disconnect")
def meta_disconnect(cid: str):
    """Remove Meta OAuth token from a channel."""
    chs = load_channels()
    for c in chs:
        if c["id"] == cid:
            c.pop("meta", None)
            c.pop("post_to_instagram", None)
            c.pop("post_to_facebook", None)
    save_channels(chs)
    S.log(f"Meta disconnected for channel {cid}")
    return {"ok": True}


class MetaSettingsIn(BaseModel):
    meta_app_id: str = ""
    meta_app_secret: str = ""


@app.post("/api/meta/settings")
def set_meta_settings(s: MetaSettingsIn):
    """Save Meta App ID and Secret in config."""
    c = load_json(CONFIG_FILE, {})
    c["meta_app_id"] = s.meta_app_id.strip()
    c["meta_app_secret"] = s.meta_app_secret.strip()
    save_json(CONFIG_FILE, c)
    S.log("Meta App ID/Secret saved")
    return {"ok": True}


# ---------------------------------------------------------------- Social Media Page

SOCIAL_MEDIA_FILE = ROOT / "social_media.json"


def get_social_media_accounts():
    """Load social media accounts from file."""
    return load_json(SOCIAL_MEDIA_FILE, {"instagram": [], "facebook": [], "tiktok": []})


def save_social_media_accounts(data):
    """Save social media accounts to file."""
    save_json(SOCIAL_MEDIA_FILE, data)


def get_meta_oauth_url(platform):
    """Build Meta OAuth URL for Instagram or Facebook."""
    c = cfg()
    app_id = c.get("meta_app_id", "")
    if not app_id:
        return None
    redirect_uri = f"{os.environ.get('APP_BASE_URL', 'https://studio.dhakaexpressbd.net')}/meta/oauth2callback"
    # Facebook Pages scopes only — Instagram product not available in this Meta app
    scope = "pages_show_list,pages_read_engagement,pages_manage_posts"
    if platform == "facebook":
        scope = "pages_show_list,pages_read_engagement,pages_manage_posts"
    state = uuid.uuid4().hex
    S._meta_state = state  # store for callback verification
    return (f"https://www.facebook.com/v18.0/dialog/oauth"
            f"?client_id={app_id}"
            f"&redirect_uri={redirect_uri}"
            f"&scope={scope}"
            f"&state={state}"
            f"&response_type=code")


class SocialMediaConnectIn(BaseModel):
    platform: str = "instagram"  # instagram, facebook, tiktok


@app.post("/api/social-media/connect")
def social_media_connect(req: SocialMediaConnectIn):
    """Start OAuth flow for a social media platform."""
    platform = req.platform.lower()
    if platform in ("instagram", "facebook"):
        url = get_meta_oauth_url(platform)
        if not url:
            return {"ok": False, "error": "Meta App credentials not configured. Please save them first."}
        # Store the platform for the callback
        S._meta_platform = platform
        return {"ok": True, "url": url}
    elif platform == "tiktok":
        c = cfg()
        tk_key = c.get("tiktok_client_key", "")
        if not tk_key:
            return {"ok": False, "error": "TikTok Client Key not configured. Please save it first."}
        redirect_uri = f"{os.environ.get('APP_BASE_URL', 'https://studio.dhakaexpressbd.net')}/tiktok/oauth2callback"
        state = uuid.uuid4().hex
        _TIKTOK_OAUTH[state] = (time.time())
        url = tiktok_posting.get_oauth_url(tk_key, redirect_uri, state)
        return {"ok": True, "url": url}
    return {"ok": False, "error": f"Unknown platform: {platform}"}


class SocialMediaDisconnectIn(BaseModel):
    platform: str
    account_id: str


@app.post("/api/social-media/disconnect")
def social_media_disconnect(req: SocialMediaDisconnectIn):
    """Remove a social media account."""
    sm = get_social_media_accounts()
    platform = req.platform.lower()
    if platform in sm:
        sm[platform] = [a for a in sm[platform] if a["id"] != req.account_id]
        save_social_media_accounts(sm)
        S.log(f"Disconnected {platform} account {req.account_id}")
    # Also remove from channel links
    chs = load_channels()
    for ch in chs:
        links = ch.get("social_media_links", {})
        if platform in links:
            links[platform] = [a for a in links[platform] if a != req.account_id]
            ch["social_media_links"] = links
    save_channels(chs)
    return {"ok": True}


class SocialMediaLinkIn(BaseModel):
    channel_id: str
    links: dict  # { "instagram": [account_ids], "facebook": [account_ids] }


@app.post("/api/social-media/link")
def social_media_link(req: SocialMediaLinkIn):
    """Link social media accounts to a YouTube channel."""
    chs = load_channels()
    for ch in chs:
        if ch["id"] == req.channel_id:
            ch["social_media_links"] = req.links
            save_channels(chs)
            S.log(f"Social media links updated for channel {req.channel_id}")
            return {"ok": True}
    return {"ok": False, "error": "Channel not found"}


# ---------------------------------------------------------------- TikTok OAuth

class TikTokSettingsIn(BaseModel):
    tiktok_client_key: str = ""
    tiktok_client_secret: str = ""


@app.post("/api/tiktok/settings")
def set_tiktok_settings(s: TikTokSettingsIn):
    """Save TikTok Client Key and Secret in config."""
    c = load_json(CONFIG_FILE, {})
    c["tiktok_client_key"] = s.tiktok_client_key.strip()
    c["tiktok_client_secret"] = s.tiktok_client_secret.strip()
    save_json(CONFIG_FILE, c)
    S.log("TikTok Client Key/Secret saved")
    return {"ok": True}


@app.get("/tiktok/oauth2callback")
def tiktok_oauth_callback(request: Request):
    """Handle TikTok OAuth callback."""
    code = request.query_params.get("code", "")
    state = request.query_params.get("state", "")
    error = request.query_params.get("error", "")
    c = cfg()
    tk_key = c.get("tiktok_client_key", "")
    tk_secret = c.get("tiktok_client_secret", "")
    redirect_uri = f"{os.environ.get('APP_BASE_URL', 'https://studio.dhakaexpressbd.net')}/tiktok/oauth2callback"

    if error or not code:
        return HTMLResponse(f"""
        <html><body style="font-family:sans-serif;text-align:center;padding:60px">
        <h2>TikTok sign-in failed</h2>
        <p>{error or 'No authorization code received.'}</p>
        <p>You can close this window.</p>
        </body></html>""")

    if not tk_key or not tk_secret:
        return HTMLResponse("""
        <html><body style="font-family:sans-serif;text-align:center;padding:60px">
        <h2>TikTok credentials not configured</h2>
        <p>Please save your TikTok Client Key and Secret in the Social Media page first.</p>
        </body></html>""")

    try:
        token_data = tiktok_posting.exchange_code(tk_key, tk_secret, code, redirect_uri)
        if not token_data:
            return HTMLResponse("""
            <html><body style="font-family:sans-serif;text-align:center;padding:60px">
            <h2>TikTok token exchange failed</h2>
            <p>Could not get access token from TikTok.</p>
            </body></html>""")

        # Get user info
        user_info = tiktok_posting.get_user_info(token_data["access_token"])
        display_name = user_info.get("display_name", "TikTok Account") if user_info else "TikTok Account"

        # Save to social_media.json
        sm = get_social_media_accounts()
        sm["tiktok"].append({
            "id": token_data.get("open_id", uuid.uuid4().hex[:8]),
            "name": display_name,
            "access_token": token_data["access_token"],
            "refresh_token": token_data.get("refresh_token", ""),
            "expires_at": token_data.get("expires_at", 0),
            "connected": True,
        })
        save_social_media_accounts(sm)
        S.log(f"TikTok connected: {display_name}")

        return HTMLResponse(f"""
        <html><body style="font-family:sans-serif;text-align:center;padding:60px">
        <h2 style="color:#10b981">✓ Connected!</h2>
        <p>TikTok account <strong>{display_name}</strong> connected successfully.</p>
        <p>You can close this window now.</p>
        <script>
        if(window.opener) {{
            window.opener.postMessage('tiktok_connected','*');
            window.close();
        }} else {{
            setTimeout(function() {{ window.close(); }}, 2000);
        }}
        </script>
        </body></html>""")
    except Exception as e:
        S.log(f"TikTok callback error: {e}")
        return HTMLResponse(f"""
        <html><body style="font-family:sans-serif;text-align:center;padding:60px">
        <h2>Error</h2><p>{e}</p>
        <p>You can close this window.</p>
        </body></html>""")


@app.get("/oauth2callback")
def oauth_callback(request: Request):
    res = finish_oauth(str(request.url))
    ok = res.get("ok", False)
    if ok:
        msg = f"✓ YouTube connected for {res.get('channel', 'your channel')}"
    else:
        msg = f"✗ {res.get('error', 'unknown error')}"
    payload = json.dumps({"type": "yt-signin", **res})
    return HTMLResponse(f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>YouTube Sign In</title></head><body style="font-family:system-ui;padding:40px;text-align:center">
<h2>{msg}</h2>
<p id="status">Please wait…</p>
<script>
(function(){{
  var payload = {payload};
  var statusEl = document.getElementById('status');
  var notified = false;

  // Try to notify the opener (the dashboard tab) via postMessage
  // This works when the window was opened by window.open() as a popup
  if (window.opener && !window.opener.closed) {{
    try {{
      window.opener.postMessage(payload, '*');
      notified = true;
    }} catch(e) {{
      try {{ window.opener.postMessage(payload, document.location.origin); notified = true; }} catch(e2) {{}}
    }}
  }}

  // Also try to notify ALL windows on the same origin (handles tab scenario)
  try {{
    // Broadcast via localStorage event — any tab on the same origin will receive it
    localStorage.setItem('yt_oauth_callback', JSON.stringify(payload));
    setTimeout(function() {{ localStorage.removeItem('yt_oauth_callback'); }}, 5000);
  }} catch(e) {{}}

  if (notified) {{
    statusEl.textContent = 'Signing in…';
    setTimeout(function() {{
      statusEl.textContent = '✓ You can close this window now.';
    }}, 1000);
    setTimeout(function() {{ window.close(); }}, 2000);
  }} else if (window.dialogArguments) {{
    window.close();
  }} else {{
    // No opener — this opened as a regular tab
    // The dashboard's polling will detect the connection automatically
    statusEl.textContent = '✓ Connection saved. Returning to dashboard…';
    setTimeout(function() {{
      window.location.href = '/';
    }}, 2000);
  }}
}})();
</script></body></html>""")


# ---------------------------------------------------------------- music library
@app.get("/api/music")
def list_music():
    return {"tracks": music_tracks()}


@app.post("/api/music")
async def upload_music(request: Request):
    from urllib.parse import unquote
    name = Path(unquote(request.headers.get("x-filename", ""))).name
    if not name or Path(name).suffix.lower() not in (".mp3", ".m4a", ".wav", ".ogg", ".aac", ".flac"):
        return {"ok": False, "error": "send an mp3 / m4a / wav / ogg file"}
    data = await request.body()
    if len(data) > 40 * 1024 * 1024:
        return {"ok": False, "error": "file is over 40 MB"}
    MUSIC_DIR.mkdir(exist_ok=True)
    (MUSIC_DIR / name).write_bytes(data)
    S.log(f"music track added: {name}")
    return {"ok": True, "tracks": music_tracks()}


@app.delete("/api/music/{name}")
def delete_music(name: str):
    p = MUSIC_DIR / Path(name).name
    if p.exists():
        p.unlink()
    return {"ok": True, "tracks": music_tracks()}


@app.post("/api/channels/{cid}/duplicate")
def duplicate_channel(cid: str):
    """Duplicate a channel with a new ID, keeping all settings except YouTube connection."""
    ch = get_channel(cid)
    if not ch:
        return {"ok": False, "error": "unknown channel"}
    chs = load_channels()
    new_cid = uuid.uuid4().hex[:6]
    # Copy all settings except id, token_file, youtube connection
    dup = {
        "id": new_cid,
        "name": ch["name"] + " (copy)",
        "youtube": ch.get("youtube", True),
        "enabled": False,  # start disabled so user can adjust niche first
        "niche": ch.get("niche", "mixed"),
        "custom_niche": ch.get("custom_niche", ""),
        "language": ch.get("language", "en"),
        "interval_minutes": ch.get("interval_minutes", 1440),
        "privacy": ch.get("privacy", "public"),
        "made_for_kids": ch.get("made_for_kids", False),
        "script_provider": ch.get("script_provider", ""),
        "image_provider": ch.get("image_provider", ""),
        "length": ch.get("length", "long"),
        "daily_video_count": ch.get("daily_video_count", 1),
        "clip_duration": ch.get("clip_duration", 60),
        "clip_uploads_per_day": ch.get("clip_uploads_per_day", 5),
        "clip_sources": [dict(source) for source in ch.get("clip_sources", [])],
        "fb_page_id": ch.get("fb_page_id", ""),
        "post_to_facebook": ch.get("post_to_facebook", False),
        "type": ch.get("type", "shorts"),  # preserve channel type
        "scenes": ch.get("scenes", 12),
        "voice": ch.get("voice", ""),
        "voice_style": ch.get("voice_style", "original"),
        "custom_instruction": ch.get("custom_instruction", ""),
        "watermark_text": ch.get("watermark_text", ""),
        "thumbnail_file": ch.get("thumbnail_file", ""),
        "intro_file": ch.get("intro_file", ""),
        "outro_file": ch.get("outro_file", ""),
        "token_file": None,  # new channel needs its own YouTube sign-in
    }
    chs.append(dup)
    save_channels(chs)
    S.log(f"duplicated channel '{ch['name']}' → '{dup['name']}' (change niche and enable)")
    return {"ok": True, "id": new_cid, "name": dup["name"]}


@app.delete("/api/channels/{cid}")
def del_channel(cid: str):
    chs = [ch for ch in load_channels() if ch["id"] != cid]
    save_channels(chs)
    with S.lock:
        S.queue = [q for q in S.queue if q[0] != cid]
        save_queue()
    return {"ok": True}


class GenerateIn(BaseModel):
    channel_id: str = ""


@app.post("/api/generate")
def generate(g: GenerateIn = GenerateIn()):
    """Generate a video for a channel. Adds to the end of the queue normally.
    Priority reordering is done from the queue table via /api/queue/move and /api/queue/bump.
    """
    chs = load_channels()
    if not chs:
        return {"ok": False, "error": "add a channel first"}
    cid = g.channel_id or next((c["id"] for c in chs if c.get("enabled")), chs[0]["id"])
    if not get_channel(cid):
        return {"ok": False, "error": "unknown channel"}
    ch = get_channel(cid)
    if ch.get("type") == "clipping":
        return {"ok": False, "error": "Use the Clipping Story page to queue clipping jobs."}
    today_str = datetime.now().strftime('%Y-%m-%d')
    daily = max(1, ch.get("daily_video_count", 1))
    uploads = load_json(UPLOADS_FILE, {})
    uploaded = sum(1 for v in uploads.values() if v.get("channel_id") == cid and v.get("date", "").startswith(today_str))
    pending = load_pending_uploads()
    pending_count = sum(1 for v in pending.values() if v.get("channel_id") == cid)
    total = uploaded + pending_count
    if total >= daily:
        return {"ok": False, "error": f"daily quota reached ({total}/{daily}) — try again tomorrow"}
    if not enqueue(cid, "manual"):
        return {"ok": False, "error": "this channel is already running or queued"}
    with S.lock:
        pos = len(S.queue)
    if S.running:
        return {"ok": True, "queued": True, "message": f"Added to queue (position #{pos})."}
    return {"ok": True, "queued": False, "message": "Started — watch the log."}


@app.post("/api/cancel")
def cancel():
    with S.lock:
        dropped = len(S.queue)
        S.queue.clear()
        save_queue()
    if S.proc and S.proc.poll() is None:
        S.cancelled = True
        S.proc.terminate()
        return {"ok": True, "cancelled": True, "dropped": dropped}
    return {"ok": True, "cancelled": False, "dropped": dropped}


class QueueMoveIn(BaseModel):
    index: int  # 0-based index in S.queue
    direction: str = "up"  # "up" or "down"


@app.post("/api/queue/move")
def queue_move(qm: QueueMoveIn):
    """Move a queued item up or down in the queue order."""
    with S.lock:
        if not S.queue:
            return {"ok": False, "error": "queue is empty"}
        idx = qm.index
        if idx < 0 or idx >= len(S.queue):
            return {"ok": False, "error": "invalid index"}
        if qm.direction == "up":
            new_idx = max(0, idx - 1)
        else:
            new_idx = min(len(S.queue) - 1, idx + 1)
        if new_idx == idx:
            return {"ok": True, "message": "already at edge"}
        S.queue[idx], S.queue[new_idx] = S.queue[new_idx], S.queue[idx]
        save_queue()
    return {"ok": True, "message": f"moved to position #{new_idx + 1}"}


class QueueBumpIn(BaseModel):
    index: int  # 0-based index in S.queue


@app.post("/api/queue/bump")
def queue_bump(qb: QueueBumpIn):
    """Bump a queued item to the front of the queue (runs next after current video)."""
    with S.lock:
        if not S.queue:
            return {"ok": False, "error": "queue is empty"}
        idx = qb.index
        if idx < 0 or idx >= len(S.queue):
            return {"ok": False, "error": "invalid index"}
        item = S.queue.pop(idx)
        S.queue.insert(0, item)
        save_queue()
    return {"ok": True, "message": "bumped to front"}


class QueueRemoveIn(BaseModel):
    index: int  # 0-based index in S.queue


@app.post("/api/queue/remove")
def queue_remove(qr: QueueRemoveIn):
    """Remove a specific item from the queue by index."""
    with S.lock:
        if not S.queue:
            return {"ok": False, "error": "queue is empty"}
        idx = qr.index
        if idx < 0 or idx >= len(S.queue):
            return {"ok": False, "error": "invalid index"}
        removed = S.queue.pop(idx)
        save_queue()
    ch_name = next((ch["name"] for ch in load_channels() if ch["id"] == removed[0]), removed[0])
    return {"ok": True, "message": f"removed '{ch_name}' from queue"}


@app.post("/api/pause")
def pause():
    """Pause all generation. Stops the scheduler from starting new jobs."""
    with S.lock:
        S.paused = True
        S.pause_reason = "Paused by user"
        was_running = S.running is not None
        had_queue = len(S.queue) > 0
    S.log("generation paused by user")
    return {"ok": True, "was_running": was_running, "queue_cleared": not had_queue, "reason": S.pause_reason}


@app.post("/api/resume")
def resume():
    """Resume generation after pause."""
    with S.lock:
        S.paused = False
        reason = S.pause_reason
        S.pause_reason = ""
    S.log(f"generation resumed (was: {reason})")
    return {"ok": True, "previous_reason": reason}


# ---------------------------------------------------------------- Batch Jobs

BATCH_JOBS_FILE = ROOT / "batch_jobs.json"


class BatchJobIn(BaseModel):
    channel_id: str = ""
    niche: str = "history_disasters"
    custom_niche: str = ""
    scenes: int = 12
    voice: str = ""
    instruction: str = ""
    count: int = 1
    daily_limit: int = 5
    privacy: str = "public"
    made_for_kids: bool = False


def load_batch_jobs():
    return load_json(BATCH_JOBS_FILE, [])


def save_batch_jobs(jobs):
    save_json(BATCH_JOBS_FILE, jobs)


@app.post("/api/batch-jobs")
def create_batch_job(b: BatchJobIn = BatchJobIn()):
    """Create a new batch job with custom settings."""
    ch = get_channel(b.channel_id)
    if not ch:
        return {"ok": False, "error": "unknown channel"}
    if not ch.get("enabled"):
        return {"ok": False, "error": "channel is disabled"}

    job_id = str(uuid.uuid4())[:8]
    job = {
        "job_id": job_id,
        "channel_id": b.channel_id,
        "niche": b.niche,
        "custom_niche": b.custom_niche,
        "scenes": min(max(3, b.scenes), 200),
        "voice": b.voice,
        "instruction": b.instruction,
        "count": min(max(1, b.count), 50),
        "daily_limit": min(max(1, b.daily_limit), 50),
        "privacy": b.privacy,
        "made_for_kids": b.made_for_kids,
        "status": "pending",
        "done": 0,
        "total": min(max(1, b.count), 50),
        "current_video": "",
        "error": "",
        "created_at": time.time(),
    }
    jobs = load_batch_jobs()
    jobs.append(job)
    save_batch_jobs(jobs)
    S.log(f"batch job created: {job_id} for '{ch['name']}' ({b.count} videos, {b.scenes} scenes)")
    return {"ok": True, "job_id": job_id}


@app.get("/api/batch-jobs")
def list_batch_jobs():
    """List all batch jobs."""
    jobs = load_batch_jobs()
    # Clean up old done jobs (keep last 20)
    done = [j for j in jobs if j["status"] in ("done", "failed", "cancelled")]
    if len(done) > 20:
        jobs = [j for j in jobs if j["status"] not in ("done", "failed", "cancelled")] + done[-20:]
    return {"ok": True, "jobs": jobs}


@app.delete("/api/batch-jobs/{job_id}")
def cancel_batch_job(job_id: str):
    """Cancel a batch job."""
    jobs = load_batch_jobs()
    for j in jobs:
        if j["job_id"] == job_id:
            if j["status"] in ("done", "failed", "cancelled"):
                return {"ok": False, "error": "job already finished"}
            j["status"] = "cancelled"
            j["error"] = "Cancelled by user"
            save_batch_jobs(jobs)
            S.log(f"batch job cancelled: {job_id}")
            return {"ok": True}
    return {"ok": False, "error": "job not found"}


def batch_worker_loop():
    """Background worker that processes batch jobs."""
    while True:
        try:
            jobs = load_batch_jobs()
            active = [j for j in jobs if j["status"] in ("pending", "running")]
            if not active and not S.proc:
                time.sleep(5)
                continue

            # Check if a pipeline is currently running for a batch job
            if S.proc and S.batch_job_id:
                job = next((j for j in jobs if j["job_id"] == S.batch_job_id), None)
                if job and S.proc.poll() is not None:
                    # Pipeline finished
                    ret = S.proc.returncode
                    if ret == 0:
                        job["done"] += 1
                        job["current_video"] = ""
                        if job["done"] >= job["total"]:
                            job["status"] = "done"
                        else:
                            job["status"] = "pending"
                    else:
                        job["status"] = "failed"
                        job["error"] = f"Pipeline exited with code {ret}"
                    save_batch_jobs(jobs)
                    S.proc = None
                    S.batch_job_id = None
                    S.log(f"batch job {S.batch_job_id or 'unknown'} pipeline finished (exit {ret})")
                time.sleep(5)
                continue

            # Find next pending job
            next_job = None
            for j in active:
                if j["status"] == "pending":
                    next_job = j
                    break

            if next_job:
                ch = get_channel(next_job["channel_id"])
                if not ch:
                    next_job["status"] = "failed"
                    next_job["error"] = "Channel not found"
                    save_batch_jobs(jobs)
                    continue

                # Check daily limit
                today_key = _today_key(next_job["channel_id"])
                uploaded = daily_counts.get(today_key, 0)
                if uploaded >= next_job["daily_limit"]:
                    next_job["status"] = "paused"
                    next_job["error"] = f"Daily limit reached ({next_job['daily_limit']}/{next_job['daily_limit']})"
                    save_batch_jobs(jobs)
                    time.sleep(60)
                    continue

                # Start pipeline
                next_job["status"] = "running"
                folder = datetime.now().strftime("%Y-%m-%d") + f"_batch_{next_job['job_id']}_{next_job['done']}"
                next_job["current_video"] = f"Generating video {next_job['done'] + 1}/{next_job['total']}..."
                save_batch_jobs(jobs)
                S.batch_job_id = next_job["job_id"]

                cmd = [sys.executable, "-u", str(ROOT / "pipeline.py"),
                       "--channel", next_job["channel_id"], "--date", folder]
                if next_job["scenes"] > 0:
                    cmd.extend(["--scenes", str(next_job["scenes"])])
                if next_job["voice"]:
                    cmd.extend(["--voice", next_job["voice"]])
                if next_job["instruction"]:
                    cmd.extend(["--custom-instruction", next_job["instruction"]])

                env = os.environ.copy()
                env.pop("GEMINI_KEYS", None)
                S.proc = subprocess.Popen(cmd, cwd=str(ROOT), env=env,
                                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                S.log(f"batch job {next_job['job_id']}: starting pipeline for video {next_job['done'] + 1}")
                for line in S.proc.stdout:
                    line = line.rstrip()
                    if line and "HTTPS proxies" not in line:
                        S.log(f"      {line}")
            else:
                time.sleep(5)
        except Exception as e:
            S.log(f"batch worker error: {e}")
            time.sleep(10)


# Initialize batch_job_id tracking
S.batch_job_id = None


@app.get("/api/videos")
def videos():
    uploads = load_json(UPLOADS_FILE, {})
    pending = load_pending_uploads()
    out = []
    if OUT.exists():
        for d in sorted(OUT.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
            if not d.is_dir():
                continue
            meta = load_json(d / "metadata.json", {})
            if not meta:
                continue
            up = uploads.get(d.name) or {}
            ch = get_channel(meta.get("channel_id") or "")
            yt_id = up.get("youtube_id")
            is_pending = d.name in pending
            # Get upload time from uploads.json (stored as uploaded_at) or scheduled time from pending_uploads
            upload_time = up.get("uploaded_at")
            scheduled_time = None
            if is_pending and d.name in pending:
                scheduled_time = pending[d.name].get("upload_at")
            # Get channel type for video type indicator
            ch_type = (ch or {}).get("type", "shorts")
            out.append({
                "date": d.name,
                "title": meta.get("title", d.name),
                "topic": meta.get("topic", ""),
                "duration": meta.get("duration_sec"),
                "made_for": meta.get("channel_name") or (ch or {}).get("name"),
                "uploaded": bool(yt_id),
                "pending_upload": is_pending,
                "offline": bool(up.get("offline")),
                "channel": up.get("channel"),
                "youtube_id": yt_id,
                "youtube_url": f"https://youtu.be/{yt_id}" if yt_id else None,
                "images": meta.get("image_sources"),
                "upload_time": upload_time,
                "scheduled_time": scheduled_time,
                "channel_type": ch_type,
            })
    return {"videos": out}


@app.post("/api/upload")
def upload_now():
    S.last_upload_error = ""
    uploaded = upload_pending()
    return {"ok": not S.last_upload_error, "uploaded": uploaded, "error": S.last_upload_error}


@app.post("/api/upload/{folder}")
def upload_one_now(folder: str):
    """Upload a specific pending video immediately."""
    import re
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", folder):
        return {"ok": False, "error": "invalid folder name"}
    path = OUT / folder
    if not (path / "final.mp4").exists():
        return {"ok": False, "error": "video file not found"}
    result = upload_one(path)
    if result not in (None, False, "offline", "failed"):
        # Remove from pending uploads
        pending = load_pending_uploads()
        pending.pop(folder, None)
        save_pending_uploads(pending)
        # Increment today's count for the channel
        meta = load_json(path / "metadata.json", {})
        cid = meta.get("channel_id")
        if cid:
            _inc_today_count(cid)
        return {"ok": True, "youtube_id": result, "title": meta.get("title", folder)}
    return {"ok": False, "error": S.last_upload_error or "upload failed or already uploaded"}


class UploadTo(BaseModel):
    channel_id: str


@app.post("/api/videos/{day}/upload")
def upload_video_to(day: str, u: UploadTo):
    d = OUT / day
    if not d.is_dir() or "/" in day or ".." in day:
        return {"ok": False, "error": "video not found"}
    # If no channel_id provided, use the video's original channel from metadata
    if not u.channel_id:
        meta = load_json(d / "metadata.json", {})
        cid = meta.get("channel_id", "")
        if cid:
            ch = get_channel(cid)
            if ch and is_connected(ch):
                return _do_upload_one(d, cid)
        # Fallback: use first connected channel
        for ch in load_channels():
            if is_connected(ch):
                return _do_upload_one(d, ch["id"])
        return {"ok": False, "error": "no connected YouTube channel found"}
    ch = get_channel(u.channel_id)
    if not ch or not is_connected(ch):
        return {"ok": False, "error": "that channel isn't signed in to YouTube"}
    return _do_upload_one(d, u.channel_id)


def _do_upload_one(d, cid):
    """Upload a single video folder to YouTube via the given channel."""
    res = upload_one(d, force_channel=cid)
    if res in (None, False, "offline", "failed"):
        return {"ok": False, "error": S.last_upload_error or "upload failed or already uploaded — see the log"}
    # Remove from pending uploads
    pending = load_pending_uploads()
    pending.pop(d.name, None)
    save_pending_uploads(pending)
    # Increment today's count
    meta = load_json(d / "metadata.json", {})
    if cid:
        _inc_today_count(cid)
    return {"ok": True, "youtube_id": res, "title": meta.get("title", d.name)}


@app.get("/api/video/{day}")
def video_file(day: str):
    p = OUT / day / "final.mp4"
    if "/" in day or ".." in day or not p.exists():
        return {"error": "not found"}
    return FileResponse(p, media_type="video/mp4", filename=f"short_{day}.mp4")


# ---------------------------------------------------------------- setup wizard
@app.get("/api/setup")
def setup_status():
    chs = load_channels()
    return {
        "setup_done": load_json(ROOT / "setup_done.json", False),
        "gemini": has_script_key(),
        "youtube": any(is_connected(ch) for ch in chs),
        "youtube_secret": CLIENT_SECRET.exists(),
        "channels": len(chs),
    }


@app.post("/api/setup_done")
def mark_setup_done():
    save_json(ROOT / "setup_done.json", True)
    S.log("setup closed — everything can be changed later in the panel")
    return {"ok": True}


class SecretIn(BaseModel):
    content: str


@app.post("/api/youtube/secret")
def youtube_secret(s: SecretIn):
    try:
        data = json.loads(s.content)
    except json.JSONDecodeError:
        return {"ok": False, "error": "that file isn't valid JSON"}
    if "installed" not in data and "web" not in data:
        return {"ok": False, "error": "that doesn't look like a Google OAuth client_secret.json"}
    if "web" in data:   # Web application client → automatic sign-in on the VPS
        CLIENT_SECRET_WEB.write_text(s.content)
        os.chmod(CLIENT_SECRET_WEB, 0o600)
        S.log("Web OAuth client saved — YouTube sign-in now returns to this site automatically")
        if CLIENT_SECRET.exists():
            return {"ok": True}
    CLIENT_SECRET.write_text(s.content)
    S.log("client_secret.json uploaded (one file is shared by all channels)")
    return {"ok": True}


@app.get("/api/usage")
def usage():
    today = datetime.now().date().isoformat()
    rows = [u for u in load_json(ROOT / "usage.json", []) if u.get("date") == today]
    per_key = {}
    for u in rows:
        k = u.get("key", "?")
        if k.startswith("key "):          # old rows were Gemini-only
            k = "gemini " + k
        d = per_key.setdefault(k, {"requests": 0, "errors": 0, "last_error": ""})
        d["requests"] += 1
        if not u.get("ok"):
            d["errors"] += 1
            d["last_error"] = u.get("error", "")
    uploads = load_json(UPLOADS_FILE, {})
    uploads_today = sum(1 for v in uploads.values() if (v.get("uploaded_at") or "")[:10] == today)
    return {
        "date": today,
        "api": {"requests_today": len(rows), "errors_today": sum(1 for u in rows if not u.get("ok")),
                "per_key": per_key, "keys_total": len(all_keys())},
        "youtube": {"uploads_today": uploads_today,
                    "estimated_daily_limit": 6},  # per Google Cloud project (10k units / 1600 per upload)
        "last_outcome": S.last_outcome,
    }


def _diagnostic_output(check):
    if check == "all":
        return "\n\n".join(_diagnostic_output(item) for item in ("status", "errors", "safety", "storage"))

    with S.lock:
        recent_logs = list(S.logs[-300:])
        running = S.running
        queued = len(S.queue)
        last_outcome = S.last_outcome
        last_upload_error = S.last_upload_error

    if check == "status":
        pending = load_pending_uploads()
        pending_count = len(pending) if isinstance(pending, dict) else 0
        outcome = _safe_log_text(str(last_outcome or "not run"))[:240]
        upload_error = _safe_log_text(str(last_upload_error or "none"))[:240]
        return "\n".join((
            "App status",
            f"App: {'RUNNING' if running else 'IDLE'}",
            f"Queue: {queued}",
            f"Last outcome: {outcome}",
            f"Pending uploads: {pending_count}",
            f"Last upload error: {upload_error}",
            "Log window: recent messages from this app process (up to 300).",
        ))
    if check == "errors":
        markers = ("error", "failed", "failure", "traceback", "exception", "invalid_grant")
        matches = [line for line in recent_logs if any(marker in line.casefold() for marker in markers)][-40:]
        output = "Recent generation/upload errors (current app session):\n"
        return output + ("\n".join(_safe_log_text(line) for line in matches)
                         if matches else "No recent error entries found.")
    if check == "safety":
        matches = [line for line in recent_logs if "nudity check" in line.casefold()][-60:]
        output = "Nudity-check report (current app session):\n"
        return output + ("\n".join(_safe_log_text(line) for line in matches)
                         if matches else "No nudity checks are in the current session log. Start a generation to see new scan results.")

    usage = shutil.disk_usage(ROOT)
    free_gb = usage.free / (1024 ** 3)
    output = "Storage check\n"
    output += (f"Available space: {free_gb:.1f} GB\n"
               f"Used: {usage.used / (1024 ** 3):.1f} GB of {usage.total / (1024 ** 3):.1f} GB")
    if free_gb < 2:
        output += "\nWarning: less than 2 GB remains available."
    return output


@app.get("/api/diagnostics/{check}")
def diagnostics(check: str):
    if check not in {"status", "errors", "safety", "storage", "all"}:
        return {"ok": False, "error": "unknown diagnostic check"}
    return {"ok": True, "output": _diagnostic_output(check)}


@app.get("/api/logs")
def logs():
    with S.lock:
        return {"logs": S.logs[-120:]}


app.mount("/static", StaticFiles(directory=str(STATIC), html=False), name="static")


@app.on_event("startup")
def _start():
    migrate()
    recover_interrupted_clip_jobs()
    # Restore persisted queue from disk
    saved = load_queue()
    if saved:
        # Restore only regular video channels; clipping has its own persistent queue.
        existing = {ch["id"] for ch in load_channels()
                    if ch.get("enabled") and ch.get("type") != "clipping"}
        S.queue = [(cid, trig) for cid, trig in saved if cid in existing]
        save_queue()
        S.log(f"restored {len(S.queue)} items from saved queue")
    # Reset stale schedule entries so generation starts immediately on fresh boot
    nr = next_runs()
    now = time.time()
    changed = False
    for cid in list(nr.keys()):
        ch = get_channel(cid)
        if not ch or not ch.get("enabled"):
            nr.pop(cid, None)
            changed = True
        elif nr[cid] > now + 86400:
            # Stale future entry (>24h ahead) — reset to now so generation starts
            nr[cid] = now
            changed = True
    if changed:
        save_json(SCHEDULE_FILE, nr)
        S.log("reset stale schedule entries — generation will start immediately")
    restore_clip_queue()
    migrate_legacy_clip_uploads()
    threading.Thread(target=worker_loop, daemon=True).start()
    threading.Thread(target=scheduler_loop, daemon=True).start()
    threading.Thread(target=batch_worker_loop, daemon=True).start()
    threading.Thread(target=clip_worker_loop, daemon=True).start()
    threading.Thread(target=clip_auto_scheduler_loop, daemon=True).start()
    threading.Thread(target=clip_upload_scheduler_loop, daemon=True).start()
    S.log("studio backend started" + (" (login required)" if AUTH_HASH else " — open http://localhost:8000"))


# ---------------------------------------------------------------------------
# Clipping Story Endpoints
# ---------------------------------------------------------------------------

CLIP_JOBS_FILE = ROOT / "clip_jobs.json"
CLIP_JOBS_LOCK = threading.Lock()
CLIP_QUEUE_FILE = ROOT / "clip_queue.json"
CLIP_QUEUE_LOCK = threading.Lock()
CLIP_RETRY_LOCK = threading.Lock()
CLIP_LOG_FILE = ROOT / "clip_logs.json"
CLIP_LOG_LOCK = threading.Lock()
CLIP_PENDING_FILE = ROOT / "clip_pending_uploads.json"
CLIP_PENDING_LOCK = threading.Lock()
CLIP_COOKIES_FILE = ROOT / "youtube_cookies.txt"
MAX_CLIP_COOKIES_SIZE = 2 * 1024 * 1024
CLIP_SOURCE_DIR = ROOT / "clip_source_files"
CLIP_SOURCE_UPLOADS_DIR = ROOT / "clip_source_uploads"
CLIP_SOURCE_UPLOAD_LOCK = threading.Lock()
CLIP_SOURCE_CHUNK_SIZE = 512 * 1024
MAX_CLIP_SOURCE_SIZE = 2 * 1024 * 1024 * 1024
MAX_CLIP_SOURCE_STORAGE = 20 * 1024 * 1024 * 1024
CLIP_SOURCE_EXTENSIONS = {".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi", ".mpeg", ".mpg"}


def _clip_source_path(source_file_id):
    if not re.fullmatch(r"[a-f0-9]{32}", str(source_file_id or "")):
        return None
    metadata = load_json(CLIP_SOURCE_DIR / f"{source_file_id}.json", {})
    extension = str(metadata.get("extension") or "").lower()
    if extension not in CLIP_SOURCE_EXTENSIONS:
        return None
    source_path = CLIP_SOURCE_DIR / f"{source_file_id}{extension}"
    return source_path if source_path.is_file() else None


def _clip_source_reference(source):
    file_id = str(source.get("source_file_id") or "")
    if file_id and _clip_source_path(file_id):
        return f"uploaded://{file_id}"
    return str(source.get("url") or "").strip()


def _clip_source_label(source):
    if source.get("source_file_id"):
        metadata = load_json(CLIP_SOURCE_DIR / f"{source['source_file_id']}.json", {})
        return str(source.get("source_file_name") or metadata.get("filename") or "Uploaded video")
    return str(source.get("url") or "")


def _clip_source_storage_usage():
    total = sum(path.stat().st_size for path in CLIP_SOURCE_DIR.glob("*") if path.is_file())
    for manifest_path in CLIP_SOURCE_UPLOADS_DIR.glob("*/manifest.json"):
        if time.time() - manifest_path.stat().st_mtime > 24 * 60 * 60:
            shutil.rmtree(manifest_path.parent, ignore_errors=True)
            continue
        total += int(load_json(manifest_path, {}).get("size", 0) or 0)
    return total


def _save_uploaded_clip_source(channel_id, source_id, file_id, filename, num_clips, effects=None):
    channels = load_channels()
    channel = next((item for item in channels if item.get("id") == channel_id), None)
    if not channel or channel.get("type") != "clipping":
        return False
    sources = normalize_clip_sources(channel.get("clip_sources", []))
    source = next((item for item in sources if item.get("id") == source_id), None)
    if source is None:
        source = {"id": source_id, "queued_key": ""}
        sources.append(source)
    source.update({
        "url": "",
        "source_file_id": file_id,
        "source_file_name": filename,
        "num_clips": max(1, min(20, int(num_clips))),
        **(effects or {}),
    })
    channel["clip_sources"] = normalize_clip_sources(sources)
    save_channels(channels)
    return True


def load_clip_jobs():
    with CLIP_JOBS_LOCK:
        return load_json(CLIP_JOBS_FILE, {})


def save_clip_jobs(jobs):
    with CLIP_JOBS_LOCK:
        save_json(CLIP_JOBS_FILE, jobs)


def load_clip_queue():
    with CLIP_QUEUE_LOCK:
        return load_json(CLIP_QUEUE_FILE, [])


def save_clip_queue(queue):
    with CLIP_QUEUE_LOCK:
        save_json(CLIP_QUEUE_FILE, queue)


def _enqueue_clip_job_id(job_id):
    with CLIP_QUEUE_LOCK:
        queue = load_json(CLIP_QUEUE_FILE, [])
        if job_id not in queue:
            queue.append(job_id)
            save_json(CLIP_QUEUE_FILE, queue)


def load_clip_pending_uploads():
    with CLIP_PENDING_LOCK:
        return load_json(CLIP_PENDING_FILE, {})


def save_clip_pending_uploads(pending):
    with CLIP_PENDING_LOCK:
        save_json(CLIP_PENDING_FILE, pending)


def _update_clip_jobs(update):
    """Apply one read-modify-write operation to the persisted clipping jobs."""
    with CLIP_JOBS_LOCK:
        jobs = load_json(CLIP_JOBS_FILE, {})
        if update(jobs):
            save_json(CLIP_JOBS_FILE, jobs)
        return jobs


def _persist_clip_job(job_id, job_data):
    snapshot = dict(job_data)

    def update(jobs):
        jobs[job_id] = snapshot
        return True

    _update_clip_jobs(update)


def recover_interrupted_clip_jobs():
    """Mark jobs left active by a process restart so they don't appear stuck forever."""
    interrupted = []

    def update(jobs):
        now = time.time()
        for job in jobs.values():
            if job.get("status") not in ("queued", "done", "error"):
                job["status"] = "error"
                job["message"] = "Interrupted by server restart. Start this clipping job again."
                job["progress_stage"] = "error"
                job["updated_at"] = now
                job["completed_at"] = now
                interrupted.append(job.get("id", "unknown"))
        return bool(interrupted)

    _update_clip_jobs(update)
    if interrupted:
        _clip_log(f"Marked {len(interrupted)} interrupted clipping job(s) after restart")


def restore_clip_queue():
    jobs = load_clip_jobs()
    queued = sorted(
        (job for job in jobs.values() if job.get("status") == "queued"),
        key=lambda job: job.get("created_at", 0),
    )
    save_clip_queue([job["id"] for job in queued if job.get("id")])
    if queued:
        _clip_log(f"Restored {len(queued)} queued clipping job(s) after restart")


def migrate_legacy_clip_uploads():
    """Move legacy clip-upload records out of the Shorts/Long Video upload queue."""
    legacy = load_pending_uploads()
    clip_pending = load_clip_pending_uploads()
    moved = False
    for key, info in list(legacy.items()):
        if info.get("is_clip") or info.get("clip_path"):
            clip_pending.setdefault(key, info)
            del legacy[key]
            moved = True
    if moved:
        save_clip_pending_uploads(clip_pending)
        save_pending_uploads(legacy)
        _clip_log("Migrated legacy clipping uploads into the separate clipping upload queue")


class ClipJobIn(BaseModel):
    urls: list[str] = []       # multiple video URLs
    url: str = ""              # single URL (legacy)
    source_file_id: str = ""   # previously uploaded local source
    num_clips: int = 5
    clip_duration: int = 60
    language: str = ""
    channel_id: str = ""       # target channel for upload
    source_id: str = ""
    upload_mode: str = "schedule"  # "save", "now", or "schedule"
    auto_reframe: bool = False
    voice_style: str = "original"
    music_track: str = ""
    transition_effect: str = "none"


class ClipSourceUploadIn(BaseModel):
    channel_id: str
    source_id: str
    filename: str
    size: int


def _clip_upload_manifest(upload_id):
    if not re.fullmatch(r"[a-f0-9]{32}", str(upload_id or "")):
        return None, None
    upload_dir = CLIP_SOURCE_UPLOADS_DIR / upload_id
    manifest_path = upload_dir / "manifest.json"
    manifest = load_json(manifest_path, {})
    return (upload_dir, manifest) if manifest else (None, None)


@app.post("/api/clipping/source-upload/start")
def start_clip_source_upload(upload: ClipSourceUploadIn):
    channel = get_channel(upload.channel_id)
    if not channel or channel.get("type") != "clipping":
        return {"ok": False, "error": "select a valid clipping channel"}
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,120}", upload.source_id or ""):
        return {"ok": False, "error": "invalid clipping source id"}
    filename = (upload.filename or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    extension = Path(filename).suffix.lower()
    if not filename or extension not in CLIP_SOURCE_EXTENSIONS:
        return {"ok": False, "error": "upload a supported video file (MP4, MOV, MKV, WebM, AVI, or MPEG)"}
    if upload.size < 1 or upload.size > MAX_CLIP_SOURCE_SIZE:
        return {"ok": False, "error": "video file must be between 1 byte and 2 GB"}
    with CLIP_SOURCE_UPLOAD_LOCK:
        if _clip_source_storage_usage() + upload.size > MAX_CLIP_SOURCE_STORAGE:
            return {"ok": False, "error": "Clipping source storage is full (20 GB maximum); remove unused uploaded sources first."}
        upload_id = uuid.uuid4().hex
        chunk_count = math.ceil(upload.size / CLIP_SOURCE_CHUNK_SIZE)
        CLIP_SOURCE_UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
        CLIP_SOURCE_UPLOADS_DIR.chmod(0o700)
        upload_dir = CLIP_SOURCE_UPLOADS_DIR / upload_id
        upload_dir.mkdir(mode=0o700)
        manifest = {
            "upload_id": upload_id,
            "filename": filename[:200],
            "extension": extension,
            "size": upload.size,
            "chunk_size": CLIP_SOURCE_CHUNK_SIZE,
            "chunk_count": chunk_count,
            "channel_id": upload.channel_id,
            "source_id": upload.source_id,
        }
        save_json(upload_dir / "manifest.json", manifest)
        (upload_dir / "manifest.json").chmod(0o600)
    return {
        "ok": True,
        "upload_id": upload_id,
        "chunk_size": CLIP_SOURCE_CHUNK_SIZE,
        "chunk_count": chunk_count,
    }


@app.post("/api/clipping/source-upload/{upload_id}/chunk/{chunk_index}")
async def upload_clip_source_chunk(upload_id: str, chunk_index: int, file: UploadFile = File(...)):
    upload_dir, manifest = _clip_upload_manifest(upload_id)
    if not manifest:
        return {"ok": False, "error": "upload session expired or not found; start the upload again"}
    if chunk_index < 0 or chunk_index >= manifest["chunk_count"]:
        return {"ok": False, "error": "invalid upload chunk number"}
    expected_size = min(
        manifest["chunk_size"],
        manifest["size"] - chunk_index * manifest["chunk_size"],
    )
    content = await file.read(expected_size + 1)
    await file.close()
    if len(content) != expected_size:
        return {"ok": False, "error": "upload chunk size did not match; retry this upload"}

    part_path = upload_dir / f"{chunk_index:08d}.part"
    temp_path = upload_dir / f"{chunk_index:08d}.part.tmp"
    temp_path.write_bytes(content)
    temp_path.chmod(0o600)
    temp_path.replace(part_path)
    (upload_dir / "manifest.json").touch()
    return {"ok": True, "chunk_index": chunk_index}


@app.post("/api/clipping/source-upload/{upload_id}/complete")
def complete_clip_source_upload(upload_id: str):
    upload_dir, manifest = _clip_upload_manifest(upload_id)
    if not manifest:
        source_path = _clip_source_path(upload_id)
        if source_path:
            metadata = load_json(CLIP_SOURCE_DIR / f"{upload_id}.json", {})
            return {"ok": True, "source_file_id": upload_id,
                    "filename": metadata.get("filename", source_path.name)}
        return {"ok": False, "error": "upload session expired or not found; start the upload again"}

    parts = [upload_dir / f"{index:08d}.part" for index in range(manifest["chunk_count"])]
    if any(not part.is_file() for part in parts):
        return {"ok": False, "error": "some upload chunks are missing; retry the upload"}

    CLIP_SOURCE_DIR.mkdir(parents=True, exist_ok=True)
    CLIP_SOURCE_DIR.chmod(0o700)
    source_path = CLIP_SOURCE_DIR / f"{upload_id}{manifest['extension']}"
    temp_path = source_path.with_name(source_path.name + ".tmp")
    written = 0
    try:
        with temp_path.open("wb") as destination:
            for part in parts:
                with part.open("rb") as chunk:
                    shutil.copyfileobj(chunk, destination, length=1024 * 1024)
                written += part.stat().st_size
        if written != manifest["size"]:
            raise OSError("uploaded file size did not match the declared size")
        temp_path.chmod(0o600)
        temp_path.replace(source_path)
        metadata_path = CLIP_SOURCE_DIR / f"{upload_id}.json"
        save_json(metadata_path, {
            "source_file_id": upload_id,
            "filename": manifest["filename"],
            "extension": manifest["extension"],
            "size": written,
            "uploaded_at": time.time(),
        })
        metadata_path.chmod(0o600)
    except OSError as error:
        temp_path.unlink(missing_ok=True)
        return {"ok": False, "error": f"could not assemble uploaded video: {error}"}
    finally:
        shutil.rmtree(upload_dir, ignore_errors=True)

    S.log(f"Clipping source file uploaded: {manifest['filename']}")
    return {"ok": True, "source_file_id": upload_id, "filename": manifest["filename"]}


@app.delete("/api/clipping/source-upload/{upload_id}")
def cancel_clip_source_upload(upload_id: str):
    upload_dir, manifest = _clip_upload_manifest(upload_id)
    if not manifest:
        return {"ok": False, "error": "upload session expired or not found"}
    shutil.rmtree(upload_dir, ignore_errors=True)
    return {"ok": True, "message": "Incomplete upload removed."}


@app.delete("/api/clipping/sources/{source_file_id}")
def delete_clipping_source(source_file_id: str):
    source_path = _clip_source_path(source_file_id)
    if not source_path:
        return {"ok": False, "error": "uploaded source file not found"}
    active_statuses = {
        "queued", "starting", "downloading", "downloaded", "transcribing",
        "transcribed", "analyzing", "analyzed", "clipping",
    }
    source_ref = f"uploaded://{source_file_id}"
    if any(source_ref in job.get("urls", []) and job.get("status") in active_statuses
           for job in load_clip_jobs().values()):
        return {"ok": False, "error": "this source is currently queued or being clipped; remove it after the job finishes"}

    channels = load_channels()
    changed = False
    for channel in channels:
        sources = normalize_clip_sources(channel.get("clip_sources", []))
        channel_changed = False
        for source in sources:
            if source.get("source_file_id") == source_file_id:
                source["source_file_id"] = ""
                source["source_file_name"] = ""
                changed = True
                channel_changed = True
        if channel_changed:
            channel["clip_sources"] = sources
    if changed:
        save_channels(channels)
    source_path.unlink(missing_ok=True)
    (CLIP_SOURCE_DIR / f"{source_file_id}.json").unlink(missing_ok=True)
    S.log(f"Clipping source file removed: {source_path.name}")
    return {"ok": True, "message": "Uploaded source removed."}


def _clip_log(message):
    with CLIP_LOG_LOCK:
        logs = load_json(CLIP_LOG_FILE, [])
        if not isinstance(logs, list):
            logs = []
        logs.append({"time": time.time(), "message": str(message)[:1200]})
        save_json(CLIP_LOG_FILE, logs[-500:])
    sys.stderr.write(f"{message}\n")
    sys.stderr.flush()


def _clip_source_key(channel_id, source):
    source_text = "\0".join((channel_id, str(source.get("id", "")),
                              str(source.get("url", "")),
                              str(source.get("source_file_id", "")),
                              str(source.get("num_clips", 5)),
                              str(source.get("clip_duration", 60)),
                              str(bool(source.get("auto_reframe", False))),
                              str(source.get("voice_style", "original")),
                              str(source.get("music_track", "")),
                              str(source.get("transition_effect", "none"))))
    return hashlib.sha256(source_text.encode("utf-8")).hexdigest()


def _create_clip_job(urls, num_clips, clip_duration, language, channel_id,
                     upload_mode="schedule", source_id="", auto_source_key="", source_labels=None,
                     auto_reframe=False, voice_style="original", music_track="",
                     transition_effect="none"):
    job_id = uuid.uuid4().hex[:8]
    now = time.time()
    job_data = {
        "id": job_id,
        "urls": urls,
        "url": urls[0] if len(urls) == 1 else "",
        "source_labels": source_labels or list(urls),
        "num_clips": num_clips,
        "clip_duration": clip_duration,
        "language": language,
        "channel_id": channel_id,
        "source_id": source_id,
        "auto_source_key": auto_source_key,
        "upload_mode": upload_mode,
        "auto_reframe": bool(auto_reframe),
        "voice_style": voice_style,
        "music_track": music_track,
        "transition_effect": transition_effect,
        "status": "queued",
        "message": "Waiting in the clipping queue",
        "progress_percent": 0,
        "progress_stage": "queued",
        "video_index": 1,
        "video_count": len(urls),
        "clip_current": None,
        "clip_total": None,
        "errors": [],
        "clips": [],
        "created_at": now,
        "updated_at": now,
    }
    _persist_clip_job(job_id, job_data)
    _enqueue_clip_job_id(job_id)
    _clip_log(f"[clipping {job_id}] Added to separate clipping queue ({len(urls)} source video(s))")
    return job_data


def _dequeue_clip_job():
    with CLIP_QUEUE_LOCK:
        queue = load_json(CLIP_QUEUE_FILE, [])
        jobs = load_clip_jobs()
        while queue:
            job_id = queue.pop(0)
            job = jobs.get(job_id)
            if job and job.get("status") == "queued":
                save_json(CLIP_QUEUE_FILE, queue)
                return job
        save_json(CLIP_QUEUE_FILE, queue)
    return None


def clip_worker_loop():
    """Process clipping jobs sequentially on their own persistent queue."""
    while True:
        try:
            job = _dequeue_clip_job()
            if not job:
                time.sleep(2)
                continue
            job["status"] = "starting"
            job["progress_stage"] = "starting"
            job["message"] = "Starting clipping worker..."
            job["updated_at"] = time.time()
            _persist_clip_job(job["id"], job)
            _clip_worker(
                job["id"], job.get("urls", []), job.get("num_clips", 5),
                job.get("clip_duration", 60), job.get("language", ""),
                job.get("channel_id", ""), job, job.get("upload_mode", "schedule"),
            )
        except Exception as e:
            _clip_log(f"[clipping] Queue worker error: {e}")
            time.sleep(2)


def clip_auto_scheduler_loop():
    """Queue every saved, enabled clipping source once, without using the regular scheduler."""
    while True:
        try:
            queue_saved_clip_sources_once()
        except Exception as e:
            _clip_log(f"[clipping] Auto-scheduler error: {e}")
        time.sleep(15)


def queue_saved_clip_sources_once():
    jobs = load_clip_jobs()
    known_sources = {job.get("auto_source_key") for job in jobs.values()
                     if job.get("auto_source_key")}
    queued = 0
    channels = load_channels()
    for channel in channels:
        if channel.get("type") != "clipping" or not channel.get("enabled"):
            continue
        clip_duration = int(channel.get("clip_duration", 60) or 60)
        sources = normalize_clip_sources(channel.get("clip_sources", []))
        for source in sources:
            source_ref = _clip_source_reference(source)
            if not source_ref:
                continue
            source_key = _clip_source_key(channel["id"], {
                **source, "clip_duration": clip_duration,
            })
            if source_key in known_sources or source.get("queued_key") == source_key:
                continue
            job = _create_clip_job(
                [source_ref], source["num_clips"], clip_duration, "",
                channel["id"], "schedule", source["id"], source_key,
                [_clip_source_label(source)], source.get("auto_reframe", False),
                source.get("voice_style", "original"), source.get("music_track", ""),
                source.get("transition_effect", "none"),
            )
            jobs[job["id"]] = job
            known_sources.add(source_key)
            source["queued_key"] = source_key
            queued += 1
        channel["clip_sources"] = sources
    if queued:
        save_channels(channels)
    return queued


def _clip_worker(job_id, urls, num_clips, clip_duration, language, channel_id, job_data, upload_mode="schedule"):
    """Background worker for clipping jobs — processes multiple URLs."""
    try:
        stage_progress = {
            "starting": 0,
            "downloading": 5,
            "downloaded": 20,
            "transcribing": 25,
            "transcribed": 50,
            "analyzing": 55,
            "analyzed": 65,
            "clipping": 65,
            "reframing": 65,
            "done": 100,
        }

        def progress(status, msg, video_index=0, clip_current=None, clip_total=None,
                     stage_percent=None):
            stage_pct = stage_progress.get(status, 0)
            if status == "downloading" and stage_percent is not None:
                stage_pct = 5 + 15 * max(0, min(100, stage_percent)) / 100
            elif status == "clipping" and clip_current and clip_total:
                stage_pct = 65 + 30 * clip_current / clip_total
            overall_pct = round(((video_index + stage_pct / 100) / max(1, len(urls))) * 100)
            with S.lock:
                job_data["status"] = status
                job_data["message"] = msg
                job_data["updated_at"] = time.time()
                job_data["progress_percent"] = overall_pct
                job_data["progress_stage"] = status
                job_data["video_index"] = video_index + 1
                job_data["video_count"] = len(urls)
                job_data["clip_current"] = clip_current
                job_data["clip_total"] = clip_total
            _persist_clip_job(job_id, job_data)
            _clip_log(f"[clipping {job_id}] {msg}")

        from clipping_pipeline import process_video
        from pipeline import llm_json as pipeline_llm_json

        cfg = load_config()
        output_dir = str(ROOT / "output")
        all_clips = []
        source_errors = []

        # Process each URL or uploaded file separately.
        source_labels = job_data.get("source_labels", [])
        for idx, source_ref in enumerate(urls):
            source_label = source_labels[idx] if idx < len(source_labels) else source_ref
            source_input = source_ref
            if source_ref.startswith("uploaded://"):
                source_path = _clip_source_path(source_ref.removeprefix("uploaded://"))
                if not source_path:
                    source_errors.append({
                        "video_index": idx + 1,
                        "url": source_label,
                        "message": "Uploaded source file is missing; upload it again.",
                    })
                    progress("error", f"Uploaded source missing: {source_label}", idx)
                    continue
                source_input = str(source_path)
                progress("downloading", f"[{idx+1}/{len(urls)}] Preparing uploaded file: {source_label}", idx)
            else:
                progress("downloading", f"[{idx+1}/{len(urls)}] Downloading video...", idx)

            def video_progress(status, msg, clip_current=None, clip_total=None,
                               stage_percent=None):
                progress(status, f"[{idx+1}/{len(urls)}] {msg}", idx,
                         clip_current, clip_total, stage_percent)

            try:
                music_path = _clip_music_path(job_data.get("music_track", ""))
                if job_data.get("music_track") and not music_path:
                    raise RuntimeError("The selected clipping music track was removed from the music library")
                clips = process_video(
                    source_input, output_dir, num_clips, clip_duration,
                    language or None,
                    llm_json=lambda prompt, check=None: pipeline_llm_json(cfg, prompt, check=check),
                    progress_cb=video_progress,
                    cookies_file=str(CLIP_COOKIES_FILE) if CLIP_COOKIES_FILE.is_file() else None,
                    auto_reframe=job_data.get("auto_reframe", False),
                    voice_style=job_data.get("voice_style", "original"),
                    music_path=music_path,
                    transition_effect=job_data.get("transition_effect", "none"),
                )
                for c in clips:
                    c["source_url"] = source_label
                    c["video_index"] = idx
                all_clips.extend(clips)
            except Exception as e:
                error_message = str(e)[:800]
                source_errors.append({
                    "video_index": idx + 1,
                    "url": source_label,
                    "message": error_message,
                })
                _clip_log(f"[clipping {job_id}] Video {idx+1} failed: {error_message}")
                progress("error", f"Video {idx+1} failed: {error_message}", idx)

        # Save all clips info
        clip_info = []
        for c in all_clips:
            clip_info.append({
                "path": c["path"],
                "title": c["title"],
                "start": c["start"],
                "end": c["end"],
                "score": c.get("score", 0),
                "source_url": c.get("source_url", ""),
                "video_index": c.get("video_index", 0),
                "created_at": time.time(),
                "uploaded": False,
                "upload_time": None,
                "scheduled_time": None,
            })

        with S.lock:
            job_data["status"] = "done" if clip_info else "error"
            if clip_info:
                job_data["message"] = f"Created {len(clip_info)} clips from {len(urls)} video(s)"
                if source_errors:
                    job_data["message"] += f"; {len(source_errors)} source failure(s): {source_errors[0]['message']}"
            else:
                details = "; ".join(error["message"] for error in source_errors)
                job_data["message"] = f"No clips created. {details or 'No usable source video was returned.'}"
            job_data["clips"] = clip_info
            job_data["errors"] = source_errors
            job_data["progress_percent"] = 100 if clip_info else job_data.get("progress_percent", 0)
            job_data["progress_stage"] = "done" if clip_info else "error"
            job_data["clip_current"] = None
            job_data["clip_total"] = None
            job_data["completed_at"] = time.time()

        _persist_clip_job(job_id, job_data)
        _clip_log(f"[clipping {job_id}] Done: {len(clip_info)} clips from {len(urls)} videos")

        # Schedule or upload clips based on upload_mode
        if channel_id and clip_info:
            if upload_mode == "save":
                _clip_log(f"[clipping {job_id}] Save only — {len(clip_info)} clips saved locally")
            elif upload_mode == "now":
                _upload_clips_now(channel_id, clip_info)
            elif upload_mode == "schedule":
                try:
                    _schedule_clip_uploads(channel_id, clip_info, job_id=job_id)
                    _persist_clip_job(job_id, job_data)
                except Exception as e:
                    job_data["upload_schedule_error"] = str(e)[:500]
                    job_data["message"] += f"; scheduling failed: {str(e)[:300]}"
                    _persist_clip_job(job_id, job_data)
                    _clip_log(f"[clipping {job_id}] Upload scheduling failed: {e}")

    except Exception as e:
        with S.lock:
            job_data["status"] = "error"
            job_data["message"] = str(e)[:500]
            job_data["progress_stage"] = "error"
            job_data["updated_at"] = time.time()
            job_data["completed_at"] = time.time()
        _persist_clip_job(job_id, job_data)
        _clip_log(f"[clipping {job_id}] Error: {e}")


def _get_clip_uploaded_count(channel_id, day):
    count = 0
    for job in load_clip_jobs().values():
        if job.get("channel_id") != channel_id:
            continue
        for clip in job.get("clips", []):
            uploaded_at = clip.get("upload_time")
            if uploaded_at and datetime.fromtimestamp(uploaded_at).date() == day:
                count += 1
    return count


def _schedule_clip_uploads(channel_id, clip_info, count=None, start_tomorrow=False, job_id=""):
    """Put ready clips into the independent clipping upload queue, quota-spaced by day."""
    ch = get_channel(channel_id)
    if not ch:
        raise RuntimeError("clipping channel no longer exists")
    quota = max(1, int(ch.get("clip_uploads_per_day", ch.get("daily_video_count", 5))))
    now = time.time()
    day = datetime.now().date()
    if start_tomorrow:
        from datetime import timedelta
        day += timedelta(days=1)
    pending = load_clip_pending_uploads()
    interval = 17 * 60 * 60 / quota

    for index, clip in enumerate(clip_info):
        while True:
            day_start = datetime.combine(day, datetime.min.time()).replace(hour=6)
            day_end = day_start.replace(hour=23)
            if now >= day_end.timestamp():
                from datetime import timedelta
                day += timedelta(days=1)
                continue
            same_day_uploads = [info.get("upload_at", 0) for info in pending.values()
                                if info.get("channel_id") == channel_id
                                and info.get("upload_at")
                                and datetime.fromtimestamp(info["upload_at"]).date() == day]
            pending_today = len(same_day_uploads)
            used = _get_clip_uploaded_count(channel_id, day) + pending_today
            if used >= quota:
                from datetime import timedelta
                day += timedelta(days=1)
                continue
            elapsed = max(0, now - day_start.timestamp())
            first_future_slot = max(_get_clip_uploaded_count(channel_id, day), math.ceil(elapsed / interval))
            occupied_slots = {
                round((upload_at - day_start.timestamp()) / interval)
                for upload_at in same_day_uploads
            }
            slot = next((candidate for candidate in range(first_future_slot, quota)
                         if candidate not in occupied_slots), None)
            if slot is None:
                from datetime import timedelta
                day += timedelta(days=1)
                continue
            upload_at = max(now + 30, day_start.timestamp() + slot * interval)
            break

        key = f"{job_id or 'clip'}:{index}:{uuid.uuid4().hex[:8]}"
        pending[key] = {
            "channel_id": channel_id,
            "upload_at": upload_at,
            "created_at": clip.get("created_at", now),
            "clip_path": clip["path"],
            "clip_title": clip.get("title", "Clip"),
            "source_url": clip.get("source_url", ""),
            "job_id": job_id,
        }
        clip["scheduled_time"] = upload_at

    save_clip_pending_uploads(pending)
    _clip_log(f"[clipping] Added {len(clip_info)} clip(s) to the separate scheduled-upload queue")


def clip_upload_scheduler_loop():
    """Upload due clips from their own persisted queue, independently of Shorts/Long Video."""
    while True:
        try:
            now = time.time()
            pending = load_clip_pending_uploads()
            changed = False
            for key, info in list(pending.items()):
                if info.get("upload_at", 0) > now or info.get("retry_after", 0) > now:
                    continue
                channel_id = info.get("channel_id", "")
                channel = get_channel(channel_id)
                if not channel or channel.get("type") != "clipping":
                    info["last_error"] = "Clipping channel is missing or has the wrong type"
                    info["retry_after"] = now + 300
                    changed = True
                    continue
                if not channel.get("enabled"):
                    continue
                try:
                    _upload_single_clip(channel_id, {
                        "path": info["clip_path"], "title": info.get("clip_title", "Clip"),
                        "source_url": info.get("source_url", ""),
                    })
                    del pending[key]
                    changed = True
                except Exception as e:
                    info["last_error"] = str(e)[:500]
                    info["retry_after"] = now + 300
                    changed = True
                    _clip_log(f"[clipping] Scheduled upload failed for {key}: {e}")
            if changed:
                save_clip_pending_uploads(pending)
        except Exception as e:
            _clip_log(f"[clipping] Upload scheduler error: {e}")
        time.sleep(20)


def _upload_clips_now(channel_id, clip_info):
    """Upload clips immediately to the channel."""
    for ci in clip_info:
        try:
            _upload_single_clip(channel_id, ci)
        except Exception as e:
            _clip_log(f"[clipping] Upload failed: {e}")


def _upload_single_clip(channel_id, ci):
    """Upload a single clip to YouTube and social media."""
    ch = get_channel(channel_id)
    if not ch:
        raise RuntimeError("clipping channel not found")
    if ch.get("type") != "clipping":
        raise RuntimeError("target channel is not a clipping channel")
    if not is_connected(ch):
        raise RuntimeError("YouTube is not connected for this clipping channel")

    title = ci.get("title", "Clip")[:100]
    video_path = ci["path"]
    if not Path(video_path).is_file():
        raise RuntimeError("clipped video file is missing")

    # Upload to YouTube
    from youtube import upload_video
    vid = upload_video(
        video_path, title, title, ["shorts"], token_file=ch["token_file"],
        privacy=ch.get("privacy", "public"),
        made_for_kids=ch.get("made_for_kids", False),
    )
    if not vid:
        raise RuntimeError("YouTube did not return an upload ID")
    ci["uploaded"] = True
    ci["upload_time"] = time.time()
    ci["youtube_url"] = f"https://youtu.be/{vid}"
    _clip_log(f"[clipping] Uploaded clip: {title} → https://youtu.be/{vid}")

    # Post to social media (Facebook, TikTok)
    _post_clip_to_social(video_path, ch, ci)

    def mark_uploaded(jobs):
        updated = False
        for job in jobs.values():
            for clip in job.get("clips", []):
                if clip.get("path") == ci.get("path"):
                    clip["uploaded"] = True
                    clip["upload_time"] = ci.get("upload_time")
                    clip["youtube_url"] = ci.get("youtube_url")
                    updated = True
        return updated

    _update_clip_jobs(mark_uploaded)
    return vid


def _post_clip_to_social(video_path, ch, ci):
    """Post a clip to connected social media platforms."""
    caption = ci.get("title", "")

    # Facebook — use channel's selected page
    fb_page_id = ch.get("fb_page_id")
    fb_page_token = ""
    if not fb_page_id:
        fb = ch.get("meta", {}).get("facebook")
        if fb and fb.get("connected") and fb.get("fb_page_id"):
            fb_page_id = fb["fb_page_id"]
            fb_page_token = fb.get("fb_page_token", "")
    if (ch.get("post_to_facebook") or fb_page_id) and fb_page_id:
        if not fb_page_token:
            sm = get_social_media_accounts()
            for acc in sm.get("facebook", []):
                if acc.get("id") == fb_page_id:
                    fb_page_token = acc.get("page_token") or acc.get("access_token", "")
                    break
            if not fb_page_token:
                ig = ch.get("meta", {}).get("instagram")
                fb_page_token = ig.get("access_token", "") if ig else ""
        try:
            import meta_posting
            result = meta_posting.post_to_facebook(video_path, caption, fb_page_id, fb_page_token)
            if result:
                S.log(f"[clipping] Posted to Facebook: {result.get('video_id')}")
        except Exception as e:
            S.log(f"[clipping] Facebook post failed: {e}")

    # TikTok
    tk = ch.get("tiktok")
    if tk and tk.get("connected") and tk.get("access_token"):
        try:
            import tiktok_posting
            if tk.get("expires_at", 0) < time.time():
                tk_key = cfg().get("tiktok_client_key", "")
                tk_secret = cfg().get("tiktok_client_secret", "")
                if tk_key and tk_secret and tk.get("refresh_token"):
                    refreshed = tiktok_posting.refresh_token(tk_key, tk_secret, tk["refresh_token"])
                    if refreshed:
                        tk.update(refreshed)
                        chs = load_channels()
                        for c in chs:
                            if c["id"] == ch["id"]:
                                c["tiktok"] = tk
                                break
                        save_channels(chs)
            result = tiktok_posting.post_to_tiktok(video_path, caption, tk["access_token"], cfg().get("tiktok_client_key", ""))
            if result:
                S.log(f"[clipping] Posted to TikTok: {result.get('publish_id')}")
        except Exception as e:
            S.log(f"[clipping] TikTok post failed: {e}")


def upload_clip_to_channel(channel_id, clip_info):
    """Upload a clipped video to a YouTube channel (legacy)."""
    _upload_single_clip(channel_id, clip_info)


@app.post("/api/clipping/start")
def start_clipping(job: ClipJobIn):
    """Queue a clipping job on the independent clipping worker."""
    # Combine urls list and legacy url field
    urls = [u.strip() for u in job.urls if u.strip()]
    if job.url.strip():
        urls.append(job.url.strip())
    source_labels = list(urls)
    source_file_id = job.source_file_id.strip()
    if source_file_id:
        if urls:
            return {"ok": False, "error": "provide either a video URL or an uploaded file, not both"}
        source_path = _clip_source_path(source_file_id)
        if not source_path:
            return {"ok": False, "error": "uploaded source file not found; upload it again"}
        if job.source_id and not re.fullmatch(r"[A-Za-z0-9_-]{1,120}", job.source_id):
            return {"ok": False, "error": "invalid clipping source id"}
        metadata = load_json(CLIP_SOURCE_DIR / f"{source_file_id}.json", {})
        urls = [f"uploaded://{source_file_id}"]
        source_labels = [metadata.get("filename") or source_path.name]
    if not urls:
        return {"ok": False, "error": "add a video URL or upload a source video first"}
    if job.num_clips < 1 or job.num_clips > 20:
        return {"ok": False, "error": "clips per source must be between 1 and 20"}
    if job.clip_duration < 5 or job.clip_duration > 600:
        return {"ok": False, "error": "clip length must be between 5 and 600 seconds"}
    if job.upload_mode not in ("save", "now", "schedule"):
        return {"ok": False, "error": "unknown clipping upload mode"}
    if job.voice_style not in ("original", "clear", "warm", "deeper"):
        return {"ok": False, "error": "unknown clipping voice style"}
    if job.transition_effect not in ("none", "fade", "flash"):
        return {"ok": False, "error": "unknown clipping transition effect"}
    music_track = job.music_track.replace("\\", "/").rsplit("/", 1)[-1]
    if job.music_track and not _clip_music_path(music_track):
        return {"ok": False, "error": "selected music track is not in the uploaded music library"}
    from urllib.parse import urlparse
    if not source_file_id:
        for url in urls:
            parsed = urlparse(url)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                return {"ok": False, "error": "video links must be complete http or https URLs"}
    channel = get_channel(job.channel_id) if job.channel_id else None
    if job.channel_id and (not channel or channel.get("type") != "clipping"):
        return {"ok": False, "error": "select a valid clipping channel"}
    source_key = _clip_source_key(job.channel_id, {
        "id": job.source_id, "url": "" if source_file_id else urls[0],
        "source_file_id": source_file_id, "num_clips": job.num_clips,
        "clip_duration": job.clip_duration, "auto_reframe": job.auto_reframe,
        "voice_style": job.voice_style, "music_track": music_track,
        "transition_effect": job.transition_effect,
    }) if job.channel_id and job.source_id and len(urls) == 1 else ""
    if source_key:
        active = next((saved for saved in load_clip_jobs().values()
                       if saved.get("auto_source_key") == source_key
                       and saved.get("status") in ("queued", "starting", "downloading", "downloaded",
                                                    "transcribing", "transcribed", "analyzing", "analyzed", "clipping")), None)
        if active:
            return {"ok": True, "job_id": active["id"], "queued": True, "existing": True}
    created = _create_clip_job(
        urls, job.num_clips, job.clip_duration, job.language, job.channel_id,
        job.upload_mode, job.source_id, source_key, source_labels,
        job.auto_reframe, job.voice_style, music_track, job.transition_effect,
    )
    if source_file_id and job.channel_id and job.source_id:
        _save_uploaded_clip_source(
            job.channel_id, job.source_id, source_file_id,
            source_labels[0], job.num_clips,
            {
                "auto_reframe": job.auto_reframe,
                "voice_style": job.voice_style,
                "music_track": music_track,
                "transition_effect": job.transition_effect,
            },
        )
    return {"ok": True, "job_id": created["id"], "url_count": len(urls), "queued": True}


@app.get("/api/clipping/cookies")
def clipping_cookies_status():
    return {"configured": CLIP_COOKIES_FILE.is_file()}


@app.post("/api/clipping/cookies")
async def upload_clipping_cookies(file: UploadFile = File(...)):
    """Store an authorized yt-dlp Netscape cookies file outside the static directory."""
    filename = (file.filename or "").lower()
    if not filename.endswith(".txt"):
        return {"ok": False, "error": "Choose a .txt cookies file in Netscape format."}

    content = await file.read(MAX_CLIP_COOKIES_SIZE + 1)
    await file.close()
    if len(content) > MAX_CLIP_COOKIES_SIZE:
        return {"ok": False, "error": "The cookies file must be 2 MB or smaller."}

    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        return {"ok": False, "error": "The cookies file must be a UTF-8 Netscape-format text file."}

    has_youtube_cookie = False
    for line in text.splitlines():
        if not line or (line.startswith("#") and not line.startswith("#HttpOnly_")):
            continue
        fields = line.split("\t")
        if len(fields) < 7:
            continue
        domain = fields[0]
        if domain.startswith("#HttpOnly_"):
            domain = domain[len("#HttpOnly_"):]
        domain = domain.lstrip(".").lower()
        if domain == "youtube.com" or domain.endswith(".youtube.com"):
            has_youtube_cookie = True
            break
    if not has_youtube_cookie:
        return {"ok": False, "error": "No YouTube cookie entries found. Export cookies for youtube.com in Netscape format."}

    temporary_file = CLIP_COOKIES_FILE.with_name(CLIP_COOKIES_FILE.name + ".tmp")
    try:
        temporary_file.write_bytes(content)
        temporary_file.chmod(0o600)
        temporary_file.replace(CLIP_COOKIES_FILE)
        CLIP_COOKIES_FILE.chmod(0o600)
    except OSError as error:
        temporary_file.unlink(missing_ok=True)
        return {"ok": False, "error": f"Could not save the cookies file: {error}"}

    return {"ok": True, "message": "YouTube cookies saved securely for Clipping Story."}


@app.delete("/api/clipping/cookies")
def remove_clipping_cookies():
    CLIP_COOKIES_FILE.unlink(missing_ok=True)
    return {"ok": True, "message": "Clipping YouTube cookies removed."}


class ClipGenerateIn(BaseModel):
    channel_id: str


@app.post("/api/clipping/generate")
def generate_clipping_channel(request_data: ClipGenerateIn):
    """Manually queue every saved URL or uploaded source for a clipping channel."""
    channel = get_channel(request_data.channel_id)
    if not channel or channel.get("type") != "clipping":
        return {"ok": False, "error": "unknown clipping channel"}
    sources = [source for source in normalize_clip_sources(channel.get("clip_sources", []))
               if _clip_source_reference(source)]
    if not sources:
        return {"ok": False, "error": "add and save at least one source URL or uploaded video first"}
    clip_duration = int(channel.get("clip_duration", 60) or 60)
    jobs = load_clip_jobs()
    queued = []
    for source in sources:
        source_key = _clip_source_key(channel["id"], {
            **source, "clip_duration": clip_duration,
        })
        active = next((saved for saved in jobs.values()
                       if saved.get("auto_source_key") == source_key
                       and saved.get("status") in ("queued", "starting", "downloading", "downloaded",
                                                    "transcribing", "transcribed", "analyzing", "analyzed", "clipping")), None)
        if active:
            queued.append(active["id"])
            continue
        source_ref = _clip_source_reference(source)
        created = _create_clip_job(
            [source_ref], source["num_clips"], clip_duration, "", channel["id"],
            "schedule", source["id"], source_key, [_clip_source_label(source)],
            source.get("auto_reframe", False), source.get("voice_style", "original"),
            source.get("music_track", ""), source.get("transition_effect", "none"),
        )
        queued.append(created["id"])
        jobs[created["id"]] = created
    return {"ok": True, "queued": len(queued), "job_ids": queued}


@app.get("/api/clipping/jobs")
def get_clipping_jobs():
    """Get all clipping jobs."""
    def prune_old_jobs(jobs):
        now = time.time()
        to_remove = [jid for jid, job in jobs.items()
                     if job.get("status") in ("done", "error")
                     and now - job.get("completed_at", job.get("created_at", 0)) > 604800]
        for jid in to_remove:
            del jobs[jid]
        return bool(to_remove)

    jobs = _update_clip_jobs(prune_old_jobs)

    queue_positions = {job_id: index + 1 for index, job_id in enumerate(load_clip_queue())}
    job_list = []
    for job in jobs.values():
        item = dict(job)
        item["queue_position"] = queue_positions.get(item.get("id"))
        job_list.append(item)
    job_list.sort(key=lambda item: item.get("created_at", 0), reverse=True)
    return {"jobs": job_list}


@app.post("/api/clipping/jobs/{job_id}/retry")
def retry_clipping_job(job_id: str):
    """Queue a fresh attempt using the failed job's saved inputs and settings."""
    with CLIP_RETRY_LOCK:
        jobs = load_clip_jobs()
        failed_job = jobs.get(job_id)
        if not failed_job:
            return {"ok": False, "error": "clipping job not found"}
        if failed_job.get("status") != "error":
            return {"ok": False, "error": "only failed clipping jobs can be restarted"}

        previous_retry = jobs.get(failed_job.get("retry_job_id", ""))
        active_statuses = {
            "queued", "starting", "downloading", "downloaded", "transcribing",
            "transcribed", "analyzing", "analyzed", "clipping",
        }
        if previous_retry and previous_retry.get("status") in active_statuses:
            return {
                "ok": True,
                "job_id": previous_retry["id"],
                "existing": True,
                "message": "A restart attempt is already queued or running.",
            }

        stored_urls = failed_job.get("urls")
        urls = [url.strip() for url in stored_urls if isinstance(url, str) and url.strip()] \
            if isinstance(stored_urls, list) else []
        if not urls and failed_job.get("url"):
            urls = [str(failed_job["url"]).strip()]
        if not urls:
            return {"ok": False, "error": "the failed job has no saved source URL"}
        for source_ref in urls:
            if source_ref.startswith("uploaded://") and not _clip_source_path(source_ref.removeprefix("uploaded://")):
                return {"ok": False, "error": "the uploaded source file was removed; upload it again before restarting"}

        try:
            num_clips = max(1, min(20, int(failed_job.get("num_clips", 5))))
            clip_duration = max(5, min(600, int(failed_job.get("clip_duration", 60))))
        except (TypeError, ValueError):
            return {"ok": False, "error": "the failed job has invalid saved clipping settings"}

        upload_mode = failed_job.get("upload_mode", "schedule")
        if upload_mode not in ("save", "now", "schedule"):
            upload_mode = "schedule"
        retry_job = _create_clip_job(
            urls, num_clips, clip_duration, failed_job.get("language", ""),
            failed_job.get("channel_id", ""), upload_mode,
            failed_job.get("source_id", ""), failed_job.get("auto_source_key", ""),
            failed_job.get("source_labels", urls),
            failed_job.get("auto_reframe", False), failed_job.get("voice_style", "original"),
            failed_job.get("music_track", ""), failed_job.get("transition_effect", "none"),
        )

        def link_retry(saved_jobs):
            original = saved_jobs.get(job_id)
            if not original or original.get("status") != "error":
                return False
            original["retry_job_id"] = retry_job["id"]
            original["updated_at"] = time.time()
            return True

        _update_clip_jobs(link_retry)
        _clip_log(f"[clipping {retry_job['id']}] Restarted failed job {job_id}")
        return {
            "ok": True,
            "job_id": retry_job["id"],
            "message": "Restarted using the saved video link and settings.",
        }


@app.get("/api/clipping/queue")
def get_clipping_queue():
    jobs = load_clip_jobs()
    queue = [dict(jobs[job_id]) for job_id in load_clip_queue() if job_id in jobs]
    pending = load_clip_pending_uploads()
    uploads = []
    for key, info in pending.items():
        channel = get_channel(info.get("channel_id", ""))
        uploads.append({
            "id": key,
            "clip_path": info.get("clip_path", ""),
            "title": info.get("clip_title", "Clip"),
            "channel_name": channel.get("name", "Unknown") if channel else "Unknown",
            "upload_at": info.get("upload_at", 0),
            "retry_after": info.get("retry_after", 0),
            "last_error": info.get("last_error", ""),
        })
    uploads.sort(key=lambda item: item.get("upload_at", 0))
    return {"generation": queue, "uploads": uploads}


@app.get("/api/clipping/logs")
def get_clipping_logs():
    with CLIP_LOG_LOCK:
        logs = load_json(CLIP_LOG_FILE, [])
    return {"logs": logs[-200:] if isinstance(logs, list) else []}


@app.get("/api/clipping/clips")
def get_clipping_clips():
    """Get all completed clips from all jobs."""
    jobs = load_clip_jobs()
    clips = []
    for j in jobs.values():
        for c in j.get("clips", []):
            c["job_id"] = j["id"]
            if not c.get("source_url"):
                c["source_url"] = j.get("url", "")
            clips.append(c)
    clips.sort(key=lambda c: c.get("created_at", 0), reverse=True)
    return {"clips": clips}


@app.post("/api/clipping/upload")
def upload_clip_now(body: dict):
    """Upload a clip immediately to the selected channel."""
    clip_path = body.get("clip_path", "")
    if not clip_path:
        return {"ok": False, "error": "clip_path required"}

    # Find the clip in jobs
    jobs = load_clip_jobs()
    ci = None
    for j in jobs.values():
        for c in j.get("clips", []):
            if c.get("path") == clip_path:
                ci = c
                break
        if ci:
            break

    if not ci:
        return {"ok": False, "error": "clip not found"}

    # Find channel from job
    job = None
    for j in jobs.values():
        if any(c.get("path") == clip_path for c in j.get("clips", [])):
            job = j
            break

    channel_id = (job or {}).get("channel_id", "")
    if not channel_id:
        return {"ok": False, "error": "no channel associated with this clip"}

    try:
        _upload_single_clip(channel_id, ci)
        pending = load_clip_pending_uploads()
        for key, info in list(pending.items()):
            if info.get("clip_path") == clip_path:
                del pending[key]
        save_clip_pending_uploads(pending)
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": str(e)[:200]}


if __name__ == "__main__":
    if "--hash-password" in sys.argv:
        import getpass
        pw = getpass.getpass("New studio password: ")
        if pw != getpass.getpass("Repeat: "):
            sys.exit("passwords don't match")
        print(hash_password(pw))
        sys.exit(0)
    import uvicorn
    uvicorn.run(app, host=os.environ.get("STUDIO_HOST", "127.0.0.1"),
                port=int(os.environ.get("STUDIO_PORT", "8000")), proxy_headers=True,
                forwarded_allow_ips="127.0.0.1")
