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
        with mock.patch.dict("os.environ", {"FREEMODEL_API_KEY": "test-secret"}), \
             mock.patch.object(pipeline, "freemodel_chat_completion",
                               return_value='```json\n{"title": "Test"}\n```') as chat:
            result = pipeline.text_json_any(
                {"script_provider": "freemodel", "script_models": {"freemodel": "grok-4.7"}},
                "Return JSON.",
            )

        self.assertEqual(result, {"title": "Test"})
        self.assertEqual(chat.call_args.args[0], "test-secret")
        self.assertEqual(chat.call_args.args[1], "grok-4.7")

    def test_settings_require_key_and_save_freemodel_model(self):
        settings = server.Settings(script_provider="freemodel", freemodel_model="gpt-6-luna")
        with mock.patch.object(server, "freemodel_key", return_value=""):
            result = server.set_settings(settings)
        self.assertFalse(result["ok"])

        config = {"script_models": {"nvidia": "existing-model"}}
        with mock.patch.object(server, "freemodel_key", return_value="test-secret"), \
             mock.patch.object(server, "cfg", return_value=config), \
             mock.patch.object(server, "save_json"):
            result = server.set_settings(settings)

        self.assertEqual(result, {"ok": True})
        self.assertEqual(config["script_models"]["freemodel"], "gpt-6-luna")
        self.assertEqual(config["script_models"]["nvidia"], "existing-model")

    def test_key_is_tested_and_saved_with_restrictive_permissions(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            key_path = Path(temp_dir) / "freemodel_api_key.json"
            config = {}
            with mock.patch.object(server, "FREEMODEL_KEY_FILE", key_path), \
                 mock.patch.object(server, "freemodel_chat_completion", return_value="OK") as chat, \
                 mock.patch.object(server, "active_keys", return_value=[]), \
                 mock.patch.object(server, "nvidia_key", return_value=""), \
                 mock.patch.object(server, "cfg", return_value=config), \
                 mock.patch.object(server, "save_json"):
                result = server.add_freemodel_key(server.FreeModelKeyIn(
                    key="test-secret", model="gpt-6-luna"))

            self.assertEqual(result, {"ok": True})
            self.assertEqual(json.loads(key_path.read_text()), {"key": "test-secret"})
            self.assertEqual(key_path.stat().st_mode & 0o777, 0o600)
            self.assertNotIn("test-secret", json.dumps(result))
            self.assertEqual(chat.call_args.args[1], "gpt-6-luna")
            self.assertEqual(config["script_provider"], "freemodel")
            self.assertEqual(config["script_models"]["freemodel"], "gpt-6-luna")

    def test_pipeline_passes_freemodel_key_without_requiring_gemini_key(self):
        class FakeProcess:
            stdout = []

            @staticmethod
            def wait():
                return 0

        with mock.patch.object(server, "cfg", return_value={"script_provider": "freemodel"}), \
             mock.patch.object(server, "freemodel_key", return_value="fm-secret"), \
             mock.patch.object(server, "active_keys", return_value=[]), \
             mock.patch.object(server.subprocess, "Popen", return_value=FakeProcess()) as popen, \
             mock.patch.object(server, "upload_pending"):
            server.run_pipeline("test")

        env = popen.call_args.kwargs["env"]
        self.assertEqual(env["FREEMODEL_API_KEY"], "fm-secret")
        self.assertNotIn("GEMINI_KEYS", env)

    def test_removing_key_disables_freemodel_provider(self):
        config = {"script_provider": "freemodel"}
        with tempfile.TemporaryDirectory() as temp_dir:
            key_path = Path(temp_dir) / "freemodel_api_key.json"
            key_path.write_text('{"key":"test-secret"}')
            with mock.patch.object(server, "FREEMODEL_KEY_FILE", key_path), \
                 mock.patch.object(server, "cfg", return_value=config), \
                 mock.patch.object(server, "save_json") as save_json:
                result = server.delete_freemodel_key()

        self.assertEqual(result, {"ok": True})
        self.assertFalse(key_path.exists())
        self.assertEqual(config["script_provider"], "gemini")
        save_json.assert_called_once()


if __name__ == "__main__":
    unittest.main()