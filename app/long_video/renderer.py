#!/usr/bin/env python3
"""AI Content Platform — Long Video Studio: Video Renderer.

Assembles scene clips, audio, and subtitles into the final long-form video
using FFmpeg. Reuses existing FFmpeg infrastructure from pipeline.py.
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

from models import Scene, Story, Project, FinalVideo, GeneratedAsset

logger = logging.getLogger(__name__)

# Output directory for final videos
FINAL_DIR = Path(__file__).parent.parent.parent / "output" / "long_video"


class LongVideoRenderer:
    """Assembles long-form videos from scene clips."""

    def __init__(self):
        pass

    def assemble_video(self, project_id: int,
                        width: int = 1920, height: int = 1080,
                        fps: int = 30) -> Dict[str, Any]:
        """Assemble all scenes into a final video.

        Args:
            project_id: Project ID
            width: Video width
            height: Video height
            fps: Frames per second

        Returns:
            Dictionary with output file paths
        """
        project = Project.get(project_id)
        if not project:
            raise ValueError(f"Project {project_id} not found")

        story = Story.get_by_project(project_id)
        if not story:
            raise ValueError(f"No story found for project {project_id}")

        scenes = Scene.list_by_story(story.id)
        if not scenes:
            raise ValueError("No scenes to assemble")

        project_dir = FINAL_DIR / str(project_id)
        final_dir = project_dir / "final"
        final_dir.mkdir(parents=True, exist_ok=True)

        # Update project status
        project.status = "active"
        project.config["rendering"] = True
        project.save()

        logger.info(f"Assembling video for project {project_id}: {len(scenes)} scenes...")

        # Generate scene clips
        clip_list = []
        subtitle_entries = []
        total_duration = 0

        for scene in scenes:
            clip_info = self._create_scene_clip(
                scene, project_id, width, height, fps
            )
            if clip_info:
                clip_list.append(clip_info["clip_path"])
                subtitle_entries.extend(clip_info.get("subtitles", []))
                total_duration += clip_info.get("duration", 0)

        if not clip_list:
            raise ValueError("No clips generated")

        # Merge clips into final video
        output_path = str(final_dir / "final_video.mp4")
        success = self._merge_clips(clip_list, output_path, width, height, fps)

        if success:
            # Generate subtitles file
            subtitle_path = str(final_dir / "subtitles.srt")
            self._generate_subtitles(subtitle_entries, subtitle_path)

            # Generate thumbnail
            thumbnail_path = str(final_dir / "thumbnail.jpg")
            self._generate_thumbnail(output_path, thumbnail_path)

            # Generate metadata
            metadata = {
                "title": project.title or "Untitled",
                "description": story.content[:500] if story.content else "",
                "duration": total_duration,
                "scenes": len(scenes),
                "resolution": f"{width}x{height}",
                "fps": fps,
            }
            metadata_path = str(final_dir / "metadata.json")
            with open(metadata_path, "w") as f:
                json.dump(metadata, f, indent=2)

            # Save final video record
            final_video = FinalVideo(
                project_id=project_id,
                file_path=output_path,
                duration=total_duration,
                thumbnail_path=thumbnail_path,
                metadata=json.dumps(metadata),
                status="completed",
            )
            final_video.save()

            # Update project status
            project.config["rendering"] = False
            project.save()

            logger.info(f"Video assembled: {output_path}")
            return {
                "video_path": output_path,
                "subtitle_path": subtitle_path,
                "thumbnail_path": thumbnail_path,
                "metadata_path": metadata_path,
                "duration": total_duration,
                "final_video_id": final_video.id,
            }
        else:
            logger.error("Video assembly failed")
            return {"error": "Video assembly failed"}

    def _create_scene_clip(self, scene: Scene, project_id: int,
                            width: int, height: int, fps: int) -> Optional[Dict[str, Any]]:
        """Create a video clip from a scene's assets."""
        project_dir = FINAL_DIR / str(project_id)
        clips_dir = project_dir / "clips"
        clips_dir.mkdir(parents=True, exist_ok=True)

        clip_path = str(clips_dir / f"scene_{scene.scene_number:04d}.mp4")

        # Find scene image
        scene_dir = project_dir / "scenes" / f"scene_{scene.id:04d}"
        image_path = scene_dir / "main.png" if (scene_dir / "main.png").exists() else None

        # Find narration audio
        audio_dir = project_dir / "audio" / f"scene_{scene.id:04d}"
        narration_path = audio_dir / "narration.mp3" if (audio_dir / "narration.mp3").exists() else None

        # Calculate duration
        duration = scene.estimated_duration or 10
        if narration_path:
            duration = self._get_audio_duration(str(narration_path)) or duration

        # Create clip using FFmpeg
        try:
            import subprocess

            if image_path:
                # Image + audio clip
                cmd = [
                    "ffmpeg", "-y", "-loop", "1",
                    "-i", str(image_path),
                    "-t", str(duration),
                    "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-s", f"{width}x{height}",
                    "-r", str(fps),
                ]
                if narration_path:
                    cmd += ["-i", str(narration_path), "-c:a", "aac", "-b:a", "128k"]
                cmd += [clip_path]

                subprocess.run(cmd, check=True, capture_output=True, timeout=300)
            else:
                # Black screen with audio
                cmd = [
                    "ffmpeg", "-y",
                    "-f", "lavfi", "-i", f"color=c=black:s={width}x{height}:d={duration}",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-r", str(fps),
                ]
                if narration_path:
                    cmd += ["-i", str(narration_path), "-c:a", "aac"]
                cmd += [clip_path]

                subprocess.run(cmd, check=True, capture_output=True, timeout=300)

            # Build subtitle entry
            subtitles = []
            if scene.narration:
                subtitles.append({
                    "start": 0,
                    "end": duration,
                    "text": scene.narration[:200],
                })

            return {
                "clip_path": clip_path,
                "duration": duration,
                "subtitles": subtitles,
            }

        except Exception as e:
            logger.error(f"Failed to create clip for scene {scene.id}: {e}")
            return None

    def _merge_clips(self, clip_paths: List[str], output_path: str,
                      width: int, height: int, fps: int) -> bool:
        """Merge multiple clips into one video using FFmpeg."""
        try:
            import subprocess

            # Create concat file
            concat_file = Path(output_path).parent / "concat_list.txt"
            with open(concat_file, "w") as f:
                for clip in clip_paths:
                    f.write(f"file '{clip}'\n")

            cmd = [
                "ffmpeg", "-y",
                "-f", "concat", "-safe", "0",
                "-i", str(concat_file),
                "-c:v", "libx264", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "128k",
                "-s", f"{width}x{height}",
                "-r", str(fps),
                output_path,
            ]

            subprocess.run(cmd, check=True, capture_output=True, timeout=3600)
            concat_file.unlink(missing_ok=True)
            return True

        except Exception as e:
            logger.error(f"Clip merge failed: {e}")
            return False

    def _generate_subtitles(self, entries: List[Dict[str, Any]],
                             output_path: str) -> bool:
        """Generate SRT subtitle file."""
        try:
            with open(output_path, "w", encoding="utf-8") as f:
                time_offset = 0
                for i, entry in enumerate(entries):
                    duration = entry.get("end", 10) - entry.get("start", 0)
                    start_time = self._format_srt_time(time_offset)
                    end_time = self._format_srt_time(time_offset + duration)

                    f.write(f"{i + 1}\n")
                    f.write(f"{start_time} --> {end_time}\n")
                    f.write(f"{entry['text']}\n\n")

                    time_offset += duration

            return True
        except Exception as e:
            logger.error(f"Subtitle generation failed: {e}")
            return False

    def _format_srt_time(self, seconds: float) -> str:
        """Format seconds to SRT time format."""
        hours = int(seconds // 3600)
        minutes = int((seconds % 3600) // 60)
        secs = int(seconds % 60)
        millis = int((seconds % 1) * 1000)
        return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"

    def _generate_thumbnail(self, video_path: str, thumbnail_path: str) -> bool:
        """Generate thumbnail from video."""
        try:
            import subprocess
            subprocess.run(
                ["ffmpeg", "-y", "-i", video_path,
                 "-ss", "00:00:05", "-vframes", "1",
                 "-q:v", "2", thumbnail_path],
                check=True, capture_output=True, timeout=60
            )
            return True
        except Exception as e:
            logger.error(f"Thumbnail generation failed: {e}")
            return False

    def _get_audio_duration(self, audio_path: str) -> Optional[float]:
        """Get audio file duration using ffprobe."""
        try:
            import subprocess
            result = subprocess.run(
                ["ffprobe", "-v", "quiet", "-show_entries",
                 "format=duration", "-of", "default=noprint_wrappers=1:nokey=1",
                 audio_path],
                capture_output=True, text=True, timeout=30
            )
            if result.returncode == 0:
                return float(result.stdout.strip())
        except Exception:
            pass
        return None
