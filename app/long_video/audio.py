#!/usr/bin/env python3
"""AI Content Platform — Long Video Studio: Audio Production.

Generates narration, dialogue, background music, and sound effects
for long-form video scenes.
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

from models import Scene, Character, GeneratedAsset, Project

logger = logging.getLogger(__name__)

# Output directory for audio files
AUDIO_DIR = Path(__file__).parent.parent.parent / "output" / "long_video"


class AudioProducer:
    """Produces audio for scenes: narration, dialogue, music, SFX."""

    def __init__(self):
        pass

    def generate_scene_audio(self, scene_id: int, project_id: int) -> Dict[str, Any]:
        """Generate all audio for a single scene.

        Args:
            scene_id: Scene ID
            project_id: Project ID

        Returns:
            Dictionary with generated audio file paths
        """
        scene = Scene.get(scene_id)
        if not scene:
            raise ValueError(f"Scene {scene_id} not found")

        project = Project.get(project_id)
        if not project:
            raise ValueError(f"Project {project_id} not found")

        project_dir = AUDIO_DIR / str(project_id)
        audio_dir = project_dir / "audio" / f"scene_{scene_id:04d}"
        audio_dir.mkdir(parents=True, exist_ok=True)

        results = {
            "narration": None,
            "dialogue": [],
            "background_music": None,
        }

        # Generate narration
        if scene.narration:
            narration_path = self._generate_narration(
                scene.narration, audio_dir, "narration", project
            )
            if narration_path:
                results["narration"] = narration_path
                asset = GeneratedAsset(
                    scene_id=scene_id,
                    asset_type="audio",
                    file_path=narration_path,
                    status="completed",
                    provider="edge-tts",
                )
                asset.save()

        # Generate dialogue for characters
        if scene.dialogue:
            characters = self._get_scene_characters(scene)
            dialogue_results = self._generate_dialogue(
                scene.dialogue, characters, audio_dir, project
            )
            results["dialogue"] = dialogue_results

        return results

    def generate_all_scene_audio(self, project_id: int) -> Dict[str, Any]:
        """Generate audio for all scenes in a project.

        Args:
            project_id: Project ID

        Returns:
            Progress statistics
        """
        from models import Story
        story = Story.get_by_project(project_id)
        if not story:
            raise ValueError(f"No story found for project {project_id}")

        scenes = Scene.list_by_story(story.id)
        total = len(scenes)
        completed = 0
        failed = 0

        for scene in scenes:
            try:
                self.generate_scene_audio(scene.id, project_id)
                completed += 1
            except Exception as e:
                logger.error(f"Failed to generate audio for scene {scene.id}: {e}")
                failed += 1

        return {
            "total": total,
            "completed": completed,
            "failed": failed,
            "progress": (completed / total * 100) if total > 0 else 0,
        }

    def _generate_narration(self, text: str, output_dir: Path, name: str,
                             project: Project) -> Optional[str]:
        """Generate narration audio using edge-tts."""
        output_path = str(output_dir / f"{name}.mp3")

        try:
            from pipeline import edge_tts_generate
            voice = project.config.get("narration_voice", "en-US-GuyNeural")
            edge_tts_generate(text, output_path, voice=voice)
            return output_path
        except Exception as e:
            logger.warning(f"Narration generation failed: {e}")
            # Fallback
            try:
                import subprocess
                voice = project.config.get("narration_voice", "en-US-GuyNeural")
                subprocess.run(
                    ["edge-tts", "--voice", voice, "--text", text,
                     "--write-media", output_path],
                    check=True, capture_output=True, timeout=120
                )
                return output_path
            except Exception as e2:
                logger.error(f"Fallback narration also failed: {e2}")
                return None

    def _generate_dialogue(self, dialogue_text: str,
                            characters: List[Character],
                            output_dir: Path,
                            project: Project) -> List[Dict[str, Any]]:
        """Generate dialogue audio for characters."""
        results = []

        # Parse dialogue by character
        import re
        dialogue_lines = re.findall(
            r'(\w+)\s*[:"]\s*([^""]+)',
            dialogue_text
        )

        for char_name, line_text in dialogue_lines:
            # Find character voice
            voice = "en-US-GuyNeural"  # Default
            for char in characters:
                if char.name.lower() == char_name.lower():
                    if char.voice_profile:
                        try:
                            voice_data = json.loads(char.voice_profile)
                            voice = voice_data.get("voice", voice)
                        except (json.JSONDecodeError, TypeError):
                            pass
                    break

            output_path = str(output_dir / f"dialogue_{char_name}.mp3")
            try:
                import subprocess
                subprocess.run(
                    ["edge-tts", "--voice", voice, "--text", line_text,
                     "--write-media", output_path],
                    check=True, capture_output=True, timeout=120
                )
                results.append({
                    "character": char_name,
                    "text": line_text,
                    "path": output_path,
                })

                asset = GeneratedAsset(
                    scene_id=0,  # Will be set by caller
                    asset_type="audio",
                    file_path=output_path,
                    status="completed",
                    provider="edge-tts",
                )
            except Exception as e:
                logger.warning(f"Dialogue generation failed for {char_name}: {e}")

        return results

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

    def generate_background_music(self, project_id: int,
                                    duration_seconds: int = 1800) -> Optional[str]:
        """Generate or select background music for a project.

        Args:
            project_id: Project ID
            duration_seconds: Music duration in seconds

        Returns:
            Path to music file
        """
        project_dir = AUDIO_DIR / str(project_id)
        music_dir = project_dir / "audio" / "music"
        music_dir.mkdir(parents=True, exist_ok=True)

        music_path = str(music_dir / "background.mp3")

        # For now, create a placeholder — free music sources would be integrated here
        logger.info("Background music generation not yet implemented, using placeholder")
        with open(music_path, "w") as f:
            f.write("Background music placeholder\n")

        return music_path

    def generate_silence(self, duration_seconds: float, output_path: str) -> bool:
        """Generate a silent audio file using FFmpeg.

        Args:
            duration_seconds: Duration in seconds
            output_path: Output file path

        Returns:
            True if successful
        """
        try:
            import subprocess
            subprocess.run(
                ["ffmpeg", "-y", "-f", "lavfi", "-i",
                 f"anullsrc=r=24000:cl=stereo", "-t", str(duration_seconds),
                 "-c:a", "aac", "-b:a", "128k", output_path],
                check=True, capture_output=True, timeout=60
            )
            return True
        except Exception as e:
            logger.error(f"Silence generation failed: {e}")
            return False
