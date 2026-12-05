#!/usr/bin/env python3
"""AI Content Platform — Long Video Studio: Quality Checks.

Validates video quality before publishing to YouTube.
"""
import json
import logging
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

# Add parent dir to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent))

from models import Project, FinalVideo, Scene, Story

logger = logging.getLogger(__name__)


class QualityChecker:
    """Checks video quality before publishing."""

    def __init__(self):
        pass

    def check_video(self, project_id: int) -> Dict[str, Any]:
        """Run quality checks on a project's final video.

        Args:
            project_id: Project ID

        Returns:
            Dictionary with check results
        """
        project = Project.get(project_id)
        if not project:
            raise ValueError(f"Project {project_id} not found")

        final_videos = FinalVideo.list_by_project(project_id)
        if not final_videos:
            return {
                "passed": False,
                "checks": [],
                "error": "No final video found",
            }

        final_video = final_videos[0]
        video_path = final_video.file_path

        checks = []

        # Check 1: Video file exists
        checks.append({
            "name": "file_exists",
            "passed": Path(video_path).exists() if video_path else False,
            "message": "Video file exists" if video_path and Path(video_path).exists() else "Video file not found",
        })

        # Check 2: Video duration
        if video_path and Path(video_path).exists():
            duration = self._get_video_duration(video_path)
            target_duration = project.config.get("duration_minutes", 30) * 60
            duration_ok = duration is not None and abs(duration - target_duration) < target_duration * 0.3
            checks.append({
                "name": "duration",
                "passed": duration_ok,
                "message": f"Duration: {duration:.0f}s (target: {target_duration}s)" if duration else "Could not determine duration",
            })

        # Check 3: Scene count
        story = Story.get_by_project(project_id)
        if story:
            scenes = Scene.list_by_story(story.id)
            completed_scenes = sum(1 for s in scenes if s.status == "completed")
            total_scenes = len(scenes)
            scene_ok = completed_scenes == total_scenes
            checks.append({
                "name": "scenes_complete",
                "passed": scene_ok,
                "message": f"{completed_scenes}/{total_scenes} scenes completed",
            })

        # Check 4: Thumbnail exists
        thumbnail_path = final_video.thumbnail_path
        thumbnail_ok = thumbnail_path and Path(thumbnail_path).exists()
        checks.append({
            "name": "thumbnail",
            "passed": thumbnail_ok,
            "message": "Thumbnail exists" if thumbnail_ok else "Thumbnail not found",
        })

        # Check 5: Subtitles exist
        subtitle_path = str(Path(video_path).parent / "subtitles.srt") if video_path else None
        subtitle_ok = subtitle_path and Path(subtitle_path).exists()
        checks.append({
            "name": "subtitles",
            "passed": subtitle_ok,
            "message": "Subtitles exist" if subtitle_ok else "Subtitles not found",
        })

        # Overall result
        all_passed = all(c["passed"] for c in checks)

        return {
            "passed": all_passed,
            "checks": checks,
            "video_path": video_path,
            "duration": self._get_video_duration(video_path) if video_path and Path(video_path).exists() else None,
        }

    def _get_video_duration(self, video_path: str) -> Optional[float]:
        """Get video duration using ffprobe."""
        try:
            import subprocess
            result = subprocess.run(
                ["ffprobe", "-v", "quiet", "-show_entries",
                 "format=duration", "-of", "default=noprint_wrappers=1:nokey=1",
                 video_path],
                capture_output=True, text=True, timeout=30
            )
            if result.returncode == 0:
                return float(result.stdout.strip())
        except Exception as e:
            logger.error(f"Failed to get video duration: {e}")
        return None
