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
            scene = {"image_prompt": "A detailed cinematic scene", "search_query": "cinematic scene"}
            with mock.patch.object(pipeline, "provider_keys", return_value=["test-secret"]), \
                 mock.patch.object(pipeline, "nvidia_generate_image", return_value=sample_png()) as generate, \
                 mock.patch.object(pipeline, "record_usage"):
                provider = pipeline.get_visual(scene, output, cfg)

            self.assertEqual(provider, "nvidia")
            self.assertEqual(output.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
            self.assertEqual(generate.call_args.args, (
                "test-secret", "black-forest-labs/flux.1-schnell", "A detailed cinematic scene"))

    def test_selected_nvidia_provider_falls_back_to_stock_when_image_is_unreadable(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "scene.png"
            scene = {"image_prompt": "A scene", "search_query": "a scene"}
            with mock.patch.dict(pipeline.AI_IMAGE_PROVIDERS, {
                     "nvidia": mock.Mock(side_effect=RuntimeError("NVIDIA unavailable"))}), \
                 mock.patch.object(pipeline, "stock_image", return_value="pexels") as stock, \
                 mock.patch.object(pipeline, "placeholder_image") as placeholder:
                result = pipeline.get_visual(scene, output, {"image_provider": "nvidia"})

            self.assertEqual(result, "pexels")
            stock.assert_called_once_with("a scene", output)
            placeholder.assert_not_called()

    def test_nvidia_image_settings_do_not_change_script_provider(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.json"
            settings = server.GlobalSettings(
                script_provider="gemini", image_provider="nvidia",
                image_models={"nvidia": "black-forest-labs/flux.1-schnell"})
            with mock.patch.object(server, "CONFIG_FILE", config_path):
                result = server.set_settings(settings)
            saved = json.loads(config_path.read_text())

        self.assertEqual(result, {"ok": True})
        self.assertEqual(saved["script_provider"], "gemini")
        self.assertEqual(saved["image_provider"], "nvidia")
        self.assertEqual(saved["image_models"]["nvidia"], "black-forest-labs/flux.1-schnell")

    def test_legacy_nvidia_key_is_visible_and_removable(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            legacy_key = root / "nvidia_api_key.json"
            legacy_key.write_text(json.dumps({"key": "test-secret"}))
            with mock.patch.object(server, "KEYS_FILE", root / "keys.json"), \
                 mock.patch.object(server, "NVIDIA_KEY_FILE", legacy_key), \
                 mock.patch.object(server, "FREEMODEL_KEY_FILE", root / "freemodel_api_key.json"):
                self.assertEqual(server.all_keys()[0]["id"], "legacy-nvidia")
                result = server.del_key("legacy-nvidia")

        self.assertEqual(result, {"ok": True})
        self.assertFalse(legacy_key.exists())


if __name__ == "__main__":
    unittest.main()