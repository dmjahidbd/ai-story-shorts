import shutil
import sys
import unittest
from pathlib import Path
from unittest import mock

APP_DIR = Path(__file__).parent.parent / "app"
sys.path.insert(0, str(APP_DIR))

import server


class DiagnosticsTests(unittest.TestCase):
    def test_safety_check_returns_only_safety_log_entries(self):
        log_lines = [
            "[12:00:00] generation started",
            "[12:00:01] nudity check passed for scene 1",
            "[12:00:02] nudity check flagged scene 2 (ANUS_EXPOSED)",
        ]
        with mock.patch.object(server.S, "logs", log_lines):
            result = server.diagnostics("safety")

        self.assertTrue(result["ok"])
        self.assertIn("nudity check passed for scene 1", result["output"])
        self.assertIn("nudity check flagged scene 2", result["output"])
        self.assertNotIn("generation started", result["output"])

    def test_errors_check_includes_recent_failures(self):
        log_lines = [
            "[12:00:00] generation started",
            "[12:00:01] upload failed: invalid_grant",
            "[12:00:02] generation FAILED after retries",
        ]
        with mock.patch.object(server.S, "logs", log_lines):
            result = server.diagnostics("errors")

        self.assertTrue(result["ok"])
        self.assertIn("upload failed: invalid_grant", result["output"])
        self.assertIn("generation FAILED after retries", result["output"])
        self.assertNotIn("generation started", result["output"])

    def test_status_check_reports_app_state_and_pending_work(self):
        with mock.patch.object(server.S, "running", "channel-1"), \
             mock.patch.object(server.S, "queue", [("channel-2", "scheduled")]), \
             mock.patch.object(server.S, "last_outcome", "running"), \
             mock.patch.object(server.S, "last_upload_error", "invalid_grant"), \
             mock.patch.object(server, "load_pending_uploads", return_value={"video-1": {}}):
            result = server.diagnostics("status")

        self.assertTrue(result["ok"])
        self.assertIn("App: RUNNING", result["output"])
        self.assertIn("Queue: 1", result["output"])
        self.assertIn("Pending uploads: 1", result["output"])
        self.assertIn("Last upload error: invalid_grant", result["output"])

    def test_storage_check_reports_available_space(self):
        disk_usage = shutil._ntuple_diskusage(total=10 * 1024**3, used=7 * 1024**3, free=3 * 1024**3)
        with mock.patch.object(server.shutil, "disk_usage", return_value=disk_usage):
            result = server.diagnostics("storage")

        self.assertTrue(result["ok"])
        self.assertIn("Available space: 3.0 GB", result["output"])

    def test_unknown_check_is_rejected(self):
        result = server.diagnostics("rm -rf /")

        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "unknown diagnostic check")


if __name__ == "__main__":
    unittest.main()