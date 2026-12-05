#!/usr/bin/env python3
"""AI Content Platform — Long Video Studio: Scene Generation.

Generates visual assets (images) for each scene using AI image providers.
Uses character reference images for visual consistency.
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

from models import Scene, Character, GeneratedAsset, Project, Story

logger = logging.getLogger(__name__)

# Output directory for scene assets
SCENES_DIR = Path(__file__).parent.parent.parent / "output" / "long_video"


class SceneGenerator:
    """Generates visual assets for scenes."""

    def __init__(self):
        pass

    def generate_scene_assets(self, scene_id: int, project_id: int) -> Dict[str, Any]:
        """Generate all visual assets for a single scene.

        Args:
            scene_id: Scene ID
            project_id: Project ID

        Returns:
            Dictionary with generated asset paths
        """
        scene = Scene.get(scene_id)
        if not scene:
            raise ValueError(f"Scene {scene_id} not found")

        project = Project.get(project_id)
        if not project:
            raise ValueError(f"Project {project_id} not found")

        # Update scene status
        scene.status = "processing"
        scene.save()

        project_dir = SCENES_DIR / str(project_id)
        scene_dir = project_dir / "scenes" / f"scene_{scene_id:04d}"
        scene_dir.mkdir(parents=True, exist_ok=True)

        visual_style = project.config.get("visual_style", "cinematic")
        characters = self._get_scene_characters(scene)

        # Generate main scene image
        image_prompt = self._build_scene_image_prompt(scene, characters, visual_style)
        main_image = self._generate_image(image_prompt, scene_dir, "main")

        assets = {
            "main_image": main_image,
            "additional_images": [],
        }

        # Generate additional shots if needed
        if scene.estimated_duration and scene.estimated_duration > 20:
            extra_prompt = self._build_extra_shot_prompt(scene, characters, visual_style)
            extra_image = self._generate_image(extra_prompt, scene_dir, "extra")
            if extra_image:
                assets["additional_images"].append(extra_image)

        # Save assets to database
        if main_image:
            asset = GeneratedAsset(
                scene_id=scene_id,
                asset_type="image",
                file_path=main_image,
                status="completed",
                provider="pollinations",
            )
            asset.save()

        # Update scene status
        scene.status = "completed"
        scene.save()

        logger.info(f"Generated assets for scene {scene_id}")
        return assets

    def generate_all_scene_assets(self, project_id: int) -> Dict[str, Any]:
        """Generate assets for all scenes in a project.

        Args:
            project_id: Project ID

        Returns:
            Progress statistics
        """
        story = Story.get_by_project(project_id)
        if not story:
            raise ValueError(f"No story found for project {project_id}")

        scenes = Scene.list_by_story(story.id)
        total = len(scenes)
        completed = 0
        failed = 0
        errors = []

        for scene in scenes:
            if scene.status == "completed":
                completed += 1
                continue

            try:
                self.generate_scene_assets(scene.id, project_id)
                completed += 1
            except Exception as e:
                scene.status = "failed"
                scene.save()
                failed += 1
                errors.append({"scene_id": scene.id, "error": str(e)})
                logger.error(f"Failed to generate scene {scene.id}: {e}")

        return {
            "total": total,
            "completed": completed,
            "failed": failed,
            "errors": errors,
            "progress": (completed / total * 100) if total > 0 else 0,
        }

    def _get_scene_characters(self, scene: Scene) -> List[Character]:
        """Get characters for a scene."""
        char_ids = []
        if scene.characters:
            try:
                char_ids = json.loads(scene.characters)
            except (json.JSONDecodeError, TypeError):
                pass

        characters = []
        for char_id in char_ids:
            char = Character.get(char_id)
            if char:
                characters.append(char)
        return characters

    def _build_scene_image_prompt(self, scene: Scene, characters: List[Character],
                                    visual_style: str) -> str:
        """Build image generation prompt for a scene."""
        location = scene.location or ""
        visual_prompt = scene.visual_prompt or ""

        # Add character descriptions for consistency
        char_descriptions = []
        for char in characters:
            desc = char.appearance or char.description or ""
            if desc:
                char_descriptions.append(f"{char.name}: {desc}")

        char_str = "\n".join(char_descriptions) if char_descriptions else "No specific characters"

        return f"""{visual_style} style scene:
{visual_prompt}
{location}

Characters present:
{char_str}

High quality, detailed, consistent lighting, cinematic composition"""

    def _build_extra_shot_prompt(self, scene: Scene, characters: List[Character],
                                  visual_style: str) -> str:
        """Build prompt for an additional shot angle."""
        return f"""{visual_style} style, different angle:
{scene.visual_prompt or 'Scene from the story'}

Close-up or wide angle variation, maintaining character consistency"""

    def _generate_image(self, prompt: str, output_dir: Path, name: str) -> Optional[str]:
        """Generate an image using AI."""
        image_path = str(output_dir / f"{name}.png")

        try:
            from pipeline import pollinations_image
            result = pollinations_image(prompt, width=1920, height=1080)
            if result:
                import urllib.request
                urllib.request.urlretrieve(result, image_path)
                return image_path
        except Exception as e:
            logger.warning(f"Image generation failed: {e}")

        # Create placeholder
        placeholder = str(output_dir / f"{name}_placeholder.txt")
        with open(placeholder, "w") as f:
            f.write(f"Image placeholder\nPrompt: {prompt}\n")
        return None

    def regenerate_scene(self, scene_id: int, project_id: int) -> Dict[str, Any]:
        """Regenerate assets for a single scene.

        Args:
            scene_id: Scene ID
            project_id: Project ID

        Returns:
            Generated assets
        """
        scene = Scene.get(scene_id)
        if not scene:
            raise ValueError(f"Scene {scene_id} not found")

        # Delete existing assets
        from db import execute
        execute("DELETE FROM generated_assets WHERE scene_id = :scene_id",
                {"scene_id": scene_id})

        # Regenerate
        scene.status = "pending"
        scene.save()
        return self.generate_scene_assets(scene_id, project_id)
