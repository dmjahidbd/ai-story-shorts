#!/usr/bin/env python3
"""AI Content Platform — Language Learning Studio: Scheduler.

Manages daily lesson publishing schedules for language courses.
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

from models import LanguageCourse, Lesson

logger = logging.getLogger(__name__)


class LessonScheduler:
    """Schedules and publishes daily language lessons."""

    def __init__(self):
        pass

    def publish_day(self, course_id: int, day_number: int) -> Dict[str, Any]:
        """Publish all lessons for a specific day.

        Args:
            course_id: Course ID
            day_number: Day number

        Returns:
            Publishing results
        """
        course = LanguageCourse.get(course_id)
        if not course:
            raise ValueError(f"Course {course_id} not found")

        lessons = Lesson.list_by_course(course_id)
        day_lessons = [l for l in lessons if l.day_number == day_number]

        published = 0
        failed = 0
        errors = []

        for lesson in day_lessons:
            if lesson.published:
                published += 1
                continue
            if lesson.status != "completed":
                errors.append({
                    "lesson_id": lesson.id,
                    "error": "Lesson not completed",
                })
                failed += 1
                continue

            try:
                # In a real implementation, this would upload to YouTube
                lesson.published = 1
                lesson.save()
                published += 1
                logger.info(f"Published lesson {lesson.id}: {lesson.topic}")
            except Exception as e:
                failed += 1
                errors.append({
                    "lesson_id": lesson.id,
                    "error": str(e),
                })
                logger.error(f"Failed to publish lesson {lesson.id}: {e}")

        return {
            "day": day_number,
            "total": len(day_lessons),
            "published": published,
            "failed": failed,
            "errors": errors,
        }

    def generate_and_publish_day(self, course_id: int, day_number: int) -> Dict[str, Any]:
        """Generate and publish all lessons for a day.

        Args:
            course_id: Course ID
            day_number: Day number

        Returns:
            Combined results
        """
        # Generate lesson scripts
        from language.lesson import LessonGenerator
        lg = LessonGenerator()
        script_result = lg.generate_day_lessons(course_id, day_number)

        # Generate videos
        from language.video_gen import LessonVideoGenerator
        vlg = LessonVideoGenerator()
        video_result = vlg.generate_day_videos(course_id, day_number)

        # Publish
        publish_result = self.publish_day(course_id, day_number)

        return {
            "day": day_number,
            "scripts": script_result,
            "videos": video_result,
            "publishing": publish_result,
        }

    def get_upcoming_days(self, course_id: int, days_ahead: int = 7) -> Dict[str, Any]:
        """Get upcoming days that need to be generated/published.

        Args:
            course_id: Course ID
            days_ahead: Number of days to check

        Returns:
            Dictionary with upcoming days
        """
        course = LanguageCourse.get(course_id)
        if not course:
            raise ValueError(f"Course {course_id} not found")

        lessons = Lesson.list_by_course(course_id)
        days = set(l.day_number for l in lessons)

        upcoming = []
        for day in range(1, days_ahead + 1):
            if day in days:
                day_lessons = [l for l in lessons if l.day_number == day]
                completed = sum(1 for l in day_lessons if l.status == "completed")
                published = sum(1 for l in day_lessons if l.published)
                upcoming.append({
                    "day": day,
                    "total": len(day_lessons),
                    "completed": completed,
                    "published": published,
                    "ready": completed == len(day_lessons) and published == 0,
                })

        return {
            "course_id": course_id,
            "upcoming_days": upcoming,
        }
