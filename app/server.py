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
import queue as thread_queue
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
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

from fastapi import FastAPI, File, Form, Header, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parent          # .../ai-story-shorts/app
sys.path.insert(0, str(ROOT))
from pipeline import (LANG_NAMES, VOICE_OPTIONS, VOICE_ALIASES, VOICE_STYLE_FILTERS, DEFAULT_MODELS,
                      DEFAULT_IMAGE_MODELS, FFMPEG, load_config)  # noqa: E402
import pipeline as pipeline_module  # noqa: E402
import content_safety  # noqa: E402
import render_backends  # noqa: E402
import notifications  # noqa: E402
import key_registry  # noqa: E402
from nvidia_api import DEFAULT_NVIDIA_MODEL, chat_completion  # noqa: E402
from freemodel_api import (DEFAULT_FREEMODEL_MODEL,
                           chat_completion as freemodel_chat_completion)  # noqa: E402
import character_video_store  # noqa: E402
import character_video_providers  # noqa: E402
import character_video_pipeline  # noqa: E402
import character_video_colab  # noqa: E402
import colab_runtime  # noqa: E402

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
    "pexels": {"label": "Pexels (stock photos)", "uses": ["image"],
               "url": "https://www.pexels.com/api/"},
    "rendi": {"label": "Rendi (cloud FFmpeg)", "uses": ["video rendering"],
              "url": "https://app.rendi.dev/"},
    "groq": {"label": "Groq (free tier, Llama)", "uses": ["script"],
             "url": "https://console.groq.com/keys"},
    "openrouter": {"label": "OpenRouter (free models)", "uses": ["script"],
                   "url": "https://openrouter.ai/settings/keys"},
    "nvidia": {"label": "NVIDIA NIM", "uses": ["script"],
               "url": "https://build.nvidia.com/"},
    "freemodel": {"label": "FreeModel", "uses": ["script"],
                  "url": "https://freemodel.in/docs/getting-started"},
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
SCRIPT_PROVIDERS = ["gemini", "pollinations", "groq", "openrouter", "nvidia", "openai", "anthropic", "freemodel"]
KEYLESS = {"pollinations"}   # works with no key at all
IMAGE_PROVIDERS = {
    "stock": "Stock photos (Pexels if key added, else Openverse) — free",
    "pollinations": "AI images · Pollinations — free (no key: ~1 image/45 s; add free key = faster)",
    "gemini": "AI images · Gemini — needs paid Gemini plan",
    "openai": "AI images · OpenAI — paid OpenAI key",
    "nvidia": "AI images · NVIDIA NIM — needs NVIDIA API key",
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
    for k in keys:
        k.setdefault("provider", "gemini")
        k.setdefault("purpose", "general")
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
    if provider == "rendi":
        return render_backends.rendi_test_key(key)
    if provider in ("groq", "openrouter"):
        url = {"groq": "https://api.groq.com/openai/v1/models",
               "openrouter": "https://openrouter.ai/api/v1/key"}[provider]
        data, err = curl_json(["curl", "-sS", "--max-time", "30", url, "-H", f"Authorization: Bearer {key}"])
        if err:
            return False, err
        return (False, str(data["error"])[:200]) if data.get("error") else (True, "")
    if provider == "nvidia":
        try:
            chat_completion(key, DEFAULT_NVIDIA_MODEL,
                            [{"role": "user", "content": "Reply with OK only."}],
                            max_tokens=16, timeout=30)
        except Exception as exc:
            return False, str(exc)[:200]
        return True, ""
    if provider == "freemodel":
        try:
            freemodel_chat_completion(key, DEFAULT_FREEMODEL_MODEL,
                                      [{"role": "user", "content": "Reply with OK only."}],
                                      max_tokens=16, timeout=30)
        except Exception as exc:
            return False, str(exc)[:200]
        return True, ""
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
    for channel in _configured_notification_settings().values():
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
    return _generation_pending_count(pending, cid)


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


SAFETY_BLOCKED_STATUSES = {"unsafe", "blocked", "not_checked", "scan_error", "repair_failed"}


UPLOAD_OPERATION_LOCK = threading.RLock()


def _save_safety_review(date_dir, status, *, findings=None, error="", checked_images=0,
                        checked_frames=0, replaced_images=None):
    report = {
        "status": status,
        "checked_at": time.time(),
        "checked_images": max(0, int(checked_images or 0)),
        "checked_frames": max(0, int(checked_frames or 0)),
        "findings": [item for item in (findings or []) if isinstance(item, dict)][:100],
        "error": str(error or "")[:500],
        "replaced_images": [str(name)[:100] for name in (replaced_images or [])][:50],
    }
    save_json(Path(date_dir) / "safety_review.json", report)
    metadata = load_json(Path(date_dir) / "metadata.json", {})
    if isinstance(metadata, dict) and metadata:
        metadata["visual_safety_check"] = {
            "scanner": "NudeNet", "checked_images": report["checked_images"],
            "checked_frames": report["checked_frames"], "status": status,
            "error": report["error"],
        }
        save_json(Path(date_dir) / "metadata.json", metadata)
    return report


def _save_visual_safety_state(date_dir, status, *, image_count=0, checked_frames=0,
                              findings=None, error="", replaced_images=None):
    return _save_safety_review(date_dir, status, findings=findings, error=error,
                               checked_images=image_count, checked_frames=checked_frames,
                               replaced_images=replaced_images)


def _scan_visual_safety(date_dir, metadata=None):
    date_dir = Path(date_dir)
    metadata = metadata if isinstance(metadata, dict) else load_json(date_dir / "metadata.json", {})
    if not isinstance(metadata, dict):
        metadata = {}
    image_report = {"safe": False, "image_count": 0, "findings": []}
    video_report = {"safe": False, "frame_count": 0, "findings": []}
    try:
        image_report = content_safety.inspect_scene_images(
            date_dir, expected_count=metadata.get("scene_count"))
        scene_count = max(1, int(metadata.get("scene_count") or image_report.get("image_count") or 1))
        video_report = content_safety.inspect_video_frames(
            date_dir / "final.mp4", sample_count=max(12, min(48, scene_count * 2)))
    except content_safety.ContentSafetyError as exc:
        detail = _safe_log_text(str(exc))[:400]
        findings = list(image_report.get("findings") or [])
        _save_safety_review(date_dir, "not_checked", findings=findings,
                            checked_images=image_report.get("image_count", 0),
                            checked_frames=video_report.get("frame_count", 0), error=detail)
        return {"safe": False, "status": "not_checked", "image_count": image_report.get("image_count", 0),
                "frame_count": video_report.get("frame_count", 0), "findings": findings, "error": detail}
    findings = list(image_report.get("findings") or [])
    if not video_report.get("safe"):
        try:
            findings.extend(content_safety.map_video_findings_to_scenes(video_report, scene_count))
        except content_safety.ContentSafetyError as exc:
            detail = _safe_log_text(str(exc))[:400]
            _save_safety_review(date_dir, "not_checked", findings=findings,
                                checked_images=image_report.get("image_count", 0),
                                checked_frames=video_report.get("frame_count", 0), error=detail)
            return {"safe": False, "status": "not_checked", "image_count": image_report.get("image_count", 0),
                    "frame_count": video_report.get("frame_count", 0), "findings": findings, "error": detail}
    status = "passed" if image_report.get("safe") and video_report.get("safe") else "unsafe"
    error = "" if status == "passed" else "Possible explicit nudity was detected in source images or sampled video frames."
    _save_safety_review(date_dir, status, findings=findings,
                        checked_images=image_report.get("image_count", 0),
                        checked_frames=video_report.get("frame_count", 0), error=error)
    return {"safe": status == "passed", "status": status,
            "image_count": image_report.get("image_count", 0),
            "frame_count": video_report.get("frame_count", 0), "findings": findings, "error": error}


def _safety_status(date_dir):
    report = load_json(Path(date_dir) / "safety_review.json", {})
    if isinstance(report, dict) and report.get("status"):
        return report.get("status")
    metadata = load_json(Path(date_dir) / "metadata.json", {})
    visual = metadata.get("visual_safety_check", {}) if isinstance(metadata, dict) else {}
    return visual.get("status") if isinstance(visual, dict) else None


def _is_safety_blocked(folder):
    return _safety_status(OUT / str(folder)) in SAFETY_BLOCKED_STATUSES


def _generation_pending_count(pending, channel_id):
    return sum(1 for folder, info in (pending or {}).items()
               if isinstance(info, dict) and info.get("channel_id") == channel_id
               and not (info.get("safety_blocked") or info.get("safety_hold") or _is_safety_blocked(folder)))


def enqueue_safety_repair(channel_id, folder):
    trigger = f"safety-repair:{folder}"
    with S.lock:
        if not any(item[0] == channel_id and item[1] == trigger for item in S.queue):
            S.queue.append((channel_id, trigger))
            save_queue()
    return True

def find_unfinished_run_date(channel_id=None):
    if not OUT.exists():
        return None
    for date_dir in sorted((path for path in OUT.iterdir() if path.is_dir()), key=lambda path: path.name):
        if channel_id and not date_dir.name.endswith(f"_{channel_id}"):
            continue
        if _is_safety_blocked(date_dir.name):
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
            S.log("no AI key for script writing — add a supported provider key in the panel")
            S.last_outcome = "failed: no API key"
            return
        repair_folder = trigger.partition(":")[2] if trigger.startswith("safety-repair:") else ""
        if repair_folder:
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", repair_folder):
                S.last_outcome = "failed: invalid safety-repair run"
                return
            repair_dir = OUT / repair_folder
            repair_metadata = load_json(repair_dir / "metadata.json", {})
            if (not repair_dir.is_dir() or repair_dir.parent.resolve() != OUT.resolve()
                    or repair_metadata.get("channel_id") != cid):
                S.last_outcome = "failed: safety-repair run was not found for this channel"
                return
            unfinished = repair_folder
        else:
            unfinished = None if trigger.startswith("topic:") else find_unfinished_run_date(cid)
        folder = unfinished or f"{datetime.now():%Y-%m-%d_%H%M}_{cid}"
        S.log(f"generation started for '{ch['name']}' ({trigger})")
        if unfinished:
            prefix = "rebuilding safety-repaired run" if repair_folder else "resuming unfinished run"
            S.log(f"{prefix} {folder} before starting a new video")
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
        safety_error = False
        rc = 1
        for attempt in range(1, PIPELINE_ATTEMPTS + 1):
            S.proc = subprocess.Popen(cmd, cwd=str(ROOT), env=env, stdout=subprocess.PIPE,
                                      stderr=subprocess.STDOUT, text=True)
            for line in S.proc.stdout:
                line = line.rstrip()
                if line and "HTTPS proxies" not in line:
                    S.log(line)
                    lower_line = line.casefold()
                    if ("contentsafetyerror" in lower_line or
                            ("nudity check" in lower_line and any(
                                marker in lower_line for marker in ("failed", "error", "could not", "not pass")))):
                        safety_error = True
                        last_error = line
                    if any(kw in line for kw in ["FAILED", "error", "RuntimeError", "failed:",
                                                  "pollinations", "gemini failed"]):
                        last_error = line
                        sys.stderr.write(f"[pipeline {cid}] {line}\n")
                        sys.stderr.flush()
            rc = S.proc.wait()
            if rc == 0 or S.cancelled or safety_error:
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
            safety_report = _scan_visual_safety(date_dir)
            safety_blocked = safety_report["status"] != "passed"
            if safety_blocked:
                safety_message = (f"Video {folder} is held because the visual safety scan is "
                                  f"{safety_report['status']}; review or repair it before upload. "
                                  "Generation and uploads for other channels will continue.")
                S.log(safety_message)
                S.last_outcome = f"safety review required ({ch['name']})"
                notify_failure(f"safety-review:{folder}", "Shorts video held for safety review", safety_message)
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
                "created_at": time.time(),
                "safety_blocked": safety_blocked,
            }
            save_pending_uploads(pending)
            S.log(f"video '{folder}' queued for upload at {datetime.fromtimestamp(upload_at)}")
            S.last_upload_error = ""
            _clear_notification(f"generation:{folder}")
        elif safety_error:
            date_dir = OUT / folder
            error_text = _safe_log_text(last_error)
            folded_error = error_text.casefold()
            review_status = "not_checked" if any(
                marker in folded_error for marker in ("scanner", "unavailable", "could not", "not checked")
            ) else "unsafe"
            _save_visual_safety_state(date_dir, review_status, error=error_text)
            run_state_path = date_dir / "run_state.json"
            run_state = load_json(run_state_path, {})
            if isinstance(run_state, dict):
                run_state["last_error"] = error_text
                save_json(run_state_path, run_state)
            final_video = date_dir / "final.mp4"
            if final_video.is_file():
                script = load_json(date_dir / "script.json", {})
                if not isinstance(script, dict):
                    script = {}
                metadata = load_json(date_dir / "metadata.json", {})
                if not isinstance(metadata, dict):
                    metadata = {}
                metadata.update({
                    "title": metadata.get("title") or script.get("title") or folder,
                    "description": metadata.get("description") or script.get("description") or "",
                    "tags": metadata.get("tags") or script.get("tags") or [],
                    "topic": metadata.get("topic") or script.get("topic") or script.get("title") or folder,
                    "niche": metadata.get("niche") or script.get("niche") or "",
                    "video_path": str(final_video),
                    "duration_sec": metadata.get("duration_sec") or 0,
                    "channel_id": cid,
                    "channel_name": ch.get("name"),
                    "scene_count": metadata.get("scene_count") or len(script.get("scenes") or []),
                    "visual_safety_check": {
                        "scanner": "NudeNet", "status": review_status, "error": error_text[:500],
                    },
                })
                save_json(date_dir / "metadata.json", metadata)
                pending = load_pending_uploads()
                if not isinstance(pending, dict):
                    pending = {}
                pending[folder] = {
                    "channel_id": cid, "upload_at": _calc_next_run_time(ch),
                    "created_at": time.time(), "safety_blocked": True,
                }
                save_pending_uploads(pending)
            S.log(f"video '{folder}' parked for safety review ({review_status}); other generation can continue")
            S.last_outcome = f"safety review required ({ch['name']})"
            notify_failure(
                f"safety-review:{folder}", "Shorts video held for safety review",
                f"Video {folder} was not uploaded because its visual safety status is {review_status}. "
                "It remains in Videos for review; the next generation and other channels can continue.\n\n"
                f"Details: {error_text[:400]}",
            )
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


def _process_due_uploads(now=None):
    """Retry pending videos independently so one upload failure cannot block others."""
    now = time.time() if now is None else now
    pending = load_pending_uploads()
    if not isinstance(pending, dict):
        return {}
    still_pending = {}
    for folder, raw_info in pending.items():
        if not isinstance(raw_info, dict):
            still_pending[folder] = raw_info
            continue
        info = dict(raw_info)
        if info.get("safety_blocked") or info.get("safety_hold") or _is_safety_blocked(folder):
            info["safety_blocked"] = True
            still_pending[folder] = info
            continue
        try:
            upload_at = float(info.get("upload_at", 0) or 0)
        except (TypeError, ValueError):
            upload_at = 0
        cid = info.get("channel_id")
        if now < upload_at or not cid:
            still_pending[folder] = info
            continue
        ch = get_channel(cid)
        if not ch or not ch.get("enabled"):
            still_pending[folder] = info
            continue

        S.log(f"upload time reached for '{folder}' → '{ch['name']}'")
        result = upload_one(OUT / folder, force_channel=cid)
        if result and result != "failed":
            _inc_today_count(cid)
            S.log(f"uploaded '{folder}' to YouTube: https://youtu.be/{result}")
            continue
        info["upload_at"] = now + 900
        info["safety_blocked"] = _is_safety_blocked(folder)
        still_pending[folder] = info
        if info["safety_blocked"]:
            S.log(f"'{folder}' remains blocked for safety review; other scheduled uploads continue")
        elif result == "failed":
            S.log(f"upload retry for '{folder}' scheduled in 15 minutes; other channels continue")
    save_pending_uploads(still_pending)
    return still_pending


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
            still_pending = _process_due_uploads(now)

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
                    pending_count = sum(
                        1 for folder, item in still_pending.items()
                        if isinstance(item, dict) and item.get("channel_id") == cid
                        and not item.get("safety_blocked") and not _is_safety_blocked(folder))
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

def upload_one(date_dir: Path, force_channel=None, allow_safety_hold=False):
    with UPLOAD_OPERATION_LOCK:
        return _upload_one_locked(date_dir, force_channel=force_channel,
                                  allow_safety_hold=allow_safety_hold)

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
    S.log(f"{day}: visual safety check started before upload")
    safety_report = _scan_visual_safety(date_dir, meta)
    if safety_report["status"] != "passed":
        detail = safety_report.get("error") or safety_report["status"]
        error = f"{day}: upload blocked by visual safety status {safety_report['status']} ({detail})"
        S.last_upload_error = error
        S.next_upload_retry = time.time() + 900
        S.log(f"upload blocked: {error}; video is held for review")
        notify_failure(f"upload-safety:{day}:{cid}", "Shorts Studio: visual safety check blocked upload", error)
        return "failed"
    S.log(f"{day}: nudity check passed ({safety_report['image_count']} scene images; "
          f"{safety_report['frame_count']} sampled video frames); upload may proceed")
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
            if d.name == "clips" or not d.is_dir():
                continue
            result = upload_one(d)
            if result == "failed":
                continue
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

# Google Colab managed-runtime OAuth and control plane.
COLAB_API_SCOPES = ["https://www.googleapis.com/auth/colaboratory"]
COLAB_RUNTIME_ID = "ai-story-shorts-musetalk"
COLAB_WORKER_SCRIPT = ROOT.parent / "colab" / "musetalk_worker.py"
_COLAB_OAUTH = {}   # state -> (flow, started, callback_uri, mode)
_COLAB_RUNTIME_LOCK = threading.RLock()
_COLAB_RUNTIME_THREAD = None
_COLAB_RUNTIME_STOP = threading.Event()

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
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response  # noqa: E402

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
    if not AUTH_HASH or request.url.path in ("/login", "/favicon.ico", "/api/reset-credentials", "/oauth2callback", "/drive/oauth2callback", "/meta/oauth2callback", "/tiktok/oauth2callback", "/colab/oauth2callback"):
        return await call_next(request)
    if (request.method == "GET" and
            request.url.path.startswith("/api/character-videos/public-reference/")):
        return await call_next(request)
    if request.method == "GET" and request.url.path == "/colab/character_video_lipsync.ipynb":
        return await call_next(request)
    if request.url.path.startswith("/api/character-videos/colab/worker/"):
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
        "keys": [key_registry.public_key_view(k) for k in all_keys()],
        "providers": PROVIDERS,
        "key_purposes": key_registry.KEY_PURPOSES,
        "provider_purposes": {provider: key_registry.compatible_purposes(provider)
                              for provider in PROVIDERS},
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
    purpose: str = "general"
    test: bool = True


class NotificationSettingsIn(BaseModel):
    email: dict = {}
    telegram: dict = {}
    whatsapp: dict = {}


@app.post("/api/notifications")
def set_notification_settings(settings: NotificationSettingsIn):
    submitted = settings.dict()
    existing = _configured_notification_settings()
    for channel, fields in {"email": ("password",), "telegram": ("bot_token",),
                            "whatsapp": ("account_sid", "auth_token")}.items():
        for field in fields:
            if not submitted[channel].get(field):
                submitted[channel][field] = existing[channel].get(field, "")
    email = submitted["email"]
    if email.get("enabled") and not all(email.get(field) for field in ("smtp_host", "sender", "recipient")):
        return {"ok": False, "error": "Email requires an SMTP host, sender, and recipient"}
    try:
        port = int(email.get("smtp_port") or 587)
    except (TypeError, ValueError):
        return {"ok": False, "error": "SMTP port must be a number"}
    if not 1 <= port <= 65535:
        return {"ok": False, "error": "SMTP port must be between 1 and 65535"}
    email["smtp_port"] = port
    telegram = submitted["telegram"]
    if telegram.get("enabled") and not all(telegram.get(field) for field in ("bot_token", "chat_id")):
        return {"ok": False, "error": "Telegram requires a bot token and chat ID"}
    whatsapp = submitted["whatsapp"]
    if whatsapp.get("enabled") and not all(whatsapp.get(field) for field in
                                           ("account_sid", "auth_token", "from_number", "to_number")):
        return {"ok": False, "error": "WhatsApp requires Twilio credentials and both phone numbers"}
    notifications.save_settings(NOTIFICATIONS_FILE, submitted)
    S.log("failure notification settings saved")
    return {"ok": True, "notifications": notifications.public_status(submitted)}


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
    purpose = str(k.purpose or "general").strip()
    if purpose not in key_registry.KEY_PURPOSES or not key_registry.purpose_supported(k.provider, purpose):
        return {"ok": False, "error": f"{PROVIDERS[k.provider]['label']} cannot be assigned to that purpose"}
    label = k.label.strip()
    if len(label) > 100:
        return {"ok": False, "error": "key label must be at most 100 characters"}
    keys = load_json(KEYS_FILE, [])
    if any(x["key"] == key for x in keys):
        return {"ok": False, "error": "key already added"}
    if k.test:
        ok, err = test_provider_key(k.provider, key)
        if not ok:
            return {"ok": False, "error": f"key test failed: {err}"}
    n = sum(1 for x in keys if x.get("provider", "gemini") == k.provider) + 1
    keys.append({"id": uuid.uuid4().hex[:8], "provider": k.provider,
                 "label": label or f"{k.provider} key {n}", "purpose": purpose, "key": key})
    save_json(KEYS_FILE, keys)
    S.log(f"{PROVIDERS[k.provider]['label']} key added ({n} for this provider)")
    return {"ok": True}


@app.delete("/api/keys/{key_id}")
def del_key(key_id: str):
    keys = [k for k in load_json(KEYS_FILE, []) if k.get("id") != key_id]
    save_json(KEYS_FILE, keys)
    provider_settings = character_video_store.load_provider_settings()
    changed = False
    for role in ("script", "video"):
        field = f"{role}_key_id"
        if provider_settings.get(field) == key_id:
            provider_settings[field] = ""
            changed = True
    if changed:
        character_video_store.save_provider_settings(provider_settings)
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
    pending_count = _generation_pending_count(pending, cid)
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
    pending_count = _generation_pending_count(pending, cid)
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
    if not isinstance(uploads, dict):
        uploads = {}
    if not isinstance(pending, dict):
        pending = {}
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
            safety_review = load_json(d / "safety_review.json", {})
            if not isinstance(safety_review, dict) or not safety_review:
                safety = meta.get("visual_safety_check") if isinstance(meta.get("visual_safety_check"), dict) else {}
                safety_review = {"status": safety.get("status", "not_checked"),
                                 "findings": [], "error": safety.get("error", "")}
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
                "safety_review": safety_review,
                "safety_blocked": bool((pending.get(d.name) or {}).get("safety_blocked") or
                                       _is_safety_blocked(d.name)),
            })
    return {"videos": out}


@app.post("/api/videos/{folder}/safety-check")
def safety_check_video(folder: str):
    with UPLOAD_OPERATION_LOCK:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", folder):
            return {"ok": False, "error": "invalid video folder name"}
        date_dir = OUT / folder
        metadata = load_json(date_dir / "metadata.json", {})
        if not date_dir.is_dir() or not (date_dir / "final.mp4").is_file() or not isinstance(metadata, dict):
            return {"ok": False, "error": "finished video or metadata not found"}
        channel_id = str(metadata.get("channel_id") or "")
        if channel_id and S.running == channel_id:
            return {"ok": False, "error": "this channel is generating; retry the check after it finishes"}
        report = _scan_visual_safety(date_dir, metadata)
        pending = load_pending_uploads()
        if isinstance(pending, dict) and isinstance(pending.get(folder), dict):
            record = pending[folder]
            if report["status"] == "passed":
                record.pop("safety_blocked", None)
                record.pop("safety_hold", None)
                record["upload_at"] = max(float(record.get("upload_at") or 0), time.time())
            else:
                record["safety_blocked"] = True
            save_pending_uploads(pending)
        S.log(f"nudity check {report['status']} for {folder}: {report['image_count']} scene images, "
              f"{report['frame_count']} sampled video frames")
        return {"ok": report["status"] != "not_checked", "status": report["status"],
                "message": "Visual scan passed; the video can follow its upload schedule. Review remaining platform guidelines manually." if report["status"] == "passed" else
                "Unsafe visuals were detected. Upload remains blocked; replace flagged scenes and rebuild." if report["status"] == "unsafe" else
                f"The video could not be verified and remains blocked: {report['error']}"}


@app.post("/api/videos/{folder}/safety-repair")
def repair_unsafe_video(folder: str):
    with UPLOAD_OPERATION_LOCK:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", folder):
            return {"ok": False, "error": "invalid video folder name"}
        date_dir = OUT / folder
        if not date_dir.is_dir() or date_dir.parent.resolve() != OUT.resolve():
            return {"ok": False, "error": "video folder not found"}
        metadata = load_json(date_dir / "metadata.json", {})
        pending = load_pending_uploads()
        if not isinstance(metadata, dict) or not (date_dir / "final.mp4").is_file():
            return {"ok": False, "error": "finished video or metadata not found"}
        if not isinstance(pending, dict):
            return {"ok": False, "error": "pending-upload data is invalid; no files were changed"}
        uploads = load_json(UPLOADS_FILE, {})
        if uploads.get(folder, {}).get("youtube_id"):
            return {"ok": False, "error": "this video has already been published; repair the original and publish a new copy explicitly"}
        channel_id = str(metadata.get("channel_id") or (pending.get(folder) or {}).get("channel_id") or "")
        if not channel_id or not get_channel(channel_id):
            return {"ok": False, "error": "the video channel is missing; cannot safely queue a repair"}
        if S.running == channel_id:
            return {"ok": False, "error": "this channel is generating another video; wait for it to finish before repairing"}
        report = _scan_visual_safety(date_dir, metadata)
        if report["status"] == "passed":
            record = pending.get(folder)
            if isinstance(record, dict):
                record.pop("safety_blocked", None)
                record.pop("safety_hold", None)
                record["upload_at"] = max(float(record.get("upload_at") or 0), time.time())
                save_pending_uploads(pending)
            return {"ok": False, "error": "the latest visual scan passes; use Upload to publish it or keep its normal schedule"}
        if report["status"] != "unsafe":
            return {"ok": False, "error": f"the safety scan could not verify this video ({report['error']}); upload remains blocked"}
        indices = set()
        for finding in report["findings"]:
            match = re.fullmatch(r"img_(\d+)\.png", str(finding.get("image") or ""))
            if match:
                indices.add(int(match.group(1)))
        if not indices:
            return {"ok": False, "error": "no replaceable flagged scene image was found; upload remains blocked"}
        replaced = []
        try:
            for index in sorted(indices):
                image = date_dir / f"img_{index}.png"
                pipeline_module.placeholder_image(image, seed=index)
                if not content_safety.inspect_image(image)["safe"]:
                    raise content_safety.ContentSafetyError(f"neutral replacement for scene {index + 1} did not pass")
                replaced.append(image.name)
            verified = content_safety.inspect_scene_images(date_dir, expected_count=metadata.get("scene_count"))
            if not verified["safe"]:
                raise content_safety.ContentSafetyError("the scene-image rescan still found flagged content")
        except Exception as exc:
            detail = _safe_log_text(str(exc))[:300]
            _save_safety_review(date_dir, "repair_failed", findings=report["findings"],
                                checked_images=len(replaced), checked_frames=report["frame_count"],
                                replaced_images=replaced, error=detail)
            return {"ok": False, "error": f"could not complete a safe replacement ({detail}); upload remains blocked"}
        for index in sorted(indices):
            (date_dir / f"scene_{index}.mp4").unlink(missing_ok=True)
        for filename in ("video_noaudio.mp4", "final.mp4"):
            (date_dir / filename).unlink(missing_ok=True)
        run_state = load_json(date_dir / "run_state.json", {})
        run_state.update({"completed": False, "stage": "images", "last_error": "visual-safety repair queued"})
        save_json(date_dir / "run_state.json", run_state)
        _save_safety_review(date_dir, "repairing", findings=report["findings"],
                            checked_images=verified["image_count"], checked_frames=report["frame_count"],
                            replaced_images=replaced)
        record = pending.get(folder) if isinstance(pending.get(folder), dict) else {}
        record.update({"channel_id": channel_id, "upload_at": max(float(record.get("upload_at") or 0), time.time() + 60),
                       "created_at": record.get("created_at") or time.time(), "safety_blocked": True})
        pending[folder] = record
        save_pending_uploads(pending)
        enqueue_safety_repair(channel_id, folder)
        S.last_upload_error = ""
        S.log(f"nudity check repair queued for {folder}: replaced {', '.join(replaced)} with neutral graphics")
        return {"ok": True, "message": "Flagged scenes were replaced and this same video was queued for rebuild. It will be rescanned; if it passes, it returns to its upload schedule, or you can upload it manually."}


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


_DIAGNOSTIC_COMMANDS = {
    "status": "status",
    "errors": "errors",
    "safety": "safety",
    "storage": "storage",
    "all": "all",
}
_DIAGNOSTIC_HELP = (
    "Supported commands: help, status, errors, safety, storage, all.\n"
    "These are predefined read-only checks. No shell commands are executed."
)


def _execute_diagnostic_command(command):
    if not isinstance(command, str) or not command.strip() or len(command) > 64:
        return {"ok": False, "error": "command must be a string of 1–64 characters"}

    normalized = command.strip().casefold()
    if normalized in {"help", "?"}:
        return {"ok": True, "output": _DIAGNOSTIC_HELP}
    check = _DIAGNOSTIC_COMMANDS.get(normalized)
    if check is None:
        return {"ok": False, "error": "unsupported command", "help": _DIAGNOSTIC_HELP}
    return {"ok": True, "output": _diagnostic_output(check)}


@app.post("/api/diagnostics/command")
def diagnostic_command(payload: dict):
    return _execute_diagnostic_command(payload.get("command"))


@app.get("/api/logs")
def logs():
    with S.lock:
        return {"logs": S.logs[-120:]}


app.mount("/static", StaticFiles(directory=str(STATIC), html=False), name="static")


@app.on_event("startup")
def _start():
    migrate()
    character_video_store.recover_interrupted_jobs()
    restore_character_video_jobs()
    start_character_video_planner()
    start_character_video_worker()
    start_character_video_publish_scheduler()
    start_character_video_auto_scheduler()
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
# Independent Character Videos profiles and draft jobs
# ---------------------------------------------------------------------------

def _character_video_destinations():
    destinations = []
    for channel in load_channels():
        if is_connected(channel):
            destinations.append({"platform": "youtube", "id": channel["id"],
                                 "name": channel.get("name") or "YouTube channel"})
    social = get_social_media_accounts()
    for platform in ("facebook", "instagram", "tiktok"):
        for account in social.get(platform, []):
            if not isinstance(account, dict) or not account.get("id"):
                continue
            destinations.append({"platform": platform, "id": str(account["id"]),
                                 "name": account.get("name") or account.get("username") or platform.title()})
    return destinations


def _validate_character_destination(profile):
    platform = profile.get("destination_platform", "none")
    destination_id = profile.get("destination_id", "")
    if platform == "none":
        return True
    return any(item["platform"] == platform and item["id"] == destination_id
               for item in _character_video_destinations())


def _validate_character_niche(profile):
    niche = str(profile.get("niche") or "history_disasters")
    configured_niches = cfg().get("niches", [])
    if niche == "custom":
        return bool(str(profile.get("custom_niche") or "").strip())
    return niche in configured_niches


def _character_profile_response(profile):
    result = dict(profile)
    result["references"] = [
        {**reference, "url": f"/api/character-videos/profiles/{profile['id']}/references/{reference['id']}"}
        for reference in profile.get("references", [])
    ]
    return result


class CharacterVideoProfileIn(BaseModel):
    name: str = ""
    content_mode: str = "cinematic_story"
    visual_source: str = "ai_video"
    niche: str = "history_disasters"
    custom_niche: str = ""
    daily_video_target: int = 1
    auto_generate: bool = False
    auto_publish: bool = False
    use_colab_lipsync: bool = False
    target_runtime_minutes: int = 10
    scene_duration_seconds: int = 10
    aspect_ratio: str = "16:9"
    visual_style: str = "realistic"
    language: str = "en"
    voice_id: str = ""
    voice_treatment: str = "natural"
    character_description: str = ""
    story_instructions: str = ""
    destination_platform: str = "none"
    destination_id: str = ""


class CharacterVideoJobIn(BaseModel):
    profile_id: str


class CharacterVideoSceneBatchIn(BaseModel):
    batch_size: int = character_video_pipeline.SCENE_BATCH_DEFAULT


class CharacterVideoSceneRetryIn(BaseModel):
    confirm_unknown_submission: bool = False


class CharacterVideoScheduleIn(BaseModel):
    publish_at: str


class CharacterVideoColabFailureIn(BaseModel):
    error: str = ""


class CharacterVideoColabSettingsIn(BaseModel):
    public_base_url: str = ""


class CharacterVideoColabLogIn(BaseModel):
    message: str
    level: str = "info"
    job_id: str = ""
    status: str = ""

@app.delete("/api/character-videos/profiles/{profile_id}")
def delete_character_video_profile(profile_id: str):
    try:
        deleted = character_video_store.delete_profile(profile_id)
    except character_video_store.StoreError as exc:
        return {"ok": False, "error": str(exc)}
    if deleted:
        character_video_store.append_log(f"Deleted character-video profile {profile_id}")
    return {"ok": deleted, "error": "character profile not found" if not deleted else ""}

class CharacterVideoColabAuthIn(BaseModel):
    code_or_url: str = ""


class CharacterVideoProviderSettingsIn(BaseModel):
    openrouter_api_key: str = ""
    clear_api_key: bool = False
    script_key_id: str | None = None
    video_key_id: str | None = None
    selected_model_id: str = ""
    public_base_url: str = ""
    allow_paid_models: bool = False
    confirm_paid_models: bool = False


@app.get("/api/character-videos")
def character_video_bootstrap():
    provider_settings = character_video_store.load_provider_settings()
    config = cfg()
    niche_prompts = config.get("niche_prompts", {})
    niches = [{"id": niche, "name": niche.replace("_", " ").title(),
               "description": niche_prompts.get(niche, "")}
              for niche in config.get("niches", [])]
    niches.append({"id": "custom", "name": "Custom niche", "description": ""})
    return {
        "ok": True,
        "profiles": [_character_profile_response(profile)
                     for profile in character_video_store.list_profiles()],
        "jobs": character_video_store.list_jobs(),
        "destinations": _character_video_destinations(),
        "visual_styles": character_video_store.VISUAL_STYLES,
        "content_modes": character_video_store.CONTENT_MODES,
        "visual_sources": character_video_store.VISUAL_SOURCES,
        "movement_types": character_video_store.MOVEMENT_TYPES,
        "niches": niches,
        "voice_treatments": character_video_store.VOICE_TREATMENTS,
        "languages": LANG_NAMES,
        "voices": VOICE_OPTIONS,
        "provider": {
            "name": "OpenRouter video API",
            "api_key_configured": bool(provider_settings.get("openrouter_api_key")
                                        or provider_settings.get("video_key_id")
                                        or _character_video_role_keys(provider_settings, "video")),
            "script_key_configured": bool(_character_video_role_keys(provider_settings, "script")),
            "video_key_configured": bool(_character_video_role_keys(provider_settings, "video")),
            "legacy_api_key_configured": bool(provider_settings.get("openrouter_api_key")),
            "allow_paid_models": provider_settings.get("allow_paid_models") is True,
            "free_only": provider_settings.get("allow_paid_models") is not True,
            "script_key_id": provider_settings.get("script_key_id", ""),
            "video_key_id": provider_settings.get("video_key_id", ""),
            "selected_model_id": provider_settings.get("selected_model_id", ""),
            "public_base_url": provider_settings.get("public_base_url", ""),
        },
        "api_keys": [key_registry.public_key_view(key) for key in all_keys()],
        "colab": {
            "worker_token_configured": bool(
                character_video_store.load_colab_settings().get("worker_token_hash")),
            "public_base_url": character_video_store.load_colab_settings().get("public_base_url", ""),
            "google_connected": bool(character_video_store.load_colab_settings().get("oauth_credentials")),
            "runtime_status": character_video_store.load_colab_settings().get("runtime_status", "disconnected"),
        },
    }


@app.get("/api/character-videos/colab/settings")
def character_video_colab_settings():
    settings = character_video_store.load_colab_settings()
    return {"ok": True, "public_base_url": settings.get("public_base_url", ""),
            "worker_token_configured": bool(settings.get("worker_token_hash")),
            "google_connected": bool(settings.get("oauth_credentials")),
            "runtime_status": settings.get("runtime_status", "disconnected"),
            "runtime_accelerator": settings.get("runtime_accelerator", ""),
            "runtime_name": settings.get("runtime_name", "")}


@app.get("/api/character-videos/colab/logs")
def character_video_colab_logs():
    return {"ok": True, "logs": character_video_store.load_colab_logs()}


@app.post("/api/character-videos/colab/settings")
def save_character_video_colab_settings(req: CharacterVideoColabSettingsIn):
    with character_video_store.STORE_LOCK:
        settings = character_video_store.load_colab_settings()
        settings["public_base_url"] = req.public_base_url
        try:
            saved = character_video_store.save_colab_settings(settings)
        except character_video_store.StoreError as exc:
            return {"ok": False, "error": str(exc)}
    return {"ok": True, "public_base_url": saved["public_base_url"],
            "worker_token_configured": bool(saved.get("worker_token_hash")),
            "google_connected": bool(saved.get("oauth_credentials")),
            "runtime_status": saved.get("runtime_status", "disconnected")}


def _colab_worker_configured():
    settings = character_video_store.load_colab_settings()
    return bool(settings.get("worker_token_hash") or settings.get("oauth_credentials"))


@app.post("/api/character-videos/colab/worker-token")
def create_character_video_colab_worker_token():
    token = character_video_colab.create_worker_token()
    with character_video_store.STORE_LOCK:
        settings = character_video_store.load_colab_settings()
        settings["worker_token_hash"] = character_video_colab.token_hash(token)
        character_video_store.save_colab_settings(settings)
    character_video_store.append_log("Created or rotated the private Colab lip-sync worker token.")
    return {"ok": True, "token": token, "message": "Copy this token now; it will not be shown again."}


def _colab_oauth_callback_details(request):
    host = (request.headers.get("host") or "").split(":")[0]
    local = host in ("localhost", "127.0.0.1")
    if local and CLIENT_SECRET.exists():
        return CLIENT_SECRET, f"http://{host}:{request.url.port or 80}/colab/oauth2callback", "auto"
    if CLIENT_SECRET_WEB.exists():
        return CLIENT_SECRET_WEB, f"https://{host}/colab/oauth2callback", "auto"
    return CLIENT_SECRET, PASTE_REDIRECT, "paste"


@app.post("/api/character-videos/colab/connect")
def connect_character_video_colab(request: Request):
    from google_auth_oauthlib.flow import Flow

    secret, redirect_uri, mode = _colab_oauth_callback_details(request)
    if not secret.is_file():
        return {"ok": False, "error": "Google OAuth client_secret.json is missing from this Studio server."}
    try:
        flow = Flow.from_client_secrets_file(str(secret), scopes=COLAB_API_SCOPES,
                                             redirect_uri=redirect_uri,
                                             autogenerate_code_verifier=True)
        auth_url, state = flow.authorization_url(access_type="offline", prompt="consent")
    except Exception as exc:
        return {"ok": False, "error": f"Could not start Google Colab authorization: {str(exc)[:240]}"}
    now = time.time()
    for old_state, entry in list(_COLAB_OAUTH.items()):
        if now - entry[1] > 1800:
            _COLAB_OAUTH.pop(old_state, None)
    _COLAB_OAUTH[state] = (flow, now, redirect_uri, mode)
    return {"ok": True, "auth_url": auth_url, "mode": mode, "callback": redirect_uri}


def _finish_character_video_colab_oauth(code_or_url):
    from urllib.parse import parse_qs, urlparse
    text = str(code_or_url or "").strip()
    query = parse_qs(urlparse(text).query) if "://" in text else {}
    state = (query.get("state") or [None])[0]
    if query.get("error"):
        return {"ok": False, "error": f"Google authorization failed: {query['error'][0]}"}
    entry = _COLAB_OAUTH.get(state) if state else None
    if not entry:
        return {"ok": False, "error": "Google sign-in expired or state is missing; click Connect Google again."}
    flow, started, redirect_uri, _mode = entry
    if time.time() - started > 1800:
        _COLAB_OAUTH.pop(state, None)
        return {"ok": False, "error": "Google sign-in expired; click Connect Google again."}
    code = (query.get("code") or [text if "://" not in text else ""])[0]
    if not code:
        return {"ok": False, "error": "Google did not return an authorization code."}
    try:
        flow.fetch_token(code=code)
        settings = character_video_store.load_colab_settings()
        settings["oauth_credentials"] = json.loads(flow.credentials.to_json())
        character_video_store.save_colab_settings(settings)
    except Exception as exc:
        return {"ok": False, "error": f"Google rejected the Colab authorization: {str(exc)[:240]}"}
    _COLAB_OAUTH.pop(state, None)
    S.log("Google Colab GPU access connected")
    return {"ok": True, "message": "Google Colab connected. You can now start the GPU worker from Studio."}


@app.get("/colab/oauth2callback")
def character_video_colab_oauth_callback(request: Request):
    result = _finish_character_video_colab_oauth(str(request.url))
    message = result.get("message") or result.get("error") or "Google sign-in failed."
    payload = json.dumps({"type": "colab-signin", "ok": result.get("ok") is True,
                          "message": message}, ensure_ascii=False).replace("</", "<\\/")
    from html import escape
    safe_message = escape(message)
    return HTMLResponse(f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Colab GPU access</title></head>
<body style="font-family:system-ui;padding:40px;text-align:center"><h2>{safe_message}</h2>
<p id="status">You can close this window.</p><script>
(function(){{var payload={payload};try{{if(window.opener)window.opener.postMessage(payload,'*');}}catch(e){{}}
try{{localStorage.setItem('colab_oauth_callback',JSON.stringify(payload));setTimeout(function(){{localStorage.removeItem('colab_oauth_callback');}},5000);}}catch(e){{}}
setTimeout(function(){{window.close();}},1500);}})();</script></body></html>""")


@app.post("/api/character-videos/colab/finish-auth")
def finish_character_video_colab_auth(req: CharacterVideoColabAuthIn):
    return _finish_character_video_colab_oauth(req.code_or_url)


@app.post("/api/character-videos/colab/disconnect")
def disconnect_character_video_colab():
    settings = character_video_store.load_colab_settings()
    if settings.get("runtime_name") or settings.get("runtime_status") in {
            "connecting", "starting", "running", "ready", "processing", "stopping"}:
        return {"ok": False, "error": "Stop and release the Colab GPU before disconnecting Google."}
    settings["oauth_credentials"] = {}
    character_video_store.save_colab_settings(settings)
    S.log("Google Colab authorization removed")
    return {"ok": True}


def _set_colab_runtime_state(status, *, error="", runtime_name=None, accelerator=None):
    settings = character_video_store.load_colab_settings()
    settings["runtime_status"] = status
    settings["runtime_error"] = str(error or "")[:500]
    if runtime_name is not None:
        settings["runtime_name"] = runtime_name
    if accelerator is not None:
        settings["runtime_accelerator"] = accelerator
    character_video_store.save_colab_settings(settings)


def _colab_credentials():
    from google.auth.transport.requests import Request as GoogleAuthRequest
    from google.oauth2.credentials import Credentials

    settings = character_video_store.load_colab_settings()
    data = settings.get("oauth_credentials")
    if not isinstance(data, dict) or not data:
        raise RuntimeError("Connect your Google account to Colab in Studio Settings first.")
    credentials = Credentials.from_authorized_user_info(data, scopes=COLAB_API_SCOPES)
    refreshed = False
    if not credentials.valid:
        if not credentials.refresh_token:
            raise RuntimeError("Google Colab authorization expired. Disconnect and connect Google again.")
        credentials.refresh(GoogleAuthRequest())
        refreshed = True
    if refreshed:
        settings["oauth_credentials"] = json.loads(credentials.to_json())
        character_video_store.save_colab_settings(settings)
    return credentials


def _call_colab_tool(name, arguments=None, *, timeout=60):
    credentials = _colab_credentials()
    return colab_runtime.call_tool(credentials.token, name, arguments, timeout=timeout)


def _mcp_text(result):
    output = str(result.get("stdout") or "")
    if result.get("stderr"):
        output += "\n" + str(result["stderr"])
    error = result.get("executionError")
    if error:
        raise RuntimeError(f"Colab worker launch failed: {str(error)[:350]}")
    return output[:1000]


def _run_colab_gpu_worker():
    token = ""
    try:
        settings = character_video_store.load_colab_settings()
        studio_url = settings.get("public_base_url", "")
        if not studio_url:
            raise RuntimeError("Save the public Studio HTTPS URL before starting the Colab GPU.")
        if not COLAB_WORKER_SCRIPT.is_file():
            raise RuntimeError("The MuseTalk Colab worker script is missing from this installation.")
        _set_colab_runtime_state("connecting", error="")
        character_video_store.append_colab_log("Connecting to Google Colab and checking GPU eligibility.")

        runtime_data = _call_colab_tool("list_runtimes")
        runtime_name = f"runtimes/{COLAB_RUNTIME_ID}"
        runtimes = runtime_data.get("runtimes") or []
        runtime = next((item for item in runtimes if item.get("name") == runtime_name), None)
        if not runtime:
            specs = _call_colab_tool("list_runtime_specs")
            gpu_spec = colab_runtime.choose_gpu_spec(specs)
            accelerator = gpu_spec.get("accelerator", "GPU")
            _set_colab_runtime_state("starting", accelerator=accelerator)
            character_video_store.append_colab_log(
                f"Requesting an eligible Colab {accelerator} GPU runtime; availability and free-tier quotas are controlled by Google.")
            create_request = {"runtime": {"runtimeSpec": gpu_spec},
                              "requestId": str(uuid.uuid4()), "runtimeId": COLAB_RUNTIME_ID}
            try:
                created = _call_colab_tool("create_runtime", create_request, timeout=600)
            except colab_runtime.ColabApiError as exc:
                if "deadline_exceeded" not in str(exc).lower():
                    raise
                character_video_store.append_colab_log(
                    "Colab is still provisioning the GPU; checking the same runtime request again.", level="warning")
                created = _call_colab_tool("create_runtime", create_request, timeout=600)
            runtime = created.get("runtime") if isinstance(created.get("runtime"), dict) else created
            if not runtime.get("name"):
                runtime["name"] = runtime_name
            runtime_spec = runtime.get("runtimeSpec") or gpu_spec
            accelerator = runtime_spec.get("accelerator", accelerator)
        else:
            runtime_spec = runtime.get("runtimeSpec") or {}
            accelerator = runtime_spec.get("accelerator", "GPU")
            if runtime_spec.get("variant") != "VARIANT_GPU":
                raise RuntimeError("The saved Studio Colab runtime is not a GPU runtime; stop it and start again.")

        runtime_name = runtime.get("name") or runtime_name
        _set_colab_runtime_state("starting", runtime_name=runtime_name, accelerator=accelerator)
        if _COLAB_RUNTIME_STOP.is_set():
            _call_colab_tool("delete_runtime", {"name": runtime_name, "allowMissing": True}, timeout=120)
            _set_colab_runtime_state("disconnected", runtime_name="", accelerator="")
            return
        connection = runtime.get("connectionInfo") or runtime.get("connection_info")
        if not connection:
            runtime = _call_colab_tool("get_runtime", {"name": runtime_name})
            connection = runtime.get("connectionInfo") or runtime.get("connection_info")
        if not isinstance(connection, dict):
            raise RuntimeError("Colab did not provide a runtime connection. Try connecting again.")

        token = character_video_colab.create_worker_token()
        settings = character_video_store.load_colab_settings()
        settings["runtime_worker_token_hash"] = character_video_colab.token_hash(token)
        settings["runtime_worker_token_expires_at"] = time.time() + 12 * 60 * 60
        settings["runtime_status"] = "starting"
        settings["runtime_error"] = ""
        character_video_store.save_colab_settings(settings)

        session_id = f"musetalk-{uuid.uuid4().hex[:16]}"
        session_result = _call_colab_tool("create_session", {
            "parent": runtime_name, "sessionId": session_id,
        })
        session_resource = session_result.get("session") if isinstance(session_result.get("session"), dict) else session_result
        session_name = session_resource.get("name") or f"{runtime_name}/sessions/{session_id}"
        settings = character_video_store.load_colab_settings()
        settings["runtime_session_name"] = session_name
        character_video_store.save_colab_settings(settings)

        worker_source = COLAB_WORKER_SCRIPT.read_text(encoding="utf-8")
        colab_runtime.upload_text_file(connection, "content/ai_story_shorts_musetalk_worker.py", worker_source)
        if _COLAB_RUNTIME_STOP.is_set():
            _call_colab_tool("delete_runtime", {"name": runtime_name, "allowMissing": True}, timeout=120)
            _set_colab_runtime_state("disconnected", runtime_name="", accelerator="")
            return
        code = "\n".join((
            "import os, runpy",
            f"os.environ['STUDIO_URL'] = {json.dumps(studio_url)}",
            f"os.environ['STUDIO_WORKER_TOKEN'] = {json.dumps(token)}",
            "runpy.run_path('/content/ai_story_shorts_musetalk_worker.py', run_name='__main__')",
        ))
        execution = {"code": code, "executionId": str(uuid.uuid4()), "session": session_name}
        result = None
        for attempt in range(4):
            try:
                result = _call_colab_tool("execute_code", execution, timeout=630)
                break
            except colab_runtime.ColabApiError as exc:
                message = str(exc).lower()
                if ("deadline_exceeded" not in message and "deadline exceeded" not in message
                        and "unavailable" not in message):
                    raise
                current_settings = character_video_store.load_colab_settings()
                if _COLAB_RUNTIME_STOP.is_set() or (
                        current_settings.get("runtime_status") == "disconnected"
                        and not current_settings.get("runtime_name")):
                    return
                if attempt < 3:
                    character_video_store.append_colab_log(
                        f"Colab worker is still running; reconnecting to its existing execution ({attempt + 1}/3).",
                        level="warning")
                    continue
                character_video_store.append_colab_log(
                    "Colab worker is still running after the monitoring window; it continues posting progress to Studio.",
                    level="warning")
                return
        output = _mcp_text(result)
        settings = character_video_store.load_colab_settings()
        if settings.get("runtime_status") not in {"error", "idle", "disconnected"}:
            _set_colab_runtime_state("idle", runtime_name=runtime_name, accelerator=accelerator)
        _call_colab_tool("delete_session", {"name": session_name}, timeout=60)
        settings = character_video_store.load_colab_settings()
        settings["runtime_session_name"] = ""
        character_video_store.save_colab_settings(settings)
        character_video_store.append_colab_log(
            f"Colab {accelerator} GPU worker finished its run. {output.strip()[:300]}", level="success")
    except Exception as exc:
        if _COLAB_RUNTIME_STOP.is_set():
            settings = character_video_store.load_colab_settings()
            settings.update({"runtime_name": "", "runtime_status": "disconnected", "runtime_error": "",
                             "runtime_session_name": "", "runtime_accelerator": "", "runtime_worker_token_hash": "",
                             "runtime_worker_token_expires_at": 0})
            character_video_store.save_colab_settings(settings)
            return
        current_settings = character_video_store.load_colab_settings()
        if current_settings.get("runtime_status") == "disconnected" and not current_settings.get("runtime_name"):
            return
        message = str(exc or "Unknown Colab startup error")[:450]
        if token:
            message = message.replace(token, "[redacted]")
        settings = character_video_store.load_colab_settings()
        settings.update({"runtime_status": "error", "runtime_error": message,
                         "runtime_worker_token_hash": "", "runtime_worker_token_expires_at": 0})
        character_video_store.save_colab_settings(settings)
        character_video_store.append_colab_log(f"Colab GPU worker failed to start: {message}", level="error")


def _release_idle_colab_runtime():
    settings = character_video_store.load_colab_settings()
    runtime_name = settings.get("runtime_name")
    if not runtime_name or settings.get("runtime_status") != "idle":
        return
    try:
        _call_colab_tool("delete_runtime", {"name": runtime_name, "allowMissing": True}, timeout=120)
        settings = character_video_store.load_colab_settings()
        settings.update({"runtime_name": "", "runtime_status": "disconnected", "runtime_error": "",
                         "runtime_session_name": "", "runtime_accelerator": "", "runtime_worker_token_hash": "",
                         "runtime_worker_token_expires_at": 0})
        character_video_store.save_colab_settings(settings)
        character_video_store.append_colab_log("No queued lip-sync work for 30 minutes; Colab GPU was released automatically.",
                                               level="success")
    except Exception as exc:
        message = str(exc)[:400]
        _set_colab_runtime_state("error", error=message, runtime_name=runtime_name)
        character_video_store.append_colab_log(f"Automatic idle GPU release failed: {message}", level="error")


@app.get("/api/character-videos/colab/runtime/status")
def character_video_colab_runtime_status():
    settings = character_video_store.load_colab_settings()
    return {"ok": True, "google_connected": bool(settings.get("oauth_credentials")),
            "runtime_status": settings.get("runtime_status", "disconnected"),
            "runtime_accelerator": settings.get("runtime_accelerator", ""),
            "runtime_error": settings.get("runtime_error", ""),
            "runtime_name": settings.get("runtime_name", "")}


@app.post("/api/character-videos/colab/run")
def run_character_video_colab_worker():
    global _COLAB_RUNTIME_THREAD
    settings = character_video_store.load_colab_settings()
    if not settings.get("oauth_credentials"):
        return {"ok": False, "error": "Connect your Google account to Colab first."}
    if not settings.get("public_base_url"):
        return {"ok": False, "error": "Save the public Studio HTTPS URL first."}
    with _COLAB_RUNTIME_LOCK:
        if _COLAB_RUNTIME_THREAD and _COLAB_RUNTIME_THREAD.is_alive():
            return {"ok": False, "error": "Colab GPU startup is already in progress."}
        if (settings.get("runtime_status") in {"starting", "running", "ready", "processing", "connecting"}
                or (settings.get("runtime_status") == "error" and settings.get("runtime_name"))):
            return {"ok": False, "error": "The Colab GPU worker is already running. Stop it before starting another."}
        _COLAB_RUNTIME_STOP.clear()
        _COLAB_RUNTIME_THREAD = threading.Thread(target=_run_colab_gpu_worker,
                                                 name="colab-musetalk-controller", daemon=True)
        _COLAB_RUNTIME_THREAD.start()
    return {"ok": True, "message": "Colab GPU startup started. Watch the Colab worker activity log for setup and job progress."}


@app.post("/api/character-videos/colab/stop")
def stop_character_video_colab_worker():
    _COLAB_RUNTIME_STOP.set()
    settings = character_video_store.load_colab_settings()
    runtime_name = settings.get("runtime_name") or f"runtimes/{COLAB_RUNTIME_ID}"
    if not settings.get("oauth_credentials"):
        return {"ok": False, "error": "Reconnect Google before stopping the managed Colab runtime."}
    try:
        _set_colab_runtime_state("stopping", runtime_name=runtime_name)
        _call_colab_tool("delete_runtime", {"name": runtime_name, "allowMissing": True}, timeout=120)
        settings = character_video_store.load_colab_settings()
        settings.update({"runtime_name": "", "runtime_status": "disconnected", "runtime_error": "",
                         "runtime_session_name": "", "runtime_accelerator": "", "runtime_worker_token_hash": "",
                         "runtime_worker_token_expires_at": 0})
        character_video_store.save_colab_settings(settings)
        character_video_store.append_colab_log("Colab GPU runtime stopped and released.", level="success")
        return {"ok": True, "message": "Colab GPU runtime stopped."}
    except Exception as exc:
        message = str(exc)[:400]
        _set_colab_runtime_state("error", error=message, runtime_name=runtime_name)
        character_video_store.append_colab_log(f"Could not stop the Colab runtime: {message}", level="error")
        return {"ok": False, "error": message}


def _character_video_colab_notebook_response(*, download=False):
    notebook = ROOT.parent / "colab" / "character_video_lipsync.ipynb"
    if not notebook.is_file():
        return JSONResponse({"ok": False, "error": "Colab worker notebook is missing"}, status_code=404)
    public_base_url = character_video_store.load_colab_settings().get("public_base_url", "")
    if not public_base_url:
        return JSONResponse({"ok": False, "error": "Save the public Studio URL in Settings before opening the Colab notebook."},
                            status_code=400)
    try:
        notebook_data = json.loads(notebook.read_text(encoding="utf-8"))
        configured_url = False
        for cell in notebook_data.get("cells", []):
            source = cell.get("source")
            if cell.get("cell_type") != "code" or not isinstance(source, list):
                continue
            for index, line in enumerate(source):
                if line.strip() == 'STUDIO_URL = "__STUDIO_URL__"':
                    source[index] = f"STUDIO_URL = {json.dumps(public_base_url)}\n"
                    configured_url = True
        if not configured_url:
            return JSONResponse({"ok": False, "error": "Colab notebook is missing its Studio URL placeholder."},
                                status_code=500)
    except (OSError, json.JSONDecodeError) as exc:
        return JSONResponse({"ok": False, "error": f"Could not prepare Colab notebook: {str(exc)[:200]}"},
                            status_code=500)
    headers = {"Cache-Control": "private, no-store"}
    if download:
        headers["Content-Disposition"] = 'attachment; filename="character_video_lipsync.ipynb"'
    else:
        headers["Access-Control-Allow-Origin"] = "https://colab.research.google.com"
    return Response(content=json.dumps(notebook_data, ensure_ascii=False),
                    media_type="application/x-ipynb+json", headers=headers)


@app.get("/colab/character_video_lipsync.ipynb")
def public_character_video_colab_notebook():
    """Serve the secret-free notebook for Colab's open-by-URL flow."""
    return _character_video_colab_notebook_response()


@app.get("/api/character-videos/colab/notebook")
def download_character_video_colab_notebook():
    return _character_video_colab_notebook_response(download=True)


def _colab_worker_authorized(authorization):
    value = str(authorization or "")
    if not value.lower().startswith("bearer "):
        return False
    settings = character_video_store.load_colab_settings()
    token = value[7:].strip()
    if character_video_colab.verify_worker_token(token, settings.get("worker_token_hash")):
        return True
    return (settings.get("runtime_worker_token_expires_at", 0) > time.time()
            and character_video_colab.verify_worker_token(token, settings.get("runtime_worker_token_hash")))


def _colab_task_authorized(job_id, task_token):
    settings = character_video_store.load_colab_settings()
    return character_video_colab.verify_job_token(job_id, task_token, settings.get("job_tokens", {}))


def _character_video_role_keys(settings, role):
    key_id = settings.get(f"{role}_key_id")
    if key_id:
        try:
            return [key_registry.resolve_key(all_keys(), key_id, "openrouter", role)["key"]]
        except ValueError:
            return []
    if role == "video" and settings.get("openrouter_api_key"):
        return [settings["openrouter_api_key"]]
    keys = [key["key"] for key in all_keys()
            if key_registry.key_matches_role(key, "openrouter", role) and key.get("key")]
    if keys:
        return keys
    legacy_key = str(settings.get("openrouter_api_key") or "").strip()
    return [legacy_key] if legacy_key else []


@app.get("/api/character-videos/providers")
def character_video_provider_models():
    settings = character_video_store.load_provider_settings()
    try:
        models = character_video_providers.discover_openrouter_video_models(
            (_character_video_role_keys(settings, "video") or [None])[0])
    except character_video_providers.VideoProviderError as exc:
        return {"ok": False, "error": str(exc), "models": []}
    available = []
    for model in models:
        caps = character_video_providers.model_capabilities(model)
        pricing = caps.get("pricing_skus")
        if not isinstance(pricing, dict) or not pricing:
            pricing = {"status": "unknown — rejected in free-only mode"}
        available.append({
            "id": str(model.get("id"))[:200],
            "name": str(model.get("name") or model.get("id"))[:200],
            "pricing_skus": pricing,
            "cost_verified_zero": caps.get("cost_verified_zero", False),
            "capabilities": caps,
            "eligible_free_reference_video": (
                caps.get("cost_verified_zero") and caps.get("reference_conditioning")
                and isinstance(caps.get("supported_durations"), list)
                and isinstance(caps.get("supported_aspect_ratios"), list)
            ),
            "eligible_billable_reference_video": (
                caps.get("pricing_verified") and caps.get("reference_conditioning")
                and isinstance(caps.get("supported_durations"), list)
                and isinstance(caps.get("supported_aspect_ratios"), list)
            ),
        })
    return {"ok": True, "models": available,
            "free_reference_models": sum(item["eligible_free_reference_video"] for item in available),
            "message": "Models without verified zero pricing or explicit input capabilities are not eligible."}


@app.post("/api/character-videos/provider-settings")
def save_character_video_provider_settings(req: CharacterVideoProviderSettingsIn):
    if len(req.openrouter_api_key) > 500:
        return {"ok": False, "error": "OpenRouter API key is too long"}
    if len(req.selected_model_id) > 200 or len(req.public_base_url) > 500:
        return {"ok": False, "error": "model selection or public reference URL is too long"}
    if req.allow_paid_models and not req.confirm_paid_models:
        return {"ok": False, "error": "Confirm the explicit billable-model opt-in first"}
    current = character_video_store.load_provider_settings()
    script_key_id = current.get("script_key_id", "") if req.script_key_id is None else req.script_key_id.strip()
    video_key_id = current.get("video_key_id", "") if req.video_key_id is None else req.video_key_id.strip()
    for key_id, role in ((script_key_id, "script"), (video_key_id, "video")):
        if key_id:
            try:
                key_registry.resolve_key(all_keys(), key_id, "openrouter", role)
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
    if req.clear_api_key:
        api_key = ""
    elif req.openrouter_api_key.strip() and req.openrouter_api_key.strip() != "***configured***":
        api_key = req.openrouter_api_key.strip()
    else:
        api_key = current.get("openrouter_api_key", "")
    try:
        saved = character_video_store.save_provider_settings({
            "openrouter_api_key": api_key,
            "script_key_id": script_key_id,
            "video_key_id": video_key_id,
            "allow_paid_models": req.allow_paid_models,
            "selected_model_id": req.selected_model_id,
            "public_base_url": req.public_base_url,
        })
    except character_video_store.StoreError as exc:
        return {"ok": False, "error": str(exc)}
    character_video_store.append_log(
        "OpenRouter provider settings updated; "
        + ("billable models explicitly enabled." if saved["allow_paid_models"] else "free-only mode enabled."))
    return {"ok": True, "api_key_configured": bool(
                saved.get("openrouter_api_key") or saved.get("video_key_id")
                or _character_video_role_keys(saved, "video")),
            "script_key_id": saved.get("script_key_id", ""),
            "video_key_id": saved.get("video_key_id", ""),
            "allow_paid_models": saved["allow_paid_models"],
            "free_only": not saved["allow_paid_models"],
            "selected_model_id": saved["selected_model_id"],
            "public_base_url": saved["public_base_url"]}


@app.post("/api/character-videos/profiles")
def create_character_video_profile(req: CharacterVideoProfileIn):
    data = req.model_dump(exclude_unset=True)
    try:
        validated = character_video_store.validate_profile(data)
        if not _validate_character_niche(validated):
            return {"ok": False, "error": "select a configured niche or provide a custom niche description"}
        if not _validate_character_destination(validated):
            return {"ok": False, "error": "selected publishing destination is no longer connected"}
        if validated.get("use_colab_lipsync") and not _colab_worker_configured():
            return {"ok": False, "error": "connect Google Colab or create a manual Colab worker token before enabling lip sync"}
        profile = character_video_store.create_profile(data)
    except character_video_store.StoreError as exc:
        return {"ok": False, "error": str(exc)}
    character_video_store.append_log(f"Saved character-video profile: {profile['name']}")
    return {"ok": True, "profile": _character_profile_response(profile)}


@app.put("/api/character-videos/profiles/{profile_id}")
def update_character_video_profile(profile_id: str, req: CharacterVideoProfileIn):
    current = character_video_store.get_profile(profile_id)
    if not current:
        return {"ok": False, "error": "character profile not found"}
    data = req.model_dump(exclude_unset=True)
    try:
        validated = character_video_store.validate_profile(data, current)
        if not _validate_character_niche(validated):
            return {"ok": False, "error": "select a configured niche or provide a custom niche description"}
        if not _validate_character_destination(validated):
            return {"ok": False, "error": "selected publishing destination is no longer connected"}
        if validated.get("use_colab_lipsync") and not _colab_worker_configured():
            return {"ok": False, "error": "connect Google Colab or create a manual Colab worker token before enabling lip sync"}
        profile = character_video_store.update_profile(profile_id, data)
    except character_video_store.StoreError as exc:
        return {"ok": False, "error": str(exc)}
    character_video_store.append_log(f"Updated character-video profile: {profile['name']}")
    return {"ok": True, "profile": _character_profile_response(profile)}


@app.post("/api/character-videos/profiles/{profile_id}/duplicate")
def duplicate_character_video_profile(profile_id: str):
    try:
        profile = character_video_store.duplicate_profile(profile_id)
    except character_video_store.StoreError as exc:
        return {"ok": False, "error": str(exc)}
    if not profile:
        return {"ok": False, "error": "character profile not found"}
    character_video_store.append_log(f"Duplicated character-video profile: {profile['name']}")
    return {"ok": True, "profile": _character_profile_response(profile)}


@app.delete("/api/character-videos/profiles/{profile_id}")
def delete_character_video_profile(profile_id: str):
    try:
        deleted = character_video_store.delete_profile(profile_id)
    except character_video_store.StoreError as exc:
        return {"ok": False, "error": str(exc)}
    if deleted:
        character_video_store.append_log(f"Deleted character-video profile {profile_id}")
    return {"ok": deleted, "error": "character profile not found" if not deleted else ""}


def _valid_character_reference_bytes(path, kind, extension):
    if kind == "image":
        try:
            from PIL import Image
            with Image.open(path) as image:
                image.verify()
            return True
        except Exception:
            return False
    if kind == "video":
        try:
            character_video_pipeline.verify_actual_motion(path)
            return True
        except Exception:
            return False
    try:
        with Path(path).open("rb") as source:
            header = source.read(16)
        if extension == ".wav":
            return header.startswith(b"RIFF") and header[8:12] == b"WAVE"
        if extension == ".flac":
            return header.startswith(b"fLaC")
        if extension == ".ogg":
            return header.startswith(b"OggS")
        if extension == ".m4a":
            return header[4:8] == b"ftyp"
        if extension == ".mp3":
            return header.startswith(b"ID3") or (len(header) > 1 and header[0] == 0xFF and header[1] & 0xE0 == 0xE0)
    except OSError:
        return False
    return False


@app.post("/api/character-videos/profiles/{profile_id}/references")
async def upload_character_video_reference(profile_id: str, kind: str = Form(...),
                                           authorized: bool = Form(False), character_name: str = Form(""),
                                           movement_type: str = Form(""),
                                           file: UploadFile = File(...)):
    profile = character_video_store.get_profile(profile_id)
    if not profile:
        return {"ok": False, "error": "character profile not found"}
    if not authorized:
        return {"ok": False, "error": "confirm that you own or are authorized to use this reference"}
    if kind not in character_video_store.REFERENCE_EXTENSIONS:
        return {"ok": False, "error": "reference type must be image, audio, or video"}
    extension = Path(file.filename or "").suffix.lower()
    if extension not in character_video_store.REFERENCE_EXTENSIONS[kind]:
        return {"ok": False, "error": f"unsupported {kind} file type"}
    if kind == "video" and movement_type not in character_video_store.MOVEMENT_TYPES:
        return {"ok": False, "error": "choose a movement type for the avatar video"}
    assets_dir = character_video_store.ASSETS_DIR
    assets_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        assets_dir.chmod(0o700)
    except OSError:
        pass
    asset_id = uuid.uuid4().hex
    temp_path = assets_dir / f".upload-{asset_id}.part"
    final_path = assets_dir / f"{profile_id}_{asset_id}{extension}"
    size = 0
    try:
        with temp_path.open("wb") as target:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                max_size = (character_video_store.MAX_VIDEO_REFERENCE_BYTES if kind == "video"
                            else character_video_store.MAX_REFERENCE_BYTES)
                if size > max_size:
                    limit_mb = max_size // (1024 * 1024)
                    raise ValueError(f"reference file exceeds the {limit_mb} MB limit")
                target.write(chunk)
        if size == 0 or not _valid_character_reference_bytes(temp_path, kind, extension):
            raise ValueError(f"file contents do not match a supported {kind} format or the video has no real motion")
        if kind == "video":
            try:
                scan = content_safety.inspect_video_frames(temp_path)
            except content_safety.ContentSafetyError as exc:
                character_video_store.append_log(
                    f"nudity check failed for uploaded avatar movement video: {str(exc)[:300]}")
                raise
            if not scan["safe"]:
                character_video_store.append_log(
                    f"nudity check flagged uploaded avatar movement video ({scan['frame_count']} sampled frames); upload rejected.")
                raise ValueError("video upload rejected because sampled frames contain nudity")
            character_video_store.append_log(
                f"nudity check passed for uploaded avatar movement video ({scan['frame_count']} sampled frames).")
        temp_path.chmod(0o600)
        os.replace(temp_path, final_path)
        final_path.chmod(0o600)
        original_name = Path(file.filename or f"reference{extension}").name
        original_name = re.sub(r"[\x00-\x1f\x7f]", "", original_name)[:180]
        character_name = re.sub(r"[\x00-\x1f\x7f]", "", character_name).strip()[:120]
        metadata = {"id": asset_id, "kind": kind, "filename": original_name,
                    "extension": extension, "size": size, "content_type": file.content_type or "",
                    "character_name": character_name, "movement_type": movement_type if kind == "video" else "",
                    "created_at": time.time(), "authorized": True}
        if not character_video_store.add_reference(profile_id, metadata):
            final_path.unlink(missing_ok=True)
            return {"ok": False, "error": "character profile not found"}
        character_video_store.append_log(
            f"Added authorized {kind} reference to profile {profile.get('name')}")
        return {"ok": True, "reference": {
            **metadata, "url": f"/api/character-videos/profiles/{profile_id}/references/{asset_id}"}}
    except ValueError as exc:
        temp_path.unlink(missing_ok=True)
        final_path.unlink(missing_ok=True)
        return {"ok": False, "error": str(exc)}
    except content_safety.ContentSafetyError as exc:
        temp_path.unlink(missing_ok=True)
        final_path.unlink(missing_ok=True)
        return {"ok": False, "error": str(exc)}
    except OSError as exc:
        temp_path.unlink(missing_ok=True)
        final_path.unlink(missing_ok=True)
        return {"ok": False, "error": f"could not store reference: {exc}"}
    finally:
        await file.close()


@app.get("/api/character-videos/profiles/{profile_id}/references/{asset_id}")
def get_character_video_reference(profile_id: str, asset_id: str):
    reference = character_video_store.get_reference(profile_id, asset_id)
    path = character_video_store.reference_path(profile_id, asset_id)
    if not reference or not path:
        return JSONResponse({"ok": False, "error": "reference asset not found"}, status_code=404)
    media_types = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
                   ".webp": "image/webp", ".wav": "audio/wav", ".mp3": "audio/mpeg",
                   ".m4a": "audio/mp4", ".ogg": "audio/ogg", ".flac": "audio/flac",
                   ".mp4": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm",
                   ".mkv": "video/x-matroska"}
    return FileResponse(path, media_type=media_types.get(path.suffix, "application/octet-stream"),
                        filename=reference.get("filename", path.name))


def _character_video_reference_signature(profile_id, asset_id, expires):
    message = f"character-video-reference:{profile_id}:{asset_id}:{expires}".encode("utf-8")
    return hmac.new(AUTH_SECRET, message, hashlib.sha256).hexdigest()


def _character_video_reference_url(profile_id, asset_id, *, ttl_seconds=900):
    settings = character_video_store.load_provider_settings()
    public_base = str(settings.get("public_base_url") or "").rstrip("/")
    if not public_base:
        raise character_video_store.StoreError("set the public HTTPS base URL before using reference-conditioned generation")
    expires = int(time.time()) + min(max(int(ttl_seconds), 60), 3600)
    signature = _character_video_reference_signature(profile_id, asset_id, expires)
    return (f"{public_base}/api/character-videos/public-reference/{profile_id}/{asset_id}"
            f"?expires={expires}&signature={signature}")


@app.get("/api/character-videos/public-reference/{profile_id}/{asset_id}")
def get_signed_character_video_reference(profile_id: str, asset_id: str,
                                         expires: int, signature: str):
    now = int(time.time())
    if expires < now or expires > now + 3600:
        return JSONResponse({"ok": False, "error": "signed reference URL expired"}, status_code=403)
    expected = _character_video_reference_signature(profile_id, asset_id, expires)
    if not hmac.compare_digest(str(signature or ""), expected):
        return JSONResponse({"ok": False, "error": "invalid reference signature"}, status_code=403)
    reference = character_video_store.get_reference(profile_id, asset_id)
    path = character_video_store.reference_path(profile_id, asset_id)
    if not reference or reference.get("authorized") is not True or reference.get("kind") != "image" or not path:
        return JSONResponse({"ok": False, "error": "authorized image reference not found"}, status_code=404)
    media_types = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
    return FileResponse(path, media_type=media_types.get(path.suffix, "application/octet-stream"),
                        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


@app.delete("/api/character-videos/profiles/{profile_id}/references/{asset_id}")
def delete_character_video_reference(profile_id: str, asset_id: str):
    try:
        reference = character_video_store.remove_reference(profile_id, asset_id)
    except character_video_store.StoreError as exc:
        return {"ok": False, "error": str(exc)}
    if reference:
        character_video_store.append_log(f"Removed reference from profile {profile_id}")
    return {"ok": bool(reference), "error": "reference asset not found" if not reference else ""}


@app.get("/api/character-videos/jobs")
def list_character_video_jobs():
    return {"ok": True, "jobs": character_video_store.list_jobs()}


COLAB_MAX_UPLOAD_BYTES = 1024 * 1024 * 1024


def _record_colab_lipsync_failure(job_id, message):
    settings = character_video_store.load_colab_settings()
    settings.setdefault("job_tokens", {}).pop(str(job_id), None)
    character_video_store.save_colab_settings(settings)
    job = character_video_store.get_job(job_id)
    if job and job.get("status") == "lipsync_processing":
        character_video_store.update_job(job_id, {
            "status": "lipsync_failed", "lipsync_status": "failed",
            "error": str(message or "Colab lip-sync failed")[:600], "updated_at": time.time(),
        })
        character_video_store.append_log(
            f"Colab lip-sync failed: {str(message or 'unknown error')[:400]}", job_id=job_id)


@app.post("/api/character-videos/jobs/{job_id}/lipsync")
def queue_character_video_lipsync(job_id: str):
    if not _colab_worker_configured():
        return {"ok": False, "error": "connect Google Colab or create a manual Colab worker token before queueing lip sync"}
    with character_video_store.STORE_LOCK:
        jobs = character_video_store.load_jobs()
        job = jobs.get(job_id)
        if not job:
            return {"ok": False, "error": "character-video job not found"}
        profile = job.get("profile_snapshot") or {}
        if profile.get("content_mode") != "avatar_advice":
            return {"ok": False, "error": "Colab lip sync is available only for avatar-advice jobs"}
        if job.get("status") not in {"preview_ready", "lipsync_failed"}:
            return {"ok": False, "error": "only a completed, unpublished preview can be queued for lip sync"}
        output_dir = character_video_store.job_output_dir(job_id)
        if not (output_dir / "final.mp4").is_file():
            return {"ok": False, "error": "preview video is missing"}
        job.update({"status": "lipsync_queued", "lipsync_status": "queued", "error": "",
                    "updated_at": time.time()})
        character_video_store.save_jobs(jobs)
        settings = character_video_store.load_colab_settings()
        settings.setdefault("job_tokens", {}).pop(job_id, None)
        character_video_store.save_colab_settings(settings)
    character_video_store.append_log("Queued final avatar preview for MuseTalk processing in Colab.", job_id=job_id)
    return {"ok": True, "message": "Queued. Use Run All in Studio Settings to start the Colab GPU worker."}


@app.post("/api/character-videos/colab/worker/claim")
def claim_character_video_colab_job(authorization: str = Header(default="")):
    if not _colab_worker_authorized(authorization):
        return JSONResponse({"ok": False, "error": "invalid Colab worker token"}, status_code=401)
    with character_video_store.STORE_LOCK:
        jobs = character_video_store.load_jobs()
        settings = character_video_store.load_colab_settings()
        claim = character_video_colab.claim_next_job(jobs, settings.setdefault("job_tokens", {}))
        if not claim:
            return {"ok": True, "job": None}
        job = claim["job"]
        character_video_store.save_jobs(jobs)
        character_video_store.save_colab_settings(settings)
    character_video_store.append_log("Colab worker claimed lip-sync task.", job_id=job["id"])
    return {"ok": True, "job": {"id": job["id"],
                                  "duration_seconds": job.get("preview_duration_seconds") or 0},
            "task_token": claim["task_token"]}


@app.post("/api/character-videos/colab/worker/log")
def record_character_video_colab_worker_log(req: CharacterVideoColabLogIn,
                                             authorization: str = Header(default="")):
    if not _colab_worker_authorized(authorization):
        return JSONResponse({"ok": False, "error": "invalid Colab worker token"}, status_code=401)
    allowed_statuses = {"", "starting", "running", "ready", "processing", "idle", "error"}
    if (len(req.message) > 1000 or req.level not in {"info", "success", "warning", "error"}
            or req.status not in allowed_statuses):
        return JSONResponse({"ok": False, "error": "invalid Colab log entry"}, status_code=400)
    try:
        entry = character_video_store.append_colab_log(req.message, req.level, req.job_id)
    except character_video_store.StoreError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    if req.status:
        settings = character_video_store.load_colab_settings()
        settings["runtime_status"] = req.status
        settings["runtime_error"] = req.message[:500] if req.status == "error" else ""
        character_video_store.save_colab_settings(settings)
        if req.status == "idle" and settings.get("runtime_name"):
            threading.Thread(target=_release_idle_colab_runtime,
                             name="colab-idle-runtime-release", daemon=True).start()
    return {"ok": True, "log": entry}


@app.get("/api/character-videos/colab/worker/jobs/{job_id}/input")
def download_character_video_colab_input(job_id: str,
                                         x_lipsync_task_token: str = Header(default="")):
    if not _colab_task_authorized(job_id, x_lipsync_task_token):
        return JSONResponse({"ok": False, "error": "invalid or expired task token"}, status_code=401)
    job = character_video_store.get_job(job_id)
    if not job or job.get("status") != "lipsync_processing":
        return JSONResponse({"ok": False, "error": "lip-sync job is no longer active"}, status_code=404)
    try:
        path = character_video_store.job_output_dir(job_id) / "final.mp4"
    except character_video_store.StoreError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=404)
    if not path.is_file():
        return JSONResponse({"ok": False, "error": "preview video not found"}, status_code=404)
    return FileResponse(path, media_type="video/mp4", filename="avatar_preview.mp4",
                        headers={"Cache-Control": "private, no-store"})


@app.post("/api/character-videos/colab/worker/jobs/{job_id}/failed")
def fail_character_video_colab_job(job_id: str, req: CharacterVideoColabFailureIn,
                                   x_lipsync_task_token: str = Header(default="")):
    if not _colab_task_authorized(job_id, x_lipsync_task_token):
        return JSONResponse({"ok": False, "error": "invalid or expired task token"}, status_code=401)
    _record_colab_lipsync_failure(job_id, req.error)
    return {"ok": True}


def _validate_colab_lipsync_video(path, expected_duration):
    expected = float(expected_duration or 0)
    character_video_pipeline.verify_actual_motion(path, expected_duration=expected if expected > 0 else None)
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        sibling = Path(FFMPEG).with_name("ffprobe")
        ffprobe = str(sibling) if sibling.is_file() else None
    if not ffprobe:
        raise RuntimeError("ffprobe is required to validate the returned audio/video streams")
    result = subprocess.run(
        [ffprobe, "-v", "error", "-show_entries", "stream=codec_type", "-of", "json", str(path)],
        capture_output=True, text=True, timeout=30, check=True)
    streams = json.loads(result.stdout).get("streams", [])
    stream_types = {stream.get("codec_type") for stream in streams}
    if not {"video", "audio"}.issubset(stream_types):
        raise RuntimeError("returned MP4 must contain both video and lip-synced audio")
    scan = content_safety.inspect_video_frames(path)
    if not scan.get("safe"):
        raise content_safety.ContentSafetyError("returned lip-synced video was flagged by the safety scan")
    return scan


@app.post("/api/character-videos/colab/worker/jobs/{job_id}/complete")
def complete_character_video_colab_job(job_id: str, file: UploadFile = File(...),
                                       x_lipsync_task_token: str = Header(default="")):
    if not _colab_task_authorized(job_id, x_lipsync_task_token):
        return JSONResponse({"ok": False, "error": "invalid or expired task token"}, status_code=401)
    job = character_video_store.get_job(job_id)
    if not job or job.get("status") != "lipsync_processing":
        return JSONResponse({"ok": False, "error": "lip-sync job is no longer active"}, status_code=404)
    if Path(file.filename or "").suffix.lower() != ".mp4":
        _record_colab_lipsync_failure(job_id, "Colab must return an MP4 file")
        return JSONResponse({"ok": False, "error": "Colab must return an MP4 file"}, status_code=400)
    output_dir = character_video_store.job_output_dir(job_id)
    temporary = output_dir / f".lipsync-{uuid.uuid4().hex}.mp4"
    size = 0
    header = b""
    try:
        with temporary.open("wb") as target:
            while True:
                chunk = file.file.read(8 * 1024 * 1024)
                if not chunk:
                    break
                if not header:
                    header = chunk[:64]
                size += len(chunk)
                if size > COLAB_MAX_UPLOAD_BYTES:
                    raise ValueError("returned MP4 exceeds the 1 GiB upload limit")
                target.write(chunk)
        if size < 1024 or b"ftyp" not in header[:32]:
            raise ValueError("returned file is not a valid MP4")
        scan = _validate_colab_lipsync_video(temporary, job.get("preview_duration_seconds"))
        final_path = output_dir / "final.mp4"
        if not final_path.is_file():
            raise ValueError("the original preview disappeared before lip-sync could be installed")
        backup_path = output_dir / f"final.pre-lipsync-{uuid.uuid4().hex}.mp4"
        os.replace(final_path, backup_path)
        try:
            os.replace(temporary, final_path)
        except Exception:
            os.replace(backup_path, final_path)
            raise
    except Exception as exc:
        temporary.unlink(missing_ok=True)
        message = str(exc)[:500]
        _record_colab_lipsync_failure(job_id, message)
        return JSONResponse({"ok": False, "error": message}, status_code=400)
    settings = character_video_store.load_colab_settings()
    settings.setdefault("job_tokens", {}).pop(job_id, None)
    character_video_store.save_colab_settings(settings)
    character_video_store.update_job(job_id, {
        "status": "preview_ready", "lipsync_status": "completed", "error": "",
        "lipsync_completed_at": time.time(), "updated_at": time.time(),
        "preview_file": "final.mp4", "lipsync_safety_scan": scan,
        "audio_disclaimer": "Narration is TTS-generated and was processed for avatar lip synchronization; review the face/voice alignment before publishing.",
    })
    character_video_store.append_log(
        f"Colab lip-sync returned a validated video; nudity check passed for {scan['frame_count']} sampled frames.",
        job_id=job_id)
    refreshed = character_video_store.get_job(job_id)
    profile = (refreshed or {}).get("profile_snapshot") or {}
    if profile.get("auto_publish") is True:
        if _validate_character_destination(profile):
            character_video_store.update_job(job_id, {"status": "publishing"})
            _execute_character_video_publish(job_id)
        else:
            character_video_store.append_log(
                "Auto-publish is enabled but the destination is no longer connected; lip-synced preview awaits review.",
                job_id=job_id)
    return {"ok": True, "message": "Lip-synced preview installed; the configured review/publishing flow can continue."}


CHARACTER_VIDEO_QUEUE = thread_queue.Queue()
CHARACTER_VIDEO_QUEUE_LOCK = threading.Lock()
CHARACTER_VIDEO_QUEUED_IDS = set()
CHARACTER_VIDEO_WORKER_STARTED = False
CHARACTER_VIDEO_PLAN_QUEUE = thread_queue.Queue()
CHARACTER_VIDEO_PLAN_QUEUE_LOCK = threading.Lock()
CHARACTER_VIDEO_PLAN_QUEUED_IDS = set()
CHARACTER_VIDEO_PLANNER_STARTED = False
CHARACTER_VIDEO_SCENE_PROGRESS_LOCK = threading.Lock()
CHARACTER_VIDEO_SCENE_WORKERS = 3
CHARACTER_VIDEO_PUBLISH_SCHEDULER_STARTED = False
CHARACTER_VIDEO_PUBLISH_SCHEDULER_LOCK = threading.Lock()
CHARACTER_VIDEO_AUTO_SCHEDULER_STARTED = False
CHARACTER_VIDEO_AUTO_SCHEDULER_LOCK = threading.Lock()


def _character_video_job_canceled(job_id):
    job = character_video_store.get_job(job_id)
    return not job or job.get("status") == "canceled"


def _character_video_scene_checkpoint(job_id, scene_index, updates):
    with CHARACTER_VIDEO_SCENE_PROGRESS_LOCK:
        job = character_video_store.get_job(job_id)
        if not job or job.get("status") == "canceled":
            return
        progress = list(job.get("scene_progress") or [])
        index = next((i for i, item in enumerate(progress) if item.get("index") == scene_index), None)
        item = dict(progress[index]) if index is not None else {"index": scene_index, "attempt": 0}
        updates = dict(updates or {})
        if updates.pop("clear_provider_job_id", False):
            item.pop("provider_job_id", None)
        item.update(updates)
        if index is None:
            progress.append(item)
        else:
            progress[index] = item
        completed = sum(1 for entry in progress if entry.get("status") == "completed")
        total = max(1, int(job.get("total_scene_count") or len(job.get("scene_plan") or []) or 1))
        percent = min(99, round(completed * 100 / total))
        character_video_store.update_job(job_id, {"scene_progress": progress, "progress_percent": percent})


def _character_video_reference_urls(profile, settings):
    if not settings.get("public_base_url"):
        raise character_video_pipeline.StoryPlanError(
            "configure a public HTTPS base URL before sending private references to the provider")
    urls = {}
    for reference in profile.get("references", []):
        if reference.get("kind") != "image":
            continue
        if reference.get("authorized") is not True:
            raise character_video_pipeline.StoryPlanError("an image reference is not marked authorized")
        if not character_video_store.reference_path(profile["id"], reference.get("id")):
            raise character_video_pipeline.StoryPlanError(
                f"authorized image reference is missing: {reference.get('filename', 'unknown file')}")
        urls[reference["id"]] = _character_video_reference_url(profile["id"], reference["id"])
    return urls


def _enqueue_character_video_job(job_id, retry_scene_indices=None):
    with CHARACTER_VIDEO_QUEUE_LOCK:
        if job_id in CHARACTER_VIDEO_QUEUED_IDS:
            return False
        job = character_video_store.get_job(job_id)
        if not job or job.get("status") == "canceled":
            return False
        updates = {"status": "queued", "error": "", "retry_scene_indices": list(retry_scene_indices or [])}
        if job.get("status") == "plan_ready":
            updates["plan_progress_percent"] = 100
            updates["progress_percent"] = 0
        character_video_store.update_job(job_id, updates)
        CHARACTER_VIDEO_QUEUED_IDS.add(job_id)
        CHARACTER_VIDEO_QUEUE.put(job_id)
        return True


def _enqueue_character_video_plan(job_id):
    with CHARACTER_VIDEO_PLAN_QUEUE_LOCK:
        if job_id in CHARACTER_VIDEO_PLAN_QUEUED_IDS:
            return False
        job = character_video_store.get_job(job_id)
        if not job or job.get("status") == "canceled":
            return False
        character_video_store.update_job(job_id, {"status": "story_planning", "error": ""})
        CHARACTER_VIDEO_PLAN_QUEUED_IDS.add(job_id)
        CHARACTER_VIDEO_PLAN_QUEUE.put(job_id)
        return True


def restore_character_video_jobs():
    restored = 0
    for job in character_video_store.list_jobs():
        if job.get("status") != "interrupted":
            continue
        total = int(job.get("total_scene_count") or 0)
        if total and len(job.get("scene_plan") or []) == total:
            restored += int(_enqueue_character_video_job(job["id"]))
        else:
            restored += int(_enqueue_character_video_plan(job["id"]))
    if restored:
        character_video_store.append_log(
            f"Restored {restored} interrupted character-video planning/generation job(s) to their separate queues.")
    return restored


def start_character_video_planner():
    global CHARACTER_VIDEO_PLANNER_STARTED
    with CHARACTER_VIDEO_PLAN_QUEUE_LOCK:
        if CHARACTER_VIDEO_PLANNER_STARTED:
            return
        CHARACTER_VIDEO_PLANNER_STARTED = True
        threading.Thread(target=character_video_planner_loop, daemon=True,
                         name="character-video-planner").start()


def start_character_video_worker():
    global CHARACTER_VIDEO_WORKER_STARTED
    with CHARACTER_VIDEO_QUEUE_LOCK:
        if CHARACTER_VIDEO_WORKER_STARTED:
            return
        CHARACTER_VIDEO_WORKER_STARTED = True
        threading.Thread(target=character_video_worker_loop, daemon=True,
                         name="character-video-worker").start()


def character_video_planner_loop():
    while True:
        job_id = CHARACTER_VIDEO_PLAN_QUEUE.get()
        try:
            _plan_and_queue_character_video_job(job_id)
        except Exception as exc:
            job = character_video_store.get_job(job_id)
            if job and job.get("status") != "canceled":
                message = f"Character-video planning failed: {str(exc)[:700]}"
                character_video_store.update_job(job_id, {"status": "failed", "error": message})
                character_video_store.append_log(message, job_id=job_id)
        finally:
            with CHARACTER_VIDEO_PLAN_QUEUE_LOCK:
                CHARACTER_VIDEO_PLAN_QUEUED_IDS.discard(job_id)
            CHARACTER_VIDEO_PLAN_QUEUE.task_done()


def _plan_and_queue_character_video_job(job_id):
    job = character_video_store.get_job(job_id)
    if not job or job.get("status") == "canceled":
        return
    profile = job.get("profile_snapshot") or {}
    if not job.get("story_plan"):
        character_video_store.update_job(job_id, {
            "status": "story_planning", "plan_status": "story_planning", "error": ""})
        character_video_store.append_log(
            f"Building the story and character bible from the saved {profile.get('niche', 'custom')} niche and instructions.",
            job_id=job_id)
        blueprint = character_video_pipeline.create_story_blueprint(profile)
        current = character_video_store.get_job(job_id)
        if not current or current.get("status") == "canceled":
            return
        total_scenes = int(blueprint["planned_scene_count"])
        job = character_video_store.update_job(job_id, {
            "status": "scene_planning", "plan_status": "blueprint_ready",
            "story_plan": blueprint, "scene_plan": [], "next_scene_index": 1,
            "total_scene_count": total_scenes, "plan_progress_percent": 0,
            "progress_percent": 0, "error": ""})
        character_video_store.append_log(
            f"Saved the story bible; automatically planning {total_scenes} detailed scenes.",
            job_id=job_id)

    while True:
        job = character_video_store.get_job(job_id)
        if not job or job.get("status") == "canceled":
            return
        profile = job.get("profile_snapshot") or {}
        blueprint = job.get("story_plan") or {}
        total_scenes = int(job.get("total_scene_count") or blueprint.get("planned_scene_count") or 0)
        start_index = int(job.get("next_scene_index") or 1)
        if start_index > total_scenes:
            break
        count = min(character_video_pipeline.SCENE_BATCH_MAX, total_scenes - start_index + 1)
        character_video_store.update_job(job_id, {
            "status": "scene_planning", "plan_status": "scene_planning", "error": ""})
        scenes = character_video_pipeline.plan_scene_batch(
            profile, blueprint, start_index, count, previous_scenes=job.get("scene_plan", []))
        current = character_video_store.get_job(job_id)
        if not current or current.get("status") == "canceled":
            return
        scene_plan = list(current.get("scene_plan") or []) + scenes
        next_scene = start_index + len(scenes)
        complete = next_scene > total_scenes
        progress = round(len(scene_plan) * 100 / max(1, total_scenes))
        character_video_store.update_job(job_id, {
            "status": "plan_ready" if complete else "scene_planning",
            "plan_status": "plan_ready" if complete else "scene_batch_ready",
            "scene_plan": scene_plan, "next_scene_index": next_scene,
            "total_scene_count": total_scenes, "plan_progress_percent": progress,
            "error": ""})
        character_video_store.append_log(
            f"Automatically saved scene plan {start_index}-{next_scene - 1} of {total_scenes} ({progress}%).",
            job_id=job_id)

    job = character_video_store.get_job(job_id)
    if not job or job.get("status") == "canceled":
        return
    try:
        model, _capabilities = _preflight_character_video_job(job)
    except (character_video_pipeline.StoryPlanError, character_video_providers.VideoProviderError) as exc:
        message = f"Story and scene plan are saved, but video generation is blocked: {str(exc)[:600]}"
        character_video_store.update_job(job_id, {"status": "failed", "error": message})
        character_video_store.append_log(message, job_id=job_id)
        return
    if _enqueue_character_video_job(job_id):
        character_video_store.append_log(
            f"Full scene plan complete; queued all scenes for model {model['id']}.", job_id=job_id)


def start_character_video_publish_scheduler():
    global CHARACTER_VIDEO_PUBLISH_SCHEDULER_STARTED
    with CHARACTER_VIDEO_PUBLISH_SCHEDULER_LOCK:
        if CHARACTER_VIDEO_PUBLISH_SCHEDULER_STARTED:
            return
        CHARACTER_VIDEO_PUBLISH_SCHEDULER_STARTED = True
        threading.Thread(target=character_video_publish_scheduler_loop, daemon=True,
                         name="character-video-publish-scheduler").start()


def start_character_video_auto_scheduler():
    global CHARACTER_VIDEO_AUTO_SCHEDULER_STARTED
    with CHARACTER_VIDEO_AUTO_SCHEDULER_LOCK:
        if CHARACTER_VIDEO_AUTO_SCHEDULER_STARTED:
            return
        CHARACTER_VIDEO_AUTO_SCHEDULER_STARTED = True
        threading.Thread(target=character_video_auto_scheduler_loop, daemon=True,
                         name="character-video-auto-scheduler").start()


def character_video_auto_scheduler_loop():
    while True:
        try:
            _enqueue_daily_character_video_jobs()
        except Exception as exc:
            character_video_store.append_log(
                f"Automatic profile scheduler error: {str(exc)[:500]}")
        time.sleep(30)


def _enqueue_daily_character_video_jobs(now=None):
    now = float(now or time.time())
    local_today = datetime.fromtimestamp(now).date()
    day_start = datetime.combine(local_today, datetime.min.time()).timestamp()
    day_end = day_start + 86400
    jobs = character_video_store.list_jobs()
    settings = character_video_store.load_provider_settings()
    queued = 0
    for profile in character_video_store.list_profiles():
        if profile.get("auto_generate") is not True:
            continue
        uses_uploaded_clips = (profile.get("content_mode") == "avatar_advice"
                               and profile.get("visual_source") == "uploaded_clips")
        if uses_uploaded_clips:
            if not any(reference.get("kind") == "video" and reference.get("authorized") is True
                       for reference in profile.get("references", [])):
                continue
        elif not _character_video_role_keys(settings, "video") or not settings.get("selected_model_id"):
            continue
        made_today = sum(1 for job in jobs
                         if job.get("profile_id") == profile.get("id")
                         and day_start <= float(job.get("created_at") or 0) < day_end
                         and job.get("status") != "canceled")
        target = int(profile.get("daily_video_target") or 1)
        for _ in range(max(0, target - made_today)):
            try:
                job = character_video_store.create_job(profile["id"])
            except character_video_store.StoreError as exc:
                character_video_store.append_log(
                    f"Automatic generation skipped for {profile.get('name', 'profile')}: {str(exc)[:300]}")
                break
            jobs.append(job)
            if _enqueue_character_video_plan(job["id"]):
                queued += 1
                made_today += 1
                character_video_store.append_log(
                    f"Automatic daily target: queued job {made_today}/{target} for {profile.get('name', 'profile')}.",
                    job_id=job["id"])
    return queued


def character_video_worker_loop():
    while True:
        job_id = CHARACTER_VIDEO_QUEUE.get()
        try:
            _run_character_video_job(job_id)
        except Exception as exc:
            job = character_video_store.get_job(job_id)
            if job and job.get("status") != "canceled":
                message = f"Character-video worker failed: {str(exc)[:700]}"
                character_video_store.update_job(job_id, {"status": "failed", "error": message})
                character_video_store.append_log(message, job_id=job_id)
        finally:
            with CHARACTER_VIDEO_QUEUE_LOCK:
                CHARACTER_VIDEO_QUEUED_IDS.discard(job_id)
            CHARACTER_VIDEO_QUEUE.task_done()


def _run_character_video_job(job_id):
    job = character_video_store.get_job(job_id)
    if not job or job.get("status") == "canceled":
        return
    profile = job.get("profile_snapshot") or {}
    scene_plan = job.get("scene_plan") or []
    total = int(job.get("total_scene_count") or 0)
    if not total or len(scene_plan) != total:
        raise character_video_pipeline.StoryPlanError("complete the saved scene plan before generating video")
    uses_uploaded_clips = (profile.get("content_mode") == "avatar_advice"
                           and profile.get("visual_source") == "uploaded_clips")
    settings = character_video_store.load_provider_settings()
    model, capabilities = _preflight_character_video_job(job)
    reference_urls = {} if uses_uploaded_clips else _character_video_reference_urls(
        profile, character_video_store.load_provider_settings())

    output_dir = character_video_store.job_output_dir(job_id)
    job = character_video_store.update_job(job_id, {
        "status": "running", "error": "", "started_at": time.time(),
        "preview_file": "", "publication": None,
        "progress_percent": min(99, round(sum(1 for item in job.get("scene_progress", [])
                                                if item.get("status") == "completed") * 100 / max(1, total))),
    })
    progress_by_scene = {item.get("index"): item for item in job.get("scene_progress", [])}
    for scene in scene_plan:
        progress_by_scene.setdefault(scene["index"], {"index": scene["index"], "status": "pending",
                                                       "progress": 0, "attempt": 0})
    job = character_video_store.update_job(job_id, {
        "scene_progress": [progress_by_scene[scene["index"]] for scene in scene_plan]})
    retry_only = {int(index) for index in job.get("retry_scene_indices", [])}
    selected_scenes = [scene for scene in scene_plan if not retry_only or scene["index"] in retry_only]

    def generate_one_scene(scene):
        if _character_video_job_canceled(job_id):
            character_video_store.append_log("Stopped scene worker after cancellation; provider jobs may still finish remotely.",
                                             job_id=job_id)
            return
        index = scene["index"]
        current_job = character_video_store.get_job(job_id) or {}
        previous = next((item for item in current_job.get("scene_progress", [])
                         if item.get("index") == index), progress_by_scene.get(index, {}))
        scene_video = output_dir / f"scene_{index:04d}_provider.mp4"
        normalized_video = output_dir / f"scene_{index:04d}_normalized.mp4"
        final_scene = output_dir / f"scene_{index:04d}_final.mp4"
        asset_rel = final_scene.name
        if (index not in retry_only and previous.get("status") == "completed"
                and (output_dir / str(previous.get("asset_file") or asset_rel)).is_file()):
            return
        if index in retry_only:
            normalized_video.unlink(missing_ok=True)
            final_scene.unlink(missing_ok=True)
            if scene_video.is_file() and scene_video.stat().st_size:
                try:
                    character_video_pipeline.verify_actual_motion(
                        scene_video, expected_duration=scene["duration_seconds"])
                except character_video_pipeline.StoryPlanError:
                    scene_video.unlink(missing_ok=True)
            if not scene_video.exists():
                terminal_provider_status = previous.get("provider_status") in {"failed", "cancelled", "expired"}
                if previous.get("provider_job_id") and not terminal_provider_status:
                    _character_video_scene_checkpoint(job_id, index, {
                        "status": "queued", "progress": 0, "error": ""})
                else:
                    previous = {"index": index, "attempt": 0}
                    _character_video_scene_checkpoint(job_id, index, {
                        "status": "queued", "progress": 0, "error": "", "clear_provider_job_id": True})
            else:
                _character_video_scene_checkpoint(job_id, index, {
                    "status": "queued", "progress": 0, "error": ""})

        if (not uses_uploaded_clips and previous.get("status") == "submitting"
                and not previous.get("provider_job_id")
                and not scene_video.is_file()):
            message = "Worker stopped while a provider submission was in progress; provider may have accepted it. Check provider activity before retrying."
            _character_video_scene_checkpoint(job_id, index, {
                "status": "submit_unknown", "submission_outcome_unknown": True,
                "progress": 0, "error": message})
            character_video_store.append_log(f"Scene {index}: {message}", job_id=job_id)
            return

        try:
            if uses_uploaded_clips:
                reference = character_video_pipeline.select_uploaded_movement_reference(
                    profile, scene, index)
                source_video = character_video_store.reference_path(profile["id"], reference["id"])
                if not source_video:
                    raise character_video_pipeline.StoryPlanError(
                        f"avatar movement video is missing: {reference.get('filename', 'unknown file')}")
                motion = character_video_pipeline.verify_actual_motion(source_video)
                _character_video_scene_checkpoint(job_id, index, {
                    "status": "normalizing", "attempt": int(previous.get("attempt", 0)) + 1,
                    "provider_model": f"uploaded movement: {reference.get('movement_type', 'other')}",
                    "error": ""})
                character_video_pipeline.normalize_scene_video(
                    source_video, normalized_video, profile["aspect_ratio"],
                    scene["duration_seconds"], loop_input=True)
                generation = {"path": str(source_video), "provider_job_id": "",
                              "provider_model": f"uploaded movement: {reference.get('movement_type', 'other')}",
                              "motion_check": motion}
            else:
                provider_job_id = str(previous.get("provider_job_id") or "")
                if not scene_video.is_file():
                    character_video_pipeline._scene_reference_inputs(scene, reference_urls, capabilities)
                if not provider_job_id and not scene_video.is_file():
                    _character_video_scene_checkpoint(job_id, index, {
                        "status": "submitting", "attempt": int(previous.get("attempt", 0)) + 1,
                        "error": ""})
                if scene_video.is_file() and scene_video.stat().st_size:
                    motion = character_video_pipeline.verify_actual_motion(
                        scene_video, expected_duration=scene["duration_seconds"])
                    generation = {"path": str(scene_video), "provider_job_id": provider_job_id,
                                  "provider_model": model["id"],
                                  "provider_usage_cost": previous.get("provider_usage_cost"),
                                  "motion_check": motion}
                else:
                    generation = character_video_pipeline.generate_scene_video(
                        profile, scene, model, capabilities, settings, reference_urls, scene_video,
                        existing_provider_job_id=provider_job_id,
                        checkpoint=lambda state, scene_index=index: _character_video_scene_checkpoint(
                            job_id, scene_index, state),
                        canceled=lambda current_job_id=job_id: _character_video_job_canceled(current_job_id))
                _character_video_scene_checkpoint(job_id, index, {
                    "status": "normalizing", "provider_job_id": generation.get("provider_job_id"),
                    "provider_model": generation.get("provider_model"),
                    "provider_usage_cost": generation.get("provider_usage_cost"),
                    "motion_check": generation.get("motion_check"), "error": ""})
                if _character_video_job_canceled(job_id):
                    return
                character_video_pipeline.normalize_scene_video(
                    scene_video, normalized_video, profile["aspect_ratio"], scene["duration_seconds"])
            _character_video_scene_checkpoint(job_id, index, {"status": "voiceover", "progress": 92})
            audio = character_video_pipeline.add_scene_voiceover(
                normalized_video, scene, profile, final_scene)
            _character_video_scene_checkpoint(job_id, index, {
                "status": "completed", "progress": 100, "asset_file": asset_rel,
                "audio_mode": audio["audio_mode"], "error": ""})
            character_video_store.append_log(f"Completed moving scene {index}/{total}.", job_id=job_id)
        except character_video_pipeline.StoryPlanError as exc:
            if _character_video_job_canceled(job_id):
                return
            _character_video_scene_checkpoint(job_id, index, {
                "status": "failed", "progress": 0, "error": str(exc)[:700]})
            character_video_store.append_log(f"Scene {index} failed: {str(exc)[:600]}", job_id=job_id)
        except character_video_providers.SubmissionOutcomeUnknown as exc:
            if _character_video_job_canceled(job_id):
                return
            message = f"Provider submission outcome is unknown; inspect provider activity before retrying: {str(exc)[:500]}"
            _character_video_scene_checkpoint(job_id, index, {
                "status": "submit_unknown", "progress": 0, "error": message,
                "submission_outcome_unknown": True})
            character_video_store.append_log(f"Scene {index}: {message}", job_id=job_id)
        except Exception as exc:
            if _character_video_job_canceled(job_id):
                return
            _character_video_scene_checkpoint(job_id, index, {
                "status": "failed", "progress": 0, "error": str(exc)[:700]})
            character_video_store.append_log(f"Scene {index} failed: {str(exc)[:600]}", job_id=job_id)

    if selected_scenes:
        worker_count = min(CHARACTER_VIDEO_SCENE_WORKERS, len(selected_scenes))
        character_video_store.append_log(
            f"Generating {len(selected_scenes)} scene(s) with up to {worker_count} concurrent scene workers.",
            job_id=job_id)
        with ThreadPoolExecutor(max_workers=worker_count, thread_name_prefix="character-scene") as executor:
            futures = [executor.submit(generate_one_scene, scene) for scene in selected_scenes]
            for future in as_completed(futures):
                future.result()

    job = character_video_store.get_job(job_id)
    if not job or job.get("status") == "canceled":
        return
    progress_by_scene = {item.get("index"): item for item in job.get("scene_progress", [])}
    failures = [index for index in range(1, total + 1)
                if progress_by_scene.get(index, {}).get("status") != "completed"]
    if failures:
        message = f"{len(failures)} scene(s) are not complete: {', '.join(map(str, failures[:20]))}"
        character_video_store.update_job(job_id, {"status": "failed", "error": message,
                                                 "retry_scene_indices": []})
        character_video_store.append_log(message, job_id=job_id)
        return
    character_video_store.update_job(job_id, {"status": "assembling", "error": "",
                                               "retry_scene_indices": [], "assembly_progress": 10})
    scene_paths = [output_dir / progress_by_scene[index]["asset_file"]
                   for index in range(1, total + 1)]
    final_video = output_dir / "final.mp4"
    character_video_pipeline.assemble_scene_videos(scene_paths, final_video)
    words_by_scene = [character_video_pipeline.shorts_pipeline.load_json(
        (output_dir / progress_by_scene[index]["asset_file"]).with_suffix(".words.json"), [])
        for index in range(1, total + 1)]
    captioned_video = output_dir / "final-captioned.mp4"
    character_video_pipeline.burn_scene_captions(
        final_video, words_by_scene, scene_plan, captioned_video,
        aspect_ratio=profile.get("aspect_ratio", "9:16"))
    os.replace(captioned_video, final_video)
    try:
        scan = content_safety.inspect_video_frames(final_video)
    except content_safety.ContentSafetyError as exc:
        character_video_store.append_log(f"nudity check failed for final preview: {str(exc)[:300]}.", job_id=job_id)
        raise
    character_video_store.append_log(
        f"nudity check {'passed' if scan['safe'] else 'flagged'} for {scan['frame_count']} sampled preview frames.",
        job_id=job_id)
    if not scan["safe"]:
        raise content_safety.ContentSafetyError("final preview blocked because sampled frames contain nudity")
    use_colab_lipsync = (profile.get("content_mode") == "avatar_advice"
                         and profile.get("use_colab_lipsync") is True)
    job = character_video_store.update_job(job_id, {
        "status": "lipsync_queued" if use_colab_lipsync else "preview_ready",
        "lipsync_status": "queued" if use_colab_lipsync else "",
        "error": "", "progress_percent": 100,
        "assembly_progress": 100, "preview_file": final_video.name,
        "preview_duration_seconds": sum(int(scene["duration_seconds"]) for scene in scene_plan),
        "audio_disclaimer": ("Narration is TTS-generated; this preview is waiting for MuseTalk lip synchronization in Colab."
                             if use_colab_lipsync else
                             "Narration uses one selected TTS voice as a voiceover; it is not character-specific voice cloning or lip-synced."),
    })
    if use_colab_lipsync:
        character_video_store.append_log(
            f"Assembled preview ({job['preview_duration_seconds']} seconds) and queued it for Colab lip synchronization; publishing is paused until return.",
            job_id=job_id)
    else:
        character_video_store.append_log(
            f"Assembled review preview ({job['preview_duration_seconds']} seconds). Explicit approval is required before publishing.",
            job_id=job_id)
    if profile.get("auto_publish") is True and not use_colab_lipsync:
        if _validate_character_destination(profile):
            character_video_store.update_job(job_id, {"status": "publishing"})
            character_video_store.append_log(
                "Profile explicitly allows automatic publishing; sending the completed preview to its selected destination.",
                job_id=job_id)
            _execute_character_video_publish(job_id)
        else:
            character_video_store.append_log(
                "Automatic publishing was enabled, but the selected destination is no longer connected; preview awaits review.",
                job_id=job_id)


def _preflight_character_video_job(job):
    profile = job.get("profile_snapshot") or {}
    settings = character_video_store.load_provider_settings()
    model, capabilities, _resolution = character_video_pipeline.discover_selected_video_model(profile, settings)
    reference_urls = _character_video_reference_urls(profile, settings)
    scene_plan = job.get("scene_plan") or []
    total = int(job.get("total_scene_count") or 0)
    if not total or len(scene_plan) != total:
        raise character_video_pipeline.StoryPlanError("all scene plans must be completed before generation")
    uses_uploaded_clips = (profile.get("content_mode") == "avatar_advice"
                           and profile.get("visual_source") == "uploaded_clips")
    if uses_uploaded_clips:
        character_video_pipeline.validate_uploaded_movement_clips(profile)
        return None, {}
    model, capabilities, _resolution = character_video_pipeline.discover_selected_video_model(profile, settings)
    reference_urls = _character_video_reference_urls(profile, settings)
    for scene in scene_plan:
        character_video_pipeline._scene_reference_inputs(scene, reference_urls, capabilities)
    return model, capabilities


@app.post("/api/character-videos/jobs/{job_id}/generate")
def start_character_video_generation(job_id: str):
    job = character_video_store.get_job(job_id)
    if not job:
        return {"ok": False, "error": "character-video job not found"}
    if job.get("status") not in {"plan_ready", "interrupted"}:
        return {"ok": False, "error": "complete/review the scene plan first; retry failed scenes individually"}
    try:
        model, _capabilities = _preflight_character_video_job(job)
    except (character_video_pipeline.StoryPlanError, character_video_providers.VideoProviderError) as exc:
        character_video_store.append_log(f"Generation preflight blocked: {str(exc)[:600]}", job_id=job_id)
        return {"ok": False, "error": str(exc)}
    if not _enqueue_character_video_job(job_id):
        return {"ok": False, "error": "job is already queued or canceled"}
    model_label = model["id"] if model else "uploaded avatar movement clips"
    character_video_store.append_log(f"Queued character-video job using {model_label}.", job_id=job_id)
    return {"ok": True, "message": "Queued in the separate character-video worker.",
            "job": character_video_store.get_job(job_id)}


@app.post("/api/character-videos/jobs/{job_id}/scenes/{scene_index}/retry")
def retry_character_video_scene(job_id: str, scene_index: int, req: CharacterVideoSceneRetryIn):
    job = character_video_store.get_job(job_id)
    if not job:
        return {"ok": False, "error": "character-video job not found"}
    if job.get("status") not in {"failed", "interrupted"}:
        return {"ok": False, "error": "only a failed or interrupted job can retry a scene"}
    scene_progress = next((item for item in job.get("scene_progress", [])
                           if item.get("index") == scene_index), None)
    if not scene_progress or scene_progress.get("status") not in {"failed", "submit_unknown"}:
        return {"ok": False, "error": "the selected scene is not failed"}
    if (scene_progress.get("status") == "submit_unknown"
            and not req.confirm_unknown_submission):
        return {"ok": False, "error": "check provider activity first, then explicitly confirm you want to retry this possibly submitted scene"}
    try:
        _preflight_character_video_job(job)
    except (character_video_pipeline.StoryPlanError, character_video_providers.VideoProviderError) as exc:
        return {"ok": False, "error": str(exc)}
    if not _enqueue_character_video_job(job_id, [scene_index]):
        return {"ok": False, "error": "job is already queued or canceled"}
    character_video_store.append_log(f"Queued an isolated retry for scene {scene_index}.", job_id=job_id)
    return {"ok": True, "message": f"Scene {scene_index} queued for a bounded retry."}


@app.get("/api/character-videos/jobs/{job_id}/preview")
def character_video_preview(job_id: str):
    job = character_video_store.get_job(job_id)
    if not job or job.get("status") not in {"preview_ready", "approved", "publishing", "published",
                                             "publish_unknown", "lipsync_queued", "lipsync_processing",
                                             "lipsync_failed"}:
        return JSONResponse({"ok": False, "error": "approved review preview is not ready"}, status_code=404)
    try:
        output_dir = character_video_store.job_output_dir(job_id)
    except character_video_store.StoreError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=404)
    path = output_dir / "final.mp4"
    if not path.is_file():
        return JSONResponse({"ok": False, "error": "preview file not found"}, status_code=404)
    return FileResponse(path, media_type="video/mp4", headers={"Cache-Control": "private, no-store"})


@app.post("/api/character-videos/jobs/{job_id}/approve")
def approve_character_video_preview(job_id: str):
    job = character_video_store.get_job(job_id)
    if not job or job.get("status") != "preview_ready":
        return {"ok": False, "error": "only a completed review preview can be approved"}
    job = character_video_store.update_job(job_id, {"status": "approved", "approved_at": time.time()})
    character_video_store.append_log("User explicitly approved the final preview for publishing.", job_id=job_id)
    return {"ok": True, "job": job, "message": "Approved. Publishing is still a separate action."}


@app.post("/api/character-videos/jobs/{job_id}/schedule")
def schedule_approved_character_video(job_id: str, req: CharacterVideoScheduleIn):
    job = character_video_store.get_job(job_id)
    if not job or job.get("status") != "approved":
        return {"ok": False, "error": "approve the review preview before scheduling it"}
    if not _validate_character_destination(job.get("profile_snapshot") or {}):
        return {"ok": False, "error": "select a connected destination before scheduling"}
    try:
        scheduled = datetime.fromisoformat(req.publish_at.replace("Z", "+00:00"))
        if scheduled.tzinfo is None:
            return {"ok": False, "error": "scheduled time must include a timezone"}
        publish_at = scheduled.timestamp()
    except (ValueError, OverflowError):
        return {"ok": False, "error": "invalid scheduled time"}
    if publish_at <= time.time():
        return {"ok": False, "error": "scheduled time must be in the future"}
    job = character_video_store.update_job(job_id, {
        "status": "scheduled", "scheduled_publish_at": publish_at,
        "error": "", "approved_at": job.get("approved_at") or time.time(),
    })
    character_video_store.append_log(
        f"Scheduled approved video for {datetime.fromtimestamp(publish_at).isoformat()}.", job_id=job_id)
    return {"ok": True, "job": job, "message": "Approved preview scheduled for publishing."}


@app.post("/api/character-videos/jobs/{job_id}/unschedule")
def unschedule_character_video(job_id: str):
    job = character_video_store.get_job(job_id)
    if not job or job.get("status") != "scheduled":
        return {"ok": False, "error": "job is not scheduled"}
    job = character_video_store.update_job(job_id, {
        "status": "approved", "scheduled_publish_at": None, "error": ""})
    character_video_store.append_log("Removed scheduled publishing; approved preview retained.", job_id=job_id)
    return {"ok": True, "job": job}


def _publish_character_video(job):
    profile = job.get("profile_snapshot") or {}
    platform = profile.get("destination_platform", "none")
    destination_id = profile.get("destination_id", "")
    video_path = character_video_store.job_output_dir(job["id"]) / "final.mp4"
    if not video_path.is_file():
        raise RuntimeError("review video file is missing")
    if platform == "youtube":
        channel = get_channel(destination_id)
        if not channel or not is_connected(channel):
            raise RuntimeError("selected YouTube destination is no longer connected")
        import youtube
        video_id = youtube.upload_video(
            str(video_path), job.get("story_plan", {}).get("title", profile.get("name", "Character video")),
            job.get("story_plan", {}).get("synopsis", ""), [],
            token_file=channel.get("token_file") or f"token_{channel['id']}.json",
            privacy=channel.get("privacy", "public"), made_for_kids=channel.get("made_for_kids", False))
        return {"platform": platform, "destination_id": destination_id, "remote_id": video_id,
                "url": f"https://youtu.be/{video_id}"}
    social = get_social_media_accounts()
    account = next((item for item in social.get(platform, [])
                    if str(item.get("id")) == str(destination_id)), None)
    if not account:
        raise RuntimeError("selected social destination is no longer connected")
    caption = job.get("story_plan", {}).get("title", profile.get("name", "Character video"))
    caption += "\n\n" + str(job.get("story_plan", {}).get("synopsis") or "")
    if platform == "facebook":
        import meta_posting
        page_token = account.get("access_token") or account.get("fb_page_token")
        if not page_token:
            raise RuntimeError("selected Facebook Page has no saved page token")
        result = meta_posting.post_to_facebook(str(video_path), caption, destination_id, page_token)
        if not result:
            raise RuntimeError("Facebook did not confirm the post")
        return {"platform": platform, "destination_id": destination_id,
                "remote_id": result.get("video_id"), "status": result.get("status", "published")}
    if platform == "instagram":
        import meta_posting
        ig_id = account.get("ig_user_id") or account.get("id")
        token = account.get("access_token")
        if not ig_id or not token:
            raise RuntimeError("selected Instagram account has no usable publishing token")
        result = meta_posting.post_to_instagram(str(video_path), caption, ig_id, token)
        if not result:
            raise RuntimeError("Instagram did not confirm the post")
        return {"platform": platform, "destination_id": destination_id,
                "remote_id": result.get("media_id"), "status": result.get("status", "published")}
    if platform == "tiktok":
        import tiktok_posting
        account = dict(account)
        if float(account.get("expires_at", 0) or 0) < time.time():
            config = cfg()
            refreshed = tiktok_posting.refresh_token(
                config.get("tiktok_client_key", ""), config.get("tiktok_client_secret", ""),
                account.get("refresh_token", ""))
            if not refreshed:
                raise RuntimeError("TikTok token expired and could not be refreshed")
            account.update(refreshed)
            social["tiktok"] = [account if str(item.get("id")) == str(destination_id) else item
                                for item in social.get("tiktok", [])]
            save_social_media_accounts(social)
        result = tiktok_posting.post_to_tiktok(
            str(video_path), caption, account.get("access_token", ""), cfg().get("tiktok_client_key", ""))
        if not result:
            raise RuntimeError("TikTok did not confirm the post")
        return {"platform": platform, "destination_id": destination_id,
                "remote_id": result.get("publish_id"), "status": result.get("status", "unknown")}
    raise RuntimeError("select a connected publishing destination on the profile before publishing")


@app.post("/api/character-videos/jobs/{job_id}/publish")
def publish_approved_character_video(job_id: str):
    job = character_video_store.get_job(job_id)
    if not job or job.get("status") != "approved":
        return {"ok": False, "error": "approve the review preview before publishing"}
    if not _validate_character_destination(job.get("profile_snapshot") or {}):
        return {"ok": False, "error": "selected publishing destination is no longer connected"}
    character_video_store.update_job(job_id, {"status": "publishing", "error": ""})
    character_video_store.append_log("User started publishing the approved preview.", job_id=job_id)
    return _execute_character_video_publish(job_id)


def _execute_character_video_publish(job_id):
    job = character_video_store.get_job(job_id)
    if not job or job.get("status") not in {"publishing", "scheduled"}:
        return {"ok": False, "error": "job is not approved for publication"}
    if job.get("status") == "scheduled":
        character_video_store.update_job(job_id, {"status": "publishing", "error": ""})
        job = character_video_store.get_job(job_id)
    try:
        publication = _publish_character_video(job)
    except Exception as exc:
        message = ("Publishing result may be ambiguous; verify the destination before attempting another upload. "
                   + str(exc))[:700]
        character_video_store.update_job(job_id, {"status": "publish_unknown", "error": message})
        character_video_store.append_log(f"Publication needs destination verification: {message}", job_id=job_id)
        return {"ok": False, "error": message}
    job = character_video_store.update_job(job_id, {
        "status": "published", "publication": publication, "published_at": time.time(), "error": ""})
    character_video_store.append_log(
        f"Published approved video to {publication['platform']} destination {publication['destination_id']}.",
        job_id=job_id)
    return {"ok": True, "job": job, "publication": publication}


def character_video_publish_scheduler_loop():
    while True:
        now = time.time()
        for job in character_video_store.list_jobs():
            if (job.get("status") == "scheduled" and job.get("approved_at")
                    and float(job.get("scheduled_publish_at") or 0) <= now):
                character_video_store.append_log("Scheduled publishing time reached.", job_id=job["id"])
                _execute_character_video_publish(job["id"])
        time.sleep(20)


@app.post("/api/character-videos/jobs")
def create_character_video_job(req: CharacterVideoJobIn):
    profile = character_video_store.get_profile(req.profile_id)
    if not profile:
        return {"ok": False, "error": "character profile not found"}
    if not _validate_character_destination(profile):
        return {"ok": False, "error": "selected publishing destination is no longer connected"}
    try:
        job = character_video_store.create_job(req.profile_id)
    except character_video_store.StoreError as exc:
        return {"ok": False, "error": str(exc)}
    character_video_store.append_log(
        f"Created draft for {profile['name']}; generation is not started until a verified backend is available.",
        job_id=job["id"])
    return {"ok": True, "job": job, "message": "Saved as a draft; no generation request was submitted."}


@app.post("/api/character-videos/profiles/{profile_id}/generate")
def generate_character_video_from_profile(profile_id: str):
    profile = character_video_store.get_profile(profile_id)
    if not profile:
        return {"ok": False, "error": "character profile not found"}
    if not _validate_character_destination(profile):
        return {"ok": False, "error": "selected publishing destination is no longer connected"}
    try:
        job = character_video_store.create_job(profile_id)
    except character_video_store.StoreError as exc:
        return {"ok": False, "error": str(exc)}
    if not _enqueue_character_video_plan(job["id"]):
        return {"ok": False, "error": "could not enqueue character-video planning"}
    character_video_store.append_log(
        f"Generate now: queued story, character bible, scene plan, and video generation for {profile['name']}.",
        job_id=job["id"])
    return {"ok": True, "job": character_video_store.get_job(job["id"]),
            "message": "Queued. The worker will write the story and detailed scene plan, then check for an eligible motion-video model."}


@app.post("/api/character-videos/jobs/{job_id}/story")
def create_character_video_story(job_id: str):
    job = character_video_store.get_job(job_id)
    if not job:
        return {"ok": False, "error": "character-video job not found"}
    if job.get("status") in {"canceled", "done", "running", "queued"}:
        return {"ok": False, "error": f"cannot create a story while job status is {job.get('status')}"}
    if job.get("story_plan"):
        return {"ok": True, "job": job, "message": "Existing story blueprint restored from its checkpoint."}
    character_video_store.update_job(job_id, {
        "status": "story_planning", "error": "", "plan_status": "story_planning"})
    character_video_store.append_log("Generating a structured story and character bible using free text providers only.",
                                     job_id=job_id)
    try:
        blueprint = character_video_pipeline.create_story_blueprint(job["profile_snapshot"])
    except character_video_pipeline.StoryPlanError as exc:
        current = character_video_store.get_job(job_id)
        if current and current.get("status") == "canceled":
            return {"ok": False, "error": "job was canceled; generated response was discarded"}
        message = str(exc)[:700]
        character_video_store.update_job(job_id, {
            "status": "failed", "plan_status": "story_failed", "error": message})
        character_video_store.append_log(f"Story blueprint failed: {message}", job_id=job_id)
        return {"ok": False, "error": message}
    current = character_video_store.get_job(job_id)
    if current and current.get("status") == "canceled":
        character_video_store.append_log("Discarded blueprint response after cancellation.", job_id=job_id)
        return {"ok": False, "error": "job was canceled; generated response was discarded"}
    total_scenes = blueprint["planned_scene_count"]
    job = character_video_store.update_job(job_id, {
        "status": "planning", "error": "", "plan_status": "blueprint_ready",
        "story_plan": blueprint, "scene_plan": [], "next_scene_index": 1,
        "total_scene_count": total_scenes, "plan_progress_percent": 0,
        "progress_percent": 0,
    })
    character_video_store.append_log(
        f"Story blueprint saved; {total_scenes} scenes are planned in resumable batches.", job_id=job_id)
    return {"ok": True, "job": job, "message": "Story blueprint saved. Review it, then plan the next scene batch."}


@app.post("/api/character-videos/jobs/{job_id}/scenes")
def create_character_video_scene_batch(job_id: str, req: CharacterVideoSceneBatchIn):
    job = character_video_store.get_job(job_id)
    if not job:
        return {"ok": False, "error": "character-video job not found"}
    if job.get("status") in {"canceled", "done", "running", "queued"}:
        return {"ok": False, "error": f"cannot plan scenes while job status is {job.get('status')}"}
    blueprint = job.get("story_plan")
    if not blueprint:
        return {"ok": False, "error": "create the story blueprint first"}
    try:
        start_index = int(job.get("next_scene_index", 1))
        total_scenes = int(job.get("total_scene_count") or blueprint.get("planned_scene_count") or 0)
        if start_index > total_scenes:
            return {"ok": True, "job": job, "message": "The complete scene plan is already saved."}
        if not 1 <= req.batch_size <= character_video_pipeline.SCENE_BATCH_MAX:
            return {"ok": False, "error": f"batch size must be from 1 to {character_video_pipeline.SCENE_BATCH_MAX}"}
        character_video_store.update_job(job_id, {
            "status": "scene_planning", "plan_status": "scene_planning", "error": ""})
        character_video_store.append_log(
            f"Planning scene batch beginning with scene {start_index}.", job_id=job_id)
        scenes = character_video_pipeline.plan_scene_batch(
            job["profile_snapshot"], blueprint, start_index, req.batch_size,
            previous_scenes=job.get("scene_plan", []))
    except (character_video_pipeline.StoryPlanError, TypeError, ValueError) as exc:
        current = character_video_store.get_job(job_id)
        if current and current.get("status") == "canceled":
            return {"ok": False, "error": "job was canceled; generated response was discarded"}
        message = str(exc)[:700]
        character_video_store.update_job(job_id, {
            "status": "failed", "plan_status": "scene_failed", "error": message})
        character_video_store.append_log(f"Scene-plan batch failed: {message}", job_id=job_id)
        return {"ok": False, "error": message}
    current = character_video_store.get_job(job_id)
    if current and current.get("status") == "canceled":
        character_video_store.append_log("Discarded scene batch after cancellation.", job_id=job_id)
        return {"ok": False, "error": "job was canceled; generated response was discarded"}
    scene_plan = list(job.get("scene_plan") or []) + scenes
    next_scene_index = start_index + len(scenes)
    complete = next_scene_index > total_scenes
    progress = round((len(scene_plan) / max(1, total_scenes)) * 100)
    job = character_video_store.update_job(job_id, {
        "status": "plan_ready" if complete else "planning",
        "plan_status": "plan_ready" if complete else "scene_batch_ready",
        "error": "", "scene_plan": scene_plan, "next_scene_index": next_scene_index,
        "total_scene_count": total_scenes, "plan_progress_percent": progress,
    })
    character_video_store.append_log(
        f"Saved scene plan {start_index}-{next_scene_index - 1} of {total_scenes} ({progress}%).",
        job_id=job_id)
    return {"ok": True, "job": job,
            "message": "Full scene plan saved." if complete else f"Saved {len(scenes)} scenes; continue with scene {next_scene_index}."}


@app.post("/api/character-videos/jobs/{job_id}/cancel")
def cancel_character_video_job(job_id: str):
    try:
        job = character_video_store.cancel_job(job_id)
    except character_video_store.StoreError as exc:
        return {"ok": False, "error": str(exc)}
    if job:
        character_video_store.append_log("Canceled draft/job.", job_id=job_id)
    return {"ok": bool(job), "job": job, "error": "job not found" if not job else ""}


@app.post("/api/character-videos/jobs/{job_id}/restart")
def restart_character_video_job(job_id: str):
    try:
        job = character_video_store.restart_job(job_id)
    except character_video_store.StoreError as exc:
        return {"ok": False, "error": str(exc)}
    if job:
        total = int(job.get("total_scene_count") or 0)
        if total and len(job.get("scene_plan") or []) == total:
            _enqueue_character_video_job(job_id)
        else:
            _enqueue_character_video_plan(job_id)
        character_video_store.append_log("Restarted job in its independent planning or generation queue.",
                                         job_id=job_id)
    return {"ok": bool(job), "job": job, "error": "job not found" if not job else ""}


@app.delete("/api/character-videos/jobs/{job_id}")
def delete_character_video_job(job_id: str):
    try:
        deleted = character_video_store.delete_job(job_id)
    except character_video_store.StoreError as exc:
        return {"ok": False, "error": str(exc)}
    if deleted:
        settings = character_video_store.load_colab_settings()
        settings.setdefault("job_tokens", {}).pop(job_id, None)
        character_video_store.save_colab_settings(settings)
        character_video_store.append_log("Deleted saved draft/job.", job_id=job_id)
    return {"ok": deleted, "error": "job not found" if not deleted else ""}


@app.get("/api/character-videos/logs")
def character_video_logs():
    return {"ok": True, "logs": character_video_store.load_logs()[-200:]}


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
