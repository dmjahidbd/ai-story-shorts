import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

APP_DIR = Path(__file__).parent.parent / "app"
sys.path.insert(0, str(APP_DIR))

import server


class SafetyQueueTests(unittest.TestCase):
    def test_safety_held_run_is_not_automatically_resumed(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir)
            folder = "2026-12-08_0200_channel1"
            run_dir = output / folder
            run_dir.mkdir()
            (run_dir / "run_state.json").write_text(
                json.dumps({"completed": False, "stage": "video"}), encoding="utf-8")
            (run_dir / "safety_review.json").write_text(
                json.dumps({"status": "unsafe"}), encoding="utf-8")

            with patch.object(server, "OUT", output):
                result = server.find_unfinished_run_date("channel1")

        self.assertIsNone(result)

    def test_safety_held_upload_does_not_consume_generation_quota(self):
        pending = {
            "unsafe-video": {"channel_id": "channel1", "safety_hold": True},
            "safe-video": {"channel_id": "channel1", "safety_hold": False},
            "other-channel": {"channel_id": "channel2", "safety_hold": True},
        }

        self.assertEqual(server._generation_pending_count(pending, "channel1"), 1)

    def test_repaired_safe_video_returns_to_normal_schedule(self):
        record = server._scheduled_pending_record(
            {"channel_id": "channel1", "safety_hold": True},
            "channel1", 2000, safety_repaired=True)

        self.assertEqual(record["upload_at"], 2000)
        self.assertNotIn("safety_hold", record)

    def test_repair_queue_preserves_generation_already_waiting(self):
        original_queue = server.S.queue
        server.S.queue = [("channel1", "pre-generate"), ("channel2", "scheduled")]
        try:
            with patch.object(server, "save_queue"):
                server.enqueue_safety_repair("channel1", "unsafe-video")
                server.enqueue_safety_repair("channel1", "unsafe-video")

            self.assertEqual(server.S.queue, [
                ("channel1", "pre-generate"), ("channel2", "scheduled"),
                ("channel1", "safety-repair:unsafe-video"),
            ])
        finally:
            server.S.queue = original_queue

    def test_one_failed_upload_does_not_block_another_channel(self):
        pending = {
            "failed-video": {"channel_id": "channel1", "upload_at": 0},
            "safe-video": {"channel_id": "channel2", "upload_at": 0},
        }
        with patch.object(server, "load_pending_uploads", return_value=pending), \
                patch.object(server, "save_pending_uploads") as save_pending, \
                patch.object(server, "get_channel", side_effect=lambda cid: {"id": cid, "name": cid,
                                                                             "enabled": True}), \
                patch.object(server, "upload_one", side_effect=lambda path, force_channel=None:
                             "failed" if Path(path).name == "failed-video" else "youtube-id") as upload, \
                patch.object(server, "_inc_today_count"):
            server._process_due_uploads(now=1000)

        self.assertEqual(upload.call_count, 2)
        saved = save_pending.call_args.args[0]
        self.assertNotIn("safe-video", saved)
        self.assertEqual(saved["failed-video"]["upload_at"], 1900)


if __name__ == "__main__":
    unittest.main()