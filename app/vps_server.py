#!/usr/bin/env python3
"""AI Content Platform — VPS Server Configuration.

Full server deployment for VPS cloud execution. Supports running the entire
platform (not just rendering) on a VPS 24/7. Environment-based configuration
separates local development from cloud production.

Usage:
    cd /opt/ai-story-shorts/app
    RENDER_TOKEN=my-secret-token uvicorn vps_server:app --host 0.0.0.0 --port 8000
"""
import os
import sys
import logging
import shutil
import subprocess
from pathlib import Path

# Add app directory to path
sys.path.insert(0, str(Path(__file__).parent))

from fastapi import FastAPI, Header, HTTPException
import secrets

# ---------------------------------------------------------------------------
# VPS Configuration
# ---------------------------------------------------------------------------

# Required environment variables
RENDER_TOKEN = os.environ.get("RENDER_TOKEN", "")
VPS_HOST = os.environ.get("VPS_HOST", "0.0.0.0")
VPS_PORT = int(os.environ.get("VPS_PORT", "8000"))
STUDIO_HOST = os.environ.get("STUDIO_HOST", VPS_HOST)
STUDIO_PORT = int(os.environ.get("STUDIO_PORT", VPS_PORT))

# Optional: password hash for authentication
AUTH_HASH = os.environ.get("STUDIO_AUTH_HASH", "")

# Database path — use absolute path on VPS
DB_PATH = os.environ.get("STUDIO_DB_PATH", str(Path(__file__).parent.parent / "data" / "platform.db"))

# Output directory
OUTPUT_DIR = Path(os.environ.get("STUDIO_OUTPUT_DIR", str(Path(__file__).parent.parent / "output")))

# Logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(str(Path(__file__).parent.parent / "vps_server.log"), maxBytes=5_000_000, backupCount=3),
    ],
)
logger = logging.getLogger("vps_server")

# ---------------------------------------------------------------------------
# Health Check Middleware
# ---------------------------------------------------------------------------

def check_render_auth(authorization: str) -> None:
    """Check Bearer token for render endpoints."""
    if not RENDER_TOKEN:
        raise HTTPException(500, "server has no RENDER_TOKEN set")
    if not secrets.compare_digest(authorization or "", f"Bearer {RENDER_TOKEN}"):
        raise HTTPException(401, "bad token")


# ---------------------------------------------------------------------------
# System Health Checks
# ---------------------------------------------------------------------------

def check_ffmpeg() -> dict:
    """Check FFmpeg availability and capabilities."""
    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    ffprobe = shutil.which("ffprobe") or "ffprobe"
    try:
        ver = subprocess.run([ffmpeg, "-version"], capture_output=True, text=True, timeout=10).stdout[:200]
        has_ass = False
        filters = subprocess.run([ffmpeg, "-hide_banner", "-filters"], capture_output=True, text=True, timeout=10).stdout
        if "ass" in filters:
            has_ass = True
        return {"ok": True, "ffmpeg": ffmpeg, "ffprobe": ffprobe, "version": ver.strip(), "ass": has_ass}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def check_disk() -> dict:
    """Check disk space."""
    try:
        disk = shutil.disk_usage("/")
        return {
            "total_gb": round(disk.total / (1024**3), 2),
            "used_gb": round(disk.used / (1024**3), 2),
            "free_gb": round(disk.free / (1024**3), 2),
            "usage_percent": round((disk.used / disk.total) * 100, 1),
        }
    except Exception as e:
        return {"error": str(e)}


def check_python_packages() -> dict:
    """Check required Python packages."""
    required = ["fastapi", "uvicorn", "edge_tts", "httpx"]
    missing = []
    for pkg in required:
        try:
            __import__(pkg.replace("-", "_"))
        except ImportError:
            missing.append(pkg)
    return {"ok": len(missing) == 0, "missing": missing}


# ---------------------------------------------------------------------------
# VPS-specific endpoints (mounted on /vps/)
# ---------------------------------------------------------------------------

app = FastAPI(title="AI Content Platform — VPS Server")


@app.get("/vps/health")
def vps_health(authorization: str = Header(None)):
    """Full system health check for VPS monitoring."""
    if RENDER_TOKEN and authorization:
        try:
            check_render_auth(authorization)
        except HTTPException:
            pass  # Ignore auth failure for health check

    ffmpeg_info = check_ffmpeg()
    disk_info = check_disk()
    packages = check_python_packages()

    # Check database
    db_ok = False
    db_path = Path(DB_PATH)
    if db_path.exists():
        db_ok = True

    # Check output directory
    output_ok = OUTPUT_DIR.exists()

    return {
        "ok": True,
        "ffmpeg": ffmpeg_info,
        "disk": disk_info,
        "packages": packages,
        "database": {"ok": db_ok, "path": str(db_path)},
        "output": {"ok": output_ok, "path": str(OUTPUT_DIR)},
        "host": VPS_HOST,
        "port": VPS_PORT,
    }


@app.get("/vps/status")
def vps_status():
    """Quick status check."""
    return {
        "ok": True,
        "host": VPS_HOST,
        "port": VPS_PORT,
        "auth_enabled": bool(AUTH_HASH),
        "render_token_set": bool(RENDER_TOKEN),
    }


# ---------------------------------------------------------------------------
# Startup
# ---------------------------------------------------------------------------

@app.on_event("startup")
def vps_startup():
    """Initialize VPS server."""
    logger.info(f"VPS server starting on {VPS_HOST}:{VPS_PORT}")

    # Ensure output directory exists
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    for subdir in ["shorts", "long_video", "language"]:
        (OUTPUT_DIR / subdir).mkdir(parents=True, exist_ok=True)

    # Ensure data directory exists for database
    db_dir = Path(DB_PATH).parent
    db_dir.mkdir(parents=True, exist_ok=True)

    # Initialize database
    try:
        from db import initialize_database
        initialize_database()
        logger.info("Database initialized")
    except Exception as e:
        logger.error(f"Database initialization failed: {e}")

    # Initialize automation defaults
    try:
        from automation import get_automation_manager
        get_automation_manager()
        logger.info("Automation settings initialized")
    except Exception as e:
        logger.error(f"Automation initialization failed: {e}")

    # Check system requirements
    ffmpeg_info = check_ffmpeg()
    if not ffmpeg_info.get("ok"):
        logger.warning(f"FFmpeg not found: {ffmpeg_info.get('error')}")
    else:
        logger.info(f"FFmpeg found: {ffmpeg_info.get('version', 'unknown')}")

    disk_info = check_disk()
    if "free_gb" in disk_info:
        logger.info(f"Disk space: {disk_info['free_gb']} GB free")

    packages = check_python_packages()
    if not packages.get("ok"):
        logger.warning(f"Missing packages: {packages.get('missing', [])}")

    logger.info("VPS server started successfully")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        app,
        host=VPS_HOST,
        port=VPS_PORT,
        proxy_headers=True,
        forwarded_allow_ips="*",
    )
