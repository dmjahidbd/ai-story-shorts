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

    def test_missing_expected_scene_image_fails_closed(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            (Path(temp_dir) / "img_0.png").write_bytes(b"image")
            with self.assertRaisesRegex(content_safety.ContentSafetyError, "img_1.png"):
                content_safety.inspect_scene_images(temp_dir, expected_count=2)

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
            root = Path(temp_dir)
            run_dir = root / "2026-12-07"
            run_dir.mkdir()
            (run_dir / "final.mp4").write_bytes(b"video")
            (run_dir / "metadata.json").write_text('{"title":"Test","tags":[]}')
            with mock.patch.object(server, "UPLOADS_FILE", root / "uploads.json"), \
                 mock.patch.object(server, "get_channel", return_value={
                     "id": "channel", "name": "Channel", "youtube": True,
                 }), \
                 mock.patch.object(server.content_safety, "inspect_scene_images", return_value={
                     "safe": False,
                     "findings": [{"image": "img_0.png", "label": "FEMALE_BREAST_EXPOSED"}],
                 }), \
                 mock.patch.object(server, "notify_failure") as notify:
                result = server.upload_one(run_dir, force_channel="channel")

        self.assertEqual(result, "failed")
        self.assertIn("nudity detected", server.S.last_upload_error)
        self.assertFalse((root / "uploads.json").exists())
        notify.assert_called_once()

    def test_upload_is_blocked_when_safety_scanner_is_unavailable(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            run_dir = root / "2026-12-07"
            run_dir.mkdir()
            (run_dir / "final.mp4").write_bytes(b"video")
            (run_dir / "metadata.json").write_text('{"title":"Test","tags":[]}')
            with mock.patch.object(server, "UPLOADS_FILE", root / "uploads.json"), \
                 mock.patch.object(server, "get_channel", return_value={
                     "id": "channel", "name": "Channel", "youtube": True,
                 }), \
                 mock.patch.object(server.content_safety, "inspect_scene_images",
                                   side_effect=content_safety.ContentSafetyError("scanner unavailable")), \
                 mock.patch.object(server, "notify_failure") as notify:
                result = server.upload_one(run_dir, force_channel="channel")

        self.assertEqual(result, "failed")
        self.assertIn("could not run", server.S.last_upload_error)
        self.assertFalse((root / "uploads.json").exists())
        notify.assert_called_once()

    def test_upload_logs_successful_nudity_check(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            run_dir = root / "2026-12-07"
            run_dir.mkdir()
            (run_dir / "final.mp4").write_bytes(b"video")
            (run_dir / "metadata.json").write_text('{"title":"Test","tags":[]}')
            with mock.patch.object(server, "UPLOADS_FILE", root / "uploads.json"), \
                 mock.patch.object(server, "get_channel", return_value={
                     "id": "channel", "name": "Channel", "youtube": True,
                 }), \
                 mock.patch.object(server, "is_connected", return_value=False), \
                 mock.patch.object(server.content_safety, "inspect_scene_images", return_value={
                     "safe": True, "image_count": 2, "findings": [],
                 }), \
                 mock.patch.object(server.S, "log") as log:
                result = server.upload_one(run_dir, force_channel="channel")

        self.assertEqual(result, "failed")
        log_text = " ".join(str(call.args[0]) for call in log.call_args_list)
        self.assertIn("nudity check started before upload", log_text)
        self.assertIn("nudity check passed (2 scene images)", log_text)


if __name__ == "__main__":
    unittest.main()