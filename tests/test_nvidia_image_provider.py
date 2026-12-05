import base64
import json
import sys
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest import mock

from PIL import Image

APP_DIR = Path(__file__).parent.parent / "app"
sys.path.insert(0, str(APP_DIR))

import nvidia_api
import pipeline
import server


def sample_png():
    buffer = BytesIO()
    Image.new("RGB", (1, 1), (255, 0, 0)).save(buffer, format="PNG")
    return buffer.getvalue()


class FakeResponse:
    def __init__(self, data):
        self.data = json.dumps(data).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return self.data


class NvidiaImageProviderTests(unittest.TestCase):
    def test_image_generation_uses_nvidia_openai_compatible_endpoint(self):
        image_bytes = b"test-png-bytes"
        response = FakeResponse({"data": [{"b64_json": base64.b64encode(image_bytes).decode()}]})
        with mock.patch.object(nvidia_api, "urlopen", return_value=response) as urlopen:
            result = nvidia_api.generate_image(
                "test-secret", "black-forest-labs/flux.1-schnell", "A vertical scene")

        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "https://ai.api.nvidia.com/v1/images/generations")
        self.assertEqual(request.get_header("Authorization"), "Bearer test-secret")
        payload = json.loads(request.data)
        self.assertEqual(payload["model"], "black-forest-labs/flux.1-schnell")
        self.assertEqual(payload["prompt"], "A vertical scene")
        self.assertEqual(payload["response_format"], "b64_json")
        self.assertEqual(result, image_bytes)

    def test_image_generation_rejects_response_without_image_data(self):
        response = FakeResponse({"data": []})
        with mock.patch.object(nvidia_api, "urlopen", return_value=response):
            with self.assertRaisesRegex(RuntimeError, "valid base64 image"):
                nvidia_api.generate_image("test-secret", "model", "A scene")

    def test_selected_nvidia_image_provider_saves_image_from_scene_prompt(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "scene.png"
            cfg = {
                "image_provider": "nvidia",
                "image_models": {"nvidia": "black-forest-labs/flux.1-schnell"},
            }
            with mock.patch.object(pipeline, "generate_image", return_value=sample_png()) as generate:
                provider = pipeline.get_visual("A detailed cinematic scene", output, cfg)

            self.assertEqual(provider, "nvidia")
            self.assertEqual(output.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
            self.assertEqual(generate.call_args.args[1], "black-forest-labs/flux.1-schnell")
            self.assertEqual(generate.call_args.args[2], "A detailed cinematic scene")

    def test_selected_nvidia_provider_falls_back_to_stock_when_image_is_unreadable(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "scene.png"
            with mock.patch.object(pipeline, "generate_image", return_value=b"not an image"), \
                 mock.patch.object(pipeline, "pexels_image") as pexels, \
                 mock.patch.object(pipeline, "placeholder_image") as placeholder:
                result = pipeline.get_visual("A scene", output, {"image_provider": "nvidia"})

            self.assertEqual(result, "pexels")
            pexels.assert_called_once_with("A scene", output)
            placeholder.assert_not_called()

    def test_settings_allow_nvidia_images_without_nvidia_script_provider(self):
        config = {"script_provider": "gemini", "script_models": {}}
        settings = server.Settings(
            script_provider="gemini",
            image_provider="nvidia",
            nvidia_image_model="black-forest-labs/flux.1-schnell",
        )
        with mock.patch.object(server, "cfg", return_value=config), \
             mock.patch.object(server, "nvidia_key", return_value="test-secret"), \
             mock.patch.object(server, "save_json"):
            result = server.set_settings(settings)

        self.assertEqual(result, {"ok": True})
        self.assertEqual(config["image_provider"], "nvidia")
        self.assertEqual(config["image_models"]["nvidia"], "black-forest-labs/flux.1-schnell")
        self.assertEqual(config["script_provider"], "gemini")

    def test_removing_nvidia_key_restores_stock_image_provider(self):
        config = {"script_provider": "gemini", "image_provider": "nvidia"}
        with tempfile.TemporaryDirectory() as temp_dir:
            key_path = Path(temp_dir) / "nvidia_api_key.json"
            key_path.write_text('{"key":"test-secret"}')
            with mock.patch.object(server, "NVIDIA_KEY_FILE", key_path), \
                 mock.patch.object(server, "cfg", return_value=config), \
                 mock.patch.object(server, "save_json") as save_json:
                result = server.delete_nvidia_key()

        self.assertEqual(result, {"ok": True})
        self.assertFalse(key_path.exists())
        self.assertEqual(config["image_provider"], "stock")
        save_json.assert_called_once()

    def test_pipeline_passes_nvidia_key_for_image_only_provider(self):
        class FakeProcess:
            stdout = []

            @staticmethod
            def wait():
                return 0

        config = {"script_provider": "gemini", "image_provider": "nvidia"}
        with mock.patch.object(server, "cfg", return_value=config), \
             mock.patch.object(server, "active_keys", return_value=[{"key": "gemini-secret"}]), \
             mock.patch.object(server, "nvidia_key", return_value="nvidia-secret"), \
             mock.patch.object(server.subprocess, "Popen", return_value=FakeProcess()) as popen, \
             mock.patch.object(server, "upload_pending"):
            server.run_pipeline("test")

        env = popen.call_args.kwargs["env"]
        self.assertEqual(env["GEMINI_KEYS"], "gemini-secret")
        self.assertEqual(env["NVIDIA_API_KEY"], "nvidia-secret")


if __name__ == "__main__":
    unittest.main()