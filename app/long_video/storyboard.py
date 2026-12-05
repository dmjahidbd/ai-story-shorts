#!/usr/bin/env python3
"""AI Content Platform — Long Video Studio: Storyboard Generation.

Divides stories into chapters, scenes, dialogue segments, and narration
segments with per-scene metadata for video generation.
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

from models import Chapter, Scene, Story, Character, Project

logger = logging.getLogger(__name__)


class StoryboardGenerator:
    """Generates storyboards from stories with chapters, scenes, and metadata."""

    def __init__(self):
        pass

    def generate_storyboard(self, project_id: int,
                             num_scenes: Optional[int] = None) -> Dict[str, Any]:
        """Generate a complete storyboard for a project.

        Args:
            project_id: Project ID
            num_scenes: Target number of scenes (optional, auto-calculated if None)

        Returns:
            Dictionary with chapters and scenes
        """
        project = Project.get(project_id)
        if not project:
            raise ValueError(f"Project {project_id} not found")

        story = Story.get_by_project(project_id)
        if not story:
            raise ValueError(f"No story found for project {project_id}")

        # Get characters for reference
        characters = Character.list_by_project(project_id)
        character_names = [c.name for c in characters]

        # Calculate target scenes
        if num_scenes is None:
            duration_minutes = project.config.get("duration_minutes", 30)
            num_scenes = duration_minutes * 3  # ~3 scenes per minute

        logger.info(f"Generating storyboard for project {project_id}: {num_scenes} scenes...")

        # Step 1: Generate chapters
        chapters = self._generate_chapters(story, num_scenes)

        # Step 2: Generate scenes for each chapter
        all_scenes = []
        scene_number = 0

        for chapter_data in chapters:
            chapter_scenes = self._generate_scenes_for_chapter(
                story, chapter_data, characters, character_names,
                scene_number, num_scenes // len(chapters)
            )
            all_scenes.extend(chapter_scenes)
            scene_number += len(chapter_scenes)

        # Link scenes together
        for i in range(len(all_scenes) - 1):
            all_scenes[i].next_scene_id = all_scenes[i + 1].id
            all_scenes[i].save()
            all_scenes[i + 1].previous_scene_id = all_scenes[i].id
            all_scenes[i + 1].save()

        # Save storyboard to file
        project_dir = Path(__file__).parent.parent.parent / "output" / "long_video" / str(project_id)
        storyboard_file = project_dir / "storyboard.json"
        storyboard_data = {
            "project_id": project_id,
            "story_id": story.id,
            "total_chapters": len(chapters),
            "total_scenes": len(all_scenes),
            "chapters": [c.to_dict() for c in chapters],
            "scenes": [s.to_dict() for s in all_scenes],
            "generated_at": datetime.now().isoformat(),
        }
        storyboard_file.write_text(json.dumps(storyboard_data, indent=2))

        logger.info(
            f"Storyboard generated: {len(chapters)} chapters, "
            f"{len(all_scenes)} scenes for project {project_id}"
        )

        return {
            "chapters": chapters,
            "scenes": all_scenes,
            "total_chapters": len(chapters),
            "total_scenes": len(all_scenes),
        }

    def _generate_chapters(self, story: Story, target_scenes: int) -> List[Chapter]:
        """Generate chapters from story using AI."""
        prompt = f"""Divide this story into logical chapters. The story will be broken down into approximately {target_scenes} scenes total.

Story title: {story.content[:200] if len(story.content) > 200 else story.content}

Story excerpt:
{story.content[:8000]}

Return a JSON object with:
- "chapters": Array of chapter objects, each with:
  - "title": Chapter title
  - "summary": Brief summary of this chapter
  - "scene_count": Number of scenes in this chapter

Ensure chapters flow logically and cover the entire story."""

        try:
            from pipeline import compat_json, load_config
            cfg = load_config()
            result = compat_json("gemini", cfg, prompt)

            chapters_data = result.get("chapters", [])
            saved_chapters = []

            for i, chapter_data in enumerate(chapters_data):
                chapter = Chapter(
                    story_id=story.id,
                    title=chapter_data.get("title", f"Chapter {i + 1}"),
                    chapter_order=i + 1,
                    summary=chapter_data.get("summary", ""),
                )
                chapter.save()
                saved_chapters.append(chapter)

            return saved_chapters

        except Exception as e:
            logger.error(f"Chapter generation failed: {e}")
            # Fallback: single chapter
            chapter = Chapter(
                story_id=story.id,
                title="Full Story",
                chapter_order=1,
                summary=story.content[:500] if len(story.content) > 500 else story.content,
            )
            chapter.save()
            return [chapter]

    def _generate_scenes_for_chapter(self, story: Story, chapter: Chapter,
                                      characters: List[Character],
                                      character_names: List[str],
                                      start_number: int,
                                      target_scenes: int) -> List[Scene]:
        """Generate scenes for a chapter using AI."""
        prompt = f"""Break this chapter into {target_scenes} detailed scenes for a video.

Chapter: {chapter.title}
Summary: {chapter.summary}

Available characters: {', '.join(character_names) if character_names else 'None specified'}

For each scene, provide:
- scene_number: Sequential number
- dialogue: Character dialogue in this scene (or empty if narration only)
- narration: Narration text for this scene
- characters: Array of character names present in this scene
- location: Where the scene takes place
- visual_prompt: Detailed visual description for image generation
- audio_requirements: Sound effects, music mood
- estimated_duration: Estimated duration in seconds

Story context:
{story.content[:10000]}

Return a JSON array of scene objects."""

        scenes = []
        try:
            from pipeline import compat_json, load_config
            cfg = load_config()
            result = compat_json("gemini", cfg, prompt)

            if isinstance(result, list):
                scenes_data = result
            elif isinstance(result, dict):
                scenes_data = result.get("scenes", [])
            else:
                scenes_data = []

            for scene_data in scenes_data:
                scene_number = start_number + scenes_data.index(scene_data) + 1

                # Get character IDs
                char_names_in_scene = scene_data.get("characters", [])
                char_ids = []
                for char in characters:
                    if char.name in char_names_in_scene:
                        char_ids.append(char.id)

                scene = Scene(
                    chapter_id=chapter.id,
                    story_id=story.id,
                    scene_number=scene_number,
                    dialogue=scene_data.get("dialogue", ""),
                    narration=scene_data.get("narration", ""),
                    characters=json.dumps(char_ids),
                    location=scene_data.get("location", ""),
                    visual_prompt=scene_data.get("visual_prompt", ""),
                    audio_requirements=scene_data.get("audio_requirements", ""),
                    estimated_duration=scene_data.get("estimated_duration", 30),
                    status="pending",
                    generation_prompt=json.dumps(scene_data),
                )
                scene.save()
                scenes.append(scene)

        except Exception as e:
            logger.error(f"Scene generation failed: {e}")
            # Fallback: create a single scene with the chapter summary
            scene = Scene(
                chapter_id=chapter.id,
                story_id=story.id,
                scene_number=start_number + 1,
                dialogue="",
                narration=chapter.summary,
                characters="[]",
                location="",
                visual_prompt="Scene from the story",
                audio_requirements="Narration with background music",
                estimated_duration=60,
                status="pending",
            )
            scene.save()
            scenes.append(scene)

        return scenes

    def get_storyboard(self, project_id: int) -> Dict[str, Any]:
        """Get the storyboard for a project.

        Args:
            project_id: Project ID

        Returns:
            Dictionary with chapters and scenes
        """
        story = Story.get_by_project(project_id)
        if not story:
            return {"chapters": [], "scenes": []}

        chapters = Chapter.list_by_story(story.id)
        scenes = Scene.list_by_story(story.id)

        return {
            "project_id": project_id,
            "story_id": story.id,
            "chapters": [c.to_dict() for c in chapters],
            "scenes": [s.to_dict() for s in scenes],
            "total_chapters": len(chapters),
            "total_scenes": len(scenes),
        }

    def get_scene(self, scene_id: int) -> Optional[Dict[str, Any]]:
        """Get a specific scene.

        Args:
            scene_id: Scene ID

        Returns:
            Scene dictionary or None
        """
        scene = Scene.get(scene_id)
        if not scene:
            return None
        return scene.to_dict()

    def update_scene(self, scene_id: int, updates: Dict[str, Any]) -> Optional[Scene]:
        """Update a scene's data.

        Args:
            scene_id: Scene ID
            updates: Dictionary of fields to update

        Returns:
            Updated Scene instance or None
        """
        scene = Scene.get(scene_id)
        if not scene:
            return None

        for key, value in updates.items():
            if hasattr(scene, key):
                setattr(scene, key, value)

        scene.save()
        return scene

    def regenerate_scene(self, scene_id: int) -> bool:
        """Mark a scene for regeneration.

        Args:
            scene_id: Scene ID

        Returns:
            True if marked for regeneration
        """
        scene = Scene.get(scene_id)
        if not scene:
            return False

        scene.status = "pending"
        scene.save()
        logger.info(f"Scene {scene_id} marked for regeneration")
        return True

    def get_scene_progress(self, project_id: int) -> Dict[str, Any]:
        """Get scene generation progress for a project.

        Args:
            project_id: Project ID

        Returns:
            Progress statistics
        """
        story = Story.get_by_project(project_id)
        if not story:
            return {
                "total": 0,
                "pending": 0,
                "processing": 0,
                "completed": 0,
                "failed": 0,
                "progress": 0,
            }

        scenes = Scene.list_by_story(story.id)
        total = len(scenes)
        pending = sum(1 for s in scenes if s.status == "pending")
        processing = sum(1 for s in scenes if s.status == "processing")
        completed = sum(1 for s in scenes if s.status == "completed")
        failed = sum(1 for s in scenes if s.status == "failed")

        progress = (completed / total * 100) if total > 0 else 0

        return {
            "total": total,
            "pending": pending,
            "processing": processing,
            "completed": completed,
            "failed": failed,
            "progress": progress,
        }

    def delete_storyboard(self, project_id: int) -> bool:
        """Delete all chapters and scenes for a project.

        Args:
            project_id: Project ID

        Returns:
            True if deleted successfully
        """
        from db import execute

        story = Story.get_by_project(project_id)
        if not story:
            return False

        try:
            # Delete scenes first (foreign key constraint)
            execute("DELETE FROM scenes WHERE story_id = :story_id", {"story_id": story.id})
            # Delete chapters
            execute("DELETE FROM chapters WHERE story_id = :story_id", {"story_id": story.id})
            logger.info(f"Deleted storyboard for project {project_id}")
            return True
        except Exception as e:
            logger.error(f"Failed to delete storyboard: {e}")
            return False
