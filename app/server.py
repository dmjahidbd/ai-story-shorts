#!/usr/bin/env python3
"""AI Story Shorts — Mac control panel backend.

Serves the web UI at http://localhost:8000, runs the video pipeline per
channel on its own schedule, and uploads finished videos to the YouTube
channel they were made for.
"""
import json
import os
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

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parent          # .../ai-story-shorts/app
sys.path.insert(0, str(ROOT))
from pipeline import LANG_NAMES, DEFAULT_MODELS, DEFAULT_IMAGE_MODELS, FFMPEG, load_config  # noqa: E402
import render_backends  # noqa: E402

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
    "pollinations": {"label": "Pollinations (free; key optional, removes image limit)",
                     "uses": ["script", "image"], "url": "https://enter.pollinations.ai/"},
}
RENDER_BACKENDS = {
    "auto": "Auto — this computer if its ffmpeg can, else Rendi, else my server",
    "local": "This computer (Mac or VPS ffmpeg — free)",
    "rendi": "Rendi cloud FFmpeg (Rendi key)",
    "remote": "My own server / VPS",
}
SCRIPT_PROVIDERS = ["gemini", "pollinations", "groq", "openrouter", "openai", "anthropic"]
KEYLESS = {"pollinations"}   # works with no key at all
IMAGE_PROVIDERS = {
    "stock": "Stock photos (Pexels if key added, else Openverse) — free",
    "pollinations": "AI images · Pollinations — free (no key: ~1 image/45 s; add free key = faster)",
    "gemini": "AI images · Gemini — needs paid Gemini plan",
    "openai": "AI images · OpenAI — paid OpenAI key",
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
    """Live-check a key with a cheap request. Returns (ok, error)."""
    if provider == "gemini":
        data, err = curl_json([
            "curl", "-sS", "--max-time", "120", "-X", "POST",
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-flash-latest:generateContent",
            "-H", "Content-Type: application/json", "-H", f"x-goog-api-key: {key}",
            "-d", json.dumps({"contents": [{"parts": [{"text": "Reply with the word OK only."}]}]})])
        if err:
            return False, err
        return (False, data["error"].get("message", "")[:200]) if data.get("error") else (True, "")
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
    "made_for_kids": False, "script_provider": "", "image_provider": "", "length": "long",
}
LENGTH_OPTIONS = {"short": "Short · ~30 s (6 scenes)", "medium": "Medium · ~45 s (9 scenes)",
                  "long": "Long · ~60 s (12 scenes)"}
MUSIC_MODES = {"auto": "My music if uploaded, else soft ambient pad", "library": "Only my uploaded music",
               "ambient": "Generated ambient pad", "off": "No background music"}
MUSIC_DIR = ROOT / "music"


def load_channels():
    chs = load_json(CHANNELS_FILE, [])
    for ch in chs:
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
        self.last_run = None
        self.last_outcome = None
        self.logs = []

    def log(self, line):
        stamp = datetime.now().strftime("%H:%M:%S")
        with self.lock:
            self.logs.append(f"[{stamp}] {line}")
            self.logs = self.logs[-400:]


S = State()


def next_runs():
    return load_json(SCHEDULE_FILE, {})


def set_next_run(cid, ts):
    nr = next_runs()
    nr[cid] = ts
    save_json(SCHEDULE_FILE, nr)


def enqueue(cid, trigger):
    with S.lock:
        if S.running == cid or any(q[0] == cid for q in S.queue):
            return False
        S.queue.append((cid, trigger))
    return True


def run_pipeline(cid, trigger):
    ch = get_channel(cid)
    if not ch:
        return
    S.running, S.cancelled, S.last_run = cid, False, time.time()
    try:
        if not has_script_key():
            S.log("no AI key for script writing — add a Gemini, OpenAI or Claude key in the panel")
            S.last_outcome = "failed: no API key"
            return
        folder = f"{datetime.now():%Y-%m-%d_%H%M}_{cid}"
        S.log(f"generation started for '{ch['name']}' ({trigger})")
        env = os.environ.copy()
        env.pop("GEMINI_KEYS", None)   # pipeline reads keys.json itself
        S.proc = subprocess.Popen(
            [sys.executable, "-u", str(ROOT / "pipeline.py"), "--channel", cid, "--date", folder],
            cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        for line in S.proc.stdout:
            line = line.rstrip()
            if line and "HTTPS proxies" not in line:
                S.log(line)
        rc = S.proc.wait()
        if S.cancelled:
            S.log(f"generation for '{ch['name']}' cancelled")
            S.last_outcome = "cancelled"
        elif rc == 0:
            S.log(f"generation finished OK ({ch['name']})")
            S.last_outcome = "ok"
            upload_one(OUT / folder)
        else:
            S.log(f"generation FAILED (exit {rc})")
            S.last_outcome = f"failed ({ch['name']})"
    except Exception as e:
        S.log(f"generation error: {e}")
        S.last_outcome = f"failed: {e}"
    finally:
        S.proc = None
        S.running = None
        ch = get_channel(cid)
        if ch:
            set_next_run(cid, time.time() + ch["interval_minutes"] * 60)


def worker_loop():
    while True:
        job = None
        with S.lock:
            if S.running is None and S.queue:
                job = S.queue.pop(0)
        if job:
            run_pipeline(*job)
        time.sleep(2)


def scheduler_loop():
    while True:
        try:
            nr = next_runs()
            now = time.time()
            for ch in load_channels():
                if not ch.get("enabled"):
                    continue
                due = nr.get(ch["id"])
                if due is None:   # first time: wait one interval (use "Generate now" to start sooner)
                    set_next_run(ch["id"], now + ch["interval_minutes"] * 60)
                elif now >= due:
                    if enqueue(ch["id"], "scheduled"):
                        set_next_run(ch["id"], now + ch["interval_minutes"] * 60)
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
    if not is_connected(ch):
        S.log(f"{day}: upload skipped — channel '{ch['name']}' is not signed in")
        return None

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
        S.log(f"uploaded {day} to {ch['name']}: https://youtu.be/{vid}")
        return vid
    except Exception as e:
        S.log(f"upload failed: {e}")
        return None


def upload_pending():
    n = 0
    if OUT.exists():
        for d in sorted(OUT.iterdir()):
            if d.is_dir() and upload_one(d) not in (None, "offline"):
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


def start_oauth(cid, request):
    from google_auth_oauthlib.flow import Flow
    host = (request.headers.get("host") or "").split(":")[0]
    local = host in ("localhost", "127.0.0.1")
    secret, auto = CLIENT_SECRET, local
    if local:
        redirect = f"http://{host}:{request.url.port or 80}/oauth2callback"
    elif CLIENT_SECRET_WEB.exists():   # web client: Google returns straight to this site
        secret, auto, redirect = CLIENT_SECRET_WEB, True, f"https://{host}/oauth2callback"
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
    q = parse_qs(urlparse(text).query) if "://" in text or text.startswith("localhost") else {}
    if q.get("error"):
        return {"ok": False, "error": f"Google said: {q['error'][0]}"}
    code = (q.get("code") or [text if "://" not in text else ""])[0]
    state = (q.get("state") or [None])[0]
    entry = _oauth.get(state) if state else None
    if not entry and cid:   # pasted only the code: use this channel's latest sign-in
        cands = sorted((v for v in _oauth.values() if v[0] == cid), key=lambda v: v[2])
        entry = cands[-1] if cands else None
    if not entry:
        return {"ok": False, "error": "sign-in expired — click Sign in to YouTube again"}
    if not code:
        return {"ok": False, "error": "no code found — paste the whole address from the browser"}
    ch_id, flow, _ = entry
    try:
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
AUTH_SECRET = (os.environ.get("STUDIO_SECRET") or secrets.token_hex(32)).encode()
SESSION_DAYS = 14
COOKIE = "studio_session"
_fails = {}   # ip -> [count, first_fail_ts]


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
form{background:#181b22;padding:32px;border-radius:12px;width:300px;box-shadow:0 8px 30px #0006}
h1{font-size:20px;margin:0 0 20px}input{width:100%;box-sizing:border-box;padding:10px;margin:6px 0 14px;
border-radius:8px;border:1px solid #333;background:#0f1115;color:#eee;font-size:15px}
button{width:100%;padding:11px;border:0;border-radius:8px;background:#4f7cff;color:#fff;font-size:15px;
cursor:pointer}.err{color:#ff6b6b;font-size:14px;margin-bottom:10px}</style></head><body>
<form method="post" action="/login"><h1>AI Story Shorts Studio</h1>__ERR__
<label>Username<input name="username" autocomplete="username" required autofocus></label>
<label>Password<input name="password" type="password" autocomplete="current-password" required></label>
<button>Log in</button></form></body></html>"""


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
    if not AUTH_HASH or request.url.path in ("/login", "/favicon.ico"):
        return await call_next(request)
    if valid_session(request.cookies.get(COOKIE)):
        return await call_next(request)
    if request.url.path.startswith("/api/"):
        return JSONResponse({"ok": False, "error": "not logged in"}, status_code=401)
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


def channel_view(ch, nr):
    return dict(ch, connected=is_connected(ch), next_run=nr.get(ch["id"]) if ch.get("enabled") else None,
                queued=any(q[0] == ch["id"] for q in S.queue), running=S.running == ch["id"])


@app.get("/api/status")
def status():
    c = cfg()
    nr = next_runs()
    chs = load_channels()
    return {
        "running": S.running is not None,
        "running_channel": (get_channel(S.running) or {}).get("name") if S.running else None,
        "queue": [(get_channel(q[0]) or {}).get("name", q[0]) for q in S.queue],
        "last_run": S.last_run,
        "last_outcome": S.last_outcome,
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
        "niches": {"mixed": "Mixed rotation", **{k: k.replace("_", " ").title()
                                                  for k in c.get("niche_prompts", {})},
                   "custom": "Custom (describe it)"},
        "interval_options": INTERVAL_OPTIONS,
        "youtube_secret": CLIENT_SECRET.exists(),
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
    if any(x["key"] == key for x in keys):
        return {"ok": False, "error": "key already added"}
    if k.test:
        ok, err = test_provider_key(k.provider, key)
        if not ok:
            return {"ok": False, "error": f"key test failed: {err}"}
    n = sum(1 for x in keys if x.get("provider", "gemini") == k.provider) + 1
    keys.append({"id": uuid.uuid4().hex[:8], "provider": k.provider,
                 "label": k.label.strip() or f"{k.provider} key {n}", "key": key})
    save_json(KEYS_FILE, keys)
    S.log(f"{PROVIDERS[k.provider]['label']} key added ({n} for this provider)")
    return {"ok": True}


@app.delete("/api/keys/{key_id}")
def del_key(key_id: str):
    keys = [k for k in load_json(KEYS_FILE, []) if k["id"] != key_id]
    save_json(KEYS_FILE, keys)
    return {"ok": True}


class ChannelIn(BaseModel):
    name: str
    youtube: bool = True


class ChannelSettings(BaseModel):
    name: str
    enabled: bool = True
    niche: str = "mixed"
    custom_niche: str = ""
    language: str = "en"
    interval_minutes: int = 1440
    privacy: str = "public"
    made_for_kids: bool = False
    script_provider: str = ""
    image_provider: str = ""
    length: str = "long"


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
    base = dict(CHANNEL_DEFAULTS, **{k: v for k, v in (chs[0] if chs else {}).items()
                                     if k in ("language", "niche", "interval_minutes")})
    chs.append(dict(base, id=cid, name=c.name.strip() or f"Channel {len(chs) + 1}",
                    youtube=c.youtube, token_file=f"token_{cid}.json" if c.youtube else None))
    save_channels(chs)
    if c.youtube:
        S.log(f"adding channel '{c.name}' — finish the Google sign-in in your browser")
        return dict(start_oauth(cid, request), id=cid)
    S.log(f"added local channel '{c.name}' (videos stay on this computer)")
    return {"ok": True, "id": cid}


@app.post("/api/channels/{cid}")
def update_channel(cid: str, s: ChannelSettings):
    chs = load_channels()
    ch = next((c for c in chs if c["id"] == cid), None)
    if not ch:
        return {"ok": False, "error": "unknown channel"}
    if s.interval_minutes < 15:
        return {"ok": False, "error": "interval must be at least 15 minutes"}
    if s.length not in LENGTH_OPTIONS:
        return {"ok": False, "error": "unknown video length"}
    old_interval, was_enabled = ch["interval_minutes"], ch["enabled"]
    ch.update(s.model_dump())
    ch["name"] = ch["name"].strip() or "Channel"
    save_channels(chs)
    if s.interval_minutes != old_interval or (s.enabled and not was_enabled):
        set_next_run(cid, time.time() + s.interval_minutes * 60)
    S.log(f"channel '{ch['name']}' saved: {s.niche}, {s.language}, every {s.interval_minutes} min, "
          f"{'on' if s.enabled else 'paused'}")
    return {"ok": True}


@app.post("/api/channels/{cid}/connect")
def connect_channel(cid: str, request: Request):
    ch = get_channel(cid)
    if not ch:
        return {"ok": False, "error": "unknown channel"}
    if not CLIENT_SECRET.exists():
        return {"ok": False, "error": "upload client_secret.json first (Setup → YouTube)"}
    chs = load_channels()
    for c in chs:
        if c["id"] == cid:
            c["youtube"] = True
            c["token_file"] = c.get("token_file") or f"token_{cid}.json"
    save_channels(chs)
    S.log(f"YouTube sign-in started for '{ch['name']}' — finish it in the new browser tab")
    return start_oauth(cid, request)


class OAuthIn(BaseModel):
    url: str


@app.post("/api/channels/{cid}/oauth")
def oauth_paste(cid: str, o: OAuthIn):
    return finish_oauth(o.url, cid)


@app.get("/oauth2callback")
def oauth_callback(request: Request):
    res = finish_oauth(str(request.url))
    msg = f"✓ YouTube connected for {res['channel']}" if res["ok"] else f"✗ {res['error']}"
    payload = json.dumps({"type": "yt-signin", **res})
    return HTMLResponse(
        "<html><body style='font-family:system-ui;padding:40px;text-align:center'>"
        f"<h2>{msg}</h2><p id='n'>You can close this window.</p>"
        f"<script>if (window.opener) {{ window.opener.postMessage({payload}, location.origin);"
        "document.getElementById('n').textContent='Closing…'; setTimeout(() => window.close(), 900); }"
        "else {{ setTimeout(() => location.href = '/', 1500); }}</script></body></html>".replace("{{", "{").replace("}}", "}"))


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


@app.delete("/api/channels/{cid}")
def del_channel(cid: str):
    chs = [ch for ch in load_channels() if ch["id"] != cid]
    save_channels(chs)
    with S.lock:
        S.queue = [q for q in S.queue if q[0] != cid]
    return {"ok": True}


class GenerateIn(BaseModel):
    channel_id: str = ""


@app.post("/api/generate")
def generate(g: GenerateIn = GenerateIn()):
    chs = load_channels()
    if not chs:
        return {"ok": False, "error": "add a channel first"}
    cid = g.channel_id or next((c["id"] for c in chs if c.get("enabled")), chs[0]["id"])
    if not get_channel(cid):
        return {"ok": False, "error": "unknown channel"}
    if not enqueue(cid, "manual"):
        return {"ok": False, "error": "this channel is already running or queued"}
    return {"ok": True, "queued": S.running is not None}


@app.post("/api/cancel")
def cancel():
    with S.lock:
        dropped = len(S.queue)
        S.queue.clear()
    if S.proc and S.proc.poll() is None:
        S.cancelled = True
        S.proc.terminate()
        return {"ok": True, "cancelled": True, "dropped": dropped}
    return {"ok": True, "cancelled": False, "dropped": dropped}


@app.get("/api/videos")
def videos():
    uploads = load_json(UPLOADS_FILE, {})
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
            out.append({
                "date": d.name,
                "title": meta.get("title", d.name),
                "topic": meta.get("topic", ""),
                "duration": meta.get("duration_sec"),
                "made_for": meta.get("channel_name") or (ch or {}).get("name"),
                "uploaded": bool(up.get("youtube_id")),
                "offline": bool(up.get("offline")),
                "channel": up.get("channel"),
                "youtube_id": up.get("youtube_id"),
                "images": meta.get("image_sources"),
            })
    return {"videos": out}


@app.post("/api/upload")
def upload_now():
    return {"ok": True, "uploaded": upload_pending()}


class UploadTo(BaseModel):
    channel_id: str


@app.post("/api/videos/{day}/upload")
def upload_video_to(day: str, u: UploadTo):
    d = OUT / day
    if not d.is_dir() or "/" in day or ".." in day:
        return {"ok": False, "error": "video not found"}
    ch = get_channel(u.channel_id)
    if not ch or not is_connected(ch):
        return {"ok": False, "error": "that channel isn't signed in to YouTube"}
    res = upload_one(d, force_channel=u.channel_id)
    if res in (None, "offline"):
        return {"ok": False, "error": "upload failed or already uploaded — see the log"}
    return {"ok": True, "youtube_id": res}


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


@app.get("/api/logs")
def logs():
    with S.lock:
        return {"logs": S.logs[-120:]}


app.mount("/", StaticFiles(directory=str(STATIC), html=True), name="static")


@app.on_event("startup")
def _start():
    migrate()
    threading.Thread(target=worker_loop, daemon=True).start()
    threading.Thread(target=scheduler_loop, daemon=True).start()
    S.log("studio backend started" + (" (login required)" if AUTH_HASH else " — open http://localhost:8000"))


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
