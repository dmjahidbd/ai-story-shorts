import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

APP_DIR = Path(__file__).parent.parent / "app"
sys.path.insert(0, str(APP_DIR))

import nvidia_api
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


class NvidiaProviderTests(unittest.TestCase):
    def test_chat_completion_uses_openai_compatible_request(self):
        response = FakeResponse({"choices": [{"message": {"content": "OK"}}]})
        with mock.patch.object(nvidia_api, "urlopen", return_value=response) as urlopen:
            result = nvidia_api.chat_completion(
                "test-secret", "meta/test-model", [{"role": "user", "content": "Hello"}])

        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, nvidia_api.NVIDIA_CHAT_URL)
        self.assertEqual(request.get_header("Authorization"), "Bearer test-secret")
        self.assertEqual(json.loads(request.data)["model"], "meta/test-model")
        self.assertEqual(result, "OK")

    def test_pipeline_uses_nvidia_provider_and_parses_json(self):
        response = 'Here is the result:\n```json\n{"topics": ["test topic"]}\n```'
        config = {"script_provider": "nvidia", "script_fallback": False,
                  "script_models": {"nvidia": "meta/test-model"}}
        with mock.patch.object(pipeline, "provider_keys", return_value=["test-secret"]), \
             mock.patch.object(pipeline, "nvidia_chat_completion", return_value=response) as chat, \
             mock.patch.object(pipeline, "record_usage"):
            result = pipeline.llm_json(config, "Return JSON.", check=lambda value: bool(value.get("topics")))

        self.assertEqual(result, {"topics": ["test topic"]})
        self.assertEqual(chat.call_args.args[0], "test-secret")
        self.assertEqual(chat.call_args.args[1], "meta/test-model")

    def test_dashboard_key_validation_uses_nvidia_client(self):
        with mock.patch.object(server, "nvidia_chat_completion", return_value="OK") as chat:
            self.assertEqual(server.test_provider_key("nvidia", "test-secret"), (True, ""))
        self.assertEqual(chat.call_args.args[0], "test-secret")
        self.assertEqual(chat.call_args.args[1], nvidia_api.DEFAULT_NVIDIA_MODEL)

    def test_dashboard_saves_nvidia_key_without_returning_it(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            key_path = root / "keys.json"
            with mock.patch.object(server, "KEYS_FILE", key_path), \
                 mock.patch.object(server, "NVIDIA_KEY_FILE", root / "nvidia_api_key.json"), \
                 mock.patch.object(server, "FREEMODEL_KEY_FILE", root / "freemodel_api_key.json"), \
                 mock.patch.object(server, "test_provider_key", return_value=(True, "")):
                result = server.add_key(server.KeyIn(
                    key="test-secret", provider="nvidia", label="NVIDIA test key"))

            self.assertTrue(result["ok"])
            saved_keys = json.loads(key_path.read_text())
            self.assertEqual(saved_keys[0]["key"], "test-secret")
            self.assertEqual(saved_keys[0]["provider"], "nvidia")
            self.assertEqual(key_path.stat().st_mode & 0o777, 0o600)
            self.assertNotIn("test-secret", json.dumps(result))


if __name__ == "__main__":
    unittest.main()