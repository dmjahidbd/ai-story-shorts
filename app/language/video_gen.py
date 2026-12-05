#!/usr/bin/env python3
"""AI Content Platform — Language Learning Studio: Video Generation.

Generates lesson videos with dual-language subtitles and narration.
Reuses the Shorts pipeline infrastructure.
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

from models import LanguageCourse, Lesson

logger = logging.getLogger(__name__)


class LessonVideoGenerator:
    """Generates videos for language learning lessons."""

    def __init__(self):
        pass

    def generate_lesson_video(self, lesson_id: int) -> Dict[str, Any]:
        """Generate a video for a lesson.

        Args:
            lesson_id: Lesson ID

        Returns:
            Dictionary with video generation result
        """
        lesson = Lesson.get(lesson_id)
        if not lesson:
            raise ValueError(f"Lesson {lesson_id} not found")

        course = LanguageCourse.get(lesson.course_id)
        if not course:
            raise ValueError(f"Course {lesson.course_id} not found")

        if not lesson.script:
            raise ValueError("Lesson script not generated yet")

        lesson.status = "processing"
        lesson.save()

        script_data = json.loads(lesson.script)
        narration = script_data.get("script", "")

        # Generate voice narration
        audio_path = self._generate_narration(narration, course, lesson_id)

        # Generate visual assets
        image_path = self._generate_image(script_data, course, lesson_id)

        # Render video using Shorts pipeline
        video_path = self._render_video(
            image_path, audio_path, lesson_id, course
        )

        if video_path:
            lesson.status = "completed"
            lesson.save()
            logger.info(f"Generated video for lesson {lesson_id}")
            return {"ok": True, "video_path": video_path}
        else:
            lesson.status = "failed"
            lesson.save()
            return {"error": "Video generation failed"}

    def generate_day_videos(self, course_id: int, day_number: int) -> Dict[str, Any]:
        """Generate videos for all lessons in a day.

        Args:
            course_id: Course ID
            day_number: Day number

        Returns:
            Progress statistics
        """
        from models import Lesson
        lessons = Lesson.list_by_course(course_id)
        day_lessons = [l for l in lessons if l.day_number == day_number]

        completed = 0
        failed = 0
        for lesson in day_lessons:
            if lesson.status == "completed":
                completed += 1
                continue
            try:
                self.generate_lesson_video(lesson.id)
                completed += 1
            except Exception as e:
                lesson.status = "failed"
                lesson.save()
                failed += 1
                logger.error(f"Failed to generate video for lesson {lesson.id}: {e}")

        return {
            "day": day_number,
            "total": len(day_lessons),
            "completed": completed,
            "failed": failed,
        }

    def _generate_narration(self, text: str, course: LanguageCourse,
                             lesson_id: int) -> Optional[str]:
        """Generate narration audio."""
        output_dir = Path(__file__).parent.parent.parent / "output" / "language"
        output_dir.mkdir(parents=True, exist_ok=True)
        audio_path = str(output_dir / f"lesson_{lesson_id}_audio.mp3")

        try:
            import subprocess
            # Use target language voice
            voice = self._get_voice_for_language(course.target_language)
            subprocess.run(
                ["edge-tts", "--voice", voice, "--text", text,
                 "--write-media", audio_path],
                check=True, capture_output=True, timeout=120
            )
            return audio_path
        except Exception as e:
            logger.warning(f"Narration generation failed: {e}")
            return None

    def _get_voice_for_language(self, language: str) -> str:
        """Get edge-tts voice for a language."""
        voice_map = {
            "german": "de-DE-AnnaNeural",
            "french": "fr-FR-DeniseNeural",
            "spanish": "es-ES-ElviraNeural",
            "italian": "it-IT-ElsaNeural",
            "japanese": "ja-JP-NanamiNeural",
            "korean": "ko-KR-SunHiNeural",
            "chinese": "zh-CN-XiaoxiaoNeural",
            "arabic": "ar-SA-HamedNeural",
            "english": "en-US-JennyNeural",
            "portuguese": "pt-BR-FranciscaNeural",
            "romanian": "ro-RO-AlinaNeural",
            "turkish": "tr-TR-EmelNeural",
            "russian": "ru-RU-SvetlanaNeural",
        }
        lang_lower = language.lower()
        for key, voice in voice_map.items():
            if key in lang_lower:
                return voice
        return "en-US-JennyNeural"

    def _generate_image(self, script_data: Dict[str, Any],
                         course: LanguageCourse,
                         lesson_id: int) -> Optional[str]:
        """Generate visual for a lesson."""
        output_dir = Path(__file__).parent.parent.parent / "output" / "language"
        output_dir.mkdir(parents=True, exist_ok=True)
        image_path = str(output_dir / f"lesson_{lesson_id}_image.png")

        try:
            from pipeline import pollinations_image
            title = script_data.get("title", lesson_id)
            prompt = f"Educational language learning video thumbnail: {title}, clean design, text overlay, bright colors"
            result = pollinations_image(prompt, width=1080, height=1920)
            if result:
                import urllib.request
                urllib.request.urlretrieve(result, image_path)
                return image_path
        except Exception as e:
            logger.warning(f"Image generation failed: {e}")
        return None

    def _render_video(self, image_path: Optional[str],
                       audio_path: Optional[str],
                       lesson_id: int,
                       course: LanguageCourse) -> Optional[str]:
        """Render the final lesson video."""
        output_dir = Path(__file__).parent.parent.parent / "output" / "language"
        output_dir.mkdir(parents=True, exist_ok=True)
        video_path = str(output_dir / f"lesson_{lesson_id}.mp4")

        try:
            import subprocess

            if image_path and audio_path:
                cmd = [
                    "ffmpeg", "-y", "-loop", "1",
                    "-i", image_path,
                    "-i", audio_path,
                    "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-s", "1080x1920",
                    "-c:a", "aac", "-b:a", "128k",
                    "-shortest", video_path,
                ]
            elif audio_path:
                cmd = [
                    "ffmpeg", "-y",
                    "-f", "lavfi", "-i", "color=c=blue:s=1080x1920",
                    "-i", audio_path,
                    "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac",
                    "-shortest", video_path,
                ]
            else:
                return None

            subprocess.run(cmd, check=True, capture_output=True, timeout=300)
            return video_path
        except Exception as e:
            logger.error(f"Video rendering failed: {e}")
            return None
