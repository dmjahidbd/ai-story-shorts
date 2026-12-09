import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

APP_DIR = Path(__file__).parent.parent / "app"
sys.path.insert(0, str(APP_DIR))

import content_safety
import server


class SafetyRepairTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.output = self.root / "output"
        self.folder = "2026-12-08_0200_channel1"
        self.video_dir = self.output / self.folder
        self.video_dir.mkdir(parents=True)
        (self.video_dir / "img_0.png").write_bytes(b"flagged image")
        (self.video_dir / "scene_0.mp4").write_bytes(b"scene clip")
        (self.video_dir / "scene_1.mp4").write_bytes(b"safe scene clip")
        (self.video_dir / "video_noaudio.mp4").write_bytes(b"silent render")
        (self.video_dir / "final.mp4").write_bytes(b"unsafe final")
        (self.video_dir / "script.json").write_text("{}", encoding="utf-8")
        (self.video_dir / "metadata.json").write_text(json.dumps({
            "scene_count": 2, "channel_id": "channel1", "visual_safety_check": {"status": "blocked"},
        }), encoding="utf-8")
        (self.video_dir / "run_state.json").write_text(json.dumps({"completed": True, "stage": "complete"}),
                                                        encoding="utf-8")
        self.pending = {self.folder: {"channel_id": "channel1", "upload_at": 10}}
        self.patches = [
            patch.object(server, "OUT", self.output),
            patch.object(server, "load_pending_uploads", return_value=self.pending),
            patch.object(server, "save_pending_uploads"),
            patch.object(server, "get_channel", return_value={"id": "channel1", "name": "Test"}),
            patch.object(server.S, "running", False),
            patch.object(server, "enqueue_safety_repair"),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)
        self.addCleanup(self.temp.cleanup)

    def test_flagged_images_are_replaced_and_same_video_is_queued_for_rebuild(self):
        unsafe = {"status": "unsafe", "image_count": 2, "frame_count": 3, "error": "",
                  "findings": [{"image": "img_0.png", "label": "FEMALE_BREAST_EXPOSED", "score": 0.94}]}
        def write_placeholder(path, seed=0):
            Path(path).write_bytes(b"neutral graphic")
        verified = {"safe": True, "image_count": 2, "findings": []}

        with patch.object(server, "_scan_visual_safety", return_value=unsafe), \
                patch.object(server.content_safety, "inspect_image", return_value={"safe": True, "findings": []}), \
                patch.object(server.content_safety, "inspect_scene_images", return_value=verified), \
                patch.object(server.pipeline_module, "placeholder_image", side_effect=write_placeholder), \
                patch.object(server, "enqueue_safety_repair") as queue_repair:
            result = server.repair_unsafe_video(self.folder)

        self.assertTrue(result["ok"])
        self.assertTrue((self.video_dir / "img_0.png").read_bytes() == b"neutral graphic")
        self.assertFalse((self.video_dir / "scene_0.mp4").exists())
        self.assertTrue((self.video_dir / "scene_1.mp4").exists())
        self.assertFalse((self.video_dir / "video_noaudio.mp4").exists())
        self.assertFalse((self.video_dir / "final.mp4").exists())
        run_state = json.loads((self.video_dir / "run_state.json").read_text(encoding="utf-8"))
        self.assertFalse(run_state["completed"])
        self.assertEqual(run_state["stage"], "images")
        queue_repair.assert_called_once_with("channel1", self.folder)
        self.assertEqual(json.loads((self.video_dir / "safety_review.json").read_text())["status"], "repairing")

    def test_scan_error_keeps_original_render_and_upload_pending(self):
        with patch.object(server.content_safety, "inspect_scene_images",
                          side_effect=content_safety.ContentSafetyError("scanner unavailable")), \
                patch.object(server.pipeline_module, "placeholder_image") as replace:
            result = server.repair_unsafe_video(self.folder)

        self.assertFalse(result["ok"])
        self.assertIn("upload remains blocked", result["error"])
        self.assertTrue((self.video_dir / "final.mp4").exists())
        self.assertTrue((self.video_dir / "scene_0.mp4").exists())
        replace.assert_not_called()
        self.assertIn(self.folder, self.pending)

    def test_safe_video_is_not_rebuilt(self):
        passed = {"status": "passed", "image_count": 2, "frame_count": 3, "error": "", "findings": []}
        with patch.object(server, "_scan_visual_safety", return_value=passed), \
                patch.object(server.pipeline_module, "placeholder_image") as replace:
            result = server.repair_unsafe_video(self.folder)

        self.assertFalse(result["ok"])
        self.assertIn("the latest visual scan passes", result["error"])
        self.assertTrue((self.video_dir / "final.mp4").exists())
        replace.assert_not_called()


if __name__ == "__main__":
    unittest.main()