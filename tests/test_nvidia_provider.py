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

    def test_pipeline_uses_nvidia_for_json_topic_and_script_requests(self):
        response = '{"topics": ["test topic"]}'
        with mock.patch.dict("os.environ", {"NVIDIA_API_KEY": "test-secret"}), \
             mock.patch.object(pipeline, "chat_completion", return_value=response) as chat:
            result = pipeline.text_json_any(
                {"script_provider": "nvidia", "script_models": {}},
                "Return JSON.",
            )

        self.assertEqual(result, {"topics": ["test topic"]})
        self.assertEqual(chat.call_args.args[0], "test-secret")
        self.assertEqual(chat.call_args.args[1], nvidia_api.DEFAULT_NVIDIA_MODEL)

    def test_pipeline_parses_json_surrounded_by_model_text(self):
        response = 'Here is the result:\n```json\n{"title": "Test"}\n```'
        with mock.patch.dict("os.environ", {"NVIDIA_API_KEY": "test-secret"}), \
             mock.patch.object(pipeline, "chat_completion", return_value=response):
            result = pipeline.text_json_any(
                {"script_provider": "nvidia", "script_models": {"nvidia": "custom"}},
                "Return JSON.",
            )
        self.assertEqual(result, {"title": "Test"})

    def test_dashboard_tests_and_saves_key_without_returning_it(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            key_path = Path(temp_dir) / "nvidia_api_key.json"
            with mock.patch.object(server, "NVIDIA_KEY_FILE", key_path), \
                 mock.patch.object(server, "chat_completion", return_value="OK"), \
                 mock.patch.object(server, "cfg", return_value={}), \
                 mock.patch.object(server, "save_json") as save_json:
                result = server.add_nvidia_key(server.NvidiaKeyIn(
                    key="test-secret", model="meta/test-model"))

            self.assertEqual(result, {"ok": True})
            self.assertEqual(json.loads(key_path.read_text()), {"key": "test-secret"})
            self.assertEqual(key_path.stat().st_mode & 0o777, 0o600)
            self.assertNotIn("test-secret", json.dumps(result))
            self.assertEqual(save_json.call_args.args[1]["script_models"]["nvidia"],
                             "meta/test-model")


if __name__ == "__main__":
    unittest.main()