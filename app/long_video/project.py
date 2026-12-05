#!/usr/bin/env python3
"""AI Content Platform — Long Video Studio: Project Management.

Handles project creation, story generation, and lifecycle management
for long-form video projects (10-60 minutes).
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

from models import Project, Story

logger = logging.getLogger(__name__)

# Output directory for long video projects
OUTPUT_DIR = Path(__file__).parent.parent.parent / "output" / "long_video"


class ProjectManager:
    """Manages long-form video projects from creation to completion."""

    def __init__(self):
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    def create_project(self, topic: str, genre: str = "story", language: str = "en",
                       duration_minutes: int = 30, audience: str = "general",
                       story_style: str = "narrative", narration_style: str = "storyteller",
                       visual_style: str = "cinematic") -> Project:
        """Create a new long video project.

        Args:
            topic: Story topic or title
            genre: Genre (story, mystery, fantasy, historical, etc.)
            language: Content language
            duration_minutes: Target video duration in minutes
            audience: Target audience
            story_style: Story style (narrative, dialogue-heavy, etc.)
            narration_style: Narration voice style
            visual_style: Visual style for generated images

        Returns:
            Created Project instance with ID
        """
        config = {
            "topic": topic,
            "genre": genre,
            "language": language,
            "duration_minutes": duration_minutes,
            "audience": audience,
            "story_style": story_style,
            "narration_style": narration_style,
            "visual_style": visual_style,
            "target_scenes": duration_minutes * 3,  # ~3 scenes per minute
            "created_at": datetime.now().isoformat(),
        }

        project = Project(
            type="long",
            status="pending",
            title=topic,
            description=f"{genre} video, {duration_minutes} minutes, {language}",
            config=config,
        )
        project_id = project.save()

        # Create project output directory
        project_dir = OUTPUT_DIR / str(project_id)
        project_dir.mkdir(parents=True, exist_ok=True)
        for subdir in ["scenes", "characters", "audio", "assets", "final"]:
            (project_dir / subdir).mkdir(parents=True, exist_ok=True)

        logger.info(f"Created long video project {project_id}: {topic}")
        project.id = project_id
        return project

    def generate_story(self, project_id: int) -> Story:
        """Generate a complete story for a project using AI.

        Args:
            project_id: Project ID

        Returns:
            Generated Story instance
        """
        project = Project.get(project_id)
        if not project:
            raise ValueError(f"Project {project_id} not found")

        config = project.config
        topic = config.get("topic", "")
        genre = config.get("genre", "story")
        language = config.get("language", "en")
        duration_minutes = config.get("duration_minutes", 30)
        audience = config.get("audience", "general")
        story_style = config.get("story_style", "narrative")
        narration_style = config.get("narration_style", "storyteller")

        # Update project status
        project.status = "active"
        project.save()

        # Build the prompt for story generation
        prompt = self._build_story_prompt(
            topic=topic,
            genre=genre,
            language=language,
            duration_minutes=duration_minutes,
            audience=audience,
            story_style=story_style,
            narration_style=narration_style,
        )

        # Generate story using AI
        logger.info(f"Generating story for project {project_id}...")
        story_data = self._call_ai_text(prompt)

        # Extract story content
        story_content = self._extract_story_content(story_data)

        # Create story record
        story = Story(
            project_id=project_id,
            content=story_content,
            genre=genre,
            language=language,
            duration_target=duration_minutes * 60,
            status="finalized",
        )
        story.save()

        # Save story to file as well
        project_dir = OUTPUT_DIR / str(project_id)
        story_file = project_dir / "story.json"
        story_file.write_text(json.dumps({
            "content": story_content,
            "genre": genre,
            "language": language,
            "duration_minutes": duration_minutes,
            "generated_at": datetime.now().isoformat(),
        }, indent=2))

        logger.info(f"Story generated for project {project_id}, {len(story_content)} characters")
        return story

    def _build_story_prompt(self, topic: str, genre: str, language: str,
                            duration_minutes: int, audience: str,
                            story_style: str, narration_style: str) -> str:
        """Build a detailed prompt for AI story generation."""
        target_words = duration_minutes * 150  # ~150 words per minute of narration

        return f"""You are a professional storyteller. Write a complete, engaging {genre} story suitable for a {duration_minutes}-minute narrated video.

Topic: {topic}
Target audience: {audience}
Language: {language}
Story style: {story_style}
Narration style: {narration_style}
Target length: approximately {target_words} words

Requirements:
1. The story must have a clear beginning, middle, and end.
2. Introduce characters with distinct personalities and appearances.
3. Include dialogue between characters.
4. Create vivid scenes with clear settings and atmospheres.
5. Maintain logical scene transitions.
6. Build tension and resolve it satisfactorily.
7. Avoid unnecessary repetition.
8. Make the story engaging for video narration.

Format your response as a JSON object with these fields:
- "title": The story title
- "summary": One-paragraph summary
- "content": The full story text with paragraphs separated by double newlines
- "characters": Array of character names mentioned in the story
- "chapters": Array of chapter titles for dividing the story

Return ONLY valid JSON, no markdown formatting."""

    def _call_ai_text(self, prompt: str) -> Dict[str, Any]:
        """Call AI text generation using the existing pipeline."""
        try:
            from pipeline import compat_json, load_config
            cfg = load_config()
            result = compat_json("gemini", cfg, prompt)
            return result
        except Exception as e:
            logger.error(f"AI text generation failed: {e}")
            # Return a minimal fallback story
            return {
                "title": "Untitled Story",
                "summary": "A story could not be generated.",
                "content": "The story generation failed. Please try again.",
                "characters": [],
                "chapters": ["Chapter 1"],
            }

    def _extract_story_content(self, story_data: Dict[str, Any]) -> str:
        """Extract the story content from AI response."""
        if isinstance(story_data, dict):
            return story_data.get("content", str(story_data))
        return str(story_data)

    def get_project(self, project_id: int) -> Optional[Dict[str, Any]]:
        """Get project details with all related data.

        Args:
            project_id: Project ID

        Returns:
            Dictionary with project, story, characters, scenes info
        """
        project = Project.get(project_id)
        if not project:
            return None

        story = Story.get_by_project(project_id)
        characters = []
        scenes = []

        # Get characters
        from models import Character
        chars = Character.list_by_project(project_id)
        characters = [c.to_dict() for c in chars]

        # Get scenes
        from models import Scene
        scene_list = Scene.list_by_story(story.id if story else None)
        scenes = [s.to_dict() for s in scene_list]

        return {
            "project": project.to_dict(),
            "story": story.to_dict() if story else None,
            "characters": characters,
            "scenes": scenes,
            "progress": self._calculate_progress(project_id),
        }

    def _calculate_progress(self, project_id: int) -> Dict[str, Any]:
        """Calculate project generation progress."""
        from models import Scene, GeneratedAsset

        project = Project.get(project_id)
        if not project:
            return {"overall": 0, "story": False, "characters": False, "storyboard": False, "generation": 0}

        story = Story.get_by_project(project_id)
        story_done = story is not None and story.status == "finalized"

        # Check characters
        from models import Character
        chars = Character.list_by_project(project_id)
        characters_done = len(chars) > 0

        # Check storyboard
        scenes = []
        if story:
            scene_list = Scene.list_by_story(story.id)
            scenes = scene_list
        storyboard_done = len(scenes) > 0

        # Calculate generation progress
        total_scenes = len(scenes)
        completed_scenes = sum(1 for s in scenes if s.status == "completed")
        generation_progress = (completed_scenes / total_scenes * 100) if total_scenes > 0 else 0

        # Overall progress
        overall = 0
        if story_done:
            overall += 20
        if characters_done:
            overall += 20
        if storyboard_done:
            overall += 20
        overall += generation_progress * 0.4  # Generation is 40% of total

        return {
            "overall": min(overall, 100),
            "story": story_done,
            "characters": characters_done,
            "storyboard": storyboard_done,
            "generation": generation_progress,
            "total_scenes": total_scenes,
            "completed_scenes": completed_scenes,
        }

    def list_projects(self, status: Optional[str] = None) -> List[Dict[str, Any]]:
        """List all long video projects.

        Args:
            status: Optional status filter

        Returns:
            List of project summaries
        """
        projects = Project.list_all(project_type="long", status=status)
        result = []
        for p in projects:
            progress = self._calculate_progress(p.id)
            result.append({
                **p.to_dict(),
                "progress": progress,
            })
        return result

    def update_project_status(self, project_id: int, status: str) -> bool:
        """Update project status.

        Args:
            project_id: Project ID
            status: New status

        Returns:
            True if updated successfully
        """
        project = Project.get(project_id)
        if not project:
            return False
        project.status = status
        project.save()
        return True
