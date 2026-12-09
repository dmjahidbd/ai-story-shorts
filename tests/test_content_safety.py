import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

APP_DIR = Path(__file__).parent.parent / "app"
sys.path.insert(0, str(APP_DIR))

import content_safety
import pipeline
import server


class ContentSafetyTests(unittest.TestCase):
    def setUp(self):
        server.S.last_upload_error = ""

    def tearDown(self):
        server.S.last_upload_error = ""

    def test_explicit_nudity_detection_marks_image_unsafe(self):
        class FakeDetector:
            @staticmethod
            def detect(_path):
                return [{"class": "FEMALE_BREAST_EXPOSED", "score": 0.91}]

        with tempfile.TemporaryDirectory() as temp_dir:
            image = Path(temp_dir) / "img_0.png"
            image.write_bytes(b"image")
            with mock.patch.object(content_safety, "_detector", FakeDetector()):
                result = content_safety.inspect_image(image)

        self.assertFalse(result["safe"])
        self.assertEqual(result["findings"][0]["label"], "FEMALE_BREAST_EXPOSED")

    def test_scanner_errors_fail_closed(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            image = Path(temp_dir) / "img_0.png"
            image.write_bytes(b"image")
            with mock.patch.object(content_safety, "_get_detector",
                                   side_effect=content_safety.ContentSafetyError("scanner unavailable")):
                with self.assertRaisesRegex(content_safety.ContentSafetyError, "scanner unavailable"):
                    content_safety.inspect_image(image)

    def test_missing_scene_images_fail_closed(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaisesRegex(content_safety.ContentSafetyError, "no scene images"):
                content_safety.inspect_scene_images(temp_dir)

    def test_unsafe_scene_is_replaced_and_old_renders_are_invalidated(self):
        unsafe = {"safe": False, "findings": [{"label": "ANUS_EXPOSED"}]}
        safe = {"safe": True, "findings": []}
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = Path(temp_dir)
            image = run_dir / "img_0.png"
            image.write_bytes(b"image")
            final_video = run_dir / "final.mp4"
            render_files = [run_dir / "scene_0.mp4", run_dir / "video_noaudio.mp4", final_video]
            for path in render_files:
                path.write_bytes(b"video")
            with mock.patch.object(pipeline.content_safety, "inspect_image",
                                   side_effect=[unsafe, safe]), \
                 mock.patch.object(pipeline, "placeholder_image") as placeholder:
                output = io.StringIO()
                with redirect_stdout(output):
                    replaced = pipeline._ensure_safe_scene_image(image, 0, run_dir, final_video)

        self.assertTrue(replaced)
        placeholder.assert_called_once_with(image, seed=0)
        self.assertTrue(all(not path.exists() for path in render_files))
        self.assertIn("nudity check flagged scene 1", output.getvalue())
        self.assertIn("nudity check passed for replacement in scene 1", output.getvalue())

    def test_safe_scene_image_logs_pass(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = Path(temp_dir)
            image = run_dir / "img_0.png"
            image.write_bytes(b"image")
            with mock.patch.object(pipeline.content_safety, "inspect_image", return_value={
                "safe": True, "findings": [],
            }):
                output = io.StringIO()
                with redirect_stdout(output):
                    replaced = pipeline._ensure_safe_scene_image(image, 0, run_dir, run_dir / "final.mp4")

        self.assertFalse(replaced)
        self.assertIn("nudity check passed for scene 1", output.getvalue())

    def test_upload_is_blocked_when_scene_scan_detects_nudity(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = Path(temp_dir) / "2026-12-07"
            run_dir.mkdir()
            (run_dir / "final.mp4").write_bytes(b"video")
            (run_dir / "metadata.json").write_text('{"title":"Test","tags":[]}')
            def read_json(path, default):
                if Path(path).name == "metadata.json":
                    return {"title": "Test", "tags": []}
                return default
            unsafe = {"status": "unsafe", "image_count": 1, "frame_count": 2, "error": "",
                      "findings": [{"image": "img_0.png", "label": "FEMALE_BREAST_EXPOSED"}]}

            with mock.patch.object(server, "UPLOADS_FILE", Path(temp_dir) / "uploads.json"), \
                 mock.patch.object(server, "cfg", return_value={"upload_mode": "channel-1"}), \
                 mock.patch.object(server, "get_channel", return_value={"youtube": True, "name": "Channel"}), \
                 mock.patch.object(server, "load_json", side_effect=read_json), \
                 mock.patch.object(server, "_scan_visual_safety", return_value=unsafe), \
                 mock.patch.object(server, "notify_failure") as notify:
                result = server.upload_one(run_dir)

        self.assertEqual(result, "failed")
        self.assertIn("upload blocked by visual safety status unsafe", server.S.last_upload_error)
        notify.assert_called_once()

    def test_upload_logs_successful_nudity_check(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            run_dir = root / "2026-12-07"
            run_dir.mkdir()
            (run_dir / "final.mp4").write_bytes(b"video")
            (run_dir / "metadata.json").write_text('{"title":"Test","tags":[]}')
            (root / "token.json").write_text("{}")

            def read_json(path, default):
                path = Path(path)
                if path.name == "uploads.json":
                    return {}
                if path.name == "metadata.json":
                    return {"title": "Test", "tags": []}
                if path.name == "channels.json":
                    return [{"id": "channel-1", "name": "Channel", "token_file": "token.json"}]
                return default

            fake_youtube = mock.Mock()
            fake_youtube.upload_video.return_value = "video-id"
            with mock.patch.object(server, "ROOT", root), \
                 mock.patch.object(server, "UPLOADS_FILE", root / "uploads.json"), \
                 mock.patch.object(server, "CHANNELS_FILE", root / "channels.json"), \
                 mock.patch.object(server, "cfg", return_value={"upload_mode": "channel-1"}), \
                 mock.patch.object(server, "load_json", side_effect=read_json), \
                 mock.patch.object(server, "save_json"), \
                 mock.patch.object(server, "_clear_notification"), \
                 mock.patch.object(server.content_safety, "inspect_scene_images", return_value={
                     "safe": True, "image_count": 2, "findings": [],
                 }), \
                 mock.patch.object(server.content_safety, "inspect_video_frames", return_value={
                     "safe": True, "frame_count": 4, "findings": [],
                 }), \
                 mock.patch.object(server.S, "log") as log, \
                 mock.patch.dict(sys.modules, {"youtube": fake_youtube}):
                result = server.upload_one(run_dir)

        self.assertEqual(result, "video-id")
        self.assertIn(
            "nudity check passed (2 scene images; 4 sampled video frames)",
            " ".join(str(call.args[0]) for call in log.call_args_list),
        )


if __name__ == "__main__":
    unittest.main()