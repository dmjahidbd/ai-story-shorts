#!/usr/bin/env python3
"""AI Content Platform — Language Learning Studio: Lesson Generation.

Generates educational lesson scripts with vocabulary, translation,
and pronunciation guidance.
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


class LessonGenerator:
    """Generates lesson scripts for language learning."""

    def __init__(self):
        pass

    def generate_lesson_script(self, lesson_id: int) -> Dict[str, Any]:
        """Generate a script for a lesson.

        Args:
            lesson_id: Lesson ID

        Returns:
            Dictionary with lesson script data
        """
        lesson = Lesson.get(lesson_id)
        if not lesson:
            raise ValueError(f"Lesson {lesson_id} not found")

        course = LanguageCourse.get(lesson.course_id)
        if not course:
            raise ValueError(f"Course {lesson.course_id} not found")

        lesson.status = "processing"
        lesson.save()

        prompt = self._build_lesson_prompt(lesson, course)
        script_data = self._call_ai(prompt)

        lesson.script = json.dumps(script_data)
        lesson.status = "completed"
        lesson.save()

        logger.info(f"Generated script for lesson {lesson_id}: {lesson.topic}")
        return script_data

    def generate_day_lessons(self, course_id: int, day_number: int) -> Dict[str, Any]:
        """Generate scripts for all lessons in a day.

        Args:
            course_id: Course ID
            day_number: Day number

        Returns:
            Progress statistics
        """
        lessons = Lesson.list_by_course(course_id)
        day_lessons = [l for l in lessons if l.day_number == day_number]

        completed = 0
        failed = 0
        for lesson in day_lessons:
            if lesson.status == "completed" and lesson.script:
                completed += 1
                continue
            try:
                self.generate_lesson_script(lesson.id)
                completed += 1
            except Exception as e:
                lesson.status = "failed"
                lesson.save()
                failed += 1
                logger.error(f"Failed to generate lesson {lesson.id}: {e}")

        return {
            "day": day_number,
            "total": len(day_lessons),
            "completed": completed,
            "failed": failed,
        }

    def _build_lesson_prompt(self, lesson: Lesson, course: LanguageCourse) -> str:
        """Build lesson script generation prompt."""
        return f"""Create a language learning lesson script.

Target language: {course.target_language}
Explanation language: {course.explanation_language}
Level: {course.start_level}
Topic: {lesson.topic}
Category: {lesson.category}

Generate a script for a 60-second educational Short video.

Return a JSON object with:
- "title": Lesson title in {course.explanation_language}
- "script": The full video script with narration
- "vocabulary": Array of new words with translations and pronunciation
- "example_sentences": Array of example sentences with translations
- "pronunciation_tips": Key pronunciation guidance
- "quiz_question": A quick quiz question with answer

The script should be engaging, clear, and educational.
Use the target language for vocabulary and examples.
Use the explanation language for instructions and explanations."""

    def _call_ai(self, prompt: str) -> Dict[str, Any]:
        """Call AI for lesson generation."""
        try:
            from pipeline import compat_json, load_config
            cfg = load_config()
            return compat_json("gemini", cfg, prompt)
        except Exception as e:
            logger.error(f"AI lesson generation failed: {e}")
            return {
                "title": "Lesson",
                "script": "Lesson content could not be generated.",
                "vocabulary": [],
                "example_sentences": [],
                "pronunciation_tips": "",
                "quiz_question": "",
            }
