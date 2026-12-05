#!/usr/bin/env python3
"""AI Content Platform — Long Video Studio: Character Bible.

Auto-detects characters from story text, generates character profiles
with reference images, and maintains visual consistency across scenes.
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

from models import Character, Project, Story

logger = logging.getLogger(__name__)

# Output directory for character references
CHARACTERS_DIR = Path(__file__).parent.parent.parent / "output" / "long_video" / "characters"


class CharacterBible:
    """Manages character detection, profiles, and reference images."""

    def __init__(self):
        CHARACTERS_DIR.mkdir(parents=True, exist_ok=True)

    def detect_characters(self, story_content: str) -> List[Dict[str, Any]]:
        """Detect characters mentioned in story text using AI.

        Args:
            story_content: Full story text

        Returns:
            List of character info dictionaries
        """
        logger.info("Detecting characters from story...")

        prompt = f"""Analyze this story and identify all characters. For each character, provide:
- name: Character name
- role: Main character, supporting, minor, antagonist, etc.
- description: Brief physical description based on the text
- personality: Personality traits mentioned or implied
- dialogue_count: Approximate number of dialogue lines

Story:
{story_content[:15000]}

Return ONLY a JSON array of character objects. Do not include narrators or unnamed background characters."""

        try:
            from pipeline import compat_json, load_config
            cfg = load_config()
            result = compat_json("gemini", cfg, prompt)
            if isinstance(result, list):
                return result
            if isinstance(result, dict) and "characters" in result:
                return result["characters"]
        except Exception as e:
            logger.error(f"Character detection failed: {e}")

        # Fallback: simple name extraction
        return self._simple_character_detection(story_content)

    def _simple_character_detection(self, story_content: str) -> List[Dict[str, Any]]:
        """Fallback character detection using simple heuristics."""
        import re

        # Look for dialogue patterns: "Name said" or "Name: 'text'"
        dialogue_patterns = re.findall(
            r'(\w+)\s+(?:said|asked|replied|shouted|whispered|exclaimed|murmured)',
            story_content
        )

        # Count occurrences
        name_counts = {}
        for name in dialogue_patterns:
            if len(name) > 2 and name[0].isupper():
                name_counts[name] = name_counts.get(name, 0) + 1

        # Return characters with at least 2 dialogue lines
        characters = []
        for name, count in name_counts.items():
            if count >= 2:
                characters.append({
                    "name": name,
                    "role": "main" if count >= 5 else "supporting",
                    "description": "",
                    "personality": "",
                    "dialogue_count": count,
                })

        return characters

    def generate_character_profiles(self, project_id: int,
                                     detected_characters: Optional[List[Dict[str, Any]]] = None) -> List[Character]:
        """Generate detailed character profiles with AI.

        Args:
            project_id: Project ID
            detected_characters: Pre-detected characters (optional)

        Returns:
            List of Character instances saved to database
        """
        project = Project.get(project_id)
        if not project:
            raise ValueError(f"Project {project_id} not found")

        story = Story.get_by_project(project_id)
        if not story:
            raise ValueError(f"No story found for project {project_id}")

        # Detect characters if not provided
        if detected_characters is None:
            detected_characters = self.detect_characters(story.content)

        if not detected_characters:
            logger.warning("No characters detected in story")
            return []

        logger.info(f"Generating profiles for {len(detected_characters)} characters...")

        # Generate detailed profiles using AI
        prompt = self._build_profile_prompt(story.content, detected_characters)

        try:
            from pipeline import compat_json, load_config
            cfg = load_config()
            profiles = compat_json("gemini", cfg, prompt)

            if isinstance(profiles, dict):
                profiles = profiles.get("characters", profiles)
            if not isinstance(profiles, list):
                profiles = [profiles]
        except Exception as e:
            logger.error(f"Character profile generation failed: {e}")
            profiles = detected_characters

        # Save characters to database
        saved_characters = []
        project_dir = Path(__file__).parent.parent.parent / "output" / "long_video" / str(project_id)
        char_dir = project_dir / "characters"
        char_dir.mkdir(parents=True, exist_ok=True)

        for profile in profiles:
            character = Character(
                project_id=project_id,
                name=profile.get("name", "Unknown"),
                description=profile.get("description", ""),
                voice_profile=json.dumps(profile.get("voice", {})),
                traits=json.dumps({
                    "personality": profile.get("personality", ""),
                    "role": profile.get("role", ""),
                    "age": profile.get("age", ""),
                }),
                age=profile.get("age"),
                appearance=profile.get("appearance", profile.get("description", "")),
                personality=profile.get("personality", ""),
            )
            char_id = character.save()
            character.id = char_id
            saved_characters.append(character)

            # Save character profile to file
            char_file = char_dir / f"{char_id}_profile.json"
            char_file.write_text(json.dumps({
                "id": char_id,
                "name": character.name,
                "description": character.description,
                "appearance": character.appearance,
                "personality": character.personality,
                "voice": profile.get("voice", {}),
                "reference_image": character.reference_image_path,
                "generated_at": datetime.now().isoformat(),
            }, indent=2))

        logger.info(f"Saved {len(saved_characters)} characters for project {project_id}")
        return saved_characters

    def generate_reference_images(self, project_id: int,
                                   character_ids: Optional[List[int]] = None) -> Dict[int, str]:
        """Generate reference images for characters.

        Args:
            project_id: Project ID
            character_ids: Specific character IDs (optional, generates all if None)

        Returns:
            Dictionary mapping character_id to image_path
        """
        project = Project.get(project_id)
        if not project:
            raise ValueError(f"Project {project_id} not found")

        # Get characters
        if character_ids:
            characters = [Character.get(cid) for cid in character_ids]
            characters = [c for c in characters if c is not None]
        else:
            characters = Character.list_by_project(project_id)

        if not characters:
            logger.warning("No characters to generate images for")
            return {}

        visual_style = project.config.get("visual_style", "cinematic")
        project_dir = Path(__file__).parent.parent.parent / "output" / "long_video" / str(project_id)
        char_dir = project_dir / "characters"
        char_dir.mkdir(parents=True, exist_ok=True)

        results = {}
        for character in characters:
            try:
                image_prompt = self._build_image_prompt(character, visual_style)
                image_path = self._generate_image(image_prompt, char_dir, character.id)

                if image_path:
                    character.reference_image_path = image_path
                    character.save()
                    results[character.id] = image_path
                    logger.info(f"Generated reference image for character {character.name}")
                else:
                    logger.warning(f"Failed to generate image for character {character.name}")

            except Exception as e:
                logger.error(f"Error generating image for character {character.name}: {e}")

        return results

    def _build_profile_prompt(self, story_content: str,
                               detected_characters: List[Dict[str, Any]]) -> str:
        """Build prompt for detailed character profile generation."""
        char_names = [c.get("name", "Unknown") for c in detected_characters]

        return f"""You are a character designer. Create detailed profiles for these characters from the story.

Characters to profile: {', '.join(char_names)}

For each character, provide:
- name: Character name
- role: Main, supporting, antagonist, etc.
- age: Approximate age
- appearance: Detailed physical description (hair, eyes, skin, build, clothing)
- description: Brief character summary
- personality: Personality traits
- voice: Voice characteristics (pitch, tone, accent)

Story excerpt:
{story_content[:10000]}

Return a JSON array of character profiles. Be specific about appearance for visual consistency."""

    def _build_image_prompt(self, character: Character, visual_style: str) -> str:
        """Build image generation prompt for a character reference image."""
        appearance = character.appearance or character.description or ""
        personality = character.personality or ""

        return f"""{visual_style} style character reference portrait:
{character.name}, {appearance}
Character expression showing: {personality}
Front-facing portrait, clear face visibility, consistent lighting,
high quality, detailed illustration"""

    def _generate_image(self, prompt: str, output_dir: Path, character_id: int) -> Optional[str]:
        """Generate a character reference image using AI."""
        image_path = str(output_dir / f"{character_id}_reference.png")

        try:
            from pipeline import pollinations_image
            # Use Pollinations for free image generation
            result = pollinations_image(prompt, width=768, height=1024)
            if result:
                # Save the image
                import urllib.request
                urllib.request.urlretrieve(result, image_path)
                return image_path
        except Exception as e:
            logger.warning(f"Image generation failed: {e}")

        # Fallback: create a placeholder
        placeholder_path = str(output_dir / f"{character_id}_placeholder.txt")
        with open(placeholder_path, "w") as f:
            f.write(f"Character reference image placeholder\nPrompt: {prompt}\n")
        return None

    def get_character_bible(self, project_id: int) -> Dict[str, Any]:
        """Get the complete character bible for a project.

        Args:
            project_id: Project ID

        Returns:
            Dictionary with all character information
        """
        characters = Character.list_by_project(project_id)

        bible = {
            "project_id": project_id,
            "characters": [],
            "total": len(characters),
        }

        for char in characters:
            traits = {}
            if char.traits:
                try:
                    traits = json.loads(char.traits)
                except (json.JSONDecodeError, TypeError):
                    pass

            voice = {}
            if char.voice_profile:
                try:
                    voice = json.loads(char.voice_profile)
                except (json.JSONDecodeError, TypeError):
                    pass

            bible["characters"].append({
                "id": char.id,
                "name": char.name,
                "description": char.description,
                "appearance": char.appearance,
                "personality": char.personality,
                "age": char.age,
                "voice": voice,
                "traits": traits,
                "reference_image": char.reference_image_path,
            })

        return bible

    def update_character(self, character_id: int, updates: Dict[str, Any]) -> Optional[Character]:
        """Update a character's information.

        Args:
            character_id: Character ID
            updates: Dictionary of fields to update

        Returns:
            Updated Character instance or None
        """
        character = Character.get(character_id)
        if not character:
            return None

        for key, value in updates.items():
            if hasattr(character, key):
                setattr(character, key, value)

        character.save()
        return character

    def delete_character(self, character_id: int) -> bool:
        """Delete a character from the project.

        Args:
            character_id: Character ID

        Returns:
            True if deleted successfully
        """
        from db import execute
        try:
            execute("DELETE FROM characters WHERE id = :id", {"id": character_id})
            return True
        except Exception as e:
            logger.error(f"Failed to delete character {character_id}: {e}")
            return False
