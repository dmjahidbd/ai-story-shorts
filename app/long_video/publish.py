#!/usr/bin/env python3
"""AI Content Platform — Long Video Studio: YouTube Publishing.

Uploads long-form videos to YouTube with generated metadata.
Reuses existing YouTube upload infrastructure.
"""
import json
import logging
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

# Add parent dir to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent))

from models import Project, FinalVideo, Story

logger = logging.getLogger(__name__)


class Publisher:
    """Publishes long-form videos to YouTube."""

    def __init__(self):
        pass

    def upload_to_youtube(self, project_id: int,
                           privacy_status: str = "public",
                           channel_id: Optional[str] = None) -> Dict[str, Any]:
        """Upload a project's final video to YouTube.

        Args:
            project_id: Project ID
            privacy_status: 'public', 'private', or 'unlisted'
            channel_id: Optional YouTube channel ID

        Returns:
            Dictionary with upload result
        """
        project = Project.get(project_id)
        if not project:
            raise ValueError(f"Project {project_id} not found")

        final_videos = FinalVideo.list_by_project(project_id)
        if not final_videos:
            raise ValueError("No final video found")

        final_video = final_videos[0]
        video_path = final_video.file_path

        if not video_path or not Path(video_path).exists():
            raise ValueError(f"Video file not found: {video_path}")

        # Generate metadata
        story = Story.get_by_project(project_id)
        metadata = self._generate_metadata(project, story)

        # Update video status
        final_video.youtube_upload_status = "uploading"
        final_video.save()

        logger.info(f"Uploading video to YouTube: {video_path}")

        try:
            from youtube import upload_video
            result = upload_video(
                video_path=video_path,
                title=metadata["title"],
                description=metadata["description"],
                tags=metadata["tags"],
                thumbnail_path=final_video.thumbnail_path,
                privacy_status=privacy_status,
            )

            # Update final video record
            final_video.youtube_video_id = result.get("video_id")
            final_video.youtube_upload_status = "completed"
            final_video.status = "uploaded"
            final_video.save()

            # Update project status
            project.status = "completed"
            project.save()

            logger.info(f"Video uploaded successfully: {result.get('video_id')}")
            return {
                "ok": True,
                "video_id": result.get("video_id"),
                "url": f"https://youtube.com/watch?v={result.get('video_id')}",
                "title": metadata["title"],
            }

        except Exception as e:
            final_video.youtube_upload_status = "failed"
            final_video.save()
            logger.error(f"YouTube upload failed: {e}")
            return {"error": str(e)}

    def _generate_metadata(self, project: Project,
                            story: Optional[Story]) -> Dict[str, Any]:
        """Generate video metadata using AI.

        Args:
            project: Project instance
            story: Story instance

        Returns:
            Dictionary with title, description, tags
        """
        title = project.title or "Untitled Video"
        genre = project.config.get("genre", "story")
        language = project.config.get("language", "en")

        # Generate title and description using AI
        prompt = f"""Generate YouTube metadata for this video.

Title: {title}
Genre: {genre}
Language: {language}

Story summary:
{story.content[:1000] if story else "No summary available"}

Return a JSON object with:
- "title": Catchy YouTube title (under 100 characters)
- "description": Video description (2-3 paragraphs)
- "tags": Array of 10-15 relevant tags
- "hashtags": Array of 3-5 hashtags"""

        try:
            from pipeline import compat_json, load_config
            cfg = load_config()
            result = compat_json("gemini", cfg, prompt)
            return {
                "title": result.get("title", title),
                "description": result.get("description", ""),
                "tags": result.get("tags", [genre, "story", "ai-generated"]),
                "hashtags": result.get("hashtags", ["#story", "#ai"]),
            }
        except Exception as e:
            logger.warning(f"Metadata generation failed: {e}")
            return {
                "title": title,
                "description": f"{genre} video: {title}",
                "tags": [genre, "story", "ai-generated", language],
                "hashtags": ["#story", "#ai"],
            }

    def schedule_upload(self, project_id: int,
                         scheduled_time: str,
                         privacy_status: str = "private") -> Dict[str, Any]:
        """Schedule a video for future upload.

        Args:
            project_id: Project ID
            scheduled_time: ISO timestamp for upload
            privacy_status: Initial privacy status

        Returns:
            Dictionary with scheduling result
        """
        from models import Schedule

        schedule = Schedule(
            module="long_video",
            cron_expression=scheduled_time,
            next_run=scheduled_time,
            enabled=1,
        )
        schedule.save()

        return {
            "ok": True,
            "scheduled_time": scheduled_time,
            "schedule_id": schedule.id,
        }

    def get_upload_status(self, project_id: int) -> Dict[str, Any]:
        """Get upload status for a project.

        Args:
            project_id: Project ID

        Returns:
            Dictionary with upload status
        """
        final_videos = FinalVideo.list_by_project(project_id)
        if not final_videos:
            return {"status": "no_video"}

        final_video = final_videos[0]
        return {
            "status": final_video.youtube_upload_status or "pending",
            "video_id": final_video.youtube_video_id,
            "url": f"https://youtube.com/watch?v={final_video.youtube_video_id}"
                   if final_video.youtube_video_id else None,
        }
