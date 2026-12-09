#!/usr/bin/env python3
"""
Faceless YouTube Shorts generator - end-to-end pipeline.

Steps:
  1. Pick niche (rotating) and a fresh topic via Gemini
  2. Generate a ~50s script (scenes with narration + image prompts) via Gemini
  3. Generate voiceover per scene with edge-tts (word boundaries captured)
  4. Generate one vertical image per scene via Gemini image model
  5. Assemble: Ken Burns motion + burned-in captions + narration (ffmpeg)
  6. Write metadata.json (title, description, tags) next to the video

Usage:
  python3 pipeline.py            # full run, output output/YYYY-MM-DD
  python3 pipeline.py --mock    # no Gemini calls; placeholder script/images
"""
import argparse
import asyncio
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import date
from pathlib import Path
from nvidia_api import DEFAULT_NVIDIA_IMAGE_MODEL, DEFAULT_NVIDIA_MODEL, generate_image
from freemodel_api import (DEFAULT_FREEMODEL_MODEL,
                           chat_completion as freemodel_chat_completion)
import content_safety
import key_registry


def _fix_path():
    extra_paths = ["/usr/local/bin", "/opt/homebrew/bin", "/usr/local/sbin", "/opt/homebrew/sbin"]
    current_path = os.environ.get("PATH", "")
    path_dirs = current_path.split(os.pathsep) if current_path else []
    for p in extra_paths:
        if p not in path_dirs:
            path_dirs.insert(0, p)
    os.environ["PATH"] = os.pathsep.join(path_dirs)


_fix_path()


def get_bin(name):
    # Homebrew's plain "ffmpeg" lacks libass (needed for burned-in captions);
    # prefer the keg-only "ffmpeg-full" build when it's installed.
    # app/bin holds a static ffmpeg with libass (evermeet.cx build) — use it first.
    dirs = ["/usr/local/opt/ffmpeg-full/bin", "/opt/homebrew/opt/ffmpeg-full/bin"]
    if sys.platform == "darwin":   # app/bin has macOS binaries only
        dirs.insert(0, Path(__file__).resolve().parent / "bin")
    for full_dir in dirs:
        p = Path(full_dir) / name
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    path = shutil.which(name)
    if path:
        return path
    for candidate_dir in ["/usr/local/bin", "/opt/homebrew/bin", "/usr/bin", "/bin"]:
        p = Path(candidate_dir) / name
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    return name


FFMPEG = get_bin("ffmpeg")
FFPROBE = get_bin("ffprobe")

ROOT = Path(__file__).resolve().parent
OUT_ROOT = ROOT / "output"
STATE_FILE = ROOT / "state.json"
CONFIG_FILE = ROOT / "config.json"                 # this machine's own settings (not in git)
DEFAULTS_FILE = ROOT / "config.defaults.json"      # shared defaults (in git)
KEYS_FILE = ROOT / "keys.json"
CHANNELS_FILE = ROOT / "channels.json"

# Progress tracking: written to app/progress_<channel_id>.json so the server
# can expose step-by-step progress to the dashboard.
PROGRESS_STAGES = ["topic", "script", "voiceover", "images", "video", "metadata"]


def write_progress(channel_id, stage, detail="", total_scenes=0, done_scenes=0):
    """Write current generation progress to a JSON file readable by the server."""
    try:
        p = {"stage": stage, "detail": detail, "total_scenes": total_scenes,
             "done_scenes": done_scenes, "updated_at": time.time()}
        pf = ROOT / f"progress_{channel_id}.json"
        save_json(pf, p)
    except Exception:
        pass  # progress is best-effort, don't fail the pipeline

GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta/models"

LANG_VOICES = {"en": "en-US-ChristopherNeural", "bn": "bn-BD-PradeepNeural",
               "ro": "ro-RO-EmilNeural", "hi": "hi-IN-MadhurNeural",
               "es": "es-ES-AlvaroNeural", "pt": "pt-BR-AntonioNeural",
               "fr": "fr-FR-HenriNeural", "de": "de-DE-ChristophNeural",
               "ar": "ar-SA-HamedNeural", "id": "id-ID-ArdiNeural"}
VOICE_ALIASES = {
    "de-DE-ConradNeural": "de-DE-ChristophNeural",
    "de-DE-KatjaNeural": "de-DE-TanjaNeural",
}
VOICE_OPTIONS = {
    "en-US-AvaNeural": "English (US) — Ava (Female)",
    "en-US-AndrewNeural": "English (US) — Andrew (Male)",
    "en-US-EmmaNeural": "English (US) — Emma (Female)",
    "en-US-BrianNeural": "English (US) — Brian (Male)",
    "en-US-AnaNeural": "English (US) — Ana (Female)",
    "en-US-AriaNeural": "English (US) — Aria (Female)",
    "en-US-ChristopherNeural": "English (US) — Christopher (Male)",
    "en-US-EricNeural": "English (US) — Eric (Male)",
    "en-US-GuyNeural": "English (US) — Guy (Male)",
    "en-US-JennyNeural": "English (US) — Jenny (Female)",
    "en-US-MichelleNeural": "English (US) — Michelle (Female)",
    "en-US-RogerNeural": "English (US) — Roger (Male)",
    "en-US-SteffanNeural": "English (US) — Steffan (Male)",
    "en-US-AvaMultilingualNeural": "English (US) — Ava Multilingual (Female)",
    "en-US-AndrewMultilingualNeural": "English (US) — Andrew Multilingual (Male)",
    "en-US-BrianMultilingualNeural": "English (US) — Brian Multilingual (Male)",
    "en-US-EmmaMultilingualNeural": "English (US) — Emma Multilingual (Female)",
    "en-GB-LibbyNeural": "English (UK) — Libby (Female)",
    "en-GB-MaisieNeural": "English (UK) — Maisie (Female)",
    "en-GB-RyanNeural": "English (UK) — Ryan (Male)",
    "en-GB-SoniaNeural": "English (UK) — Sonia (Female)",
    "en-GB-ThomasNeural": "English (UK) — Thomas (Male)",
    "en-AU-NatashaNeural": "English (Australia) — Natasha (Female)",
    "en-AU-WilliamMultilingualNeural": "English (Australia) — William Multilingual (Male)",
    "en-IN-NeerjaNeural": "English (India) — Neerja (Female)",
    "en-IN-PrabhatNeural": "English (India) — Prabhat (Male)",
    "bn-BD-NabanitaNeural": "Bengali (Bangladesh) — Nabanita (Female)",
    "bn-BD-PradeepNeural": "Bengali (Bangladesh) — Pradeep (Male)",
    "bn-IN-BashkarNeural": "Bengali (India) — Bashkar (Male)",
    "bn-IN-TanishaaNeural": "Bengali (India) — Tanishaa (Female)",
    "hi-IN-MadhurNeural": "Hindi — Madhur (Male)",
    "hi-IN-SwaraNeural": "Hindi — Swara (Female)",
    "ro-RO-AlinaNeural": "Romanian — Alina (Female)",
    "ro-RO-EmilNeural": "Romanian — Emil (Male)",
    "es-ES-AlvaroNeural": "Spanish (Spain) — Alvaro (Male)",
    "es-ES-ElviraNeural": "Spanish (Spain) — Elvira (Female)",
    "es-ES-XimenaNeural": "Spanish — Ximena (Female)",
    "es-MX-DaliaNeural": "Spanish (Mexico) — Dalia (Female)",
    "es-MX-JorgeNeural": "Spanish (Mexico) — Jorge (Male)",
    "pt-BR-AntonioNeural": "Portuguese (Brazil) — Antonio (Male)",
    "pt-BR-FranciscaNeural": "Portuguese (Brazil) — Francisca (Female)",
    "pt-BR-ThalitaMultilingualNeural": "Portuguese (Brazil) — Thalita Multilingual (Female)",
    "fr-FR-DeniseNeural": "French — Denise (Female)",
    "fr-FR-EloiseNeural": "French — Eloise (Female)",
    "fr-FR-HenriNeural": "French — Henri (Male)",
    "fr-FR-RemyMultilingualNeural": "French — Remy Multilingual (Male)",
    "fr-FR-VivienneMultilingualNeural": "French — Vivienne Multilingual (Female)",
    "de-DE-ChristophNeural": "German — Christoph (Male)",
    "de-DE-TanjaNeural": "German — Tanja (Female)",
    "ar-SA-HamedNeural": "Arabic (Saudi Arabia) — Hamed (Male)",
    "ar-SA-ZariyahNeural": "Arabic (Saudi Arabia) — Zariyah (Female)",
    "id-ID-ArdiNeural": "Indonesian — Ardi (Male)",
    "id-ID-GadisNeural": "Indonesian — Gadis (Female)",
    "it-IT-DiegoNeural": "Italian — Diego (Male)",
    "it-IT-ElsaNeural": "Italian — Elsa (Female)",
    "it-IT-IsabellaNeural": "Italian — Isabella (Female)",
    "ja-JP-KeitaNeural": "Japanese — Keita (Male)",
    "ja-JP-NanamiNeural": "Japanese — Nanami (Female)",
    "ko-KR-InJoonNeural": "Korean — InJoon (Male)",
    "ko-KR-SunHiNeural": "Korean — SunHi (Female)",
    "ru-RU-DmitryNeural": "Russian — Dmitry (Male)",
    "ru-RU-SvetlanaNeural": "Russian — Svetlana (Female)",
    "ur-PK-AsadNeural": "Urdu (Pakistan) — Asad (Male)",
    "ur-PK-UzmaNeural": "Urdu (Pakistan) — Uzma (Female)",
    "nl-NL-ColetteNeural": "Dutch — Colette (Female)",
    "nl-NL-FennaNeural": "Dutch — Fenna (Female)",
    "nl-NL-MaartenNeural": "Dutch — Maarten (Male)",
    "fil-PH-AngeloNeural": "Filipino — Angelo (Male)",
    "fil-PH-BlessicaNeural": "Filipino — Blessica (Female)",
    "th-TH-NiwatNeural": "Thai — Niwat (Male)",
    "th-TH-PremwadeeNeural": "Thai — Premwadee (Female)",
    "tr-TR-AhmetNeural": "Turkish — Ahmet (Male)",
    "tr-TR-EmelNeural": "Turkish — Emel (Female)",
    "vi-VN-HoaiMyNeural": "Vietnamese — HoaiMy (Female)",
    "vi-VN-NamMinhNeural": "Vietnamese — NamMinh (Male)",
}
VOICE_STYLE_FILTERS = {
    "original": "",
    "clear": "highpass=f=90,lowpass=f=11000,acompressor=threshold=-18dB:ratio=2:attack=15:release=180",
    "warm": "highpass=f=75,equalizer=f=180:t=q:w=1:g=2,equalizer=f=3500:t=q:w=1:g=-1.5",
    "deeper": "asetrate=24000*0.94,aresample=24000,atempo=1.06382979",
    "radio": "highpass=f=250,lowpass=f=4000,acompressor=threshold=-20dB:ratio=3:attack=10:release=100",
    "bright": "highpass=f=100,equalizer=f=3500:t=q:w=1:g=2.5,acompressor=threshold=-18dB:ratio=2:attack=15:release=180",
    "soft": "highpass=f=80,lowpass=f=8500,equalizer=f=3000:t=q:w=1:g=-1.5",
}
LANG_NAMES = {"en": "English", "bn": "Bengali", "ro": "Romanian", "hi": "Hindi",
              "es": "Spanish", "pt": "Portuguese", "fr": "French", "de": "German",
              "ar": "Arabic", "id": "Indonesian"}

DEFAULT_MODELS = {"gemini": "gemini-3.8-flash", "openai": "gpt-5-mini",
                  "anthropic": "claude-opus-5-5",
                  "groq": "llama-3.3-70b-versatile",                    # free key: console.groq.com
                  "openrouter": "nvidia/nemotron-3-ultra-550b-a55b:free",  # free key: openrouter.ai
                  "nvidia": DEFAULT_NVIDIA_MODEL,
                  "freemodel": DEFAULT_FREEMODEL_MODEL,
                  "pollinations": "openai"}                              # free, no key

# All known OpenRouter free-tier models (cost $0/M input+output).
# Ordered by preference: largest/most capable first.  The pipeline rotates
# through them so no single model hits its free-tier rate limit.
ALL_OPENROUTER_FREE_MODELS = [
    "nvidia/nemotron-3-ultra-550b-a55b:free",          # 550B MoE, 1M context
    "nvidia/nemotron-3-super-120b-a12b:free",          # 120B MoE, 262K context
    "nvidia/nemotron-3.5-lightning:free",              # 1M context
    "nvidia/nemotron-3-nano-30b-a3b:free",             # 30B MoE, 256K context
    "nvidia/nemotron-nano-9b-v2:free",                 # 9B, 128K context
    "google/gemma-4-31b-it:free",                      # 31B, 262K context
    "google/gemma-4-26b-a4b-it:free",                  # 26B MoE, 262K context
    "qwen/qwen3-next-80b-a3b-instruct:free",           # 80B MoE, 262K context
    "inclusionai/ling-3.0-flash-sante:free",           # 262K context
    "poolside/laguna-s-2.1:free",                      # 262K context
    "poolside/laguna-xs-2.1:free",                     # 262K context
    "dots-studio/dots-3-note-preview:free",            # 512K context
    "thinkingmachines/inkling-small:free",             # 1M context
    "meta-llama/llama-3.3-70b-instruct:free",          # 70B, 65K context
    "meta-llama/llama-3.2-3b-instruct:free",           # 3B, 131K context
]

_openrouter_model_idx = 0  # round-robin index across OpenRouter free models

# Pollinations free tier rate limit: 1 request per 45 seconds per IP
# Use a lock to serialize all Pollinations requests across channels
_pollinations_lock = threading.Lock()
_pollinations_last_call = 0

# video length presets: (scenes, target seconds of narration)
LENGTHS = {"short": (6, 30), "medium": (9, 45), "long": (12, 60)}
DEFAULT_IMAGE_MODELS = {"gemini": "gemini-3.1-flash-image", "openai": "gpt-image-1",
                        "pollinations": "flux", "nvidia": DEFAULT_NVIDIA_IMAGE_MODEL}


def provider_keys(provider, purpose=None):
    """API keys for a provider from keys.json (entries without "provider" are
    Gemini keys, for compatibility). Dedicated-purpose keys are isolated from
    other roles; legacy/general keys remain compatible. GEMINI_KEYS overrides Gemini."""
    if provider == "gemini" and os.environ.get("GEMINI_KEYS"):
        return [k.strip() for k in os.environ["GEMINI_KEYS"].split(",") if k.strip()]
    try:
        entries = json.loads(KEYS_FILE.read_text())
    except Exception:
        entries = []
    return [entry["key"] for entry in entries
            if entry.get("key") and entry.get("provider", "gemini") == provider
            and (purpose is None or key_registry.key_matches_role(entry, provider, purpose))]


# ---------------------------------------------------------------- utilities
def load_json(p, default):
    try:
        return json.loads(Path(p).read_text())
    except Exception:
        return default


def _deep_merge(base, over):
    out = dict(base)
    for k, v in over.items():
        out[k] = _deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load_config():
    """Shared defaults from git, overridden by this machine's config.json."""
    return _deep_merge(load_json(DEFAULTS_FILE, {}), load_json(CONFIG_FILE, {}))


def save_json(p, obj):
    Path(p).write_text(json.dumps(obj, indent=2))


def sh(cmd, **kw):
    return subprocess.run(cmd, check=True, capture_output=True, text=True, **kw)


def ffprobe_duration(path):
    r = subprocess.run(
        [FFPROBE, "-v", "quiet", "-print_format", "json", "-show_format", str(path)],
        capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"ffprobe failed on {path}: {r.stderr}")
    return float(json.loads(r.stdout)["format"]["duration"])


# ---------------------------------------------------------------- Gemini
_last_good_key_idx = 0


def record_usage(model, key_idx, ok, error="", provider="gemini"):
    """Track daily API usage per key so the panel can show it (usage.json)."""
    try:
        p = ROOT / "usage.json"
        data = json.loads(p.read_text()) if p.exists() else []
        data.append({"date": date.today().isoformat(), "time": __import__("time").strftime("%H:%M:%S"),
                     "model": model, "provider": provider,
                     "key": f"{provider} key {key_idx + 1}" if key_idx is not None else provider,
                     "ok": ok, "error": error[:120]})
        data = data[-2000:]
        p.write_text(json.dumps(data))
    except Exception:
        pass


def gemini_generate(model, payload, purpose="script"):
    """Call Gemini with every saved key in turn: any key-level failure (invalid
    key, quota, permission, server error) moves on to the next key."""
    global _last_good_key_idx
    url = f"{GEMINI_BASE}/{model}:generateContent"
    keys = provider_keys("gemini", purpose)
    if not keys:
        raise RuntimeError("no Gemini API key added")
    order = list(range(len(keys)))
    if keys and _last_good_key_idx < len(keys):  # try the last working key first
        order = ([_last_good_key_idx] + [i for i in order if i != _last_good_key_idx])
    attempts = order if keys else [None]
    last_err = None
    for idx in attempts:
        cmd = ["curl", "-sS", "--max-time", "90", "-X", "POST", url,
               "-H", "Content-Type: " + "application/json"]
        if idx is not None:
            cmd += ["-H", f"x-goog-api-key: {keys[idx]}"]
        cmd += ["-d", json.dumps(payload)]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            last_err = f"curl failed: {r.stderr[:200]}"
            record_usage(model, idx, False, last_err)
            continue
        try:
            data = json.loads(r.stdout)
        except json.JSONDecodeError:
            last_err = f"unexpected API response: {r.stdout[:200]}"
            record_usage(model, idx, False, last_err)
            continue
        err = data.get("error") or {}
        if err:
            msg = err.get("message", "")
            record_usage(model, idx, False, msg[:120])
            last_err = (f"{last_err} | " if last_err else "") + f"key {idx + 1}: {msg[:150]}"
            # Model-level problems: high demand, retired, not found — let the caller try another model
            model_problems = ["no longer available", "not found", "high demand",
                              "overloaded", "try again later"]
            if any(p in msg.lower() for p in model_problems):
                break  # model problem, not a key problem — let the caller try another model
            print(f"      gemini key {idx + 1} failed ({msg[:80]}); trying next key")
            continue
        if idx is not None:
            _last_good_key_idx = idx
        record_usage(model, idx, True)
        return data
    raise RuntimeError(f"Gemini API error: {last_err}")


def gemini_text(model, prompt, system=None):
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json",
                             "temperature": 0.9},
    }
    if system:
        payload["systemInstruction"] = {"parts": [{"text": system}]}
    data = gemini_generate(model, payload)
    text = data["candidates"][0]["content"]["parts"][0]["text"]
    # strip markdown code fences if present
    text = re.sub(r"^```[a-z]*\n?|\n?```$", "", text.strip())
    return json.loads(text)


# All known Gemini text models that can write scripts (JSON output).
# Ordered by preference: newest/fastest first.  The pipeline rotates through
# them so no single model hits its free-tier rate limit.
ALL_GEMINI_TEXT_MODELS = [
    "gemini-3.8-flash",
    "gemini-2.5-flash",
    "gemini-2.5-flash-preview-05-20",
    "gemini-2.0-flash",
    "gemini-3.5-flash-lite",
    "gemini-flash-latest",
    "gemini-flash-lite-latest",
    "gemini-2.0-flash-exp",
]

# All known Gemini models that can generate images
ALL_GEMINI_IMAGE_MODELS = [
    "gemini-3.1-flash-image",
    "gemini-2.5-flash-image",
    "gemini-2.0-flash-exp",
    "gemini-flash-latest",
]

_gemini_model_idx = 0  # round-robin index across models


def gemini_text_any(cfg, prompt, system=None):
    """Rotate through ALL available Gemini text models so no single model's
    free-tier rate limit is exhausted.  Tries the configured primary first,
    then cycles through every known model."""
    global _gemini_model_idx
    primary = (cfg.get("script_models", {}).get("gemini")
               or cfg.get("gemini_script_model") or DEFAULT_MODELS["gemini"])
    # Build ordered list: primary first, then all others (deduplicated)
    models = [primary]
    for m in ALL_GEMINI_TEXT_MODELS:
        if m not in models:
            models.append(m)
    # Round-robin: start from a rotating index to spread load
    n = len(models)
    _gemini_model_idx = (_gemini_model_idx + 1) % n
    ordered = models[_gemini_model_idx:] + models[:_gemini_model_idx]
    last = None
    for m in ordered:
        try:
            return gemini_text(m, prompt, system)
        except Exception as e:
            err_str = str(e)[:120]
            print(f"      model {m} failed: {err_str}")
            last = e
            # If the error says the model is retired/unavailable/high demand, skip it
            skip_words = ["no longer available", "not found", "high demand",
                          "overloaded", "try again later", "quota"]
            if any(w in err_str.lower() for w in skip_words):
                continue
    raise last


def _json_from_text(text):
    """Extract and parse JSON from LLM text output. Attempts repair if parsing fails."""
    if not text or not text.strip():
        raise ValueError("empty response")
    text = re.sub(r"^```[a-z]*\n?|\n?```$", "", text.strip())

    # Try to find the outermost JSON object
    a, b = text.find("{"), text.rfind("}")
    if a == -1 or b == -1 or b <= a:
        raise ValueError("no JSON object found in response")
    json_str = text[a:b + 1]
    try:
        return json.loads(json_str)
    except json.JSONDecodeError:
        # Try to repair common JSON issues from LLM output
        repaired = _repair_json(json_str)
        if repaired is not None:
            return json.loads(repaired)
        # Fallback: try to extract a simpler JSON structure from the raw text
        fallback = _extract_json_fallback(text)
        if fallback is not None:
            return fallback
        raise


def _extract_json_fallback(raw_text):
    """Last-resort JSON extraction: find any balanced brace pair that parses."""
    # Strip markdown fences
    raw_text = re.sub(r"^```[a-z]*\n?|\n?```$", "", raw_text.strip())
    # Find all potential JSON object starts
    for start in range(len(raw_text)):
        if raw_text[start] != '{':
            continue
        # Try to find matching closing brace
        depth = 0
        in_string = False
        escape_next = False
        for end in range(start, len(raw_text)):
            ch = raw_text[end]
            if escape_next:
                escape_next = False
                continue
            if ch == '\\' and in_string:
                escape_next = True
                continue
            if ch == '"' and not escape_next:
                in_string = not in_string
                continue
            if in_string:
                continue
            if ch == '{':
                depth += 1
            elif ch == '}':
                depth -= 1
                if depth == 0:
                    candidate = raw_text[start:end + 1]
                    try:
                        repaired = _repair_json(candidate)
                        if repaired is not None:
                            return json.loads(repaired)
                    except json.JSONDecodeError:
                        pass
                    break
    return None


def _repair_json(json_str):
    """Attempt to repair common JSON formatting issues from LLM output. Returns repaired string or None."""
    # Try parsing as-is first
    try:
        json.loads(json_str)
        return json_str
    except json.JSONDecodeError:
        pass

    fixed = json_str

    # Strategy 1: Iteratively fix missing commas and colons
    # LLMs often omit commas between key-value pairs and array elements
    for _ in range(10):  # up to 10 passes
        try:
            json.loads(fixed)
            return fixed
        except json.JSONDecodeError as e:
            pos = e.pos
            err_msg = str(e)
            if pos is None or pos >= len(fixed):
                break

            before = fixed[:pos]
            after = fixed[pos:]

            # Handle "Expecting ':'" - missing colon after key
            if "Expecting ':'" in err_msg:
                # Find the last closing quote before the error position
                last_quote = before.rfind('"')
                if last_quote != -1:
                    # Check if there's a value-like character after whitespace
                    between = fixed[last_quote+1:pos+1].strip()
                    if between and between[0] in ('"', '{', '[', 't', 'f', 'n', '-', '0', '1', '2', '3', '4', '5', '6', '7', '8', '9'):
                        candidate = fixed[:last_quote+1] + ": " + fixed[last_quote+1:]
                        try:
                            json.loads(candidate)
                            return candidate
                        except json.JSONDecodeError:
                            fixed = candidate
                            continue

            # Handle "Expecting ','" or "Expecting value" - missing comma
            if "Expecting ','" in err_msg or "Expecting value" in err_msg:
                before_rstrip = before.rstrip()
                after_lstrip = after.lstrip()
                if not before_rstrip or not after_lstrip:
                    break
                b_char = before_rstrip[-1]
                a_char = after_lstrip[0]
                # Check if we need a comma
                need_comma = (
                    (b_char in ('"', ']', '}') and a_char in ('"', '{', '[')) or
                    (b_char in ('}', ']') and a_char in ('"', '{', '[')) or
                    (b_char == '"' and a_char == '"') or
                    (b_char in ('}', ']') and a_char in ('t', 'f', 'n', '-')) or
                    (b_char in ('"', '0', '1', '2', '3', '4', '5', '6', '7', '8', '9') and a_char == '"')
                )
                if need_comma:
                    fixed = before + ", " + after_lstrip
                else:
                    break

    # Strategy 2: Fix unquoted string values that should be quoted
    # Some LLMs output: "key": value instead of "key": "value"
    try:
        json.loads(fixed)
        return fixed
    except json.JSONDecodeError:
        pass

    # Strategy 3: Truncate at last valid JSON structure
    try:
        json.loads(json_str)
        return json_str
    except json.JSONDecodeError as e:
        err_pos = e.pos
        if err_pos is not None:
            # Look backwards from error position for a closing brace/bracket
            for i in range(err_pos, 0, -1):
                ch = json_str[i]
                if ch in ('}', ']'):
                    candidate = json_str[:i + 1]
                    open_count = candidate.count('{')
                    close_count = candidate.count('}')
                    open_brackets = candidate.count('[')
                    close_brackets = candidate.count(']')
                    if open_count == close_count and open_brackets == close_brackets:
                        try:
                            json.loads(candidate)
                            return candidate
                        except json.JSONDecodeError:
                            continue

    return None


def openai_json(cfg, prompt, system=None):
    """OpenAI Chat Completions (JSON mode), rotating through saved keys."""
    keys = provider_keys("openai", "script")
    if not keys:
        raise RuntimeError("no OpenAI API key added")
    model = cfg.get("script_models", {}).get("openai") or DEFAULT_MODELS["openai"]
    msgs = ([{"role": "system", "content": system}] if system else []) + [
        {"role": "user", "content": prompt + "\nReply with a JSON object only."}]
    payload = {"model": model, "messages": msgs, "response_format": {"type": "json_object"}}
    last_err = None
    for idx, key in enumerate(keys):
        r = subprocess.run(["curl", "-sS", "--max-time", "300", "-X", "POST",
                            "https://api.openai.com/v1/chat/completions",
                            "-H", "Content-Type: application/json",
                            "-H", f"Authorization: Bearer {key}",
                            "-d", json.dumps(payload)], capture_output=True, text=True)
        try:
            data = json.loads(r.stdout)
        except json.JSONDecodeError:
            last_err = f"key {idx + 1}: bad response {(r.stdout or r.stderr)[:150]}"
            record_usage(model, idx, False, last_err, "openai")
            continue
        if data.get("error"):
            last_err = f"key {idx + 1}: {data['error'].get('message', '')[:200]}"
            record_usage(model, idx, False, last_err, "openai")
            print(f"      openai {last_err[:100]}; trying next key")
            continue
        record_usage(model, idx, True, "", "openai")
        return _json_from_text(data["choices"][0]["message"]["content"])
    raise RuntimeError(f"OpenAI API error: {last_err}")


def freemodel_json(cfg, prompt, system=None):
    """FreeModel OpenAI-compatible chat completions, rotating saved keys."""
    keys = provider_keys("freemodel", "script")
    if not keys:
        raise RuntimeError("no FreeModel API key added")
    model = cfg.get("script_models", {}).get("freemodel") or DEFAULT_MODELS["freemodel"]
    messages = ([{"role": "system", "content": system}] if system else []) + [
        {"role": "user", "content": prompt + "\n\nReply with ONE valid JSON object only. No markdown, no code fences, no extra text."}]
    last_err = None
    for idx, key in enumerate(keys):
        try:
            text = freemodel_chat_completion(key, model, messages, max_tokens=4096, timeout=300)
            result = _json_from_text(text)
        except Exception as exc:
            last_err = str(exc)[:200]
            record_usage(model, idx, False, last_err, "freemodel")
            print(f"      freemodel key {idx + 1} failed: {last_err[:120]}")
            continue
        record_usage(model, idx, True, "", "freemodel")
        return result
    raise RuntimeError(f"FreeModel API error: {last_err}")


def anthropic_json(cfg, prompt, system=None):
    import claude_provider
    model = cfg.get("script_models", {}).get("anthropic") or DEFAULT_MODELS["anthropic"]
    return claude_provider.generate_json(
        provider_keys("anthropic", "script"), prompt, system, model,
        on_result=lambda i, ok, err: record_usage(model, i, ok, err, "anthropic"))


# OpenAI-compatible chat endpoints. Pollinations works with no key at all, so it is the
# last-resort free backup that keeps videos coming when Gemini is out of quota.
COMPAT_URLS = {"groq": "https://api.groq.com/openai/v1/chat/completions",
               "openrouter": "https://openrouter.ai/api/v1/chat/completions",
               "nvidia": "https://integrate.api.nvidia.com/v1/chat/completions",
               "pollinations": "https://text.pollinations.ai/openai"}
KEYLESS_SCRIPT = {"pollinations", "openrouter"}

# Multiple Pollinations models/endpoints to rotate across, avoiding per-model
# rate limits. Each uses a different underlying model backend.
# Note: Pollinations Classic API only supports specific model names.
# "llama", "mixtral", "gemma" are deprecated on the Classic API.
ALL_POLLINATIONS_MODELS = [
    "openai",           # default GPT-like (primary)
    "mistral",          # Mistral 7B
    "command-r",        # Cohere Command R
    "openai-4",         # GPT-4-like
]
_pollinations_model_idx = 0


def compat_json(provider, cfg, prompt, system=None):
    """Call an OpenAI-compatible chat endpoint.  For OpenRouter, rotate through
    ALL free-tier models so no single model's rate limit is exhausted.
    For Pollinations, rotate through multiple models to avoid per-model rate limits."""
    global _openrouter_model_idx, _pollinations_last_call, _pollinations_model_idx

    configured_keys = (cfg.get("provider_key_overrides") or {}).get(provider)
    keys = list(configured_keys) if configured_keys is not None else provider_keys(provider, "script")
    if not keys and provider not in KEYLESS_SCRIPT:
        raise RuntimeError(f"no {provider} key added")
    # For keyless providers, if keys ARE available, prefer them (higher rate limits)
    if not keys:
        keys = [None]
    # For OpenRouter, free models (:free suffix) work with any API key — they just
    # don't charge. Only strip keys if none are configured, falling back to keyless.

    # Build ordered model list
    if provider == "openrouter":
        primary = cfg.get("script_models", {}).get(provider) or DEFAULT_MODELS[provider]
        models = [primary]
        for m in ALL_OPENROUTER_FREE_MODELS:
            if m not in models:
                models.append(m)
        # Round-robin rotation across all free models
        n = len(models)
        _openrouter_model_idx = (_openrouter_model_idx + 1) % n
        ordered = models[_openrouter_model_idx:] + models[:_openrouter_model_idx]
    elif provider == "pollinations":
        # Rotate through all Pollinations models to avoid per-model rate limits
        n = len(ALL_POLLINATIONS_MODELS)
        _pollinations_model_idx = (_pollinations_model_idx + 1) % n
        ordered = ALL_POLLINATIONS_MODELS[_pollinations_model_idx:] + ALL_POLLINATIONS_MODELS[:_pollinations_model_idx]
    else:
        model = cfg.get("script_models", {}).get(provider) or DEFAULT_MODELS[provider]
        ordered = [model]

    msgs = ([{"role": "system", "content": system}] if system else []) + [
        {"role": "user", "content": prompt + "\n\nReply with ONE valid JSON object only. No markdown, no code fences, no extra text. Start with { and end with }."}]

    last_err = None
    # For Pollinations, retry the entire request up to 5 times (it generates different output each time)
    max_retries = 5 if provider == "pollinations" else 1
    for retry in range(max_retries):
        for model in ordered:
            # Rate limit: Pollinations free tier = 1 request per 45 seconds per IP
            if provider == "pollinations":
                with _pollinations_lock:
                    elapsed = time.time() - _pollinations_last_call
                    if elapsed < 45:
                        wait = 45 - elapsed + 1
                        print(f"      {provider} rate limit: waiting {wait:.0f}s before next request")
                        time.sleep(wait)
                    _pollinations_last_call = time.time()

            payload = {"model": model, "messages": msgs, "temperature": 0.9}
            if provider not in ("pollinations", "nvidia"):
                payload["response_format"] = {"type": "json_object"}
            else:
                payload["max_tokens"] = 4096  # Pollinations free tier needs explicit max_tokens
            for idx, key in enumerate(keys or [None]):
                cmd = ["curl", "-sS", "--max-time", "150", "-X", "POST", COMPAT_URLS[provider],
                       "-H", "Content-Type: application/json"]
                if key:
                    cmd += ["-H", f"Authorization: Bearer {key}"]
                r = subprocess.run(cmd + ["-d", json.dumps(payload)], capture_output=True, text=True)
                try:
                    data = json.loads(r.stdout)
                    if data.get("error"):
                        err = data["error"]
                        err_str = err.get("message", str(err)) if isinstance(err, dict) else str(err)
                        # If rate limited, wait and retry
                        if "Free limit" in err_str or "rate limit" in err_str.lower():
                            wait_time = 46
                            print(f"      {provider} rate limited: waiting {wait_time}s")
                            time.sleep(wait_time)
                            last_err = err_str[:150]
                            continue
                        # If the model is retired/unavailable/high demand, skip to the next model
                        skip_reasons = ["not found", "no longer available", "isn't on the",
                                        "high demand", "overloaded", "try again later",
                                        "cookie auth", "no cookie", "provider returned error"]
                        if any(r in err_str.lower() for r in skip_reasons):
                            print(f"      {provider} {model}: {err_str[:80]}, skipping to next model")
                            last_err = err_str[:150]
                            continue
                        raise RuntimeError(err_str)
                    out = _json_from_text(data["choices"][0]["message"]["content"])
                    record_usage(model, idx if key else None, True, "", provider)
                    return out
                except Exception as e:
                    err_str = str(e) or (r.stdout or r.stderr)[:150]
                    last_err = f"{'key ' + str(idx + 1) + ': ' if key else ''}{err_str[:150]}"
                    # Check if this is a skip-able model-level error (e.g., cookie auth required)
                    skip_reasons = ["not found", "no longer available", "isn't on the",
                                    "high demand", "overloaded", "try again later",
                                    "cookie auth", "no cookie", "provider returned error"]
                    if any(r in err_str.lower() for r in skip_reasons):
                        print(f"      {provider} {model}: {err_str[:80]}, skipping to next model")
                        continue
                    if provider == "pollinations" and retry < max_retries - 1:
                        print(f"      {provider} {model} {last_err[:100]} (retry {retry + 1}/{max_retries})")
                    else:
                        record_usage(model, idx if key else None, False, last_err, provider)
                        print(f"      {provider} {model} {last_err[:100]}")
    raise RuntimeError(f"{provider} error: {last_err}")


SCRIPT_PROVIDERS = {"gemini": gemini_text_any, "openai": openai_json, "anthropic": anthropic_json,
                    "groq": lambda c, p, s=None: compat_json("groq", c, p, s),
                    "openrouter": lambda c, p, s=None: compat_json("openrouter", c, p, s),
                    "nvidia": lambda c, p, s=None: compat_json("nvidia", c, p, s),
                    "freemodel": freemodel_json,
                    "pollinations": lambda c, p, s=None: compat_json("pollinations", c, p, s)}


def llm_json(cfg, prompt, system=None, check=None):
    """Ask the chosen script provider for JSON; if it fails (or `check` rejects
    the answer) and fallback is on, try the other providers that have keys,
    then OpenRouter free models, then the free keyless one."""
    primary = cfg.get("script_provider", "gemini")
    order = [primary]
    if cfg.get("script_fallback", True):
        # Providers with keys (excluding keyless ones)
        order += [p for p in SCRIPT_PROVIDERS if p != primary and p not in KEYLESS_SCRIPT
                  and provider_keys(p, "script")]
        # OpenRouter free models — always try before Pollinations (more reliable JSON)
        if "openrouter" not in order:
            order.append("openrouter")
        # Keyless providers last
        order += [p for p in KEYLESS_SCRIPT if p not in order]
    last = None
    for prov in order:
        if prov not in SCRIPT_PROVIDERS:
            continue
        try:
            if prov != primary:
                print(f"      falling back to {prov} for script writing")
            data = SCRIPT_PROVIDERS[prov](cfg, prompt, system)
            if check and not check(data):
                raise RuntimeError(f"answer is missing required fields: {str(data)[:120]}")
            return data
        except Exception as e:
            print(f"      {prov} failed: {str(e)[:150]}")
            last = e
    raise last or RuntimeError("no script provider configured")


def _download(url, out_path, headers=()):
    cmd = ["curl", "-sS", "-L", "--max-time", "180", "-o", str(out_path)]
    for h in headers:
        cmd += ["-H", h]
    d = subprocess.run(cmd + [url], capture_output=True, text=True)
    if not (d.returncode == 0 and out_path.exists() and out_path.stat().st_size > 10000):
        return False
    return _normalize_image(out_path)


def _normalize_image(path):
    """Stock sites return JPEG/WebP/SVG/GIF under any name. Re-encode to a real PNG
    (pre-shrunk so later ffmpeg steps are fast); reject what ffmpeg can't decode (e.g. SVG)."""
    path = Path(path)
    raw = path.with_suffix(".download")
    path.replace(raw)
    r = subprocess.run([FFMPEG, "-y", "-v", "error", "-i", str(raw), "-frames:v", "1",
                        "-vf", "scale='min(1620,iw)':-2", str(path)],
                       capture_output=True, text=True)
    raw.unlink(missing_ok=True)
    if r.returncode != 0 or not path.exists() or path.stat().st_size < 1000:
        path.unlink(missing_ok=True)
        return False
    return True


def pexels_image(query, out_path):
    """Vertical stock photo from Pexels (needs a free Pexels key in the panel)."""
    import urllib.parse
    import random as _random
    keys = provider_keys("pexels", "image")
    if not keys:
        raise RuntimeError("no Pexels key")
    url = ("https://api.pexels.com/v1/search?query="
           + urllib.parse.quote(query) + "&per_page=10&orientation=portrait&size=large")
    for key in keys:
        r = subprocess.run(["curl", "-sS", "--max-time", "60", "-H", f"Authorization: {key}", url],
                           capture_output=True, text=True)
        try:
            photos = json.loads(r.stdout).get("photos", [])
        except json.JSONDecodeError:
            continue  # bad key / rate limit — try the next key
        if not photos:
            raise RuntimeError(f"pexels: no results for {query!r}")
        photo = _random.choice(photos[:5])
        src = photo["src"].get("large2x") or photo["src"].get("large") or photo["src"]["original"]
        if _download(src, out_path):
            return
    raise RuntimeError(f"pexels: failed for {query!r}")


def openverse_image(query, out_path):
    """Keyless fallback: CC-licensed photos via Openverse."""
    import urllib.parse
    import random as _random
    url = ("https://api.openverse.org/v1/images/?q=" + urllib.parse.quote(query)
           + "&page_size=20&aspect_ratio=tall&size=large")
    r = subprocess.run(["curl", "-sS", "--max-time", "60", url], capture_output=True, text=True)
    data = json.loads(r.stdout)
    results = [x for x in data.get("results", []) if x.get("url")]
    if not results:
        raise RuntimeError(f"openverse: no results for {query!r}")
    # skip vector images up front, then try a few candidates until one decodes
    results = [x for x in results if (x.get("filetype") or "").lower() != "svg"
               and not x["url"].lower().endswith(".svg")]
    if not results:
        raise RuntimeError(f"openverse: no usable results for {query!r}")
    picks = results[:8]
    _random.shuffle(picks)
    for item in picks[:3]:
        if _download(item["url"], out_path):
            return
    raise RuntimeError(f"openverse: download failed for {query!r}")


def stock_image(query, out_path):
    try:
        pexels_image(query, out_path)
        return "pexels"
    except Exception as e:
        if provider_keys("pexels", "image"):
            print(f"      pexels failed ({e}); trying openverse")
    words = query.split()
    for q in dict.fromkeys([query, " ".join(words[:2]), words[0] if words else query]):
        try:
            openverse_image(q, out_path)
            return "openverse"
        except Exception as e:
            print(f"      openverse failed for {q!r} ({e})")
    raise RuntimeError("no stock photo found")


IMAGE_STYLE = ("vertical 9:16 cinematic photo, dramatic lighting, highly detailed, "
               "no text, no letters, no watermark")


def pollinations_image(prompt, out_path, cfg):
    """Free AI images (Pollinations). With no key: ~1 image per 45 s per IP, so we
    wait and retry on rate limits. A free Pollinations key (enter.pollinations.ai)
    in the panel lifts that limit."""
    import urllib.parse
    import random as _random
    import time as _time
    model = cfg.get("image_models", {}).get("pollinations") or DEFAULT_IMAGE_MODELS["pollinations"]
    style = cfg.get("image_style") or IMAGE_STYLE
    q = urllib.parse.quote(f"{prompt}, {style}", safe="")
    params = (f"width=1080&height=1920&nologo=true&model={urllib.parse.quote(model)}"
              f"&seed={_random.randint(1, 10**6)}")
    keys = provider_keys("pollinations", "image")
    if keys:
        url, headers = f"https://gen.pollinations.ai/image/{q}?{params}", [f"Authorization: Bearer {keys[0]}"]
    else:
        url, headers = f"https://image.pollinations.ai/prompt/{q}?{params}", []
    last = ""
    for attempt in range(6):
        cmd = ["curl", "-sS", "-L", "--max-time", "180", "-o", str(out_path), "-w", "%{http_code}"]
        for h in headers:
            cmd += ["-H", h]
        r = subprocess.run(cmd + [url], capture_output=True, text=True)
        code = r.stdout.strip()[-3:]
        size = out_path.stat().st_size if out_path.exists() else 0
        if code == "200" and size > 10000 and _normalize_image(out_path):
            if not keys:   # keyless images carry a small "pollinations.ai" mark bottom-right: crop it off
                tmp = out_path.with_suffix(".crop.png")
                r2 = subprocess.run([FFMPEG, "-y", "-v", "error", "-i", str(out_path),
                                     "-vf", "crop=iw:trunc(ih*0.93/2)*2:0:0", str(tmp)],
                                    capture_output=True, text=True)
                if r2.returncode == 0 and tmp.exists():
                    tmp.replace(out_path)
            return
        body = out_path.read_text(errors="replace")[:400] if out_path.exists() else r.stderr[:200]
        out_path.unlink(missing_ok=True)
        last = f"HTTP {code}: {body[:160]}"
        m = re.search(r"[Rr]etry after (\d+)", body)
        if code in ("402", "429", "500", "502", "503", "504", "000") or m:
            wait = min(int(m.group(1)) + 2 if m else 15 * (attempt + 1), 75)
            print(f"      pollinations busy/limited, waiting {wait}s ...")
            _time.sleep(wait)
            continue
        break
    raise RuntimeError(f"pollinations: {last}")


def gemini_image(prompt, out_path, cfg):
    """Try ALL Gemini image models in turn so no single model's quota is exhausted."""
    primary = cfg.get("image_models", {}).get("gemini") or DEFAULT_IMAGE_MODELS["gemini"]
    models = [primary]
    for m in ALL_GEMINI_IMAGE_MODELS:
        if m not in models:
            models.append(m)
    last_err = None
    for model in models:
        try:
            data = gemini_generate(model, {
                "contents": [{"parts": [{"text": f"{prompt}. {IMAGE_STYLE}"}]}],
                "generationConfig": {"responseModalities": ["IMAGE"],
                                     "imageConfig": {"aspectRatio": "9:16"}}}, purpose="image")
            for part in data["candidates"][0]["content"]["parts"]:
                inline = part.get("inlineData") or part.get("inline_data")
                if inline and inline.get("data"):
                    out_path.write_bytes(base64.b64decode(inline["data"]))
                    return
            last_err = f"{model}: response contained no image"
            print(f"      {last_err}")
            continue
        except Exception as e:
            err_str = str(e)[:120]
            last_err = f"{model}: {err_str}"
            print(f"      gemini image {last_err}")
            if "no longer available" in err_str or "not found" in err_str.lower():
                continue
    raise RuntimeError(f"gemini image: {last_err}")


def openai_image(prompt, out_path, cfg):
    """OpenAI image generation (portrait 1024x1536), rotating through saved keys."""
    keys = provider_keys("openai", "image")
    if not keys:
        raise RuntimeError("no OpenAI API key added")
    model = cfg.get("image_models", {}).get("openai") or DEFAULT_IMAGE_MODELS["openai"]
    payload = {"model": model, "prompt": f"{prompt}. {IMAGE_STYLE}", "size": "1024x1536", "n": 1}
    last_err = None
    for idx, key in enumerate(keys):
        r = subprocess.run(["curl", "-sS", "--max-time", "300", "-X", "POST",
                            "https://api.openai.com/v1/images/generations",
                            "-H", "Content-Type: application/json",
                            "-H", f"Authorization: Bearer {key}",
                            "-d", json.dumps(payload)], capture_output=True, text=True)
        try:
            data = json.loads(r.stdout)
        except json.JSONDecodeError:
            last_err = (r.stdout or r.stderr)[:150]
            continue
        if data.get("error"):
            last_err = data["error"].get("message", "")[:150]
            record_usage(model, idx, False, last_err, "openai")
            continue
        item = data["data"][0]
        record_usage(model, idx, True, "", "openai")
        if item.get("b64_json"):
            out_path.write_bytes(base64.b64decode(item["b64_json"]))
            return
        if item.get("url") and _download(item["url"], out_path):
            return
        last_err = "no image in response"
    raise RuntimeError(f"openai image: {last_err}")


def nvidia_image(prompt, out_path, cfg):
    """Generate and normalize a scene image with a saved NVIDIA NIM key."""
    from io import BytesIO
    from PIL import Image

    keys = provider_keys("nvidia", "image")
    if not keys:
        raise RuntimeError("no NVIDIA API key added")
    image_models = cfg.get("image_models", {})
    model = image_models.get("nvidia") if isinstance(image_models, dict) else None
    model = model or DEFAULT_NVIDIA_IMAGE_MODEL
    styled_prompt = f"{prompt}. {IMAGE_STYLE}" if prompt else IMAGE_STYLE
    last_error = "NVIDIA image generation failed"
    temp_path = out_path.with_name(out_path.name + ".nvidia.tmp")
    for key_idx, key in enumerate(keys):
        try:
            image_bytes = generate_image(key, model, styled_prompt)
            with Image.open(BytesIO(image_bytes)) as image:
                image.convert("RGB").save(temp_path, format="PNG")
            temp_path.replace(out_path)
            record_usage(model, key_idx, True, provider="nvidia")
            return
        except Exception as exc:
            temp_path.unlink(missing_ok=True)
            last_error = str(exc)[:150]
            record_usage(model, key_idx, False, last_error, provider="nvidia")
            print(f"      nvidia image key {key_idx + 1}: {last_error}")
    raise RuntimeError(f"NVIDIA image generation failed: {last_error}")


AI_IMAGE_PROVIDERS = {"pollinations": pollinations_image, "gemini": gemini_image,
                      "openai": openai_image, "nvidia": nvidia_image}


def get_visual(scene, out_path, cfg):
    """One image for a scene: the chosen provider first, then stock photos,
    then a placeholder. Returns the source name."""
    provider = cfg.get("image_provider", "stock")
    query = scene.get("search_query") or scene.get("image_prompt") or scene.get("narration", "")
    prompt = scene.get("image_prompt") or query
    if provider == "nvidia":
        AI_IMAGE_PROVIDERS[provider](prompt, out_path, cfg)
        return provider
    if provider in AI_IMAGE_PROVIDERS:
        try:
            AI_IMAGE_PROVIDERS[provider](prompt, out_path, cfg)
            return provider
        except Exception as e:
            print(f"      {provider} image failed ({str(e)[:120]}); using stock photo")
    try:
        return stock_image(query, out_path)
    except Exception:
        print("      using placeholder image")
        placeholder_image(out_path, seed=len(query))
        return "placeholder"


# ---------------------------------------------------------------- edge-tts
async def tts_scene(text, voice, out_mp3, boundaries_path):
    import edge_tts
    communicate = edge_tts.Communicate(text, voice, rate="+10%", boundary="WordBoundary")
    words = []
    with open(out_mp3, "wb") as f:
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                f.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                words.append({"t": chunk["offset"] / 1e7, "d": chunk["duration"] / 1e7,
                              "w": chunk["text"]})
    save_json(boundaries_path, words)


def _tts_voice_for_text(text, voice):
    letters = [character for character in text if character.isalpha()]
    if not letters:
        return voice
    script_ranges = (
        ("bn", "\u0980", "\u09ff"),
        ("hi", "\u0900", "\u097f"),
        ("ar", "\u0600", "\u06ff"),
    )
    minimum = max(2, (len(letters) + 4) // 5)
    for language, first, last in script_ranges:
        count = sum(first <= character <= last for character in letters)
        if count >= minimum:
            compatible_voice = LANG_VOICES.get(language)
            if compatible_voice:
                locale = compatible_voice.rsplit("-", 1)[0] + "-"
                if not str(voice).startswith(locale):
                    return compatible_voice
            break
    return voice


def make_tts(text, voice, out_mp3, boundaries_path):
    import time

    out_mp3 = Path(out_mp3)
    boundaries_path = Path(boundaries_path)
    selected_voice = _tts_voice_for_text(text, voice)
    if selected_voice != voice:
        print(f"      narration script does not match configured voice; using {selected_voice}")

    last_error = None
    for attempt in range(1, 4):
        out_mp3.unlink(missing_ok=True)
        boundaries_path.unlink(missing_ok=True)
        try:
            asyncio.run(tts_scene(text, selected_voice, out_mp3, boundaries_path))
            if not out_mp3.is_file() or out_mp3.stat().st_size == 0:
                raise RuntimeError("Edge TTS returned an empty audio stream")
            words = load_json(boundaries_path, [])
            if not isinstance(words, list) or not words:
                raise RuntimeError("Edge TTS returned no word-boundary data")
            return
        except Exception as exc:
            last_error = exc
            out_mp3.unlink(missing_ok=True)
            boundaries_path.unlink(missing_ok=True)
            print(f"      Edge TTS attempt {attempt}/3 failed ({type(exc).__name__}: {str(exc)[:200]})")
            if attempt < 3:
                time.sleep(3 * attempt)
    raise RuntimeError(
        f"Edge TTS failed after 3 attempts using {selected_voice}: "
        f"{type(last_error).__name__}: {str(last_error)[:200]}"
    ) from last_error


# ---------------------------------------------------------------- captions
def fmt_ass_time(sec):
    h = int(sec // 3600); m = int(sec % 3600 // 60); s = sec % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def _ass_text(w):
    return w.replace("\\", "").replace("{", "(").replace("}", ")")


def build_ass(caption_cfg, video_cfg, scene_words, slots, out_path):
    """Captions in small groups; the word being spoken is highlighted and pops a
    little (karaoke style). `slots` = where each scene starts on the timeline."""
    W, H = video_cfg["width"], video_cfg["height"]
    c = caption_cfg
    hl = c.get("highlight_color", "&H00E5FF")      # ASS colours are BGR: gold-yellow
    pop = int(c.get("highlight_scale", 115))
    highlight = c.get("highlight", True)
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 2

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{c['font']},{c['size']},{c['primary_color']},&H000000FF,{c['outline_color']},&H80000000,-1,0,0,0,100,100,0,0,1,{c['outline_width']},2,2,80,80,{c['margin_v']},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = [header]
    t0 = 0.0
    for words, slot in zip(scene_words, slots):
        groups, cur = [], []
        for w in words:
            cur.append(w)
            if len(cur) >= c["words_per_group"]:
                groups.append(cur); cur = []
        if cur:
            groups.append(cur)
        for gi, g in enumerate(groups):
            g_end = t0 + g[-1]["t"] + g[-1]["d"] + 0.08
            if gi + 1 < len(groups):
                g_end = min(g_end, t0 + groups[gi + 1][0]["t"])
            g_end = min(g_end, t0 + slot)
            if not highlight:
                text = " ".join(_ass_text(x["w"]) for x in g)
                lines.append(f"Dialogue: 0,{fmt_ass_time(t0 + g[0]['t'])},{fmt_ass_time(g_end)},Cap,,0,0,0,,{text}\n")
                continue
            for j, w in enumerate(g):
                ws = t0 + w["t"]
                we = t0 + g[j + 1]["t"] if j + 1 < len(g) else g_end
                if we - ws < 0.02:
                    continue
                parts = []
                for k, x in enumerate(g):
                    txt = _ass_text(x["w"])
                    if k == j:
                        txt = (f"{{\\c{hl}&\\fscx100\\fscy100\\t(0,90,\\fscx{pop}\\fscy{pop})}}"
                               f"{txt}{{\\r}}")
                    parts.append(txt)
                lines.append(f"Dialogue: 0,{fmt_ass_time(ws)},{fmt_ass_time(we)},Cap,,0,0,0,,{' '.join(parts)}\n")
        t0 += slot
    out_path.write_text("".join(lines))


# ---------------------------------------------------------------- ffmpeg
def scene_video(img_path, dur, out_path, video_cfg, zoom_in=True, fade_in=False, fade_out=False):
    W, H, FPS = video_cfg["width"], video_cfg["height"], video_cfg["fps"]
    frames = max(1, int(round(dur * FPS)))
    Z = float(video_cfg.get("zoom_amount", 0.08))      # slow Ken Burns: 8% over the whole scene
    # zoom computed from the frame number (not accumulated) so the motion is even
    zexpr = f"1+{Z}*on/{frames}" if zoom_in else f"1+{Z}-{Z}*on/{frames}"
    ss = float(video_cfg.get("supersample", 1.5))       # headroom against zoompan jitter
    SW, SH = int(W * ss) // 2 * 2, int(H * ss) // 2 * 2
    vf = (f"scale={SW}:{SH}:force_original_aspect_ratio=increase,crop={SW}:{SH},"
          f"zoompan=z='{zexpr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s={W}x{H}:fps={FPS},"
          f"vignette=PI/5")
    if fade_in:
        vf += ",fade=t=in:st=0:d=0.4"
    if fade_out:
        vf += f",fade=t=out:st={max(0, dur - 0.6):.3f}:d=0.6"
    vf += ",format=yuv420p"
    try:
        sh([FFMPEG, "-y", "-loop", "1", "-framerate", str(FPS), "-i", str(img_path),
            "-vf", vf, "-frames:v", str(frames), "-r", str(FPS),
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", str(out_path)])
    except subprocess.CalledProcessError as e:
        raise RuntimeError(f"ffmpeg failed on {img_path.name}: {(e.stderr or '')[-600:]}") from e


def join_scenes(paths, slots, xfade, out_path, fps, transition="fade"):
    """Dissolve scenes after normalizing clip lengths to the narration slots."""
    if len(paths) == 1 or xfade <= 0:
        return concat_videos(paths, out_path)
    cmd = [FFMPEG, "-y"]
    for p in paths:
        cmd += ["-i", str(p)]
    chain, prev, t = [], "[scene0]", 0.0
    for i, path in enumerate(paths):
        target = slots[i] + (xfade if i < len(paths) - 1 else 0)
        actual = ffprobe_duration(path)
        padding = max(0.0, target - actual)
        chain.append(
            f"[{i}:v]setpts=PTS-STARTPTS,tpad=stop_mode=clone:stop_duration={padding:.6f},"
            f"trim=duration={target:.6f},fps={fps},format=yuv420p[scene{i}]"
        )
    for i in range(1, len(paths)):
        t += slots[i - 1]
        lab = f"[x{i}]"
        chain.append(f"{prev}[scene{i}]xfade=transition={transition}:duration={xfade}:offset={t:.3f}{lab}")
        prev = lab
    chain.append(f"{prev}format=yuv420p[vout]")
    try:
        sh(cmd + ["-filter_complex", ";".join(chain), "-map", "[vout]", "-r", str(fps),
                  "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", str(out_path)])
    except subprocess.CalledProcessError as e:
        raise RuntimeError(f"ffmpeg crossfade failed: {(e.stderr or '')[-600:]}") from e


MUSIC_DIR = ROOT / "music"
MUSIC_EXT = (".mp3", ".m4a", ".wav", ".ogg", ".aac", ".flac")
# soft cinematic pad (A minor), each note slowly swelling — used when the music folder is empty
AMBIENT = ("0.09*sin(2*PI*110*t)*(0.6+0.4*sin(2*PI*0.05*t))"
           "+0.07*sin(2*PI*164.81*t)*(0.6+0.4*sin(2*PI*0.07*t+1))"
           "+0.05*sin(2*PI*220*t)*(0.5+0.5*sin(2*PI*0.09*t+2))"
           "+0.04*sin(2*PI*261.63*t)*(0.5+0.5*sin(2*PI*0.06*t+3))"
           "+0.03*sin(2*PI*329.63*t)*(0.5+0.5*sin(2*PI*0.08*t+4))")


def add_music(cfg, voice, out_path, total):
    """Mix background music under the narration (ducked while the voice speaks).
    Uses a random track from app/music/, else a generated ambient pad."""
    mc = cfg.get("music", {})
    mode = mc.get("mode", "auto")          # auto | library | ambient | off
    if mode == "off":
        return voice, None
    tracks = sorted(p for p in MUSIC_DIR.glob("*") if p.suffix.lower() in MUSIC_EXT) if MUSIC_DIR.exists() else []
    import random as _random
    if tracks and mode in ("auto", "library"):
        track = _random.choice(tracks)
        src, name = ["-stream_loop", "-1", "-i", str(track)], track.name
    elif mode in ("auto", "ambient"):
        src = ["-f", "lavfi", "-i", f"aevalsrc=exprs='{AMBIENT}':s=44100:d={total + 1:.2f}"]
        name = "ambient pad"
    else:
        return voice, None
    vol = float(mc.get("volume", 0.18))
    fmt = "aformat=sample_rates=44100:channel_layouts=stereo"
    graph = (f"[0:a]{fmt},asplit=2[v1][v2];"
             f"[1:a]{fmt},atrim=0:{total:.2f},volume={vol},"
             f"afade=t=in:d=1.5,afade=t=out:st={max(0, total - 2.5):.2f}:d=2.5[m];"
             f"[m][v2]sidechaincompress=threshold=0.03:ratio=5:attack=30:release=500[md];"
             f"[v1][md]amix=inputs=2:duration=first:normalize=0[a]")
    try:
        sh([FFMPEG, "-y", "-i", str(voice)] + src +
           ["-filter_complex", graph, "-map", "[a]", "-c:a", "aac", "-b:a", "192k", str(out_path)])
        return out_path, name
    except subprocess.CalledProcessError as e:
        print(f"      music mix failed, using voice only: {(e.stderr or '')[-200:]}")
        return voice, None


def concat_videos(paths, out_path):
    listfile = out_path.parent / "concat.txt"
    listfile.write_text("".join(f"file '{p}'\n" for p in paths))
    sh([FFMPEG, "-y", "-f", "concat", "-safe", "0", "-i", str(listfile),
        "-c", "copy", str(out_path)])


def apply_voice_audio_style(input_path, output_path, style):
    """Apply an optional FFmpeg sound treatment to the generated narration."""
    if style not in VOICE_STYLE_FILTERS:
        raise ValueError(f"unknown voice audio style: {style}")
    audio_filter = VOICE_STYLE_FILTERS[style]
    if not audio_filter:
        return Path(input_path)
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    sh([FFMPEG, "-y", "-i", str(input_path), "-map", "0:a:0", "-vn",
        "-af", audio_filter, "-c:a", "aac", "-b:a", "192k", str(output_path)])
    return output_path


def concat_audio(paths, gap, out_path):
    """Concat narration files with `gap` seconds of silence between them."""
    dur_total = 0.0
    parts = []
    sil = None
    for i, p in enumerate(paths):
        d = ffprobe_duration(p)
        parts.append((p, d))
        dur_total += d + gap
    # build via adelay + amix would be complex; use silence file + concat demuxer
    sil_path = out_path.parent / "sil.mp3"
    sh([FFMPEG, "-y", "-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono",
        "-t", f"{gap}", "-c:a", "mp3", str(sil_path)])
    listfile = out_path.parent / "audio_concat.txt"
    entries = []
    for i, (p, d) in enumerate(parts):
        entries.append(f"file '{p}'")
        if i < len(parts) - 1:
            entries.append(f"file '{sil_path}'")
    listfile.write_text("\n".join(entries) + "\n")
    sh([FFMPEG, "-y", "-f", "concat", "-safe", "0", "-i", str(listfile),
        "-c:a", "mp3", str(out_path)])


# ---------------------------------------------------------------- main
def pick_topic(cfg, state, mock):
    niche_idx = state["run_count"] % len(cfg["niches"])
    niche = cfg["niches"][niche_idx]
    if mock:
        return niche, "mock topic: the lost city of Atlantis"
    used = state.get("used_topics", [])
    prompt = (
        f"Propose 10 compelling YouTube Shorts topic ideas in the niche: "
        f"{cfg['niche_prompts'][niche]}. Avoid these already-covered topics: "
        f"{json.dumps(used[-40:])}. Return JSON: "
        f'{{"topics": ["...", ...]}}'
    )
    data = llm_json(cfg, prompt, check=lambda d: isinstance(d.get("topics"), list) and d["topics"])
    topics = data["topics"]
    # pick one not used
    for t in topics:
        if t not in used:
            return niche, t
    return niche, topics[0]


def make_script(cfg, niche, topic, mock, custom_instruction=""):
    if mock:
        return {
            "title": "The Lost City of Atlantis",
            "description": "The truth about Atlantis. #history #mystery",
            "tags": ["history", "mystery", "atlantis"],
            "scenes": [
                {"narration": "Over two thousand years ago, Plato wrote about a glorious city swallowed by the sea.",
                 "image_prompt": "cinematic vertical shot of a golden ancient city on an island at sunset, ocean waves, epic scale"},
                {"narration": "Atlantis was said to be a technological paradise, richer than any empire in history.",
                 "image_prompt": "vertical cinematic view of gleaming white marble temples with water canals, advanced ancient civilization"},
                {"narration": "Its kings conquered lands from Europe to Africa, until one terrible night changed everything.",
                 "image_prompt": "dramatic vertical shot of dark storm clouds gathering over an ancient island city, ominous"},
                {"narration": "Violent earthquakes shook the ground as giant waves rose from the ocean.",
                 "image_prompt": "vertical cinematic scene of massive tsunami waves crashing over ancient marble columns, chaos"},
                {"narration": "In a single day and night, the entire civilization sank beneath the waves forever.",
                 "image_prompt": "underwater vertical shot of a sunken ancient city, statues and temples on the seafloor, light rays from above"},
                {"narration": "Scientists still hunt for its ruins today. Perhaps the greatest mystery on Earth still waits to be found.",
                 "image_prompt": "vertical cinematic shot of a modern deep sea submarine exploring sunken ruins, searchlights, mystery"},
            ],
        }
    lang = cfg.get("language", "en")
    n_scenes, secs = cfg.get("scene_count", 6), cfg.get("target_seconds", 45)
    total_words = int(secs * 2.5)
    per_scene = max(14, total_words // n_scenes + 4)
    custom_part = ""
    if custom_instruction:
        custom_part = f" Additional instruction: {custom_instruction}. "
    prompt = (
        f"Write a YouTube Shorts script about: {topic}. Niche: {cfg['niche_prompts'][niche]}. "
        f"Write ALL narration, title and description in {LANG_NAMES.get(lang, 'English')}. "
        f"It must have exactly {n_scenes} scenes. Each scene narration is 1-2 short sentences "
        f"(maximum 12 words per sentence, maximum {per_scene} words per scene). The TOTAL narration across all "
        f"scenes must be about {total_words} words (about {secs} seconds read aloud). Scene 1 must be a "
        f"shocking or curious hook; the last scene ends with a memorable final line.{custom_part}"
        f"Each scene's \"image_prompt\" (always in English) "
        f"must describe a vertical 9:16 cinematic image for an AI image generator: subject, setting, "
        f"era, mood and lighting, with no text or words in it, in a consistent visual style across scenes. "
        f"Show only fully clothed people; never depict nudity, underwear, sexualized poses, or suggestive framing. "
        f"ALSO give each scene a \"search_query\" (in English): "
        f"a short 2-4 word stock photo search query (e.g. \"sinking ship ocean\", \"data center blue\", "
        f"\"foggy forest night\") that matches the narration. Queries must be timeless and visual "
        f"(describe what is SEEN, not names, dates or places — e.g. \"old sailing ship harbor\" "
        f"works better than \"Stockholm 1628\"), so generic stock photos match the scene. "
        f"Return JSON: {{\"title\": \"catchy <60 chars\", \"description\": \"2 sentences + 3 hashtags\", "
        f"\"tags\": [15 tags], \"scenes\": [{{\"narration\": \"...\", \"image_prompt\": \"...\", \"search_query\": \"...\"}}]}}"
    )
    def ok(d):
        sc = d.get("scenes") if isinstance(d, dict) else None
        return bool(d.get("title") and isinstance(sc, list) and len(sc) >= 3
                    and all(isinstance(x, dict) and (x.get("narration") or x.get("text")) for x in sc))
    return llm_json(cfg, prompt, check=ok)


def placeholder_image(out_path, w=1080, h=1920, seed=0):
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (w, h), (20 + seed * 15 % 60, 30, 50))
    d = ImageDraw.Draw(img)
    d.rectangle([100, 800, w - 100, 1100], fill=(240, 200, 80))
    img.save(out_path)


def _valid_image(path):
    try:
        from PIL import Image
        with Image.open(path) as image:
            image.verify()
        return True
    except Exception:
        return False


def _valid_video(path):
    try:
        return Path(path).exists() and ffprobe_duration(Path(path)) > 0
    except Exception:
        return False


def _ensure_safe_scene_image(image_path, index, out_dir, final_mp4):
    print(f"      nudity check: scanning scene {index + 1} image ...")
    result = content_safety.inspect_image(image_path)
    if result["safe"]:
        print(f"      nudity check passed for scene {index + 1}")
        return False
    labels = ", ".join(finding["label"] for finding in result["findings"])
    print(f"      nudity check flagged scene {index + 1} ({labels}); replacing with a neutral graphic")
    placeholder_image(image_path, seed=index)
    if not content_safety.inspect_image(image_path)["safe"]:
        raise content_safety.ContentSafetyError(
            f"replacement image for scene {index + 1} did not pass the nudity check")
    print(f"      nudity check passed for replacement in scene {index + 1}")
    for render_path in (out_dir / f"scene_{index}.mp4", out_dir / "video_noaudio.mp4", final_mp4):
        render_path.unlink(missing_ok=True)
    return True


def _save_run_state(path, run_state, stage=None):
    if stage:
        run_state["stage"] = stage
    run_state["updated_at"] = time.time()
    save_json(path, run_state)


def apply_channel(cfg, channel_id):
    """Overlay a channel's own settings (language, niche, providers) on cfg."""
    if not channel_id:
        return None
    channel = next((c for c in load_json(CHANNELS_FILE, []) if c.get("id") == channel_id), None)
    if not channel:
        raise SystemExit(f"unknown channel id {channel_id!r}")
    for k in ("language", "script_provider", "image_provider"):
        if channel.get(k):
            cfg[k] = channel[k]
    if channel.get("voice"):
        cfg["voice"] = VOICE_ALIASES.get(channel["voice"], channel["voice"])
    cfg["voice_style"] = (channel.get("voice_style", "original")
                           if channel.get("type", "shorts") == "shorts" else "original")
    length = channel.get("length") or cfg.get("video_length", "long")
    if length in LENGTHS:
        cfg["scene_count"], cfg["target_seconds"] = LENGTHS[length]
    # Support multi-niche: if channel has a niches list, use it; otherwise fall back to single niche
    niche_list = channel.get("niches")
    if niche_list and len(niche_list) > 0:
        # Filter to only valid niches that exist in niche_prompts
        valid = [n for n in niche_list if n in cfg.get("niche_prompts", {})]
        if valid:
            cfg["niches"] = valid
        elif "mixed" in niche_list:
            cfg["niches"] = cfg.get("niches", ["history_disasters", "ai_tech", "mysteries"])
        else:
            # If custom niche is set, add it
            if channel.get("custom_niche", "").strip():
                cfg.setdefault("niche_prompts", {})["custom"] = channel["custom_niche"].strip()
                cfg["niches"] = ["custom"]
            else:
                cfg["niches"] = cfg.get("niches", ["history_disasters", "ai_tech", "mysteries"])
    else:
        # Legacy single niche
        niche = channel.get("niche") or "mixed"
        if niche == "custom" and channel.get("custom_niche", "").strip():
            cfg["niches"] = ["custom"]
            cfg.setdefault("niche_prompts", {})["custom"] = channel["custom_niche"].strip()
        elif niche in cfg.get("niche_prompts", {}):
            cfg["niches"] = [niche]
    return channel


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mock", action="store_true")
    ap.add_argument("--date", default=date.today().isoformat(),
                    help="output folder name under output/")
    ap.add_argument("--channel", default="", help="channel id from channels.json")
    ap.add_argument("--topic", default="", help="custom topic (skips topic picking)")
    ap.add_argument("--scenes", type=int, default=0,
                    help="custom scene count (overrides length preset; 0 = use preset)")
    ap.add_argument("--custom-instruction", default="",
                    help="extra instruction appended to the script prompt")
    ap.add_argument("--voice", default="",
                    help="custom edge-tts voice (overrides language default)")
    args = ap.parse_args()

    cfg = load_config()
    channel = apply_channel(cfg, args.channel)
    cid = channel["id"] if channel else "default"
    state_file = ROOT / f"state_{channel['id']}.json" if channel else STATE_FILE
    state = load_json(state_file, {"run_count": 0, "used_topics": []})
    if channel:
        print(f"      channel: {channel.get('name')}  script: {cfg.get('script_provider', 'gemini')}"
              f"  images: {cfg.get('image_provider', 'stock')}")
    out_dir = OUT_ROOT / args.date
    out_dir.mkdir(parents=True, exist_ok=True)
    final_mp4 = out_dir / "final.mp4"
    script_path = out_dir / "script.json"
    run_state_path = out_dir / "run_state.json"
    run_state = load_json(run_state_path, {})
    if not isinstance(run_state, dict):
        run_state = {}
    existing_metadata = load_json(out_dir / "metadata.json", {})
    if (_valid_video(final_mp4) and isinstance(existing_metadata, dict)
            and existing_metadata.get("title") and existing_metadata.get("duration_sec")):
        print("      nudity check: verifying existing video images and sampled frames before reuse ...")
        try:
            existing_safety = content_safety.inspect_scene_images(
                out_dir, expected_count=existing_metadata.get("scene_count"))
            existing_video_safety = (content_safety.inspect_video_frames(final_mp4, sample_count=24)
                                     if existing_safety["safe"] else {"safe": True, "frame_count": 0})
        except content_safety.ContentSafetyError as exc:
            existing_metadata["visual_safety_check"] = {
                "scanner": "NudeNet", "status": "not_checked", "error": str(exc)[:500]}
            save_json(out_dir / "metadata.json", existing_metadata)
            save_json(out_dir / "safety_review.json", {
                "status": "not_checked", "checked_at": time.time(), "findings": [],
                "checked_images": 0, "checked_frames": 0, "error": str(exc)[:500],
                "replaced_images": [],
            })
            raise
        if existing_safety["safe"] and existing_video_safety["safe"]:
            print(f"      nudity check passed: {existing_safety['image_count']} scene images and "
                  f"{existing_video_safety['frame_count']} sampled frames")
            existing_metadata["visual_safety_check"] = {
                "scanner": "NudeNet", "checked_images": existing_safety["image_count"],
                "checked_frames": existing_video_safety["frame_count"], "status": "passed", "error": ""}
            save_json(out_dir / "metadata.json", existing_metadata)
            save_json(out_dir / "safety_review.json", {
                "status": "passed", "checked_at": time.time(),
                "checked_images": existing_safety["image_count"],
                "checked_frames": existing_video_safety["frame_count"],
                "findings": [], "error": "", "replaced_images": [],
            })
            run_state["completed"] = True
            _save_run_state(run_state_path, run_state, "complete")
            print(f"ALREADY_DONE: {final_mp4}")
            return
        if not existing_safety["safe"]:
            existing_findings = list(existing_safety.get("findings") or [])
        else:
            try:
                existing_findings = content_safety.map_video_findings_to_scenes(
                    existing_video_safety, existing_metadata.get("scene_count") or existing_safety["image_count"])
            except content_safety.ContentSafetyError as exc:
                existing_metadata["visual_safety_check"] = {
                    "scanner": "NudeNet", "status": "not_checked", "error": str(exc)[:500]}
                save_json(out_dir / "metadata.json", existing_metadata)
                save_json(out_dir / "safety_review.json", {
                    "status": "not_checked", "checked_at": time.time(), "findings": [],
                    "checked_images": existing_safety["image_count"],
                    "checked_frames": existing_video_safety.get("frame_count", 0),
                    "error": str(exc)[:500], "replaced_images": [],
                })
                raise
        for finding in existing_findings:
            match = re.fullmatch(r"img_(\d+)\.png", str(finding.get("image") or ""))
            if not match:
                continue
            index = int(match.group(1))
            image_path = out_dir / f"img_{index}.png"
            placeholder_image(image_path, seed=index)
            replacement = content_safety.inspect_image(image_path)
            if not replacement["safe"]:
                existing_metadata["visual_safety_check"] = {
                    "scanner": "NudeNet", "status": "unsafe",
                    "error": f"Neutral replacement for scene {index + 1} did not pass the scanner."}
                save_json(out_dir / "metadata.json", existing_metadata)
                save_json(out_dir / "safety_review.json", {
                    "status": "unsafe", "checked_at": time.time(), "findings": existing_findings,
                    "checked_images": existing_safety["image_count"],
                    "checked_frames": existing_video_safety.get("frame_count", 0),
                    "error": existing_metadata["visual_safety_check"]["error"],
                    "replaced_images": [],
                })
                raise content_safety.ContentSafetyError(
                    f"neutral replacement for unsafe scene {index + 1} did not pass the scanner")
            existing_metadata.setdefault("image_sources", ["cached"] * int(existing_metadata.get("scene_count") or 1))
            if len(existing_metadata["image_sources"]) > index:
                existing_metadata["image_sources"][index] = "safety-placeholder"
            (out_dir / f"scene_{index}.mp4").unlink(missing_ok=True)
        (out_dir / "video_noaudio.mp4").unlink(missing_ok=True)
        final_mp4.unlink(missing_ok=True)
        run_state["image_sources"] = existing_metadata.get("image_sources", [])
        run_state["completed"] = False
        _save_run_state(run_state_path, run_state, "images")
        existing_metadata["visual_safety_check"] = {
            "scanner": "NudeNet", "status": "repairing",
            "checked_images": existing_safety["image_count"],
            "checked_frames": existing_video_safety.get("frame_count", 0),
        }
        save_json(out_dir / "metadata.json", existing_metadata)
        save_json(out_dir / "safety_review.json", {
            "status": "repairing", "checked_at": time.time(), "findings": existing_findings,
            "checked_images": existing_safety["image_count"],
            "checked_frames": existing_video_safety.get("frame_count", 0),
            "error": "Rebuilding unsafe existing output once.",
            "replaced_images": [finding["image"] for finding in existing_findings],
        })

    # Apply custom scene count override (for batch jobs with long videos)
    if args.scenes > 0:
        cfg["scene_count"] = args.scenes
        # Estimate target seconds: ~10 seconds per scene
        cfg["target_seconds"] = args.scenes * 10
        print(f"      custom scene count: {args.scenes} (~{cfg['target_seconds']}s video)")

    # Apply custom voice override
    if args.voice:
        print(f"      custom voice: {args.voice}")

    # fail fast (before spending API quota) if there's no way to burn captions
    import render_backends
    render_order = render_backends.backend_order(cfg, FFMPEG, provider_keys("rendi", "render"))
    if not render_order:
        raise SystemExit(f"ffmpeg at {FFMPEG} can't burn captions (no libass) and no other renderer "
                         "is set up. Either run  brew install ffmpeg-full , or add a Rendi key / "
                         "remote render server in the panel (AI providers → Video rendering).")
    print(f"      render: {' → '.join(render_order)}")

    run_state.setdefault("started_at", time.time())
    run_state["completed"] = False
    _save_run_state(run_state_path, run_state, run_state.get("stage") or "topic")

    write_progress(cid, "topic", "Picking topic...")
    niche = run_state.get("niche")
    topic = run_state.get("topic")
    script = load_json(script_path, {})
    if not niche or not topic:
        if isinstance(script, dict) and script.get("title") and isinstance(script.get("scenes"), list):
            niche = niche or script.get("niche") or (cfg["niches"][0] if cfg.get("niches") else "mixed")
            topic = topic or script.get("topic") or script["title"]
            print(f"      resuming saved script for topic={topic!r}")
        else:
            print("[1/6] picking topic ...")
            if args.topic:
                niche = cfg["niches"][0] if cfg.get("niches") else "mixed"
                topic = args.topic
                print(f"      custom topic={topic!r}")
            else:
                niche, topic = pick_topic(cfg, state, args.mock)
        run_state.update({"niche": niche, "topic": topic})
        _save_run_state(run_state_path, run_state, "script")
    print(f"      niche={niche} topic={topic!r}")

    write_progress(cid, "script", "Writing script...")
    script_valid = (
        isinstance(script, dict)
        and isinstance(script.get("title"), str) and bool(script["title"].strip())
        and isinstance(script.get("description"), str) and bool(script["description"].strip())
        and isinstance(script.get("scenes"), list)
        and (len(script["scenes"]) == cfg["scene_count"] or args.mock)
        and all(isinstance(scene, dict) and any(
            isinstance(scene.get(field), str) and scene[field].strip()
            for field in ("narration", "naration", "text", "image_prompt"))
                for scene in script["scenes"])
    )
    if not script_valid:
        print("[2/6] writing script ...")
        script = make_script(cfg, niche, topic, args.mock, custom_instruction=args.custom_instruction)
    # tolerate Gemini key typos (e.g. "naration") and missing search queries
    for sc in script.get("scenes", []):
        if "narration" not in sc:
            sc["narration"] = sc.get("naration") or sc.get("text") or sc.get("image_prompt", "")
        sc["search_query"] = sc.get("search_query") or sc.get("image_prompt") or sc.get("naration") or sc.get("narration", "")
    if not isinstance(script.get("tags"), list):
        script["tags"] = []
    save_json(script_path, script)
    _save_run_state(run_state_path, run_state, "voiceover")

    num_scenes = len(script["scenes"])
    lang = cfg.get("language", "en")
    # Voice priority: --voice flag > channel config > language default
    voice = args.voice or cfg.get("voice", LANG_VOICES.get(lang, "en-US-ChristopherNeural"))
    vcfg = cfg["video"]
    GAP = 0.15                                   # pause between scene narrations

    # Parallel scene generation: voiceover, images, and scene videos all run concurrently
    from concurrent.futures import ThreadPoolExecutor, as_completed

    def _gen_voiceover(i, sc):
        mp3 = out_dir / f"voice_{i}.mp3"
        bjson = out_dir / f"voice_{i}.words.json"
        words = load_json(bjson, [])
        try:
            d = ffprobe_duration(mp3) if mp3.exists() else 0
        except Exception:
            d = 0
        if d <= 0 or not isinstance(words, list) or not words:
            mp3.unlink(missing_ok=True)
            bjson.unlink(missing_ok=True)
            make_tts(sc["narration"], voice, mp3, bjson)
            d = ffprobe_duration(mp3)
            words = load_json(bjson, [])
        if d <= 0 or not isinstance(words, list) or not words:
            raise RuntimeError(f"voiceover scene {i + 1} produced no usable audio")
        print(f"      voiceover {i} done: {d:.1f}s")
        return i, mp3, d, words

    def _gen_image(i, sc):
        img = out_dir / f"img_{i}.png"
        if _valid_image(img):
            sources = run_state.get("image_sources", [])
            return i, sources[i] if isinstance(sources, list) and len(sources) > i else "cached"
        img.unlink(missing_ok=True)
        if args.mock:
            placeholder_image(img, seed=i)
            src = "placeholder"
        else:
            src = get_visual(sc, img, cfg)
        print(f"      image {i} done ({src})")
        return i, src

    def _gen_scene_video(i, img_path, dur):
        sv = out_dir / f"scene_{i}.mp4"
        if _valid_video(sv):
            return i, sv
        sv.unlink(missing_ok=True)
        scene_video(img_path, dur, sv, vcfg, zoom_in=(i % 2 == 0),
                    fade_in=(i == 0), fade_out=(i == num_scenes - 1))
        print(f"      scene clip {i + 1} done")
        return i, sv

    # Phase 1: Generate voiceovers with bounded concurrency to avoid provider throttling
    write_progress(cid, "voiceover", "Generating voiceover (parallel, max 3)...", total_scenes=num_scenes)
    print(f"[3/6] generating voiceover (parallel, {num_scenes} scenes; max 3 concurrent) ...")
    scene_mp3s = [None] * num_scenes
    scene_durs = [None] * num_scenes
    scene_words = [None] * num_scenes
    done_count = 0
    with ThreadPoolExecutor(max_workers=min(3, num_scenes)) as executor:
        futures = {executor.submit(_gen_voiceover, i, sc): i for i, sc in enumerate(script["scenes"])}
        for fut in as_completed(futures):
            i, mp3, d, words = fut.result()
            scene_mp3s[i] = mp3
            scene_durs[i] = d
            scene_words[i] = words
            done_count += 1
            write_progress(cid, "voiceover", f"Voiceover {done_count}/{num_scenes}", total_scenes=num_scenes, done_scenes=done_count)
    _save_run_state(run_state_path, run_state, "images")

    # Calculate slots and xfade before image/video generation
    n = num_scenes
    slots = [d + (GAP if i < n - 1 else 0) for i, d in enumerate(scene_durs)]
    xfade = float(vcfg.get("transition_seconds", 0.6))
    xfade = min(xfade, min(slots) / 2) if n > 1 else 0

    # Phase 2: Generate all images in parallel
    write_progress(cid, "images", "Generating images (parallel)...", total_scenes=num_scenes)
    print(f"[4/6] generating images (parallel, {num_scenes} scenes) ...")
    image_sources = [None] * num_scenes
    done_count = 0
    with ThreadPoolExecutor(max_workers=min(10, num_scenes)) as executor:
        futures = {executor.submit(_gen_image, i, sc): i for i, sc in enumerate(script["scenes"])}
        for fut in as_completed(futures):
            i, src = fut.result()
            image_sources[i] = src
            done_count += 1
            write_progress(cid, "images", f"Image {done_count}/{num_scenes}", total_scenes=num_scenes, done_scenes=done_count)
    for i in range(num_scenes):
        if _ensure_safe_scene_image(out_dir / f"img_{i}.png", i, out_dir, final_mp4):
            image_sources[i] = "safety-placeholder"
    run_state["image_sources"] = image_sources
    _save_run_state(run_state_path, run_state, "video")

    # Phase 3: Generate all scene videos in parallel
    write_progress(cid, "video", "Assembling scene clips (parallel)...")
    print(f"[5/6] assembling scene clips (parallel, {num_scenes} scenes) ...")
    scene_vids = [None] * num_scenes
    done_count = 0
    with ThreadPoolExecutor(max_workers=min(6, num_scenes)) as executor:
        futures = {
            executor.submit(
                _gen_scene_video, i, out_dir / f"img_{i}.png",
                slots[i] + (xfade if i < n - 1 else 0),
            ): i
            for i in range(n)
        }
        for fut in as_completed(futures):
            i, sv = fut.result()
            scene_vids[i] = sv
            done_count += 1
            write_progress(cid, "video", f"Scene clip {done_count}/{num_scenes}", total_scenes=num_scenes, done_scenes=done_count)
    silent_video = out_dir / "video_noaudio.mp4"
    if not _valid_video(silent_video):
        silent_video.unlink(missing_ok=True)
        join_scenes(scene_vids, slots, xfade, silent_video, vcfg["fps"], vcfg.get("transition", "fade"))

    voice_audio = out_dir / "voice_full.mp3"
    concat_audio(scene_mp3s, gap=GAP, out_path=voice_audio)
    voice_style = cfg.get("voice_style", "original")
    styled_voice = apply_voice_audio_style(
        voice_audio, out_dir / "voice_styled.m4a", voice_style)
    if voice_style != "original":
        print(f"      voice audio style: {voice_style}")
    full_audio, music_used = add_music(cfg, styled_voice, out_dir / "audio_mix.m4a", sum(slots))
    if music_used:
        print(f"      music: {music_used}")

    ass_file = out_dir / "captions.ass"
    build_ass(cfg["caption"], vcfg, scene_words, slots, ass_file)

    if not _valid_video(final_mp4):
        final_mp4.unlink(missing_ok=True)
        render_used = render_backends.render_final(
            cfg, FFMPEG, provider_keys("rendi", "render"), silent_video, full_audio, ass_file, final_mp4,
            tag=out_dir.name, watermark_text=channel.get("watermark_text") if channel else None)
        run_state["rendered_with"] = render_used
    else:
        render_used = run_state.get("rendered_with", "cached")
    print(f"      final render done ({render_used})")
    metadata = {
        "title": script["title"],
        "description": script["description"],
        "tags": script["tags"],
        "video_path": str(final_mp4),
        "niche": niche,
        "topic": topic,
        "duration_sec": round(ffprobe_duration(final_mp4), 1),
        "channel_id": channel["id"] if channel else None,
        "channel_name": channel.get("name") if channel else None,
        "language": cfg.get("language", "en"),
        "voice": voice,
        "voice_style": voice_style,
        "scene_count": num_scenes,
        "image_sources": image_sources,
        "visual_safety_check": {
            "scanner": "NudeNet",
            "checked_images": 0,
            "checked_frames": 0,
            "status": "scanning",
        },
        "rendered_with": render_used,
        "music": music_used,
    }
    save_json(out_dir / "metadata.json", metadata)

    def _write_safety_state(status, *, image_count=0, frame_count=0, findings=None, error="", replaced=None):
        review = {
            "status": status,
            "checked_at": time.time(),
            "checked_images": image_count,
            "checked_frames": frame_count,
            "findings": findings or [],
            "error": str(error or "")[:500],
            "replaced_images": replaced or [],
        }
        metadata["visual_safety_check"] = {
            "scanner": "NudeNet", "checked_images": image_count,
            "checked_frames": frame_count, "status": status,
            "error": str(error or "")[:500],
        }
        metadata["image_sources"] = list(image_sources)
        metadata["duration_sec"] = round(ffprobe_duration(final_mp4), 1) if _valid_video(final_mp4) else 0
        save_json(out_dir / "metadata.json", metadata)
        save_json(out_dir / "safety_review.json", review)

    frame_sample_count = max(12, min(48, num_scenes * 2))
    replaced_scene_images = []
    print(f"      nudity check: final verification of {num_scenes} scene images ...")
    try:
        final_safety = content_safety.inspect_scene_images(out_dir, expected_count=num_scenes)
    except content_safety.ContentSafetyError as exc:
        _write_safety_state("not_checked", error=str(exc))
        raise
    unsafe_scene_findings = list(final_safety.get("findings") or [])
    if not final_safety["safe"]:
        print(f"      nudity check flagged source scene image(s): {unsafe_scene_findings}")
    else:
        print(f"      nudity check passed: {final_safety['image_count']} scene images scanned")

    unsafe_video_findings = []
    initial_video_safety = {"safe": True, "frame_count": 0, "findings": []}
    if final_safety["safe"]:
        _write_safety_state("scanning", image_count=final_safety["image_count"])
        print(f"      nudity check: sampling {frame_sample_count} frames from final MP4 ...")
        try:
            initial_video_safety = content_safety.inspect_video_frames(
                final_mp4, sample_count=frame_sample_count)
        except content_safety.ContentSafetyError as exc:
            _write_safety_state("not_checked", image_count=final_safety["image_count"], error=str(exc))
            raise
        if not initial_video_safety["safe"]:
            try:
                unsafe_video_findings = content_safety.map_video_findings_to_scenes(
                    initial_video_safety, num_scenes)
            except content_safety.ContentSafetyError as exc:
                _write_safety_state("not_checked", image_count=final_safety["image_count"],
                                    frame_count=initial_video_safety.get("frame_count", 0), error=str(exc))
                raise

    if unsafe_scene_findings or unsafe_video_findings:
        if unsafe_video_findings:
            unsafe_scene_findings.extend(unsafe_video_findings)
        scene_indices = set()
        for finding in unsafe_scene_findings:
            image_name = str(finding.get("image") or "")
            match = re.fullmatch(r"img_(\d+)\.png", image_name)
            if not match:
                _write_safety_state("unsafe", image_count=final_safety.get("image_count", 0),
                                    frame_count=initial_video_safety.get("frame_count", 0),
                                    findings=unsafe_scene_findings,
                                    error="A flagged result could not be matched to a source scene.")
                raise content_safety.ContentSafetyError("unsafe video frame could not be matched to a source scene")
            scene_indices.add(int(match.group(1)))
        _write_safety_state("repairing", image_count=final_safety.get("image_count", 0),
                            frame_count=initial_video_safety.get("frame_count", 0),
                            findings=unsafe_scene_findings)
        print(f"      nudity check flagged rendered output; replacing scenes {sorted(scene_indices)} and rebuilding once")
        for index in sorted(scene_indices):
            image_path = out_dir / f"img_{index}.png"
            placeholder_image(image_path, seed=index)
            replacement = content_safety.inspect_image(image_path)
            if not replacement["safe"]:
                _write_safety_state("unsafe", image_count=final_safety.get("image_count", 0),
                                    frame_count=initial_video_safety.get("frame_count", 0),
                                    findings=unsafe_scene_findings,
                                    error=f"Neutral replacement for scene {index + 1} did not pass the scanner.",
                                    replaced=replaced_scene_images)
                raise content_safety.ContentSafetyError(
                    f"neutral replacement for unsafe scene {index + 1} did not pass the scanner")
            image_sources[index] = "safety-placeholder"
            replaced_scene_images.append(image_path.name)
            scene_path = out_dir / f"scene_{index}.mp4"
            scene_path.unlink(missing_ok=True)
            _, scene_vids[index] = _gen_scene_video(
                index, image_path, slots[index] + (xfade if index < n - 1 else 0))
        run_state["image_sources"] = image_sources
        _save_run_state(run_state_path, run_state, "video")
        silent_video.unlink(missing_ok=True)
        join_scenes(scene_vids, slots, xfade, silent_video, vcfg["fps"], vcfg.get("transition", "fade"))
        final_mp4.unlink(missing_ok=True)
        render_used = render_backends.render_final(
            cfg, FFMPEG, provider_keys("rendi", "render"), silent_video, full_audio, ass_file, final_mp4,
            tag=out_dir.name, watermark_text=channel.get("watermark_text") if channel else None)
        run_state["rendered_with"] = render_used
        metadata["rendered_with"] = render_used
        print(f"      automatic safety rebuild done ({render_used}); rescanning output")
        try:
            final_safety = content_safety.inspect_scene_images(out_dir, expected_count=num_scenes)
            final_video_safety = content_safety.inspect_video_frames(final_mp4, sample_count=frame_sample_count)
        except content_safety.ContentSafetyError as exc:
            _write_safety_state("not_checked", image_count=final_safety.get("image_count", 0),
                                frame_count=initial_video_safety.get("frame_count", 0),
                                error=str(exc), replaced=replaced_scene_images)
            raise
        if not final_safety["safe"] or not final_video_safety["safe"]:
            failed_findings = list(final_safety.get("findings") or [])
            if not final_video_safety["safe"]:
                try:
                    failed_findings.extend(content_safety.map_video_findings_to_scenes(
                        final_video_safety, num_scenes))
                except content_safety.ContentSafetyError:
                    failed_findings.extend(final_video_safety.get("findings") or [])
            _write_safety_state("unsafe", image_count=final_safety.get("image_count", 0),
                                frame_count=final_video_safety.get("frame_count", 0),
                                findings=failed_findings,
                                error="One automatic neutral-image rebuild was attempted; manual review/edit is required.",
                                replaced=replaced_scene_images)
            raise content_safety.ContentSafetyError(
                f"video remains unsafe after automatic scene replacement: {failed_findings}")
        print(f"      nudity check passed after automatic repair ({final_safety['image_count']} images; "
              f"{final_video_safety['frame_count']} sampled frames)")
    else:
        final_video_safety = initial_video_safety

    _write_safety_state("passed", image_count=final_safety["image_count"],
                        frame_count=final_video_safety.get("frame_count", 0),
                        replaced=replaced_scene_images)
    print(f"      nudity check passed: {final_safety['image_count']} scene images and "
          f"{final_video_safety['frame_count']} sampled video frames")
    write_progress(cid, "metadata", "Writing metadata...")
    print("[6/6] writing metadata ...")

    state["run_count"] += 1
    state.setdefault("used_topics", []).append(topic)
    save_json(state_file, state)
    run_state["completed"] = True
    run_state["last_error"] = ""
    _save_run_state(run_state_path, run_state, "complete")
    write_progress(cid, "done", f"Done: {metadata['duration_sec']}s")
    print(f"DONE: {final_mp4} ({metadata['duration_sec']}s)")


if __name__ == "__main__":
    main()
