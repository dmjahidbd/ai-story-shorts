import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

APP_DIR = Path(__file__).parent.parent / "app"
sys.path.insert(0, str(APP_DIR))

import server


class SharedKeyServerTests(unittest.TestCase):
    def test_api_key_is_saved_with_label_and_validated_purpose(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            key_file = Path(temp_dir) / "keys.json"
            with mock.patch.object(server, "KEYS_FILE", key_file), \
                 mock.patch.object(server, "test_provider_key", return_value=(True, "")), \
                 mock.patch.object(server.S, "log"):
                result = server.add_key(server.KeyIn(
                    key="test-secret", provider="openrouter", purpose="video",
                    label="Avatar video", test=True))
                saved = json.loads(key_file.read_text())
                rejected = server.add_key(server.KeyIn(
                    key="another-test-secret", provider="freemodel", purpose="image", test=False))

        self.assertTrue(result["ok"])
        self.assertEqual(saved[0]["purpose"], "video")
        self.assertEqual(saved[0]["label"], "Avatar video")
        self.assertFalse(rejected["ok"])

    def test_auto_scheduler_accepts_shared_video_key_and_skips_without_one(self):
        profile = {
            "id": "profile-1", "name": "Avatar", "auto_generate": True,
            "content_mode": "cinematic_story", "visual_source": "ai_video",
            "daily_video_target": 1,
        }
        now = 1_800_000_000
        with mock.patch.object(server.character_video_store, "list_jobs", return_value=[]), \
             mock.patch.object(server.character_video_store, "list_profiles", return_value=[profile]), \
             mock.patch.object(server.character_video_store, "load_provider_settings", return_value={
                 "video_key_id": "shared-video-key", "selected_model_id": "model-id"}), \
             mock.patch.object(server, "_character_video_role_keys", return_value=["video-secret"]), \
             mock.patch.object(server.character_video_store, "create_job", return_value={"id": "job-1"}) as create_job, \
             mock.patch.object(server, "_enqueue_character_video_plan", return_value=True), \
             mock.patch.object(server.character_video_store, "append_log"):
            queued = server._enqueue_daily_character_video_jobs(now=now)

        self.assertEqual(queued, 1)
        create_job.assert_called_once_with("profile-1")

        with mock.patch.object(server.character_video_store, "list_jobs", return_value=[]), \
             mock.patch.object(server.character_video_store, "list_profiles", return_value=[profile]), \
             mock.patch.object(server.character_video_store, "load_provider_settings", return_value={
                 "video_key_id": "missing", "selected_model_id": "model-id"}), \
             mock.patch.object(server, "_character_video_role_keys", return_value=[]), \
             mock.patch.object(server.character_video_store, "create_job") as create_job, \
             mock.patch.object(server.character_video_store, "append_log"):
            queued = server._enqueue_daily_character_video_jobs(now=now)

        self.assertEqual(queued, 0)
        create_job.assert_not_called()


if __name__ == "__main__":
    unittest.main()