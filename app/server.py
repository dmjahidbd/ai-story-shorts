#!/usr/bin/env python3
"""AI Story Shorts — Mac control panel backend.

Serves the web UI at http://localhost:8000, runs the video pipeline on a
schedule, and uploads finished videos to YouTube via your own OAuth token.
"""
import json
import os
import subprocess
import threading
import time
import uuid
from datetime import date, datetime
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

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from freemodel_api import DEFAULT_FREEMODEL_MODEL, chat_completion as freemodel_chat_completion
from nvidia_api import (DEFAULT_NVIDIA_IMAGE_MODEL, DEFAULT_NVIDIA_MODEL,
                        chat_completion)
import notifications

ROOT = Path(__file__).resolve().parent          # .../ai-story-shorts/app
OUT = ROOT / "output"
KEYS_FILE = ROOT / "keys.json"
UPLOADS_FILE = ROOT / "uploads.json"
CHANNELS_FILE = ROOT / "channels.json"
STATIC = ROOT / "static"
CLIENT_SECRET = ROOT / "client_secret.json"
TOKEN_FILE = ROOT / "token.json"
NVIDIA_KEY_FILE = ROOT / "nvidia_api_key.json"
FREEMODEL_KEY_FILE = ROOT / "freemodel_api_key.json"
NOTIFICATIONS_FILE = ROOT / "notifications.json"
NOTIFICATION_STATE_FILE = ROOT / "notification_state.json"

INTERVAL_OPTIONS = [15, 30, 60, 120, 360, 720, 1440]
PIPELINE_ATTEMPTS = 3
PIPELINE_RETRY_DELAY_SECONDS = 5
UPLOAD_RETRY_INTERVAL_SECONDS = 900


def load_json(p, default):
    try:
        return json.loads(Path(p).read_text())
    except Exception:
        return default


def save_json(p, obj):
    Path(p).write_text(json.dumps(obj, indent=2))


def cfg():
    return load_json(ROOT / "config.json", {})


# ---------------------------------------------------------------- state
class State:
    def __init__(self):
        self.lock = threading.Lock()
        self.running = False
        self.last_run = None
        self.next_run = time.time() + 60
        self.last_outcome = None   # "ok" | "failed: <msg>"
        self.last_upload_error = ""
        self.uploading = False
        self.next_upload_retry = time.time() + UPLOAD_RETRY_INTERVAL_SECONDS
        self.logs = []

    def log(self, line):
        stamp = datetime.now().strftime("%H:%M:%S")
        with self.lock:
            self.logs.append(f"[{stamp}] {line}")
            self.logs = self.logs[-300:]


S = State()


# ---------------------------------------------------------------- pipeline
def active_keys():
    return load_json(KEYS_FILE, [])


def nvidia_key():
    return load_json(NVIDIA_KEY_FILE, {}).get("key", "")


def freemodel_key():
    return load_json(FREEMODEL_KEY_FILE, {}).get("key", "")


def save_nvidia_key(key):
    fd = os.open(NVIDIA_KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as key_file:
        json.dump({"key": key}, key_file)
    os.chmod(NVIDIA_KEY_FILE, 0o600)


def save_freemodel_key(key):
    fd = os.open(FREEMODEL_KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as key_file:
        json.dump({"key": key}, key_file)
    os.chmod(FREEMODEL_KEY_FILE, 0o600)


def _configured_notification_settings():
    return notifications.load_settings(NOTIFICATIONS_FILE)


def _safe_log_text(text):
    secrets = [nvidia_key(), freemodel_key()]
    secrets.extend(item.get("key", "") for item in active_keys() if isinstance(item, dict))
    for secret in secrets:
        if secret:
            text = text.replace(secret, "[redacted]")
    return text


def notify_failure(event_id, subject, body):
    """Send a rate-limited terminal failure alert without exposing credentials."""
    settings = _configured_notification_settings()
    enabled = any(item.get("enabled") for item in settings.values())
    if not enabled:
        S.log("critical failure notification not sent — configure a notification channel in Settings")
        return []
    sent = load_json(NOTIFICATION_STATE_FILE, {})
    now = time.time()
    last_sent = sent.get(event_id, 0) if isinstance(sent, dict) else 0
    if now - last_sent < 6 * 60 * 60:
        S.log("failure alert already sent recently; suppressing duplicate notification")
        return []
    safe_body = _safe_log_text(body)[:1500]
    try:
        results = notifications.send_alert(settings, subject, safe_body)
    except Exception as exc:
        S.log(f"failure notification handler error: {_safe_log_text(str(exc))[:160]}")
        return []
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
        try:
            save_json(NOTIFICATION_STATE_FILE, sent)
        except OSError as exc:
            S.log(f"could not save notification rate-limit state: {exc}")
    return results


def _clear_notification(event_id):
    sent = load_json(NOTIFICATION_STATE_FILE, {})
    if isinstance(sent, dict) and event_id in sent:
        sent.pop(event_id, None)
        save_json(NOTIFICATION_STATE_FILE, sent)


def find_unfinished_run_date():
    if not OUT.exists():
        return None
    for date_dir in sorted((path for path in OUT.iterdir() if path.is_dir()), key=lambda path: path.name):
        progress = load_json(date_dir / "run_state.json", {})
        if isinstance(progress, dict) and progress and not progress.get("completed"):
            return date_dir.name
    return None


def has_pending_uploads():
    if cfg().get("upload_mode", "offline") == "offline" or not OUT.exists():
        return False
    uploads = load_json(UPLOADS_FILE, {})
    if not isinstance(uploads, dict):
        uploads = {}
    return any(
        d.is_dir()
        and (d.name not in uploads or (isinstance(uploads.get(d.name), dict)
                                      and uploads[d.name].get("offline")))
        and (d / "final.mp4").exists()
        and (d / "metadata.json").exists()
        for d in OUT.iterdir()
    )


def run_pipeline(trigger="manual"):
    with S.lock:
        if S.running:
            return
        S.running = True
    S.last_run = time.time()
    S.last_outcome = "running"
    try:
        settings = cfg()
        provider = settings.get("script_provider", "gemini")
        if provider not in {"gemini", "nvidia", "freemodel"}:
            raise RuntimeError(f"unknown script provider: {provider}")
        S.log(f"generation started ({trigger})")
        env = os.environ.copy()
        for secret_name in ("GEMINI_KEYS", "NVIDIA_API_KEY", "FREEMODEL_API_KEY"):
            env.pop(secret_name, None)
        keys = active_keys()
        gemini_keys = [item.get("key", "") for item in keys if isinstance(item, dict) and item.get("key")]
        nvidia_api_key = nvidia_key()
        freemodel_api_key = freemodel_key()
        if gemini_keys:
            env["GEMINI_KEYS"] = ",".join(gemini_keys)
        if nvidia_api_key:
            env["NVIDIA_API_KEY"] = nvidia_api_key
        if freemodel_api_key:
            env["FREEMODEL_API_KEY"] = freemodel_api_key
        if not (gemini_keys or nvidia_api_key or freemodel_api_key):
            raise RuntimeError("no text-generation API keys are configured")

        unfinished_run_date = find_unfinished_run_date()
        run_date = unfinished_run_date or date.today().isoformat()
        if unfinished_run_date:
            S.log(f"resuming unfinished video run for {run_date}; it will remain ahead of new videos")
        import sys
        command = [sys.executable, str(ROOT / "pipeline.py"), "--date", run_date]
        output_tail = []
        last_rc = None
        for attempt in range(1, PIPELINE_ATTEMPTS + 1):
            if attempt > 1:
                S.log(f"retrying the same video run ({attempt}/{PIPELINE_ATTEMPTS})")
            proc = subprocess.Popen(
                command, cwd=str(ROOT), env=env,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            for line in proc.stdout:
                line = line.rstrip()
                if line and "HTTPS proxies" not in line:
                    line = _safe_log_text(line)
                    output_tail.append(line)
                    output_tail = output_tail[-30:]
                    S.log(line)
            last_rc = proc.wait()
            if last_rc == 0:
                break
            S.log(f"generation attempt {attempt} failed (exit {last_rc})")
            if attempt < PIPELINE_ATTEMPTS:
                time.sleep(PIPELINE_RETRY_DELAY_SECONDS * attempt)

        if last_rc == 0:
            S.log("generation finished OK")
            _clear_notification(f"generation:{run_date}")
            upload_pending()
            if S.last_upload_error:
                S.last_outcome = f"failed: upload pending — {S.last_upload_error}"
                S.next_upload_retry = time.time() + UPLOAD_RETRY_INTERVAL_SECONDS
            else:
                S.last_outcome = "ok"
        else:
            run_state = load_json(OUT / run_date / "run_state.json", {})
            stage = run_state.get("stage", "startup") if isinstance(run_state, dict) else "startup"
            details = "\n".join(output_tail[-8:]) or f"pipeline exited with code {last_rc}"
            S.last_outcome = f"failed: {stage} — {details[-240:]}"
            S.log("generation FAILED after retries; saved progress will be resumed before a new video")
            notify_failure(
                f"generation:{run_date}",
                "Shorts Studio: video generation failed",
                f"Video run {run_date} stopped during {stage} after {PIPELINE_ATTEMPTS} attempts. "
                "Its saved progress will be retried before a new video starts.\n\n"
                f"Recent log:\n{details}",
            )
    except Exception as e:
        message = _safe_log_text(str(e))
        S.log(f"generation error: {message}")
        S.last_outcome = f"failed: {message}"
        run_date = find_unfinished_run_date() or date.today().isoformat()
        notify_failure(f"generation:{run_date}", "Shorts Studio: video generation failed",
                       f"Video run {run_date} could not start or complete.\n{message}")
    finally:
        with S.lock:
            S.running = False
        interval = cfg().get("interval_minutes", 60) * 60
        S.next_run = time.time() + interval


# ---------------------------------------------------------------- youtube
def channel_list():
    chs = load_json(CHANNELS_FILE, [])
    for ch in chs:
        ch["connected"] = (ROOT / ch["token_file"]).exists()
    return chs


def upload_one(date_dir: Path):
    uploads = load_json(UPLOADS_FILE, {})
    if not isinstance(uploads, dict):
        uploads = {}
    day = date_dir.name
    mode = cfg().get("upload_mode", "offline")
    existing_upload = uploads.get(day)
    if (existing_upload and (not isinstance(existing_upload, dict)
                             or not existing_upload.get("offline") or mode == "offline")) \
            or not (date_dir / "final.mp4").exists():
        return None
    meta_path = date_dir / "metadata.json"
    if not meta_path.exists():
        S.last_upload_error = f"{day}: completed video metadata is missing"
        S.log(f"upload blocked for {day}: {S.last_upload_error}; video remains pending")
        notify_failure(f"upload:{day}:{mode}", "Shorts Studio: video metadata missing",
                       f"Video {day} exists but has no metadata.json, so it cannot be uploaded. "
                       "The video remains pending; resume generation to restore its metadata.")
        return False
    meta = load_json(meta_path, {})
    if (not isinstance(meta, dict) or not isinstance(meta.get("title"), str)
            or not meta.get("title", "").strip() or not isinstance(meta.get("tags", []), list)):
        S.last_upload_error = f"{day}: metadata is missing required title or tags"
        S.log(f"upload stopped for {day}: {S.last_upload_error}; video remains pending")
        notify_failure(f"upload:{day}:{mode}", "Shorts Studio: video upload blocked",
                       f"Video {day} could not be uploaded because its metadata is invalid. "
                       "The video remains pending; inspect or regenerate its metadata.")
        return False
    desc = meta.get("description", "")
    hashtags = " ".join(f"#{t.replace(' ', '')}" for t in meta.get("tags", [])[:3])

    if mode == "offline":
        uploads[day] = {"offline": True, "saved_at": datetime.now().isoformat()}
        save_json(UPLOADS_FILE, uploads)
        S.log(f"{day}: saved on this Mac (offline mode — no upload)")
        return "offline"

    ch = next((c for c in load_json(CHANNELS_FILE, []) if c["id"] == mode), None)
    if not ch or not (ROOT / ch["token_file"]).exists():
        S.last_upload_error = f"channel '{mode}' is not connected"
        S.log(f"{day}: upload failed — {S.last_upload_error}; video remains pending")
        notify_failure(
            f"upload:{day}:{mode}", "Shorts Studio: YouTube upload failed",
            f"Video {day} is rendered but could not be uploaded because channel '{mode}' "
            "is not connected. Reconnect that channel; the video remains pending.",
        )
        return False
    S.log(f"uploading {day} to '{ch['name']}' ...")
    try:
        from youtube import upload_video
        vid = upload_video(
            date_dir / "final.mp4",
            meta.get("title", day),
            f"{desc}\n\n#shorts {hashtags}",
            meta.get("tags", [])[:15],
            token_file=ch["token_file"],
        )
        uploads[day] = {"youtube_id": vid, "channel": ch["name"],
                        "uploaded_at": datetime.now().isoformat()}
        save_json(UPLOADS_FILE, uploads)
        _clear_notification(f"upload:{day}:{mode}")
        S.log(f"uploaded {day} to {ch['name']}: https://youtu.be/{vid}")
        return vid
    except Exception as e:
        error = _safe_log_text(str(e))[:240]
        S.last_upload_error = error
        S.log(f"upload failed for {day}: {error}; video remains pending")
        next_step = ("Reconnect this specific YouTube channel in Studio; Google reports that its "
                     "OAuth refresh token is expired or revoked."
                     if "invalid_grant" in error.lower()
                     else "Check the YouTube error and reconnect the channel if authorization is involved.")
        notify_failure(
            f"upload:{day}:{mode}", "Shorts Studio: YouTube upload failed",
            f"Video {day} is rendered but upload to '{ch['name']}' failed. The video remains "
            f"pending. {next_step} Retry will happen automatically.\n\n"
            f"Error: {error}",
        )
        return False


def upload_pending():
    n = 0
    with S.lock:
        if S.uploading:
            return n
        S.uploading = True
    S.last_upload_error = ""
    try:
        if OUT.exists():
            for d in sorted(OUT.iterdir()):
                if not d.is_dir():
                    continue
                try:
                    result = upload_one(d)
                except Exception as exc:
                    error = _safe_log_text(str(exc))[:240]
                    S.last_upload_error = error
                    S.log(f"upload processing failed for {d.name}: {error}; video remains pending")
                    notify_failure(f"upload:{d.name}:unknown", "Shorts Studio: YouTube upload failed",
                                   f"Video {d.name} could not be processed for upload and remains pending.\n{error}")
                    result = False
                if result is False:
                    S.log("stopping upload queue at the first failure; later videos will wait")
                    break
                if result:
                    n += 1
        if n == 0 and not S.last_upload_error:
            S.log("no pending uploads")
        if S.last_upload_error:
            S.next_upload_retry = time.time() + UPLOAD_RETRY_INTERVAL_SECONDS
        elif n and S.last_outcome and S.last_outcome.startswith("failed: upload pending"):
            S.last_outcome = "ok"
        return n
    finally:
        with S.lock:
            S.uploading = False


# ---------------------------------------------------------------- scheduler
def scheduler_loop():
    while True:
        try:
            interval = cfg().get("interval_minutes", 60) * 60
            if (not S.running and not S.uploading
                    and time.time() >= S.next_upload_retry):
                if has_pending_uploads():
                    upload_pending()
                S.next_upload_retry = time.time() + UPLOAD_RETRY_INTERVAL_SECONDS
            if not S.running and time.time() >= S.next_run:
                threading.Thread(target=run_pipeline, args=("scheduled",), daemon=True).start()
        except Exception as e:
            S.log(f"scheduler error: {e}")
        time.sleep(20)


# ---------------------------------------------------------------- api
app = FastAPI()


class Settings(BaseModel):
    language: str = "en"
    niche: str = "mixed"
    interval_minutes: int = 60
    script_provider: str = "gemini"
    image_provider: str = "stock"
    freemodel_model: str = DEFAULT_FREEMODEL_MODEL
    nvidia_image_model: str = DEFAULT_NVIDIA_IMAGE_MODEL


class KeyIn(BaseModel):
    key: str
    label: str = ""


class NvidiaKeyIn(BaseModel):
    key: str
    model: str = DEFAULT_NVIDIA_MODEL


class FreeModelKeyIn(BaseModel):
    key: str
    model: str = DEFAULT_FREEMODEL_MODEL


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


@app.get("/api/status")
def status():
    c = cfg()
    keys = active_keys()
    nvidia_api_key = nvidia_key()
    freemodel_api_key = freemodel_key()
    script_models = c.get("script_models", {})
    if not isinstance(script_models, dict):
        script_models = {}
    return {
        "running": S.running,
        "last_run": S.last_run,
        "last_outcome": S.last_outcome,
        "last_upload_error": S.last_upload_error,
        "mode": c.get("upload_mode", "offline"),
        "channels": channel_list(),
        "next_run": S.next_run if not S.running else None,
        "settings": {
            "language": c.get("language", "en"),
            "niche": c.get("channel_niche", "mixed"),
            "interval_minutes": c.get("interval_minutes", 60),
            "script_provider": c.get("script_provider", "gemini"),
            "image_provider": c.get("image_provider", "stock"),
        },
        "keys": [{"id": k["id"], "label": k["label"], "masked": k["key"][:6] + "..." + k["key"][-4:]} for k in keys],
        "nvidia_key": {
            "configured": bool(nvidia_api_key),
            "masked": (nvidia_api_key[:5] + "..." + nvidia_api_key[-4:]
                       if len(nvidia_api_key) > 9 else "configured" if nvidia_api_key else ""),
        },
        "freemodel_key": {
            "configured": bool(freemodel_api_key),
            "masked": (freemodel_api_key[:5] + "..." + freemodel_api_key[-4:]
                       if len(freemodel_api_key) > 9 else "configured" if freemodel_api_key else ""),
        },
        "freemodel_model": script_models.get("freemodel") or DEFAULT_FREEMODEL_MODEL,
        "nvidia_model": script_models.get("nvidia") or DEFAULT_NVIDIA_MODEL,
        "nvidia_image_model": c.get("image_models", {}).get("nvidia") or DEFAULT_NVIDIA_IMAGE_MODEL,
        "notifications": notifications.public_status(_configured_notification_settings()),
        "interval_options": INTERVAL_OPTIONS,
        "youtube_ready": TOKEN_FILE.exists() and CLIENT_SECRET.exists(),
    }


@app.post("/api/settings")
def set_settings(s: Settings):
    if s.script_provider not in {"gemini", "nvidia", "freemodel"}:
        return {"ok": False, "error": "unknown script provider"}
    if s.image_provider not in {"stock", "nvidia"}:
        return {"ok": False, "error": "unknown image provider"}
    if (s.script_provider == "nvidia" or s.image_provider == "nvidia") and not nvidia_key():
        return {"ok": False, "error": "add an NVIDIA API key before selecting NVIDIA"}
    if s.script_provider == "freemodel" and not freemodel_key():
        return {"ok": False, "error": "add a FreeModel API key before selecting FreeModel"}
    if s.script_provider == "freemodel" and not s.freemodel_model.strip():
        return {"ok": False, "error": "FreeModel model ID is required"}
    if s.image_provider == "nvidia" and not s.nvidia_image_model.strip():
        return {"ok": False, "error": "NVIDIA image model ID is required"}
    c = cfg()
    c["language"] = s.language
    c["channel_niche"] = s.niche
    c["interval_minutes"] = s.interval_minutes
    c["script_provider"] = s.script_provider
    c["image_provider"] = s.image_provider
    script_models = c.get("script_models")
    if not isinstance(script_models, dict):
        script_models = {}
    script_models["freemodel"] = s.freemodel_model.strip() or DEFAULT_FREEMODEL_MODEL
    c["script_models"] = script_models
    image_models = c.get("image_models")
    if not isinstance(image_models, dict):
        image_models = {}
    image_models["nvidia"] = s.nvidia_image_model.strip() or DEFAULT_NVIDIA_IMAGE_MODEL
    c["image_models"] = image_models
    save_json(ROOT / "config.json", c)
    S.log(f"settings updated: language={s.language} niche={s.niche} interval={s.interval_minutes}min provider={s.script_provider}")
    S.next_run = time.time() + s.interval_minutes * 60
    return {"ok": True}


@app.post("/api/notifications")
def set_notification_settings(settings: NotificationSettingsIn):
    updated = settings.model_dump() if hasattr(settings, "model_dump") else settings.dict()
    existing = _configured_notification_settings()
    secret_fields = {
        "email": ("password",),
        "telegram": ("bot_token",),
        "whatsapp": ("account_sid", "auth_token"),
    }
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


@app.post("/api/freemodel-key")
def add_freemodel_key(k: FreeModelKeyIn):
    key = k.key.strip()
    model = k.model.strip()
    if not key or not model:
        return {"ok": False, "error": "API key and model ID are required"}
    try:
        freemodel_chat_completion(key, model, [{"role": "user", "content": "Reply with OK only."}],
                                  max_tokens=16, timeout=30)
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:240]}
    save_freemodel_key(key)
    c = cfg()
    models = c.get("script_models")
    if not isinstance(models, dict):
        models = {}
    models["freemodel"] = model
    c["script_models"] = models
    if c.get("script_provider", "gemini") == "gemini" and not active_keys() and not nvidia_key():
        c["script_provider"] = "freemodel"
    save_json(ROOT / "config.json", c)
    S.log("FreeModel API key tested and saved")
    return {"ok": True}


@app.delete("/api/freemodel-key")
def delete_freemodel_key():
    if FREEMODEL_KEY_FILE.exists():
        FREEMODEL_KEY_FILE.unlink()
    c = cfg()
    if c.get("script_provider") == "freemodel":
        c["script_provider"] = "gemini"
        save_json(ROOT / "config.json", c)
    S.log("FreeModel API key removed")
    return {"ok": True}


@app.post("/api/nvidia-key")
def add_nvidia_key(k: NvidiaKeyIn):
    key = k.key.strip()
    model = k.model.strip()
    if not key or not model:
        return {"ok": False, "error": "API key and model ID are required"}
    try:
        chat_completion(key, model, [{"role": "user", "content": "Reply with OK only."}],
                        max_tokens=64, timeout=30)
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:240]}
    save_nvidia_key(key)
    c = cfg()
    models = c.get("script_models")
    if not isinstance(models, dict):
        models = {}
    models["nvidia"] = model
    c["script_models"] = models
    save_json(ROOT / "config.json", c)
    S.log("NVIDIA API key tested and saved")
    return {"ok": True}


@app.delete("/api/nvidia-key")
def delete_nvidia_key():
    if NVIDIA_KEY_FILE.exists():
        NVIDIA_KEY_FILE.unlink()
    c = cfg()
    settings_changed = False
    if c.get("script_provider") == "nvidia":
        c["script_provider"] = "gemini"
        settings_changed = True
    if c.get("image_provider") == "nvidia":
        c["image_provider"] = "stock"
        settings_changed = True
    if settings_changed:
        save_json(ROOT / "config.json", c)
    S.log("NVIDIA API key removed")
    return {"ok": True}


@app.get("/api/keys")
def list_keys():
    return {"keys": [{"id": k["id"], "label": k["label"], "masked": k["key"][:6] + "..." + k["key"][-4:]}
                     for k in active_keys()]}


@app.post("/api/keys")
def add_key(k: KeyIn):
    if not k.key.strip():
        return {"ok": False, "error": "empty key"}
    keys = active_keys()
    if any(x["key"] == k.key.strip() for x in keys):
        return {"ok": False, "error": "key already added"}
    keys.append({"id": uuid.uuid4().hex[:8], "label": k.label or f"key {len(keys) + 1}", "key": k.key.strip()})
    save_json(KEYS_FILE, keys)
    S.log(f"Gemini key added ({len(keys)} total)")
    return {"ok": True}


@app.delete("/api/keys/{key_id}")
def del_key(key_id: str):
    keys = [k for k in active_keys() if k["id"] != key_id]
    save_json(KEYS_FILE, keys)
    return {"ok": True, "remaining": len(keys)}


@app.post("/api/generate")
def generate():
    if S.running:
        return {"ok": False, "error": "already running"}
    threading.Thread(target=run_pipeline, args=("manual",), daemon=True).start()
    return {"ok": True}


@app.get("/api/videos")
def videos():
    uploads = load_json(UPLOADS_FILE, {})
    out = []
    if OUT.exists():
        for d in sorted(OUT.iterdir(), reverse=True):
            if not d.is_dir():
                continue
            meta = load_json(d / "metadata.json", {})
            if not meta:
                continue
            up = uploads.get(d.name)
            out.append({
                "date": d.name,
                "title": meta.get("title", d.name),
                "topic": meta.get("topic", ""),
                "duration": meta.get("duration_sec"),
                "uploaded": bool(up and up.get("youtube_id")),
                "offline": bool(up and up.get("offline")),
                "channel": up.get("channel") if up else None,
                "youtube_id": up.get("youtube_id") if up else None,
            })
    return {"videos": out}


@app.post("/api/upload")
def upload_now():
    if S.running:
        return {"ok": False, "error": "generation running"}
    n = upload_pending()
    if S.last_upload_error:
        return {"ok": False, "uploaded": n, "error": S.last_upload_error}
    return {"ok": True, "uploaded": n}


# ---------------------------------------------------------------- setup wizard
@app.get("/api/setup")
def setup_status():
    keys = active_keys()
    any_channel = TOKEN_FILE.exists() or any(ch["connected"] for ch in channel_list())
    return {
        "setup_done": load_json(ROOT / "setup_done.json", False),
        "gemini": bool(keys),
        "text_provider": bool(keys or nvidia_key() or freemodel_key()),
        "youtube": any_channel,
        "youtube_secret": CLIENT_SECRET.exists(),
        "schedule": cfg().get("interval_minutes") is not None,
        "offline_ok": True,
    }


@app.post("/api/setup_done")
def mark_setup_done():
    save_json(ROOT / "setup_done.json", True)
    S.log("setup complete — studio is live")
    return {"ok": True}


@app.post("/api/test_key")
def test_key(k: KeyIn):
    """Live-test a Gemini key with a tiny real request."""
    key = k.key.strip()
    if not key:
        return {"ok": False, "error": "empty key"}
    payload = {"contents": [{"parts": [{"text": "Reply with the word OK only."}]}]}
    cmd = ["curl", "-sS", "--max-time", "120", "-X", "POST",
           "https://generativelanguage.googleapis.com/v1beta/models/gemini-flash-latest:generateContent",
           "-H", "Content-Type: application/json",
           "-H", f"x-goog-api-key: {key}",
           "-d", json.dumps(payload)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    try:
        data = json.loads(r.stdout)
        if data.get("error"):
            return {"ok": False, "error": data["error"].get("message", "")[:200]}
        return {"ok": True}
    except json.JSONDecodeError:
        return {"ok": False, "error": (r.stdout or r.stderr or "no response")[:200]}


@app.get("/api/usage")
def usage():
    today = datetime.now().date().isoformat()
    rows = [u for u in load_json(ROOT / "usage.json", []) if u.get("date") == today]
    per_key = {}
    for u in rows:
        k = u.get("key", "?")
        d = per_key.setdefault(k, {"requests": 0, "errors": 0, "last_error": ""})
        d["requests"] += 1
        if not u.get("ok"):
            d["errors"] += 1
            d["last_error"] = u.get("error", "")
    uploads = load_json(UPLOADS_FILE, {})
    uploads_today = sum(1 for v in uploads.values()
                        if (v.get("uploaded_at") or "")[:10] == today)
    return {
        "date": today,
        "gemini": {
            "requests_today": len(rows),
            "errors_today": sum(1 for u in rows if not u.get("ok")),
            "per_key": per_key,
            "keys_total": len(active_keys()),
            "estimated_daily_per_key": 250,  # free-tier estimate, resets midnight Pacific
        },
        "youtube": {
            "uploads_today": uploads_today,
            "estimated_daily_limit": 6,  # default API quota (10k units / 1600 per upload)
        },
        "last_outcome": S.last_outcome,
    }


class SecretIn(BaseModel):
    content: str


@app.post("/api/youtube/secret")
def youtube_secret(s: SecretIn):
    if "installed" not in s.content and "web" not in s.content:
        return {"ok": False, "error": "that doesn't look like a Google OAuth client_secret.json"}
    CLIENT_SECRET.write_text(s.content)
    S.log("client_secret.json uploaded")
    return {"ok": True}


@app.post("/api/youtube/auth")
def youtube_auth(channel: str = "default"):
    if not CLIENT_SECRET.exists():
        return {"ok": False, "error": "upload client_secret.json first (step 2)"}
    import sys
    subprocess.Popen([sys.executable, str(ROOT / "youtube_auth.py"), channel])
    S.log(f"YouTube connect window launched ({channel}) — finish the sign-in in your browser")
    return {"ok": True}


# ---------------------------------------------------------------- channels & mode
class ChannelIn(BaseModel):
    name: str


class ModeIn(BaseModel):
    mode: str  # "offline" or a channel id


@app.get("/api/channels")
def get_channels():
    return {"channels": channel_list(), "mode": cfg().get("upload_mode", "offline")}


@app.post("/api/channels")
def add_channel(c: ChannelIn):
    if not CLIENT_SECRET.exists():
        return {"ok": False, "error": "upload client_secret.json first (Setup, step 2)"}
    chs = load_json(CHANNELS_FILE, [])
    cid = uuid.uuid4().hex[:6]
    chs.append({"id": cid, "name": c.name or f"Channel {len(chs) + 1}",
                "token_file": f"token_{cid}.json"})
    save_json(CHANNELS_FILE, chs)
    import sys
    subprocess.Popen([sys.executable, str(ROOT / "youtube_auth.py"), cid])
    S.log(f"adding channel '{c.name}' — finish the sign-in in your browser")
    return {"ok": True, "id": cid}


@app.delete("/api/channels/{cid}")
def del_channel(cid: str):
    chs = [ch for ch in load_json(CHANNELS_FILE, []) if ch["id"] != cid]
    save_json(CHANNELS_FILE, chs)
    if cfg().get("upload_mode") == cid:
        c = cfg()
        c["upload_mode"] = "offline"
        save_json(ROOT / "config.json", c)
    return {"ok": True}


@app.post("/api/mode")
def set_mode(m: ModeIn):
    if m.mode != "offline" and not any(ch["id"] == m.mode for ch in load_json(CHANNELS_FILE, [])):
        return {"ok": False, "error": "unknown channel"}
    c = cfg()
    c["upload_mode"] = m.mode
    save_json(ROOT / "config.json", c)
    S.log(f"upload mode set to {m.mode}")
    return {"ok": True}


@app.get("/api/logs")
def logs():
    with S.lock:
        return {"logs": S.logs[-80:]}


@app.get("/api/video/{day}")
def video_file(day: str):
    p = OUT / day / "final.mp4"
    if not p.exists():
        return {"error": "not found"}
    return FileResponse(p, media_type="video/mp4", filename=f"short_{day}.mp4")


app.mount("/", StaticFiles(directory=str(STATIC), html=True), name="static")


@app.on_event("startup")
def _start():
    threading.Thread(target=scheduler_loop, daemon=True).start()
    if not TOKEN_FILE.exists():
        S.log("YouTube not connected yet — see README step 4")
    S.log("studio backend started — open http://localhost:8000")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)
