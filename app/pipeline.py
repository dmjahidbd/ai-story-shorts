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
import time
import urllib.request
from datetime import date
from pathlib import Path

from freemodel_api import (DEFAULT_FREEMODEL_MODEL,
                           chat_completion as freemodel_chat_completion)
from nvidia_api import (DEFAULT_NVIDIA_IMAGE_MODEL, DEFAULT_NVIDIA_MODEL,
                        chat_completion, generate_image)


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
    for full_dir in ["/usr/local/opt/ffmpeg-full/bin", "/opt/homebrew/opt/ffmpeg-full/bin"]:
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
CONFIG_FILE = ROOT / "config.json"
DEFAULTS_FILE = ROOT / "config.defaults.json"

GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta/models"

LANG_VOICES = {"en": "en-US-ChristopherNeural", "bn": "bn-BD-PradeepNeural",
              "ro": "ro-RO-EmilNeural"}
LANG_NAMES = {"en": "English", "bn": "Bengali", "ro": "Romanian"}


# ---------------------------------------------------------------- utilities
def load_json(p, default):
    try:
        return json.loads(Path(p).read_text())
    except Exception:
        return default


def save_json(p, obj):
    Path(p).write_text(json.dumps(obj, indent=2))


def load_config(defaults_path=DEFAULTS_FILE, overrides_path=CONFIG_FILE):
    defaults = load_json(defaults_path, {})
    overrides = load_json(overrides_path, {})

    def merge(base, override):
        result = dict(base)
        for key, value in override.items():
            if isinstance(value, dict) and isinstance(result.get(key), dict):
                result[key] = merge(result[key], value)
            else:
                result[key] = value
        return result

    return merge(defaults, overrides)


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


def record_usage(model, key_idx, ok, error=""):
    """Track daily Gemini usage so the panel can show it (usage.json)."""
    try:
        p = ROOT / "usage.json"
        data = json.loads(p.read_text()) if p.exists() else []
        data.append({"date": date.today().isoformat(), "time": __import__("time").strftime("%H:%M:%S"),
                     "model": model, "key": f"key {key_idx + 1}" if key_idx is not None else "default",
                     "ok": ok, "error": error[:120]})
        data = data[-2000:]
        p.write_text(json.dumps(data))
    except Exception:
        pass


def gemini_generate(model, payload):
    """Call Gemini. Uses GEMINI_KEYS env (comma-separated, rotated on quota
    errors) when set; otherwise the agent credential proxy injects auth."""
    global _last_good_key_idx
    url = f"{GEMINI_BASE}/{model}:generateContent"
    keys = [k.strip() for k in os.environ.get("GEMINI_KEYS", "").split(",") if k.strip()]
    order = list(range(len(keys)))
    if keys and _last_good_key_idx < len(keys):  # try the last working key first
        order = ([_last_good_key_idx] + [i for i in order if i != _last_good_key_idx])
    attempts = order if keys else [None]
    last_err = None
    for idx in attempts:
        cmd = ["curl", "-sS", "--max-time", "300", "-X", "POST", url,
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
            if (err.get("code") == 429 or "quota" in err.get("message", "").lower()) and idx is not None:
                last_err = f"key {idx + 1} quota exceeded"
                record_usage(model, idx, False, err.get("message", "quota")[:120])
                continue  # rotate to the next key
            record_usage(model, idx, False, err.get("message", "")[:120])
            raise RuntimeError(f"Gemini API error: {err.get('message', '')[:300]}")
        if idx is not None:
            _last_good_key_idx = idx
        record_usage(model, idx, True)
        return data
    raise RuntimeError(f"all Gemini keys failed; last error: {last_err}")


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


def gemini_text_any(cfg, prompt, system=None):
    """Try the configured model, then fallbacks (e.g. on high-demand spikes)."""
    # gemini-2.x models are retired for new API keys; "-latest" aliases track
    # Google's current models so this keeps working after future retirements.
    script_models = cfg.get("script_models", {})
    configured_model = (script_models.get("gemini")
                        if isinstance(script_models, dict) else None)
    models = list(dict.fromkeys([configured_model or cfg.get("gemini_script_model", "gemini-3.8-flash"),
                                 "gemini-flash-latest", "gemini-flash-lite-latest"]))
    last = None
    for m in models:
        try:
            return gemini_text(m, prompt, system)
        except Exception as e:
            print(f"      model {m} failed: {str(e)[:120]}")
            last = e
    raise last


def text_json_any(cfg, prompt, system=None, validate=None):
    """Try the selected text provider, then configured alternatives in order."""
    selected = str(cfg.get("script_provider", "gemini")).lower()
    models = cfg.get("script_models", {})
    if not isinstance(models, dict):
        models = {}
    keys = {
        "gemini": bool(os.environ.get("GEMINI_KEYS", "").strip()),
        "nvidia": bool(os.environ.get("NVIDIA_API_KEY", "").strip()),
        "freemodel": bool(os.environ.get("FREEMODEL_API_KEY", "").strip()),
    }
    if selected not in keys:
        raise RuntimeError(f"Unknown script provider: {selected}")
    providers = [selected]
    if cfg.get("script_fallback", True):
        providers.extend(provider for provider in ("gemini", "nvidia", "freemodel")
                         if provider != selected)

    messages = ([{"role": "system", "content": system}] if system else []) + [
        {"role": "user", "content": prompt}]
    failures = []
    for provider in providers:
        if not keys[provider]:
            print(f"      {provider} fallback skipped (no API key configured)")
            continue
        try:
            if provider == "gemini":
                result = gemini_text_any(cfg, prompt, system)
            elif provider == "nvidia":
                model = models.get("nvidia") or DEFAULT_NVIDIA_MODEL
                text = chat_completion(os.environ["NVIDIA_API_KEY"], model, messages,
                                       max_tokens=2048)
                result = _parse_json_response(provider, text)
            else:
                model = models.get("freemodel") or DEFAULT_FREEMODEL_MODEL
                text = freemodel_chat_completion(os.environ["FREEMODEL_API_KEY"], model,
                                                  messages, max_tokens=2048)
                result = _parse_json_response(provider, text)
            if validate and not validate(result):
                raise RuntimeError("provider response did not match the required JSON structure")
            if provider != selected:
                print(f"      script generation succeeded with fallback provider {provider}")
            return result
        except Exception as exc:
            message = str(exc)[:180]
            failures.append(f"{provider}: {message}")
            print(f"      {provider} failed: {message}; trying next provider")

    detail = "; ".join(failures) or "no configured text-provider API keys"
    raise RuntimeError(f"all configured script providers failed: {detail}")


def _parse_json_response(provider, text):
    text = re.sub(r"^```[a-z]*\n?|\n?```$", "", text.strip())
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        start, end = text.find("{"), text.rfind("}")
        if start >= 0 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except json.JSONDecodeError:
                pass
        raise RuntimeError(f"{provider} returned invalid JSON: {text[:200]}") from exc


def pexels_image(query, out_path):
    """Free vertical stock photo from Pexels (needs API key via credential proxy)."""
    import urllib.parse
    url = ("https://api.pexels.com/v1/search?query="
           + urllib.parse.quote(query) + "&per_page=10&orientation=portrait&size=large")
    r = subprocess.run(["curl", "-sS", "--max-time", "60", url],
                       capture_output=True, text=True)
    data = json.loads(r.stdout)
    photos = data.get("photos", [])
    if not photos:
        raise RuntimeError(f"pexels: no results for {query!r}")
    import random as _random
    photo = _random.choice(photos[:5])
    src = photo["src"].get("large2x") or photo["src"].get("large") or photo["src"]["original"]
    d = subprocess.run(["curl", "-sS", "-L", "--noproxy", "*", "--max-time", "120",
                        "-o", str(out_path), src], capture_output=True, text=True)
    if d.returncode != 0 or not out_path.exists() or out_path.stat().st_size < 10000:
        raise RuntimeError(f"pexels: download failed for {query!r}")


def openverse_image(query, out_path):
    """Keyless fallback: CC-licensed photos via Openverse."""
    import urllib.parse
    url = ("https://api.openverse.org/v1/images/?q=" + urllib.parse.quote(query)
           + "&page_size=20&aspect_ratio=tall&size=large")
    r = subprocess.run(["curl", "-sS", "--noproxy", "*", "--max-time", "60", url],
                       capture_output=True, text=True)
    data = json.loads(r.stdout)
    results = [x for x in data.get("results", []) if x.get("url")]
    if not results:
        raise RuntimeError(f"openverse: no results for {query!r}")
    import random as _random
    pick = _random.choice(results[:8])
    d = subprocess.run(["curl", "-sS", "-L", "--noproxy", "*", "--max-time", "120",
                        "-o", str(out_path), pick["url"]], capture_output=True, text=True)
    if d.returncode != 0 or not out_path.exists() or out_path.stat().st_size < 10000:
        raise RuntimeError(f"openverse: download failed for {query!r}")


def nvidia_image(prompt, out_path, model):
    image_bytes = generate_image(os.environ.get("NVIDIA_API_KEY", ""), model, prompt)
    from io import BytesIO
    from PIL import Image
    try:
        with Image.open(BytesIO(image_bytes)) as image:
            image.convert("RGB").save(out_path, format="PNG")
    except Exception as exc:
        raise RuntimeError("NVIDIA image API returned an unreadable image") from exc


def get_visual(query, out_path, cfg=None):
    """Fetch an image: Pexels first, Openverse as keyless fallback,
    then progressively broader Openverse queries, then a placeholder."""
    if cfg and cfg.get("image_provider") == "nvidia":
        image_models = cfg.get("image_models", {})
        model = image_models.get("nvidia") if isinstance(image_models, dict) else None
        try:
            nvidia_image(query, out_path, model or DEFAULT_NVIDIA_IMAGE_MODEL)
            return "nvidia"
        except Exception as e:
            print(f"      NVIDIA image generation failed ({e}); trying stock images")
            try:
                Path(out_path).unlink(missing_ok=True)
            except OSError:
                pass
    try:
        pexels_image(query, out_path)
        return "pexels"
    except Exception as e:
        print(f"      pexels failed ({e}); trying openverse")
    # try the query, then shorter/broader versions of it
    attempts = [query, " ".join(query.split()[:2]), query.split()[0] if query.split() else query]
    seen = []
    for q in attempts:
        if q in seen:
            continue
        seen.append(q)
        try:
            openverse_image(q, out_path)
            return "openverse"
        except Exception as e:
            print(f"      openverse failed for {q!r} ({e})")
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


def make_tts(text, voice, out_mp3, boundaries_path):
    asyncio.run(tts_scene(text, voice, out_mp3, boundaries_path))


# ---------------------------------------------------------------- captions
def fmt_ass_time(sec):
    h = int(sec // 3600); m = int(sec % 3600 // 60); s = sec % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def build_ass(caption_cfg, video_cfg, scene_words, scene_durs, out_path):
    W, H = video_cfg["width"], video_cfg["height"]
    c = caption_cfg
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 2

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{c['font']},{c['size']},{c['primary_color']},&H000000FF,{c['outline_color']},&H80000000,-1,0,0,0,100,100,0,0,1,{c['outline_width']},1,2,80,80,{c['margin_v']},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = [header]
    t0 = 0.0
    for words, dur in zip(scene_words, scene_durs):
        groups = []
        cur = []
        for w in words:
            cur.append(w)
            if len(cur) >= c["words_per_group"]:
                groups.append(cur); cur = []
        if cur:
            groups.append(cur)
        for g in groups:
            start = t0 + g[0]["t"]
            end = t0 + (g[-1]["t"] + g[-1]["d"])
            end = min(end, t0 + dur)
            text = " ".join(x["w"] for x in g)
            lines.append(f"Dialogue: 0,{fmt_ass_time(start)},{fmt_ass_time(end)},Cap,,0,0,0,,{text}\n")
        t0 += dur
    out_path.write_text("".join(lines))


# ---------------------------------------------------------------- ffmpeg
def scene_video(img_path, dur, out_path, video_cfg, zoom_in=True):
    W, H, FPS = video_cfg["width"], video_cfg["height"], video_cfg["fps"]
    frames = max(1, int(round(dur * FPS)))
    fade = 0.18
    if zoom_in:
        zexpr = f"zoom+{0.16 / frames}"
    else:
        step = 0.16 / frames
        zexpr = f"if(eq(on,0),1.16,max(1.001,zoom-{step}))"
    vf = (
        f"scale={W * 2}:{H * 2}:force_original_aspect_ratio=increase,"
        f"crop={W * 2}:{H * 2},"
        f"zoompan=z='{zexpr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s={W}x{H}:fps={FPS},"
        f"vignette=PI/5,"
        f"fade=t=in:st=0:d={fade},fade=t=out:st={max(0, dur - fade):.3f}:d={fade},"
        f"format=yuv420p"
    )
    sh([FFMPEG, "-y", "-loop", "1", "-i", str(img_path),
        "-vf", vf, "-t", f"{dur:.3f}", "-r", str(FPS), str(out_path)])


def concat_videos(paths, out_path):
    listfile = out_path.parent / "concat.txt"
    listfile.write_text("".join(f"file '{p}'\n" for p in paths))
    sh([FFMPEG, "-y", "-f", "concat", "-safe", "0", "-i", str(listfile),
        "-c", "copy", str(out_path)])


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
    def valid_topics(data):
        return (isinstance(data, dict) and isinstance(data.get("topics"), list)
                and any(isinstance(topic, str) and topic.strip()
                        for topic in data["topics"]))

    data = text_json_any(cfg, prompt, validate=valid_topics)
    topics = [topic.strip() for topic in data["topics"]
              if isinstance(topic, str) and topic.strip()]
    # pick one not used
    for t in topics:
        if t not in used:
            return niche, t
    return niche, topics[0]


def make_script(cfg, niche, topic, mock):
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
    prompt = (
        f"Write a YouTube Shorts script about: {topic}. Niche: {cfg['niche_prompts'][niche]}. "
        f"Write ALL narration, title and description in {LANG_NAMES.get(lang, 'English')}. "
        f"It must have exactly {cfg['scene_count']} scenes. Each scene narration is exactly 2 short sentences "
        f"(maximum 12 words per sentence, maximum 22 words per scene). The TOTAL narration across all scenes "
        f"must be under 110 words (about 45 seconds read aloud). Image prompts must describe a vertical 9:16 "
        f"cinematic image with no text or words in it. "
        f"IMPORTANT: instead of an image prompt, give each scene a \"search_query\": "
        f"a short 2-4 word stock photo search query (e.g. \"sinking ship ocean\", \"data center blue\", "
        f"\"foggy forest night\") that matches the narration. Queries must be timeless and visual "
        f"(describe what is SEEN, not names, dates or places — e.g. \"old sailing ship harbor\" "
        f"works better than \"Stockholm 1628\"), so generic stock photos match the scene. "
        f"Return JSON: {{\"title\": \"catchy <60 chars\", \"description\": \"2 sentences + 3 hashtags\", "
        f"\"tags\": [15 tags], \"scenes\": [{{\"narration\": \"...\", \"image_prompt\": \"...\", \"search_query\": \"...\"}}]}}"
    )
    def valid_script(data):
        if (not isinstance(data, dict) or not isinstance(data.get("title"), str)
                or not data["title"].strip()):
            return False
        if not isinstance(data.get("description"), str) or not data["description"].strip():
            return False
        scenes = data.get("scenes")
        if not isinstance(scenes, list) or len(scenes) != cfg["scene_count"]:
            return False
        return all(isinstance(scene, dict) and any(
            isinstance(scene.get(field), str) and scene[field].strip()
            for field in ("narration", "naration", "text", "image_prompt"))
                   for scene in scenes)

    script = text_json_any(cfg, prompt, validate=valid_script)
    if not isinstance(script.get("tags"), list):
        script["tags"] = []
    return script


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


def _save_run_state(path, run_state, stage=None):
    if stage:
        run_state["stage"] = stage
    run_state["updated_at"] = time.time()
    save_json(path, run_state)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mock", action="store_true")
    ap.add_argument("--date", default=date.today().isoformat())
    args = ap.parse_args()

    cfg = load_config()
    state = load_json(STATE_FILE, {"run_count": 0, "used_topics": []})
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
        run_state["completed"] = True
        _save_run_state(run_state_path, run_state, "complete")
        print(f"ALREADY_DONE: {final_mp4}")
        return
    run_state.setdefault("started_at", time.time())
    run_state["completed"] = False
    initial_stage = run_state.get("stage")
    if initial_stage == "complete":
        initial_stage = "topic"
    _save_run_state(run_state_path, run_state, initial_stage or "topic")

    niche = run_state.get("niche")
    topic = run_state.get("topic")
    script = load_json(script_path, {})
    if not niche or not topic:
        script = {}
    if not niche or not topic:
        print("[1/6] picking topic ...")
        niche, topic = pick_topic(cfg, state, args.mock)
        run_state.update({"niche": niche, "topic": topic})
        _save_run_state(run_state_path, run_state, "script")
    print(f"      niche={niche} topic={topic!r}")

    script_valid = (
        isinstance(script, dict)
        and isinstance(script.get("title"), str) and bool(script["title"].strip())
        and isinstance(script.get("description"), str) and bool(script["description"].strip())
        and isinstance(script.get("scenes"), list)
        and len(script["scenes"]) == cfg["scene_count"]
        and all(isinstance(scene, dict) and any(
            isinstance(scene.get(field), str) and scene[field].strip()
            for field in ("narration", "naration", "text", "image_prompt"))
                for scene in script["scenes"])
    )
    if not script_valid:
        print("[2/6] writing script ...")
        script = make_script(cfg, niche, topic, args.mock)
    for sc in script.get("scenes", []):
        if "narration" not in sc:
            sc["narration"] = sc.get("naration") or sc.get("text") or sc.get("image_prompt", "")
        sc["search_query"] = (sc.get("search_query") or sc.get("image_prompt")
                              or sc.get("naration") or sc.get("narration", ""))
    if not isinstance(script.get("tags"), list):
        script["tags"] = []
    save_json(script_path, script)
    _save_run_state(run_state_path, run_state, "voiceover")

    lang = cfg.get("language", "en")
    voice = LANG_VOICES.get(lang, cfg["voice"])
    scene_mp3s, scene_durs, scene_words = [], [], []
    print("[3/6] generating voiceover ...")
    for i, sc in enumerate(script["scenes"]):
        mp3 = out_dir / f"voice_{i}.mp3"
        bjson = out_dir / f"voice_{i}.words.json"
        words = load_json(bjson, [])
        try:
            duration = ffprobe_duration(mp3) if mp3.exists() else 0
        except Exception:
            duration = 0
        if duration <= 0 or not isinstance(words, list) or not words:
            mp3.unlink(missing_ok=True)
            bjson.unlink(missing_ok=True)
            make_tts(sc["narration"], voice, mp3, bjson)
            duration = ffprobe_duration(mp3)
            words = load_json(bjson, [])
        if duration <= 0:
            raise RuntimeError(f"voiceover scene {i + 1} produced no audio")
        scene_mp3s.append(mp3)
        scene_durs.append(duration)
        scene_words.append(words)
        print(f"      scene {i}: {duration:.1f}s")

    print("[4/6] generating images ...")
    for i, sc in enumerate(script["scenes"]):
        img = out_dir / f"img_{i}.png"
        if not _valid_image(img):
            img.unlink(missing_ok=True)
            if args.mock:
                placeholder_image(img, seed=i)
            else:
                if cfg.get("image_provider") == "nvidia":
                    prompt = sc.get("image_prompt") or sc.get("search_query") or sc.get("narration", "")
                    prompt = (f"{prompt}. Portrait 9:16 cinematic composition, no text or lettering."
                              if prompt else "Portrait 9:16 cinematic scene, no text or lettering.")
                else:
                    prompt = sc.get("search_query") or sc.get("image_prompt") or sc.get("narration", "")
                get_visual(prompt, img, cfg)
        if not _valid_image(img):
            raise RuntimeError(f"image scene {i + 1} could not be generated or recovered")
        print(f"      image {i} done")
    _save_run_state(run_state_path, run_state, "render")

    if not _valid_video(final_mp4):
        print("[5/6] assembling video ...")
        scene_vids = []
        for i in range(len(scene_mp3s)):
            sv = out_dir / f"scene_{i}.mp4"
            if not _valid_video(sv):
                sv.unlink(missing_ok=True)
                scene_video(out_dir / f"img_{i}.png", scene_durs[i], sv,
                            cfg["video"], zoom_in=(i % 2 == 0))
            scene_vids.append(sv)
        silent_video = out_dir / "video_noaudio.mp4"
        concat_videos(scene_vids, silent_video)

        full_audio = out_dir / "voice_full.mp3"
        concat_audio(scene_mp3s, gap=0.15, out_path=full_audio)

        ass_file = out_dir / "captions.ass"
        build_ass(cfg["caption"], cfg["video"], scene_words, scene_durs, ass_file)

        sh([FFMPEG, "-y", "-i", str(silent_video), "-i", str(full_audio),
            "-vf", f"ass={ass_file}", "-c:v", "libx264", "-preset", "fast",
            "-crf", "23", "-c:a", "aac", "-b:a", "128k", "-shortest", str(final_mp4)])
    if not _valid_video(final_mp4):
        raise RuntimeError("final render was not created or has zero duration")

    print("[6/6] writing metadata ...")
    metadata = {
        "title": script["title"],
        "description": script["description"],
        "tags": script["tags"],
        "video_path": str(final_mp4),
        "niche": niche,
        "topic": topic,
        "duration_sec": round(ffprobe_duration(final_mp4), 1),
    }
    save_json(out_dir / "metadata.json", metadata)

    state["run_count"] += 1
    state.setdefault("used_topics", []).append(topic)
    save_json(STATE_FILE, state)
    run_state["completed"] = True
    run_state["last_error"] = ""
    _save_run_state(run_state_path, run_state, "complete")
    print(f"DONE: {final_mp4} ({metadata['duration_sec']}s)")


if __name__ == "__main__":
    main()
