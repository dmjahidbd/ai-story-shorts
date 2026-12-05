#!/usr/bin/env python3
"""AI Content Platform — Global Automation Manager.

Manages automation settings, approval gates, and cross-module coordination.
All automation is ON by default; manual approval is OFF by default.
Settings are stored in the database and configurable via the dashboard.
"""
import logging
from typing import Any, Dict, List, Optional

from models import AutomationSetting

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Default automation settings
# ---------------------------------------------------------------------------

DEFAULT_SETTINGS: List[Dict[str, Any]] = [
    # Content creation
    {"key": "auto_topic_generation", "value": "1", "desc": "Automatic topic generation"},
    {"key": "auto_story_writing", "value": "1", "desc": "Automatic story writing"},
    {"key": "auto_document_processing", "value": "1", "desc": "Automatic document processing"},
    {"key": "auto_character_creation", "value": "1", "desc": "Automatic character creation"},
    {"key": "auto_scene_breakdown", "value": "1", "desc": "Automatic scene breakdown"},
    {"key": "auto_video_generation", "value": "1", "desc": "Automatic video generation"},
    {"key": "auto_narration", "value": "1", "desc": "Automatic narration"},
    {"key": "auto_subtitles", "value": "1", "desc": "Automatic subtitles"},
    {"key": "auto_editing", "value": "1", "desc": "Automatic editing"},
    {"key": "auto_rendering", "value": "1", "desc": "Automatic rendering"},
    # Publishing
    {"key": "auto_title_generation", "value": "1", "desc": "Automatic title generation"},
    {"key": "auto_description_generation", "value": "1", "desc": "Automatic description generation"},
    {"key": "auto_thumbnail_generation", "value": "1", "desc": "Automatic thumbnail generation"},
    {"key": "auto_youtube_upload", "value": "1", "desc": "Automatic YouTube upload"},
    {"key": "auto_scheduling", "value": "1", "desc": "Automatic scheduling"},
    # Manual approval gates (OFF by default)
    {"key": "require_story_approval", "value": "0", "desc": "Require story approval before continuing"},
    {"key": "require_character_approval", "value": "0", "desc": "Require character approval"},
    {"key": "require_storyboard_approval", "value": "0", "desc": "Require storyboard approval"},
    {"key": "require_scene_approval", "value": "0", "desc": "Require scene approval"},
    {"key": "require_video_approval", "value": "0", "desc": "Require final video approval"},
    {"key": "require_upload_approval", "value": "0", "desc": "Require YouTube upload approval"},
    # Free-only mode
    {"key": "free_only_mode", "value": "1", "desc": "Use only free API providers"},
]


class AutomationManager:
    """Manages global automation settings and approval gates."""

    def __init__(self) -> None:
        self._ensure_defaults()

    # ------------------------------------------------------------------ public
    def _ensure_defaults(self) -> None:
        """Insert default settings if they don't exist yet."""
        for entry in DEFAULT_SETTINGS:
            existing = AutomationSetting.get(entry["key"])
            if existing is None:
                AutomationSetting.set_value(entry["key"], entry["value"])
                logger.debug(f"Initialized automation setting: {entry['key']}={entry['value']}")

    def get_all_settings(self) -> List[Dict[str, Any]]:
        """Return all automation settings as a list of dicts."""
        settings = AutomationSetting.list_all()
        result = []
        for s in settings:
            result.append({
                "key": s.setting_key,
                "value": s.setting_value,
                "enabled": s.setting_value == "1",
                "description": s.description,
            })
        return result

    def get_setting(self, key: str) -> Optional[Dict[str, Any]]:
        """Get a single automation setting."""
        s = AutomationSetting.get(key)
        if s is None:
            return None
        return {
            "key": s.setting_key,
            "value": s.setting_value,
            "enabled": s.setting_value == "1",
            "description": s.description,
        }

    def is_enabled(self, key: str, default: bool = True) -> bool:
        """Check whether an automation setting is enabled."""
        return AutomationSetting.is_enabled(key, default)

    def set_setting(self, key: str, value: str) -> Dict[str, Any]:
        """Set or update an automation setting value."""
        AutomationSetting.set_value(key, value)
        logger.info(f"Automation setting updated: {key}={value}")
        return self.get_setting(key)

    def update_settings(self, updates: Dict[str, str]) -> List[Dict[str, Any]]:
        """Bulk-update automation settings.

        Args:
            updates: {setting_key: setting_value} mapping

        Returns:
            List of updated setting dicts
        """
        results = []
        for key, value in updates.items():
            results.append(self.set_setting(key, value))
        return results

    # ------------------------------------------------------------------ approval gates
    def check_approval(self, stage: str) -> bool:
        """Check whether a stage requires manual approval.

        Args:
            stage: Stage name (e.g. 'story', 'character', 'storyboard', 'scene', 'video', 'upload')

        Returns:
            True if manual approval is required (stage must pause), False if auto-continue.
        """
        key = f"require_{stage}_approval"
        return self.is_enabled(key, default=False)

    def should_auto(self, feature: str) -> bool:
        """Check whether an auto feature is enabled.

        Args:
            feature: Feature name (e.g. 'topic_generation', 'story_writing', 'youtube_upload')

        Returns:
            True if the feature should run automatically.
        """
        key = f"auto_{feature}"
        return self.is_enabled(key, default=True)

    # ------------------------------------------------------------------ convenience
    def get_free_only_mode(self) -> bool:
        """Check if free-only mode is enabled."""
        return self.is_enabled("free_only_mode", default=True)

    def set_free_only_mode(self, enabled: bool) -> None:
        """Enable or disable free-only mode."""
        self.set_setting("free_only_mode", "1" if enabled else "0")

    def get_approval_gates(self) -> Dict[str, bool]:
        """Get all approval gate settings."""
        gates = {
            "story": self.check_approval("story"),
            "character": self.check_approval("character"),
            "storyboard": self.check_approval("storyboard"),
            "scene": self.check_approval("scene"),
            "video": self.check_approval("video"),
            "upload": self.check_approval("upload"),
        }
        return gates

    def get_auto_features(self) -> Dict[str, bool]:
        """Get all auto-feature settings."""
        features = {
            "topic_generation": self.should_auto("topic_generation"),
            "story_writing": self.should_auto("story_writing"),
            "document_processing": self.should_auto("document_processing"),
            "character_creation": self.should_auto("character_creation"),
            "scene_breakdown": self.should_auto("scene_breakdown"),
            "video_generation": self.should_auto("video_generation"),
            "narration": self.should_auto("narration"),
            "subtitles": self.should_auto("subtitles"),
            "editing": self.should_auto("editing"),
            "rendering": self.should_auto("rendering"),
            "title_generation": self.should_auto("title_generation"),
            "description_generation": self.should_auto("description_generation"),
            "thumbnail_generation": self.should_auto("thumbnail_generation"),
            "youtube_upload": self.should_auto("youtube_upload"),
            "scheduling": self.should_auto("scheduling"),
        }
        return features


# Module-level singleton
_automation_manager: Optional[AutomationManager] = None


def get_automation_manager() -> AutomationManager:
    """Get or create the global automation manager singleton."""
    global _automation_manager
    if _automation_manager is None:
        _automation_manager = AutomationManager()
    return _automation_manager
