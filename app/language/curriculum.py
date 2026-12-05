#!/usr/bin/env python3
"""AI Content Platform — Language Learning Studio: Curriculum Generation.

Generates 100-day language learning curricula with progressive lessons
covering vocabulary, grammar, pronunciation, and more.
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


class CurriculumGenerator:
    """Generates 100-day language learning curricula."""

    CATEGORIES = [
        "vocabulary", "grammar", "pronunciation", "listening",
        "speaking", "conversation", "quiz", "revision"
    ]

    def __init__(self):
        pass

    def create_course(self, target_language: str, explanation_language: str = "en",
                      start_level: str = "A1", target_level: str = "A2",
                      duration_days: int = 100, shorts_per_day: int = 5,
                      channel_id: Optional[int] = None) -> LanguageCourse:
        """Create a new language learning course.

        Args:
            target_language: Language to learn (e.g., 'German')
            explanation_language: Language of explanations (e.g., 'English')
            start_level: Starting CEFR level
            target_level: Target CEFR level
            duration_days: Number of days
            shorts_per_day: Shorts per day
            channel_id: YouTube channel ID

        Returns:
            Created LanguageCourse instance
        """
        config = {
            "target_language": target_language,
            "explanation_language": explanation_language,
            "start_level": start_level,
            "target_level": target_level,
            "duration_days": duration_days,
            "shorts_per_day": shorts_per_day,
        }

        course = LanguageCourse(
            target_language=target_language,
            explanation_language=explanation_language,
            start_level=start_level,
            target_level=target_level,
            duration_days=duration_days,
            shorts_per_day=shorts_per_day,
            channel_id=channel_id,
            status="pending",
            config=config,
        )
        course.save()
        logger.info(f"Created language course: {target_language} ({start_level}→{target_level})")
        return course

    def generate_curriculum(self, course_id: int) -> Dict[str, Any]:
        """Generate a complete curriculum for a course.

        Args:
            course_id: Course ID

        Returns:
            Dictionary with curriculum data
        """
        course = LanguageCourse.get(course_id)
        if not course:
            raise ValueError(f"Course {course_id} not found")

        course.status = "active"
        course.save()

        logger.info(
            f"Generating curriculum for course {course_id}: "
            f"{course.target_language} ({course.start_level}→{course.target_level})"
        )

        # Generate curriculum using AI
        prompt = self._build_curriculum_prompt(course)
        curriculum_data = self._call_ai(prompt)

        # Create lessons
        lessons = []
        day_plans = curriculum_data.get("days", [])

        for day_plan in day_plans:
            day_number = day_plan.get("day", len(lessons) // course.shorts_per_day + 1)
            topics = day_plan.get("topics", [])

            for i, topic_info in enumerate(topics):
                lesson = Lesson(
                    course_id=course_id,
                    day_number=day_number,
                    video_number=i + 1,
                    topic=topic_info.get("topic", ""),
                    category=topic_info.get("category", "vocabulary"),
                    script="",
                    status="pending",
                )
                lesson.save()
                lessons.append(lesson)

        logger.info(f"Generated {len(lessons)} lessons for course {course_id}")
        return {
            "total_lessons": len(lessons),
            "total_days": len(day_plans),
            "lessons": [l.to_dict() for l in lessons],
        }

    def _build_curriculum_prompt(self, course: LanguageCourse) -> str:
        """Build curriculum generation prompt."""
        return f"""Create a {course.duration_days}-day learning plan for {course.target_language}.

Starting level: {course.start_level}
Target level: {course.target_level}
Explanation language: {course.explanation_language}
Shorts per day: {course.shorts_per_day}

Each day should have {course.shorts_per_day} short lessons covering:
- Vocabulary (new words and phrases)
- Grammar (rules and structures)
- Pronunciation (sounds and intonation)
- Listening (comprehension exercises)
- Speaking (practice conversations)
- Conversation (real-life dialogues)
- Quiz (review and testing)
- Revision (recap of previous lessons)

Progress gradually from {course.start_level} to {course.target_level} level.

Return a JSON object with:
- "days": Array of day objects, each with:
  - "day": Day number
  - "topics": Array of {course.shorts_per_day} topic objects, each with:
    - "topic": Lesson topic name
    - "category": One of vocabulary, grammar, pronunciation, listening, speaking, conversation, quiz, revision

Return ONLY valid JSON."""

    def _call_ai(self, prompt: str) -> Dict[str, Any]:
        """Call AI for curriculum generation."""
        try:
            from pipeline import compat_json, load_config
            cfg = load_config()
            return compat_json("gemini", cfg, prompt)
        except Exception as e:
            logger.error(f"AI curriculum generation failed: {e}")
            return self._generate_fallback_curriculum()

    def _generate_fallback_curriculum(self) -> Dict[str, Any]:
        """Generate a simple fallback curriculum."""
        days = []
        for day in range(1, 101):
            topics = []
            for i in range(5):
                category = self.CATEGORIES[i % len(self.CATEGORIES)]
                topics.append({
                    "topic": f"Day {day} - {category.title()} Lesson {i+1}",
                    "category": category,
                })
            days.append({"day": day, "topics": topics})
        return {"days": days}

    def get_course_progress(self, course_id: int) -> Dict[str, Any]:
        """Get course generation progress.

        Args:
            course_id: Course ID

        Returns:
            Progress statistics
        """
        course = LanguageCourse.get(course_id)
        if not course:
            return {"error": "Course not found"}

        lessons = Lesson.list_by_course(course_id)
        total = len(lessons)
        completed = sum(1 for l in lessons if l.status == "completed")
        published = sum(1 for l in lessons if l.published)

        # Count days
        days = set(l.day_number for l in lessons)
        completed_days = set()
        for day in days:
            day_lessons = [l for l in lessons if l.day_number == day]
            if all(l.status == "completed" for l in day_lessons):
                completed_days.add(day)

        return {
            "course": course.to_dict(),
            "total_lessons": total,
            "completed_lessons": completed,
            "published_lessons": published,
            "total_days": len(days),
            "completed_days": len(completed_days),
            "progress": (completed / total * 100) if total > 0 else 0,
        }

    def list_courses(self) -> List[Dict[str, Any]]:
        """List all language courses."""
        courses = LanguageCourse.list_all()
        result = []
        for course in courses:
            progress = self.get_course_progress(course.id)
            result.append({
                **course.to_dict(),
                "progress": progress.get("progress", 0),
                "total_lessons": progress.get("total_lessons", 0),
                "completed_lessons": progress.get("completed_lessons", 0),
            })
        return result
