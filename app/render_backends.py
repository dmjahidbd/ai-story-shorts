"""Where the final render step (burn captions + mux narration) runs.

  local   — this Mac's ffmpeg (needs libass, e.g. `brew install ffmpeg-full`)
  rendi   — Rendi cloud FFmpeg API (https://rendi.dev), key added in the panel
  remote  — your own server (e.g. a VPS) running vps/render_server.py

Only this last step needs libass; scenes, Ken Burns motion and audio are
always built locally with any ffmpeg. curl is used for HTTP because Rendi's
firewall rejects Python's default HTTP client.
"""
import json
import re
import subprocess
import tempfile
import time
from pathlib import Path

RENDI_API = "https://api.rendi.dev/v1"
FINAL_ARGS = "-c:v libx264 -preset fast -crf 23 -c:a aac -b:a 128k -shortest"


def ffmpeg_has_ass(ffmpeg):
    try:
        out = subprocess.run([ffmpeg, "-hide_banner", "-filters"], capture_output=True, text=True).stdout
    except OSError:
        return False
    return bool(re.search(r"\sass\s", out))


# ---------------------------------------------------------------- local
def render_local(ffmpeg, video, audio, ass, out):
    subprocess.run([ffmpeg, "-y", "-i", str(video), "-i", str(audio), "-vf", f"ass={ass}"]
                   + FINAL_ARGS.split() + [str(out)], check=True, capture_output=True, text=True)


# ---------------------------------------------------------------- rendi
def _rendi(method, path, key, body=None, timeout=120):
    cmd = ["curl", "-sS", "--max-time", str(timeout), "-X", method, f"{RENDI_API}{path}",
           "-H", f"X-API-KEY: {key}", "-H", "Content-Type: application/json",
           "-w", "\n%{http_code}"]
    if body is not None:
        cmd += ["--data-binary", "@-"]
    r = subprocess.run(cmd, input=json.dumps(body) if body is not None else None,
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"rendi: network error: {r.stderr.strip()[:200]}")
    text, _, code = r.stdout.rpartition("\n")
    try:
        data = json.loads(text) if text.strip() else {}
    except json.JSONDecodeError:
        data = {"detail": text[:200]}
    if not code.startswith("2"):
        raise RuntimeError(f"rendi: HTTP {code}: {str(data.get('detail', data))[:300]}")
    return data


def rendi_test_key(key):
    try:
        _rendi("GET", "/commands?limit=1", key, timeout=30)
        return True, ""
    except RuntimeError as e:
        return False, str(e)


def _rendi_upload(key, path, name):
    """Direct multipart upload of a local file; returns (file_id, storage_url)."""
    data = path.read_bytes()
    init = _rendi("POST", "/files/init-upload", key, {"filename": name, "size_bytes": len(data)})
    file_id, part_size = init["file_id"], init["part_size"]
    parts = []
    try:
        for i, url in enumerate(init["upload_urls"]):
            chunk = data[i * part_size:(i + 1) * part_size]
            r = subprocess.run(["curl", "-sS", "--max-time", "600", "-X", "PUT", "--data-binary", "@-",
                                "-D", "-", "-o", "/dev/null", url], input=chunk, capture_output=True)
            headers = r.stdout.decode(errors="replace")
            m = re.search(r"(?im)^etag:\s*(\S+)", headers)
            if r.returncode != 0 or not m:
                raise RuntimeError(f"rendi: upload of {name} part {i + 1} failed")
            parts.append({"part_number": i + 1, "etag": m.group(1)})
        _rendi("POST", f"/files/{file_id}/complete-upload", key, {"parts": parts})
    except Exception:
        try:
            _rendi("POST", f"/files/{file_id}/abort-upload", key, {})
        except Exception:
            pass
        raise
    for _ in range(90):   # wait for FFprobe: UPLOADED -> STORED
        f = _rendi("GET", f"/files/{file_id}", key)
        if f.get("status") == "STORED" and f.get("storage_url"):
            return file_id, f["storage_url"]
        if f.get("status") == "FAILED":
            raise RuntimeError(f"rendi: stored file failed: {f.get('external_error_message')}")
        time.sleep(2)
    raise RuntimeError(f"rendi: {name} never became ready")


def render_rendi(keys, video, audio, ass, out, tag="short", log=print):
    if not keys:
        raise RuntimeError("no Rendi API key added")
    tag = re.sub(r"[^A-Za-z0-9_-]", "_", tag)[:60]
    last = None
    for idx, key in enumerate(keys):
        uploaded, command_id = [], None
        try:
            log(f"      rendi: uploading files (key {idx + 1}) ...")
            ins = {}
            for alias, path, name in (("in_video", video, f"{tag}_video.mp4"),
                                      ("in_audio", audio, f"{tag}_voice.mp3"),
                                      ("in_subs", ass, f"{tag}_captions.ass")):
                fid, url = _rendi_upload(key, Path(path), name)
                uploaded.append(fid)
                ins[alias] = url
            command_id = _rendi("POST", "/run-ffmpeg-command", key, {
                "input_files": ins,
                "output_files": {"out_final": f"{tag}_final.mp4"},
                "ffmpeg_command": f"-i {{{{in_video}}}} -i {{{{in_audio}}}} -vf ass={{{{in_subs}}}} "
                                  f"{FINAL_ARGS} {{{{out_final}}}}",
                "max_command_run_seconds": 600,
            })["command_id"]
            log(f"      rendi: rendering (command {command_id[:8]}) ...")
            for _ in range(450):   # up to ~15 minutes
                st = _rendi("GET", f"/commands/{command_id}", key)
                if st["status"] == "SUCCESS":
                    url = (st.get("output_files") or {}).get("out_final", {}).get("storage_url")
                    if not url:
                        raise RuntimeError("rendi: no output file URL")
                    r = subprocess.run(["curl", "-sS", "-L", "--max-time", "600", "-o", str(out), url],
                                       capture_output=True, text=True)
                    if r.returncode != 0 or not Path(out).exists() or Path(out).stat().st_size < 10000:
                        raise RuntimeError("rendi: downloading the result failed")
                    log(f"      rendi: done in {st.get('total_processing_seconds') or 0:.0f}s")
                    return
                if st["status"] == "FAILED":
                    raise RuntimeError(f"rendi: render failed: {st.get('error_message') or st.get('error_status')}")
                time.sleep(2)
            raise RuntimeError("rendi: render timed out")
        except RuntimeError as e:
            last = e
            msg = str(e)
            log(f"      {msg[:200]}")
            if "HTTP 401" not in msg and "HTTP 402" not in msg and "HTTP 403" not in msg and "HTTP 429" not in msg:
                raise   # not a key problem — don't burn the other keys
        finally:   # don't leave copies in Rendi storage
            for fid in uploaded:
                try:
                    _rendi("DELETE", f"/files/{fid}", key)
                except Exception:
                    pass
            if command_id:
                try:
                    _rendi("DELETE", f"/commands/{command_id}/files", key)
                except Exception:
                    pass
    raise last or RuntimeError("rendi: all keys failed")


# ---------------------------------------------------------------- your own server
def remote_health(url, token):
    r = subprocess.run(["curl", "-sS", "--max-time", "20", "-H", f"Authorization: Bearer {token}",
                        url.rstrip("/") + "/health"], capture_output=True, text=True)
    try:
        d = json.loads(r.stdout)
    except json.JSONDecodeError:
        return False, (r.stdout or r.stderr or "no response")[:200]
    if d.get("detail"):
        return False, str(d["detail"])[:200]
    return bool(d.get("ass")), ("" if d.get("ass") else "server's ffmpeg has no libass")


def render_remote(url, token, video, audio, ass, out):
    """POST the three files to <url>/render; the server returns the finished mp4."""
    r = subprocess.run(["curl", "-sS", "--max-time", "1200", "-X", "POST", url.rstrip("/") + "/render",
                        "-H", f"Authorization: Bearer {token}",
                        "-F", f"video=@{video}", "-F", f"audio=@{audio}", "-F", f"captions=@{ass}",
                        "-o", str(out), "-w", "%{http_code}"], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"remote render: network error: {r.stderr.strip()[:200]}")
    if r.stdout.strip() != "200":
        detail = Path(out).read_text(errors="replace")[:300] if Path(out).exists() else ""
        Path(out).unlink(missing_ok=True)
        raise RuntimeError(f"remote render: HTTP {r.stdout.strip()}: {detail}")


# ---------------------------------------------------------------- choose
def available_backends(cfg, ffmpeg, rendi_keys):
    ok = []
    if ffmpeg_has_ass(ffmpeg):
        ok.append("local")
    if rendi_keys:
        ok.append("rendi")
    if cfg.get("remote_render_url"):
        ok.append("remote")
    return ok


def backend_order(cfg, ffmpeg, rendi_keys):
    """Chosen backend first, then any other working one as fallback."""
    avail = available_backends(cfg, ffmpeg, rendi_keys)
    choice = cfg.get("render_backend", "auto")
    if choice != "auto" and choice in avail:
        return [choice] + [b for b in avail if b != choice]
    return avail   # auto: local, then rendi, then remote


def _watermarked_ass(ass, watermark_text):
    ass_path = Path(ass)
    content = ass_path.read_text(encoding="utf-8-sig")
    lines = content.splitlines()
    styles_index = next((i for i, line in enumerate(lines)
                         if line.strip().lower() in {"[v4+ styles]", "[v4 styles]"}), None)
    events_index = next((i for i, line in enumerate(lines)
                         if line.strip().lower() == "[events]"), None)
    if styles_index is None or events_index is None:
        raise RuntimeError("cannot add watermark: ASS styles or events section is missing")

    height_match = re.search(r"(?im)^\s*PlayResY\s*:\s*(\d+)", content)
    width_match = re.search(r"(?im)^\s*PlayResX\s*:\s*(\d+)", content)
    height = int(height_match.group(1)) if height_match else 1920
    width = int(width_match.group(1)) if width_match else 1080
    font_size = max(18, min(48, round(height * 0.022)))
    margin = max(16, round(width * 0.03))
    margin_v = max(16, round(height * 0.025))

    style_name = "Watermark"
    existing_styles = "\n".join(lines[styles_index + 1:events_index])
    suffix = 2
    while re.search(rf"(?im)^Style:\s*{re.escape(style_name)}\s*,", existing_styles):
        style_name = f"Watermark{suffix}"
        suffix += 1
    style = (f"Style: {style_name},Arial,{font_size},&H66FFFFFF,&H000000FF,"
             f"&H80000000,&H80000000,0,0,0,0,100,100,0,0,1,1,0,9,"
             f"{margin},{margin},{margin_v},1")
    lines.insert(events_index, style)

    events_index = next(i for i, line in enumerate(lines) if line.strip().lower() == "[events]")
    format_index = next((i for i in range(events_index + 1, len(lines))
                         if lines[i].strip().lower().startswith("format:")), None)
    if format_index is None:
        raise RuntimeError("cannot add watermark: ASS events format is missing")
    text = (str(watermark_text).strip().replace("\r", " ").replace("\n", " ")
            .replace("\\", "\\\\").replace("{", r"\{").replace("}", r"\}"))
    lines.insert(format_index + 1,
                 f"Dialogue: 1,0:00:00.00,9:59:59.99,{style_name},,0,0,{margin_v},,{text}")

    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", suffix=ass_path.suffix,
        prefix=f"{ass_path.stem}-watermark-", dir=ass_path.parent, delete=False,
    ) as watermarked:
        watermarked.write("\n".join(lines) + "\n")
        return Path(watermarked.name)


def render_final(cfg, ffmpeg, rendi_keys, video, audio, ass, out, tag, log=print,
                 watermark_text=None):
    temporary_ass = (_watermarked_ass(ass, watermark_text)
                     if watermark_text is not None and str(watermark_text).strip() else None)
    captions = temporary_ass or ass
    try:
        order = backend_order(cfg, ffmpeg, rendi_keys)
        if not order:
            raise RuntimeError("no way to render captions: install ffmpeg-full, add a Rendi key, "
                               "or set a remote render server in the panel")
        last = None
        for b in order:
            try:
                if b == "local":
                    render_local(ffmpeg, video, audio, captions, out)
                elif b == "rendi":
                    render_rendi(rendi_keys, video, audio, captions, out, tag, log)
                else:
                    render_remote(cfg["remote_render_url"], cfg.get("remote_render_token", ""),
                                  video, audio, captions, out)
                return b
            except Exception as e:
                last = e
                log(f"      render via {b} failed: {str(e)[:200]}")
        raise last
    finally:
        if temporary_ass:
            temporary_ass.unlink(missing_ok=True)
