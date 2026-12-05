import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

APP_DIR = Path(__file__).parent.parent / "app"
sys.path.insert(0, str(APP_DIR))

import freemodel_api
import pipeline
import server


class FakeResponse:
    def __init__(self, data):
        self.data = json.dumps(data).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return self.data


class FreeModelProviderTests(unittest.TestCase):
    def test_chat_completion_uses_freemodel_openai_compatible_endpoint(self):
        response = FakeResponse({"choices": [{"message": {"content": "OK"}}]})
        messages = [{"role": "user", "content": "Hello"}]
        with mock.patch.object(freemodel_api, "urlopen", return_value=response) as urlopen:
            result = freemodel_api.chat_completion("test-secret", "gpt-6-luna", messages)

        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "https://freemodel.in/v1/chat/completions")
        self.assertEqual(request.get_header("Authorization"), "Bearer test-secret")
        self.assertEqual(json.loads(request.data)["model"], "gpt-6-luna")
        self.assertEqual(json.loads(request.data)["messages"], messages)
        self.assertEqual(result, "OK")

    def test_chat_completion_requires_key_and_model(self):
        with self.assertRaisesRegex(RuntimeError, "key is not configured"):
            freemodel_api.chat_completion("", "gpt-6-luna", [])
        with self.assertRaisesRegex(RuntimeError, "model ID is required"):
            freemodel_api.chat_completion("test-secret", "", [])

    def test_pipeline_uses_freemodel_for_topic_and_script_json(self):
        with mock.patch.object(pipeline, "provider_keys", return_value=["test-secret"]), \
             mock.patch.object(pipeline, "freemodel_chat_completion",
                               return_value='```json\n{"title": "Test"}\n```') as chat, \
             mock.patch.object(pipeline, "record_usage"):
            result = pipeline.llm_json(
                {"script_provider": "freemodel", "script_fallback": False,
                 "script_models": {"freemodel": "gpt-6-luna"}},
                "Return JSON.", check=lambda value: bool(value.get("title")))

        self.assertEqual(result, {"title": "Test"})
        self.assertEqual(chat.call_args.args[0], "test-secret")
        self.assertEqual(chat.call_args.args[1], "gpt-6-luna")

    def test_dashboard_key_validation_uses_freemodel_client(self):
        with mock.patch.object(server, "freemodel_chat_completion", return_value="OK") as chat:
            self.assertEqual(server.test_provider_key("freemodel", "test-secret"), (True, ""))
        self.assertEqual(chat.call_args.args[0], "test-secret")
        self.assertEqual(chat.call_args.args[1], freemodel_api.DEFAULT_FREEMODEL_MODEL)

    def test_dashboard_saves_freemodel_key_with_restrictive_permissions(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            key_path = root / "keys.json"
            with mock.patch.object(server, "KEYS_FILE", key_path), \
                 mock.patch.object(server, "NVIDIA_KEY_FILE", root / "nvidia_api_key.json"), \
                 mock.patch.object(server, "FREEMODEL_KEY_FILE", root / "freemodel_api_key.json"), \
                 mock.patch.object(server, "test_provider_key", return_value=(True, "")):
                result = server.add_key(server.KeyIn(
                    key="test-secret", provider="freemodel", label="FreeModel test key"))

            self.assertTrue(result["ok"])
            saved_keys = json.loads(key_path.read_text())
            self.assertEqual(saved_keys[0]["key"], "test-secret")
            self.assertEqual(saved_keys[0]["provider"], "freemodel")
            self.assertEqual(key_path.stat().st_mode & 0o777, 0o600)
            self.assertNotIn("test-secret", json.dumps(result))

    def test_settings_save_freemodel_and_nvidia_models(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.json"
            settings = server.GlobalSettings(
                script_provider="freemodel", script_models={"freemodel": "gpt-6-luna"},
                image_provider="nvidia", image_models={"nvidia": "black-forest-labs/flux.1-schnell"})
            with mock.patch.object(server, "CONFIG_FILE", config_path):
                result = server.set_settings(settings)
            config = json.loads(config_path.read_text())

        self.assertEqual(result, {"ok": True})
        self.assertEqual(config["script_models"]["freemodel"], "gpt-6-luna")
        self.assertEqual(config["image_models"]["nvidia"], "black-forest-labs/flux.1-schnell")

    def test_legacy_freemodel_key_is_visible_and_removable(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            legacy_key = root / "freemodel_api_key.json"
            legacy_key.write_text(json.dumps({"key": "test-secret"}))
            with mock.patch.object(server, "KEYS_FILE", root / "keys.json"), \
                 mock.patch.object(server, "NVIDIA_KEY_FILE", root / "nvidia_api_key.json"), \
                 mock.patch.object(server, "FREEMODEL_KEY_FILE", legacy_key):
                self.assertEqual(server.all_keys()[0]["id"], "legacy-freemodel")
                result = server.del_key("legacy-freemodel")

            self.assertEqual(result, {"ok": True})
            self.assertFalse(legacy_key.exists())


if __name__ == "__main__":
    unittest.main()