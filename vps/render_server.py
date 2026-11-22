#!/usr/bin/env python3
"""Minimal render server for AI Story Shorts — run it on your VPS.

The studio sends three files (silent video, narration, captions.ass) to
POST /render and gets the finished MP4 back. GET /health reports whether this
server's ffmpeg can burn captions. Every request needs
"Authorization: Bearer <RENDER_TOKEN>".

    RENDER_TOKEN=some-long-secret uvicorn render_server:app --host 0.0.0.0 --port 8100
"""
import os
import re
import secrets
import shutil
import subprocess
import tempfile
from pathlib import Path

from fastapi import FastAPI, File, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

TOKEN = os.environ.get("RENDER_TOKEN", "")
FFMPEG = os.environ.get("FFMPEG", shutil.which("ffmpeg") or "ffmpeg")
MAX_UPLOAD = 500 * 1024 * 1024   # 500 MB per file

app = FastAPI()


def check_auth(authorization):
    if not TOKEN:
        raise HTTPException(500, "server has no RENDER_TOKEN set")
    if not secrets.compare_digest(authorization or "", f"Bearer {TOKEN}"):
        raise HTTPException(401, "bad token")


def has_ass():
    out = subprocess.run([FFMPEG, "-hide_banner", "-filters"], capture_output=True, text=True).stdout
    return bool(re.search(r"\sass\s", out))


async def save(upload: UploadFile, path: Path):
    size = 0
    with path.open("wb") as f:
        while chunk := await upload.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_UPLOAD:
                raise HTTPException(413, f"{upload.filename} is too large")
            f.write(chunk)


@app.get("/health")
def health(authorization: str = Header(None)):
    check_auth(authorization)
    return {"ok": True, "ass": has_ass(), "ffmpeg": FFMPEG}


@app.post("/render")
async def render(video: UploadFile = File(...), audio: UploadFile = File(...),
                 captions: UploadFile = File(...), authorization: str = Header(None)):
    check_auth(authorization)
    work = Path(tempfile.mkdtemp(prefix="render_"))
    try:
        v, a, c, out = work / "video.mp4", work / "voice.mp3", work / "captions.ass", work / "final.mp4"
        await save(video, v)
        await save(audio, a)
        await save(captions, c)
        r = subprocess.run([FFMPEG, "-y", "-i", str(v), "-i", str(a), "-vf", f"ass={c}",
                            "-c:v", "libx264", "-preset", "fast", "-crf", "23",
                            "-c:a", "aac", "-b:a", "128k", "-shortest", str(out)],
                           capture_output=True, text=True, timeout=1200)
        if r.returncode != 0:
            raise HTTPException(500, f"ffmpeg failed: {r.stderr[-500:]}")
    except Exception:
        shutil.rmtree(work, ignore_errors=True)
        raise
    return FileResponse(out, media_type="video/mp4", filename="final.mp4",
                        background=BackgroundTask(shutil.rmtree, work, ignore_errors=True))
