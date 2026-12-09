"""Temporary Colab GPU worker launched and monitored by Studio."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlparse

import requests


STUDIO_URL = os.environ.get("STUDIO_URL", "").rstrip("/")
WORKER_TOKEN = os.environ.get("STUDIO_WORKER_TOKEN", "")
REPO = Path("/content/MuseTalk")
MUSE_PYTHON = Path("/content/musetalk-venv/bin/python")
IDLE_TIMEOUT_SECONDS = 30 * 60
WORKER_HEADERS = {"Authorization": f"Bearer {WORKER_TOKEN}"}


def post_log(message, level="info", job_id="", status=""):
    try:
        response = requests.post(
            f"{STUDIO_URL}/api/character-videos/colab/worker/log",
            headers=WORKER_HEADERS,
            json={"message": str(message)[:500], "level": level,
                  "job_id": job_id, "status": status},
            timeout=20,
        )
        if not response.ok:
            print(f"Studio log update failed (HTTP {response.status_code}).", flush=True)
    except requests.RequestException as exc:
        print(f"Studio log update failed ({type(exc).__name__}).", flush=True)


def run_command(command, *, cwd=None, env=None, label="Installing MuseTalk"):
    post_log(f"{label} started.")
    process = subprocess.Popen(command, cwd=cwd, env=env, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, text=True, bufsize=1)
    last_log = 0.0
    tail = []
    for raw_line in process.stdout:
        line = raw_line.strip()
        if not line:
            continue
        print(line, flush=True)
        tail.append(line)
        tail = tail[-10:]
        now = time.monotonic()
        if now - last_log >= 10:
            post_log(f"{label}: {line[:350]}")
            last_log = now
    code = process.wait()
    if code:
        detail = " | ".join(tail)[-700:]
        raise RuntimeError(f"{label} failed (exit {code}): {detail}")
    post_log(f"{label} finished.", level="success")


def ensure_musetalk():
    marker = Path("/content/.ai_story_shorts_musetalk_ready")
    if marker.is_file() and MUSE_PYTHON.is_file() and REPO.is_dir():
        return
    post_log("Preparing the Colab GPU runtime and installing MuseTalk dependencies.", status="starting")
    run_command(["apt-get", "-qq", "update"], label="Updating Colab packages")
    run_command(["apt-get", "-qq", "install", "-y", "ffmpeg", "libgl1", "libglib2.0-0"],
                label="Installing FFmpeg and system libraries")
    run_command([sys.executable, "-m", "pip", "install", "-q", "uv"], label="Installing uv")
    run_command(["uv", "python", "install", "3.10"], label="Installing Python 3.10")
    run_command(["uv", "venv", "--python", "3.10", "/content/musetalk-venv"], label="Creating MuseTalk environment")
    if not REPO.is_dir():
        run_command(["git", "clone", "--depth", "1", "https://github.com/TMElyralab/MuseTalk.git", str(REPO)],
                    label="Downloading MuseTalk")
    run_command(["uv", "pip", "install", "--python", str(MUSE_PYTHON), "torch==2.0.1",
                 "torchvision==0.15.2", "--index-url", "https://download.pytorch.org/whl/cu117"],
                label="Installing CUDA-enabled PyTorch")
    run_command(["uv", "pip", "install", "--python", str(MUSE_PYTHON), "-r", "requirements.txt"],
                cwd=REPO, label="Installing MuseTalk requirements")
    run_command(["uv", "pip", "install", "--python", str(MUSE_PYTHON), "openmim"], label="Installing OpenMMLab")
    for package in ("mmengine", "mmcv==2.0.1", "mmdet==3.1.0", "mmpose==1.1.0"):
        run_command([str(MUSE_PYTHON.parent / "mim"), "install", package], label=f"Installing {package}")
    environment = dict(os.environ)
    environment["PATH"] = f"{MUSE_PYTHON.parent}:{environment.get('PATH', '')}"
    run_command(["bash", "download_weights.sh"], cwd=REPO, env=environment, label="Downloading MuseTalk model weights")
    run_command([str(MUSE_PYTHON), "-m", "pip", "install", "-q", "huggingface_hub[cli]==0.30.2"],
                label="Finalizing MuseTalk dependencies")
    check = subprocess.run([str(MUSE_PYTHON), "-c", "import torch; assert torch.cuda.is_available()"],
                           capture_output=True, text=True)
    if check.returncode:
        raise RuntimeError("The selected Colab runtime does not expose a working CUDA GPU.")
    marker.write_text("ready")
    post_log("MuseTalk is installed and CUDA is available.", level="success", status="ready")


def report_failure(job_id, task_token, error):
    try:
        requests.post(
            f"{STUDIO_URL}/api/character-videos/colab/worker/jobs/{job_id}/failed",
            headers={"X-Lipsync-Task-Token": task_token},
            json={"error": str(error)[:450]}, timeout=30,
        )
    except requests.RequestException as exc:
        post_log(f"Could not report the failed job to Studio ({type(exc).__name__}).",
                 level="error", job_id=job_id, status="error")


def process_job(job, task_token):
    job_id = job["id"]
    if len(job_id) != 32 or any(ch not in "0123456789abcdef" for ch in job_id):
        raise ValueError("Studio returned an invalid job identifier.")
    work_dir = Path(tempfile.mkdtemp(prefix=f"cv_{job_id}_"))
    try:
        post_log("Downloading avatar preview from Studio.", job_id=job_id, status="processing")
        input_path = work_dir / "avatar_preview.mp4"
        download = requests.get(
            f"{STUDIO_URL}/api/character-videos/colab/worker/jobs/{job_id}/input",
            headers={"X-Lipsync-Task-Token": task_token}, stream=True, timeout=(30, 600),
        )
        download.raise_for_status()
        with input_path.open("wb") as target:
            for chunk in download.iter_content(chunk_size=4 * 1024 * 1024):
                if chunk:
                    target.write(chunk)
        post_log("Preview downloaded; preparing video and narration.", job_id=job_id)
        video_path = work_dir / "avatar_25fps.mp4"
        audio_path = work_dir / "narration.wav"
        subprocess.run(["ffmpeg", "-y", "-i", str(input_path), "-vf", "fps=25", "-an", "-c:v", "libx264",
                        "-preset", "fast", "-crf", "20", "-pix_fmt", "yuv420p", str(video_path)],
                       check=True, capture_output=True, text=True)
        subprocess.run(["ffmpeg", "-y", "-i", str(input_path), "-vn", "-map", "0:a:0", "-ac", "1", "-ar", "16000",
                        "-c:a", "pcm_s16le", str(audio_path)], check=True, capture_output=True, text=True)
        result_dir = work_dir / "results"
        result_dir.mkdir()
        config_path = work_dir / "inference.yaml"
        config_path.write_text(json.dumps({"task_0": {"video_path": str(video_path), "audio_path": str(audio_path),
                                                     "bbox_shift": 0}}))
        command = [str(MUSE_PYTHON), "-m", "scripts.inference", "--inference_config", str(config_path),
                   "--result_dir", str(result_dir), "--unet_model_path", "models/musetalkV15/unet.pth",
                   "--unet_config", "models/musetalkV15/musetalk.json", "--version", "v15"]
        post_log("MuseTalk lip-sync inference started.", job_id=job_id, status="processing")
        process = subprocess.Popen(command, cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   text=True, bufsize=1)
        last_output_log = 0.0
        tail = []
        for raw_line in process.stdout:
            line = raw_line.rstrip().replace(WORKER_TOKEN, "[redacted]")
            if line:
                print(line, flush=True)
                tail.append(line)
                tail = tail[-8:]
                if time.monotonic() - last_output_log >= 5:
                    post_log(f"MuseTalk: {line[:350]}", job_id=job_id, status="processing")
                    last_output_log = time.monotonic()
        return_code = process.wait()
        if return_code:
            raise RuntimeError(f"MuseTalk inference failed (exit {return_code}): {' | '.join(tail)[-600:]}")
        rendered_files = sorted(result_dir.rglob("*.mp4"), key=lambda item: item.stat().st_mtime, reverse=True)
        if not rendered_files:
            raise RuntimeError("MuseTalk finished without producing an MP4 file.")
        final_path = work_dir / "lipsynced.mp4"
        subprocess.run(["ffmpeg", "-y", "-i", str(rendered_files[0]), "-i", str(audio_path), "-map", "0:v:0",
                        "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest",
                        "-movflags", "+faststart", str(final_path)], check=True, capture_output=True, text=True)
        post_log("Lip-sync render finished; returning the result to Studio.", level="success", job_id=job_id)
        with final_path.open("rb") as result_file:
            response = requests.post(
                f"{STUDIO_URL}/api/character-videos/colab/worker/jobs/{job_id}/complete",
                headers={"X-Lipsync-Task-Token": task_token},
                files={"file": ("lipsynced.mp4", result_file, "video/mp4")}, timeout=(60, 3600),
            )
        if not response.ok:
            raise RuntimeError(f"Studio rejected the result (HTTP {response.status_code}): {response.text[:350]}")
        post_log("Synced preview returned to Studio for review.", level="success", job_id=job_id, status="ready")
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def main():
    parsed = urlparse(STUDIO_URL)
    if parsed.scheme != "https" or not parsed.hostname or not WORKER_TOKEN:
        raise ValueError("A public HTTPS Studio URL and temporary worker token are required.")
    ensure_musetalk()
    post_log("MuseTalk worker is online and checking queued lip-sync jobs.", level="success", status="ready")
    idle_since = time.monotonic()
    last_idle_log = 0.0
    while True:
        response = requests.post(
            f"{STUDIO_URL}/api/character-videos/colab/worker/claim",
            headers=WORKER_HEADERS, json={}, timeout=30,
        )
        if response.status_code == 401:
            raise RuntimeError("Studio rejected the temporary Colab worker authorization.")
        response.raise_for_status()
        claim = response.json()
        job = claim.get("job")
        if not job:
            if time.monotonic() - last_idle_log >= 300:
                post_log("Colab GPU worker is ready and waiting for queued lip-sync jobs.", status="ready")
                last_idle_log = time.monotonic()
            if time.monotonic() - idle_since >= IDLE_TIMEOUT_SECONDS:
                post_log("Worker stopped after 30 minutes with no queued videos.", status="idle")
                return
            time.sleep(20)
            continue
        idle_since = time.monotonic()
        job_id = job.get("id", "")
        task_token = claim.get("task_token", "")
        post_log("Claimed queued lip-sync task; starting processing.", job_id=job_id, status="processing")
        try:
            process_job(job, task_token)
        except Exception as exc:
            message = f"{type(exc).__name__}: {str(exc)[:400]}"
            post_log(message, level="error", job_id=job_id, status="error")
            report_failure(job_id, task_token, message)
        idle_since = time.monotonic()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        post_log(f"Colab worker stopped: {type(exc).__name__}: {str(exc)[:400]}",
                 level="error", status="error")
        raise