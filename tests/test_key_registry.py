import sys
import unittest
from pathlib import Path

APP_DIR = Path(__file__).parent.parent / "app"
sys.path.insert(0, str(APP_DIR))

import key_registry
import character_video_pipeline
import character_video_store
import pipeline


class KeyRegistryTests(unittest.TestCase):
    def test_purpose_must_match_provider_capabilities(self):
        self.assertTrue(key_registry.purpose_supported("openrouter", "video"))
        self.assertTrue(key_registry.purpose_supported("nvidia", "image"))
        self.assertFalse(key_registry.purpose_supported("freemodel", "image"))

    def test_general_keys_are_compatible_and_specific_purpose_isolated(self):
        self.assertTrue(key_registry.key_matches_role(
            {"provider": "openrouter", "purpose": "general"}, "openrouter", "script"))
        self.assertFalse(key_registry.key_matches_role(
            {"provider": "openrouter", "purpose": "video"}, "openrouter", "script"))

    def test_role_resolution_checks_provider_and_purpose(self):
        entries = [
            {"id": "script", "provider": "openrouter", "purpose": "script", "key": "text-secret"},
            {"id": "video", "provider": "openrouter", "purpose": "video", "key": "video-secret"},
        ]
        self.assertEqual(key_registry.resolve_key(entries, "video", "openrouter", "video")["key"],
                         "video-secret")
        with self.assertRaisesRegex(ValueError, "not compatible"):
            key_registry.resolve_key(entries, "video", "openrouter", "script")
        with self.assertRaisesRegex(ValueError, "not compatible"):
            key_registry.resolve_key(entries, "script", "freemodel", "script")

    def test_public_view_never_contains_secret(self):
        view = key_registry.public_key_view({
            "id": "abc", "provider": "openrouter", "label": "Avatar video",
            "purpose": "video", "key": "sk-secret-value",
        })
        self.assertEqual(view["purpose"], "video")
        self.assertNotIn("key", view)
        self.assertNotIn("sk-secret-value", str(view))

    def test_pipeline_returns_only_keys_for_requested_role(self):
        import json
        import tempfile
        from unittest import mock

        entries = [
            {"provider": "openrouter", "purpose": "script", "key": "text-secret"},
            {"provider": "openrouter", "purpose": "video", "key": "video-secret"},
            {"provider": "openrouter", "purpose": "general", "key": "shared-secret"},
        ]
        with tempfile.TemporaryDirectory() as temp_dir:
            keys_file = Path(temp_dir) / "keys.json"
            keys_file.write_text(json.dumps(entries))
            with mock.patch.object(pipeline, "KEYS_FILE", keys_file):
                self.assertEqual(pipeline.provider_keys("openrouter", "script"),
                                 ["text-secret", "shared-secret"])
                self.assertEqual(pipeline.provider_keys("openrouter", "video"),
                                 ["video-secret", "shared-secret"])

    def test_character_video_uses_selected_role_key_and_keeps_legacy_video_key(self):
        from unittest import mock

        entries = [
            {"id": "script", "provider": "openrouter", "purpose": "script", "key": "text-secret"},
            {"id": "video", "provider": "openrouter", "purpose": "video", "key": "video-secret"},
        ]
        with mock.patch.object(character_video_pipeline.shorts_pipeline, "load_json",
                               return_value=entries):
            self.assertEqual(character_video_pipeline.openrouter_keys_for_role(
                {"script_key_id": "script"}, "script"), ["text-secret"])
            self.assertEqual(character_video_pipeline.openrouter_keys_for_role(
                {"video_key_id": "video"}, "video"), ["video-secret"])
            with self.assertRaisesRegex(character_video_pipeline.StoryPlanError, "not compatible"):
                character_video_pipeline.openrouter_keys_for_role(
                    {"script_key_id": "video"}, "script")
        self.assertEqual(character_video_pipeline.openrouter_keys_for_role(
            {"openrouter_api_key": "legacy-secret"}, "video"), ["legacy-secret"])
        with mock.patch.object(character_video_pipeline.shorts_pipeline, "provider_keys", return_value=[]):
            self.assertEqual(character_video_pipeline.openrouter_keys_for_role(
                {"openrouter_api_key": "legacy-secret"}, "script"), ["legacy-secret"])

    def test_character_video_key_ids_persist_without_copying_secrets(self):
        import json
        import tempfile
        from unittest import mock

        with tempfile.TemporaryDirectory() as temp_dir:
            settings_file = Path(temp_dir) / "provider-settings.json"
            with mock.patch.object(character_video_store, "PROVIDER_SETTINGS_FILE", settings_file):
                saved = character_video_store.save_provider_settings({
                    "script_key_id": "script-entry",
                    "video_key_id": "video-entry",
                    "openrouter_api_key": "",
                    "public_base_url": "",
                })
                persisted = json.loads(settings_file.read_text())
        self.assertEqual(saved["script_key_id"], "script-entry")
        self.assertEqual(saved["video_key_id"], "video-entry")
        self.assertNotIn("key", persisted)


if __name__ == "__main__":
    unittest.main()