"""Isolated persistence for character-video profiles, drafts, assets, and logs."""

import json
import ipaddress
import os
import re
import shutil
import tempfile
import threading
import time
import socket
import urllib.parse
import uuid
from pathlib import Path


ROOT = Path(__file__).resolve().parent
PROFILES_FILE = ROOT / "character_video_profiles.json"
JOBS_FILE = ROOT / "character_video_jobs.json"
LOG_FILE = ROOT / "character_video_logs.json"
PROVIDER_SETTINGS_FILE = ROOT / "character_video_provider_settings.json"
COLAB_SETTINGS_FILE = ROOT / "character_video_colab.json"
COLAB_LOG_FILE = ROOT / "character_video_colab_logs.json"
ASSETS_DIR = ROOT / "character_video_assets"
OUTPUT_DIR = ROOT / "output" / "character_videos"
STORE_LOCK = threading.RLock()

VISUAL_STYLES = {
    "realistic": "Live action / realistic",
    "three_d": "3D animation",
    "cartoon": "Cartoon",
    "stick_figure": "Stick figure",
    "anime": "Anime",
    "storybook": "Hand-painted storybook animation",
    "talking_object": "Talking object",
    "animal": "Animal character",
}
VOICE_TREATMENTS = {
    "natural": "Natural",
    "dramatic": "Dramatic",
    "cartoon": "Cartoon character",
    "radio": "Radio style",
    "soft": "Soft",
    "deep": "Deep",
}
CONTENT_MODES = {
    "cinematic_story": "Cinematic story",
    "avatar_advice": "Avatar advice / podcast",
}
VISUAL_SOURCES = {
    "uploaded_clips": "Uploaded movement clips",
    "ai_video": "AI-generated motion clips",
}
MOVEMENT_TYPES = {
    "podcast": "Podcast / talking at camera",
    "seated": "Seated / at a table",
    "walking": "Walking",
    "standing": "Standing",
    "other": "Other movement",
}
ASPECT_RATIOS = {"16:9", "9:16", "1:1"}
REFERENCE_EXTENSIONS = {
    "image": {".jpg", ".jpeg", ".png", ".webp"},
    "audio": {".wav", ".mp3", ".m4a", ".ogg", ".flac"},
    "video": {".mp4", ".mov", ".webm", ".mkv"},
}
MAX_REFERENCE_BYTES = 25 * 1024 * 1024
MAX_VIDEO_REFERENCE_BYTES = 250 * 1024 * 1024
MAX_PROFILE_REFERENCES = 20
MAX_PROFILE_COUNT = 100

PROFILE_DEFAULTS = {
    "name": "",
    "content_mode": "cinematic_story",
    "visual_source": "ai_video",
    "niche": "history_disasters",
    "custom_niche": "",
    "daily_video_target": 1,
    "auto_generate": False,
    "auto_publish": False,
    "target_runtime_minutes": 10,
    "scene_duration_seconds": 10,
    "aspect_ratio": "16:9",
    "visual_style": "realistic",
    "language": "en",
    "voice_id": "",
    "voice_treatment": "natural",
    "character_description": "",
    "story_instructions": "",
    "destination_platform": "none",
    "destination_id": "",
    "use_colab_lipsync": False,
    "references": [],
    "free_only": True,
}


class StoreError(ValueError):
    pass


def _read_json(path, default):
    try:
        value = json.loads(Path(path).read_text())
        return value
    except (OSError, json.JSONDecodeError, TypeError):
        return default


def _write_json(path, value, *, private=False):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        if private:
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as target:
            json.dump(value, target, indent=2, ensure_ascii=False)
            target.flush()
            os.fsync(target.fileno())
        os.replace(temp_name, path)
        if private:
            path.chmod(0o600)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        Path(temp_name).unlink(missing_ok=True)
        raise


def load_profiles():
    with STORE_LOCK:
        data = _read_json(PROFILES_FILE, {})
        return data if isinstance(data, dict) else {}


def save_profiles(profiles):
    with STORE_LOCK:
        _write_json(PROFILES_FILE, profiles, private=True)


def load_jobs():
    with STORE_LOCK:
        data = _read_json(JOBS_FILE, {})
        return data if isinstance(data, dict) else {}


def save_jobs(jobs):
    with STORE_LOCK:
        _write_json(JOBS_FILE, jobs, private=True)


def load_logs():
    with STORE_LOCK:
        data = _read_json(LOG_FILE, [])
        return data if isinstance(data, list) else []


def append_log(message, job_id=None):
    with STORE_LOCK:
        logs = _read_json(LOG_FILE, [])
        if not isinstance(logs, list):
            logs = []
        logs.append({"time": time.time(), "job_id": job_id, "message": str(message)[:1000]})
        _write_json(LOG_FILE, logs[-1000:], private=True)


def load_colab_logs(limit=200):
    with STORE_LOCK:
        logs = _read_json(COLAB_LOG_FILE, [])
        if not isinstance(logs, list):
            return []
        return logs[-max(1, min(int(limit), 500)):]


def append_colab_log(message, level="info", job_id=""):
    clean_message = re.sub(r"[\x00-\x1f\x7f]+", " ", str(message or ""))[:600].strip()
    clean_level = level if level in {"info", "success", "warning", "error"} else "info"
    clean_job_id = str(job_id or "")
    if not re.fullmatch(r"[a-f0-9]{32}", clean_job_id):
        clean_job_id = ""
    if not clean_message:
        raise StoreError("Colab log message cannot be empty")
    with STORE_LOCK:
        logs = _read_json(COLAB_LOG_FILE, [])
        if not isinstance(logs, list):
            logs = []
        entry = {"time": time.time(), "level": clean_level, "job_id": clean_job_id,
                 "message": clean_message}
        logs.append(entry)
        _write_json(COLAB_LOG_FILE, logs[-500:], private=True)
        return entry


def load_provider_settings():
    with STORE_LOCK:
        data = _read_json(PROVIDER_SETTINGS_FILE, {})
        return data if isinstance(data, dict) else {}


def save_provider_settings(settings):
    public_base_url = str(settings.get("public_base_url") or "").strip().rstrip("/")
    if public_base_url:
        parsed = urllib.parse.urlparse(public_base_url)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                or parsed.query or parsed.fragment):
            raise StoreError("public reference URL must be an HTTPS base URL without credentials or query parameters")
        try:
            ip = ipaddress.ip_address(parsed.hostname)
        except ValueError:
            ip = None
        if ip is not None:
            if not ip.is_global:
                raise StoreError("public reference URL cannot point to a private or local address")
        else:
            if parsed.hostname.lower() in {"localhost", "localhost.localdomain"}:
                raise StoreError("public reference URL cannot point to localhost")
            try:
                addresses = {ipaddress.ip_address(item[4][0].split("%", 1)[0])
                             for item in socket.getaddrinfo(parsed.hostname, parsed.port or 443,
                                                            type=socket.SOCK_STREAM)}
            except (OSError, ValueError) as exc:
                raise StoreError("public reference URL hostname must resolve to a public address") from exc
            if not addresses or any(not address.is_global for address in addresses):
                raise StoreError("public reference URL cannot resolve to a private or local address")
    clean = {
        "openrouter_api_key": str(settings.get("openrouter_api_key") or "").strip(),
        "script_key_id": str(settings.get("script_key_id") or "").strip()[:100],
        "video_key_id": str(settings.get("video_key_id") or "").strip()[:100],
        "allow_paid_models": settings.get("allow_paid_models") is True,
        "selected_model_id": str(settings.get("selected_model_id") or "").strip()[:200],
        "public_base_url": public_base_url,
    }
    with STORE_LOCK:
        _write_json(PROVIDER_SETTINGS_FILE, clean, private=True)
    return clean


def load_colab_settings():
    with STORE_LOCK:
        data = _read_json(COLAB_SETTINGS_FILE, {})
        return data if isinstance(data, dict) else {}


def _validate_colab_studio_url(value, *, resolve_hostname=True):
    url = str(value or "").strip().rstrip("/")
    if not url:
        return ""
    if len(url) > 500:
        raise StoreError("public Studio URL must be at most 500 characters")
    parsed = urllib.parse.urlparse(url)
    try:
        port = parsed.port or 443
    except ValueError as exc:
        raise StoreError("public Studio URL has an invalid port") from exc
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
        raise StoreError("public Studio URL must be an HTTPS base URL without credentials, path, or query")
    hostname = parsed.hostname.lower().rstrip(".")
    if hostname in {"localhost", "localhost.localdomain"} or hostname.endswith((".localhost", ".local", ".internal")):
        raise StoreError("public Studio URL cannot point to a local hostname")
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        if resolve_hostname:
            try:
                addresses = {ipaddress.ip_address(item[4][0].split("%", 1)[0])
                             for item in socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)}
            except (OSError, ValueError) as exc:
                raise StoreError("public Studio URL hostname must resolve to a public address") from exc
            if not addresses or any(not item.is_global for item in addresses):
                raise StoreError("public Studio URL cannot resolve to a private or local address")
    else:
        if not address.is_global:
            raise StoreError("public Studio URL cannot point to a private or local address")
    return url


def save_colab_settings(settings):
    with STORE_LOCK:
        current = _read_json(COLAB_SETTINGS_FILE, {})
        if not isinstance(current, dict):
            current = {}
        public_base_url = str(settings.get("public_base_url") or "").strip().rstrip("/")
        tokens = settings.get("job_tokens") if isinstance(settings.get("job_tokens"), dict) else {}
        clean_tokens = {
            str(job_id): {
                "token_hash": str(value.get("token_hash") or ""),
                "expires_at": float(value.get("expires_at") or 0),
            }
            for job_id, value in tokens.items()
            if re.fullmatch(r"[a-f0-9]{32}", str(job_id)) and isinstance(value, dict)
            and re.fullmatch(r"[a-f0-9]{64}", str(value.get("token_hash") or ""))
        }
        clean = {
            "worker_token_hash": str(settings.get("worker_token_hash") or ""),
            "public_base_url": _validate_colab_studio_url(
                public_base_url, resolve_hostname=public_base_url != current.get("public_base_url", "")),
            "job_tokens": clean_tokens,
            "oauth_credentials": (settings.get("oauth_credentials")
                                  if isinstance(settings.get("oauth_credentials"), dict) else {}),
            "runtime_name": str(settings.get("runtime_name") or "")[:120],
            "runtime_session_name": str(settings.get("runtime_session_name") or "")[:180],
            "runtime_status": (settings.get("runtime_status")
                               if settings.get("runtime_status") in {
                                   "disconnected", "connecting", "starting", "running", "ready",
                                   "processing", "idle", "stopping", "error"}
                               else "disconnected"),
            "runtime_error": str(settings.get("runtime_error") or "")[:500],
            "runtime_accelerator": str(settings.get("runtime_accelerator") or "")[:40],
            "runtime_worker_token_hash": str(settings.get("runtime_worker_token_hash") or ""),
            "runtime_worker_token_expires_at": float(settings.get("runtime_worker_token_expires_at") or 0),
        }
        if clean["worker_token_hash"] and not re.fullmatch(r"[a-f0-9]{64}", clean["worker_token_hash"]):
            raise StoreError("invalid Colab worker token hash")
        if clean["runtime_worker_token_hash"] and not re.fullmatch(
                r"[a-f0-9]{64}", clean["runtime_worker_token_hash"]):
            raise StoreError("invalid temporary Colab worker token hash")
        _write_json(COLAB_SETTINGS_FILE, clean, private=True)
        return clean


def _bounded_int(value, field, minimum, maximum):
    if isinstance(value, bool):
        raise StoreError(f"{field} must be a whole number")
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        raise StoreError(f"{field} must be a whole number") from None
    if str(value).strip() != str(parsed) or not minimum <= parsed <= maximum:
        raise StoreError(f"{field} must be between {minimum} and {maximum}")
    return parsed


def validate_profile(data, existing=None):
    merged = dict(PROFILE_DEFAULTS)
    if existing:
        merged.update(existing)
        merged["references"] = list(existing.get("references") or [])
    merged.update(data or {})
    name = str(merged.get("name") or "").strip()
    if not name or len(name) > 100:
        raise StoreError("profile name is required and must be at most 100 characters")
    visual_style = str(merged.get("visual_style") or "")
    if visual_style not in VISUAL_STYLES:
        raise StoreError("unknown visual style")
    content_mode = str(merged.get("content_mode") or "cinematic_story")
    if content_mode not in CONTENT_MODES:
        raise StoreError("unknown character-video content mode")
    use_colab_lipsync = merged.get("use_colab_lipsync") is True
    if use_colab_lipsync and content_mode != "avatar_advice":
        raise StoreError("free Colab lip sync is available for avatar advice profiles only")
    visual_source = str(merged.get("visual_source") or "ai_video")
    if visual_source not in VISUAL_SOURCES:
        raise StoreError("unknown avatar video source")
    if content_mode == "cinematic_story" and visual_source != "ai_video":
        raise StoreError("cinematic stories require AI-generated motion clips")
    voice_treatment = str(merged.get("voice_treatment") or "")
    if voice_treatment not in VOICE_TREATMENTS:
        raise StoreError("unknown voice treatment")
    aspect_ratio = str(merged.get("aspect_ratio") or "")
    if aspect_ratio not in ASPECT_RATIOS:
        raise StoreError("unsupported aspect ratio")
    language = str(merged.get("language") or "en").strip()
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{1,19}", language):
        raise StoreError("language must be a short language code")
    niche = str(merged.get("niche") or "history_disasters").strip().lower()
    if not re.fullmatch(r"[a-z0-9_-]{1,60}", niche):
        raise StoreError("niche must be a valid short identifier")
    custom_niche = str(merged.get("custom_niche") or "").strip()[:1000]
    if niche == "custom" and not custom_niche:
        raise StoreError("custom niche description is required")
    platform = str(merged.get("destination_platform") or "none")
    if platform not in {"none", "youtube", "facebook", "instagram", "tiktok"}:
        raise StoreError("unknown publishing destination")
    destination_id = str(merged.get("destination_id") or "").strip()
    if platform == "none":
        destination_id = ""
    elif not destination_id or len(destination_id) > 200:
        raise StoreError("select a connected publishing destination")
    auto_generate = merged.get("auto_generate") is True
    auto_publish = merged.get("auto_publish") is True
    if auto_publish and platform == "none":
        raise StoreError("automatic publishing requires a connected publishing destination")
    references = list(existing.get("references") or []) if existing else []
    return {
        "name": name,
        "content_mode": content_mode,
        "visual_source": visual_source,
        "niche": niche,
        "custom_niche": custom_niche,
        "daily_video_target": _bounded_int(
            merged.get("daily_video_target", 1), "daily video target", 1, 20),
        "auto_generate": auto_generate,
        "auto_publish": auto_publish,
        "target_runtime_minutes": _bounded_int(
            merged.get("target_runtime_minutes"), "target runtime (minutes)", 1, 60),
        "scene_duration_seconds": _bounded_int(
            merged.get("scene_duration_seconds"), "scene duration (seconds)", 2, 60),
        "aspect_ratio": aspect_ratio,
        "visual_style": visual_style,
        "language": language,
        "voice_id": str(merged.get("voice_id") or "").strip()[:120],
        "voice_treatment": voice_treatment,
        "character_description": str(merged.get("character_description") or "").strip()[:6000],
        "story_instructions": str(merged.get("story_instructions") or "").strip()[:10000],
        "destination_platform": platform,
        "destination_id": destination_id,
        "use_colab_lipsync": use_colab_lipsync,
        "references": references,
        "free_only": True,
    }


def list_profiles():
    profiles = load_profiles()
    return sorted(profiles.values(), key=lambda item: (
        item.get("created_at", item.get("updated_at", 0)), item.get("updated_at", 0)))


def get_profile(profile_id):
    return load_profiles().get(profile_id)


def create_profile(data):
    with STORE_LOCK:
        profiles = _read_json(PROFILES_FILE, {})
        if not isinstance(profiles, dict):
            profiles = {}
        if len(profiles) >= MAX_PROFILE_COUNT:
            raise StoreError("profile limit reached")
        profile_id = uuid.uuid4().hex
        now = time.time()
        profile = validate_profile(data)
        profile.update({"id": profile_id, "created_at": now, "updated_at": now})
        profiles[profile_id] = profile
        _write_json(PROFILES_FILE, profiles, private=True)
        return profile


def update_profile(profile_id, data):
    with STORE_LOCK:
        profiles = _read_json(PROFILES_FILE, {})
        profile = profiles.get(profile_id) if isinstance(profiles, dict) else None
        if not profile:
            return None
        updated = validate_profile(data, profile)
        updated.update({"id": profile_id, "created_at": profile.get("created_at"),
                        "updated_at": time.time()})
        profiles[profile_id] = updated
        _write_json(PROFILES_FILE, profiles, private=True)
        return updated


def duplicate_profile(profile_id):
    with STORE_LOCK:
        profiles = _read_json(PROFILES_FILE, {})
        original = profiles.get(profile_id) if isinstance(profiles, dict) else None
        if not original:
            return None
        if len(profiles) >= MAX_PROFILE_COUNT:
            raise StoreError("profile limit reached")
        new_id = uuid.uuid4().hex
        now = time.time()
        data = {key: value for key, value in original.items()
                if key not in {"id", "created_at", "updated_at", "references"}}
        data["name"] = f"{str(original.get('name') or 'Character profile')[:90]} copy"
        data["auto_generate"] = False
        data["auto_publish"] = False
        duplicate = validate_profile(data)
        copied_references = []
        created_paths = []
        try:
            for reference in original.get("references", []):
                source = _reference_path_for_metadata(profile_id, reference)
                if not source:
                    raise StoreError(f"reference asset is missing: {reference.get('filename', 'unknown')}")
                copied = dict(reference)
                copied["id"] = uuid.uuid4().hex
                target = ASSETS_DIR / f"{new_id}_{copied['id']}{copied['extension']}"
                ASSETS_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
                shutil.copyfile(source, target)
                target.chmod(0o600)
                created_paths.append(target)
                copied_references.append(copied)
            duplicate["references"] = copied_references
            duplicate.update({"id": new_id, "created_at": now, "updated_at": now})
            profiles[new_id] = duplicate
            _write_json(PROFILES_FILE, profiles, private=True)
        except Exception:
            for path in created_paths:
                path.unlink(missing_ok=True)
            raise
        return duplicate


def delete_profile(profile_id):
    with STORE_LOCK:
        profiles = _read_json(PROFILES_FILE, {})
        if not isinstance(profiles, dict) or profile_id not in profiles:
            return False
        jobs = _read_json(JOBS_FILE, {})
        if isinstance(jobs, dict) and any(job.get("profile_id") == profile_id for job in jobs.values()):
            raise StoreError("profile is used by saved jobs; delete those drafts first")
        profile = profiles.pop(profile_id)
        asset_paths = [
            path for reference in profile.get("references", [])
            if (path := _reference_path_for_metadata(profile_id, reference)) is not None
        ]
        _write_json(PROFILES_FILE, profiles, private=True)
        for path in asset_paths:
            path.unlink(missing_ok=True)
        return True


def list_jobs():
    jobs = load_jobs()
    return sorted(jobs.values(), key=lambda item: item.get("updated_at", 0), reverse=True)


def get_job(job_id):
    return load_jobs().get(job_id)


def job_output_dir(job_id):
    if not re.fullmatch(r"[a-f0-9]{32}", str(job_id or "")):
        raise StoreError("invalid character-video job id")
    path = OUTPUT_DIR / job_id
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        path.chmod(0o700)
    except OSError:
        pass
    return path


def create_job(profile_id):
    with STORE_LOCK:
        profiles = _read_json(PROFILES_FILE, {})
        profile = profiles.get(profile_id) if isinstance(profiles, dict) else None
        if not profile:
            raise StoreError("character profile not found")
        jobs = _read_json(JOBS_FILE, {})
        if not isinstance(jobs, dict):
            jobs = {}
        job_id = uuid.uuid4().hex
        now = time.time()
        job = {
            "id": job_id,
            "profile_id": profile_id,
            "profile_snapshot": json.loads(json.dumps(profile)),
            "status": "draft",
            "progress_percent": 0,
            "scene_progress": [],
            "error": "",
            "created_at": now,
            "updated_at": now,
        }
        jobs[job_id] = job
        _write_json(JOBS_FILE, jobs, private=True)
        return job


def update_job(job_id, updates):
    with STORE_LOCK:
        jobs = _read_json(JOBS_FILE, {})
        job = jobs.get(job_id) if isinstance(jobs, dict) else None
        if not job:
            return None
        job.update(updates or {})
        job["updated_at"] = time.time()
        jobs[job_id] = job
        _write_json(JOBS_FILE, jobs, private=True)
        return job


def cancel_job(job_id):
    job = get_job(job_id)
    if not job:
        return None
    if job.get("status") not in {"draft", "queued", "running", "planning", "story_planning",
                                  "scene_planning", "interrupted"}:
        raise StoreError("only an active or draft job can be canceled")
    return update_job(job_id, {"status": "canceled", "error": ""})


def restart_job(job_id):
    job = get_job(job_id)
    if not job:
        return None
    if job.get("status") not in {"failed", "interrupted", "canceled"}:
        raise StoreError("only failed, interrupted, or canceled jobs can be restarted")
    return update_job(job_id, {"status": "interrupted", "error": "", "retry_scene_indices": []})


def recover_interrupted_jobs():
    with STORE_LOCK:
        jobs = _read_json(JOBS_FILE, {})
        if not isinstance(jobs, dict):
            return 0
        recovered = 0
        now = time.time()
        for job in jobs.values():
            if job.get("status") == "publishing":
                job.update({"status": "publish_unknown",
                            "error": "Server restarted during publication; verify the destination before any retry.",
                            "updated_at": now})
                recovered += 1
            elif job.get("status") in {"queued", "running", "planning", "story_planning",
                                        "scene_planning", "plan_ready", "assembling"}:
                job.update({"status": "interrupted", "error": "Worker stopped; resume when a provider is available.",
                            "updated_at": now})
                recovered += 1
        if recovered:
            _write_json(JOBS_FILE, jobs, private=True)
            _write_json(LOG_FILE, (load_logs() + [{
                "time": now, "job_id": None,
                "message": f"Recovered {recovered} nonterminal character-video job(s); ambiguous publications require manual review.",
            }])[-1000:], private=True)
        return recovered


def delete_job(job_id):
    with STORE_LOCK:
        jobs = _read_json(JOBS_FILE, {})
        if not isinstance(jobs, dict) or job_id not in jobs:
            return False
        if jobs[job_id].get("status") in {"running", "queued", "planning", "story_planning",
                                            "scene_planning", "assembling", "publishing",
                                            "lipsync_processing"}:
            raise StoreError("cancel the job before deleting it")
        if not re.fullmatch(r"[a-f0-9]{32}", str(job_id)):
            raise StoreError("invalid character-video job id")
        jobs.pop(job_id)
        _write_json(JOBS_FILE, jobs, private=True)
        output_path = OUTPUT_DIR / job_id
        if output_path.exists() and output_path.parent.resolve() == OUTPUT_DIR.resolve():
            shutil.rmtree(output_path)
        return True


def add_reference(profile_id, metadata):
    with STORE_LOCK:
        profiles = _read_json(PROFILES_FILE, {})
        profile = profiles.get(profile_id) if isinstance(profiles, dict) else None
        if not profile:
            return None
        references = list(profile.get("references") or [])
        if len(references) >= MAX_PROFILE_REFERENCES:
            raise StoreError(f"a profile can have at most {MAX_PROFILE_REFERENCES} reference assets")
        references.append(metadata)
        profile["references"] = references
        profile["updated_at"] = time.time()
        profiles[profile_id] = profile
        _write_json(PROFILES_FILE, profiles, private=True)
        return metadata


def get_reference(profile_id, asset_id):
    profile = get_profile(profile_id)
    if not profile or not re.fullmatch(r"[a-f0-9]{32}", str(asset_id or "")):
        return None
    return next((item for item in profile.get("references", []) if item.get("id") == asset_id), None)


def reference_path(profile_id, asset_id):
    metadata = get_reference(profile_id, asset_id)
    return _reference_path_for_metadata(profile_id, metadata)


def _reference_path_for_metadata(profile_id, metadata):
    if not metadata or not re.fullmatch(r"[a-f0-9]{32}", str(profile_id or "")):
        return None
    asset_id = str(metadata.get("id") or "")
    if not re.fullmatch(r"[a-f0-9]{32}", asset_id):
        return None
    kind = metadata.get("kind")
    extension = str(metadata.get("extension") or "").lower()
    if kind not in REFERENCE_EXTENSIONS or extension not in REFERENCE_EXTENSIONS[kind]:
        return None
    path = ASSETS_DIR / f"{profile_id}_{asset_id}{extension}"
    return path if path.is_file() else None


def remove_reference(profile_id, asset_id):
    with STORE_LOCK:
        profiles = _read_json(PROFILES_FILE, {})
        profile = profiles.get(profile_id) if isinstance(profiles, dict) else None
        if not profile:
            return None
        references = list(profile.get("references") or [])
        reference = next((item for item in references if item.get("id") == asset_id), None)
        if not reference:
            return None
        jobs = _read_json(JOBS_FILE, {})
        if isinstance(jobs, dict) and any(
                job.get("profile_id") == profile_id and
                any(item.get("id") == asset_id
                    for item in job.get("profile_snapshot", {}).get("references", []))
                for job in jobs.values()):
            raise StoreError("reference is used by a saved job; delete that draft first")
        path = _reference_path_for_metadata(profile_id, reference)
        profile["references"] = [item for item in references if item.get("id") != asset_id]
        profile["updated_at"] = time.time()
        profiles[profile_id] = profile
        _write_json(PROFILES_FILE, profiles, private=True)
        if path:
            path.unlink(missing_ok=True)
        return reference