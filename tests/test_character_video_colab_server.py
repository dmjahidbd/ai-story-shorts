import asyncio
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

APP_DIR = Path(__file__).parent.parent / "app"
sys.path.insert(0, str(APP_DIR))

import character_video_colab
import character_video_store
import server


class CharacterVideoColabServerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.patches = [
            patch.object(character_video_store, "COLAB_SETTINGS_FILE", self.root / "colab.json"),
            patch.object(character_video_store, "COLAB_LOG_FILE", self.root / "colab_logs.json"),
            patch.object(character_video_store, "JOBS_FILE", self.root / "jobs.json"),
            patch.object(character_video_store, "LOG_FILE", self.root / "logs.json"),
            patch.object(character_video_store, "OUTPUT_DIR", self.root / "outputs"),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)
        self.addCleanup(self.temp.cleanup)
        self.job_id = "a" * 32
        self.token = character_video_colab.create_worker_token()
        character_video_store.save_colab_settings({
            "worker_token_hash": character_video_colab.token_hash(self.token), "job_tokens": {},
        })
        output_dir = character_video_store.job_output_dir(self.job_id)
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "final.mp4").write_bytes(b"not a real video, queue route only checks existence")
        character_video_store.save_jobs({self.job_id: {
            "id": self.job_id,
            "status": "preview_ready",
            "created_at": 10,
            "preview_file": "final.mp4",
            "profile_snapshot": {"content_mode": "avatar_advice"},
        }})

    def test_worker_token_can_queue_and_claim_avatar_job(self):
        queued = server.queue_character_video_lipsync(self.job_id)
        self.assertTrue(queued["ok"])

        claim = server.claim_character_video_colab_job(f"Bearer {self.token}")
        self.assertTrue(claim["ok"])
        self.assertEqual(claim["job"]["id"], self.job_id)
        self.assertTrue(claim["task_token"])

        saved_job = character_video_store.get_job(self.job_id)
        self.assertEqual(saved_job["status"], "lipsync_processing")
        self.assertNotIn("task_token", saved_job)
        self.assertTrue(character_video_colab.verify_job_token(
            self.job_id, claim["task_token"], character_video_store.load_colab_settings()["job_tokens"]))

    def test_wrong_worker_token_is_rejected(self):
        result = server.claim_character_video_colab_job("Bearer wrong-token")
        self.assertEqual(result.status_code, 401)
        self.assertEqual(json.loads(result.body)["error"], "invalid Colab worker token")

    def test_colab_settings_save_public_url_without_exposing_worker_secret(self):
        result = server.save_character_video_colab_settings(
            server.CharacterVideoColabSettingsIn(public_base_url="https://1.1.1.1"))

        self.assertTrue(result["ok"])
        self.assertEqual(result["public_base_url"], "https://1.1.1.1")
        self.assertTrue(result["worker_token_configured"])
        self.assertNotIn("worker_token_hash", result)
        saved = server.character_video_store.load_colab_settings()
        self.assertEqual(saved["worker_token_hash"], character_video_colab.token_hash(self.token))
        self.assertEqual(saved["public_base_url"], "https://1.1.1.1")

    def test_colab_settings_reject_non_https_or_local_urls(self):
        for url in ("http://studio.example.com", "https://localhost", "https://10.0.0.1"):
            with self.subTest(url=url):
                result = server.save_character_video_colab_settings(
                    server.CharacterVideoColabSettingsIn(public_base_url=url))
                self.assertFalse(result["ok"])

    def test_downloaded_notebook_uses_saved_url_without_prompting_for_it(self):
        server.save_character_video_colab_settings(
            server.CharacterVideoColabSettingsIn(public_base_url="https://1.1.1.1"))

        response = server.download_character_video_colab_notebook()
        notebook = json.loads(response.body)
        code = "\n".join("".join(cell.get("source", [])) for cell in notebook["cells"])

        self.assertIn('STUDIO_URL = "https://1.1.1.1"', code)
        self.assertNotIn("Studio HTTPS base URL", code)
        self.assertIn("getpass.getpass", code)
        self.assertNotIn(self.token, code)

    def test_public_colab_notebook_is_configured_without_worker_secret(self):
        server.save_character_video_colab_settings(
            server.CharacterVideoColabSettingsIn(public_base_url="https://1.1.1.1"))

        response = server.public_character_video_colab_notebook()
        code = "\n".join("".join(cell.get("source", [])) for cell in json.loads(response.body)["cells"])

        self.assertIn('STUDIO_URL = "https://1.1.1.1"', code)
        self.assertIn("userdata.get('STUDIO_WORKER_TOKEN')", code)
        self.assertIn("post_worker_log", code)
        self.assertNotIn("Stop after how many idle minutes", code)
        self.assertNotIn(self.token, code)
        self.assertEqual(response.headers["access-control-allow-origin"], "https://colab.research.google.com")

        for cell in json.loads(response.body)["cells"]:
            source = "".join(cell.get("source", []))
            if cell.get("cell_type") == "code" and not any(
                    line.startswith(("!", "%")) for line in source.splitlines()):
                compile(source, "character_video_lipsync.ipynb", "exec")

    def test_only_the_fixed_colab_notebook_route_is_public(self):
        async def call_next(_request):
            return server.Response(status_code=200)

        public_request = SimpleNamespace(
            method="GET", url=SimpleNamespace(path="/colab/character_video_lipsync.ipynb"), cookies={})
        private_request = SimpleNamespace(
            method="GET", url=SimpleNamespace(path="/colab/other.ipynb"), cookies={})
        with patch.object(server, "AUTH_HASH", "configured"), patch.object(server, "valid_session", return_value=False):
            public_response = asyncio.run(server.require_login(public_request, call_next))
            private_response = asyncio.run(server.require_login(private_request, call_next))

        self.assertEqual(public_response.status_code, 200)
        self.assertEqual(private_response.status_code, 303)

    def test_worker_can_send_separate_colab_logs_but_bad_token_is_rejected(self):
        result = server.record_character_video_colab_worker_log(
            server.CharacterVideoColabLogIn(message="MuseTalk inference started", level="info"),
            f"Bearer {self.token}")

        self.assertTrue(result["ok"])
        self.assertEqual(result["log"]["message"], "MuseTalk inference started")
        self.assertEqual(server.character_video_colab_logs()["logs"], [result["log"]])
        rejected = server.record_character_video_colab_worker_log(
            server.CharacterVideoColabLogIn(message="should not be stored"), "Bearer invalid")
        self.assertEqual(rejected.status_code, 401)
        self.assertEqual(len(server.character_video_colab_logs()["logs"]), 1)

    def test_temporary_runtime_worker_token_expires(self):
        temporary_token = "temporary-runtime-token"
        settings = character_video_store.load_colab_settings()
        settings["runtime_worker_token_hash"] = character_video_colab.token_hash(temporary_token)
        settings["runtime_worker_token_expires_at"] = 200
        character_video_store.save_colab_settings(settings)

        with patch.object(server.time, "time", return_value=100):
            self.assertTrue(server._colab_worker_authorized(f"Bearer {temporary_token}"))
        with patch.object(server.time, "time", return_value=201):
            self.assertFalse(server._colab_worker_authorized(f"Bearer {temporary_token}"))

    def test_worker_log_updates_runtime_state(self):
        result = server.record_character_video_colab_worker_log(
            server.CharacterVideoColabLogIn(message="MuseTalk ready", status="ready"),
            f"Bearer {self.token}")

        self.assertTrue(result["ok"])
        self.assertEqual(character_video_store.load_colab_settings()["runtime_status"], "ready")
        rejected = server.record_character_video_colab_worker_log(
            server.CharacterVideoColabLogIn(message="bad state", status="delete-runtime"),
            f"Bearer {self.token}")
        self.assertEqual(rejected.status_code, 400)

    def test_managed_worker_creates_eligible_gpu_and_launches_fixed_worker(self):
        settings = character_video_store.load_colab_settings()
        settings.update({"public_base_url": "https://1.1.1.1", "oauth_credentials": {"token": "mock"}})
        character_video_store.save_colab_settings(settings)
        server._COLAB_RUNTIME_STOP.clear()
        tool_results = [
            {"runtimes": []},
            {"runtimeSpecs": [{"eligible": True, "key": {
                "variant": "VARIANT_GPU", "accelerator": "T4", "shape": "SHAPE_STANDARD"}}]},
            {"runtime": {"name": "runtimes/ai-story-shorts-musetalk",
                          "runtimeSpec": {"variant": "VARIANT_GPU", "accelerator": "T4"},
                          "connectionInfo": {"url": "https://runtime.example", "token": "proxy-token"}}},
            {"name": "runtimes/ai-story-shorts-musetalk/sessions/musetalk-test"},
            {"stdout": "worker started"},
            {"name": "runtimes/ai-story-shorts-musetalk/sessions/musetalk-test"},
        ]
        with patch.object(server, "_call_colab_tool", side_effect=tool_results) as call_tool, \
                patch.object(server.colab_runtime, "upload_text_file") as upload, \
                patch.object(character_video_colab, "create_worker_token", return_value="temporary-runtime-token"):
            server._run_colab_gpu_worker()

        self.assertEqual([call.args[0] for call in call_tool.call_args_list], [
            "list_runtimes", "list_runtime_specs", "create_runtime", "create_session",
            "execute_code", "delete_session"])
        self.assertEqual(call_tool.call_args_list[2].args[1]["runtime"]["runtimeSpec"]["accelerator"], "T4")
        self.assertIn("musetalk_worker.py", call_tool.call_args_list[4].args[1]["code"])
        self.assertTrue(upload.called)
        saved = character_video_store.load_colab_settings()
        self.assertEqual(saved["runtime_status"], "idle")
        self.assertEqual(saved["runtime_accelerator"], "T4")
        self.assertEqual(saved["runtime_worker_token_hash"],
                         character_video_colab.token_hash("temporary-runtime-token"))
        self.assertNotIn("temporary-runtime-token", " ".join(
            entry["message"] for entry in server.character_video_colab_logs()["logs"]))

    def test_run_requires_google_authorization(self):
        result = server.run_character_video_colab_worker()

        self.assertFalse(result["ok"])
        self.assertIn("Connect your Google account", result["error"])

    def test_processing_job_cannot_be_deleted_mid_transfer(self):
        self.assertTrue(server.queue_character_video_lipsync(self.job_id)["ok"])
        server.claim_character_video_colab_job(f"Bearer {self.token}")

        result = server.delete_character_video_job(self.job_id)

        self.assertFalse(result["ok"])
        self.assertEqual(character_video_store.get_job(self.job_id)["status"], "lipsync_processing")

    def test_completed_video_replaces_preview_only_after_validation(self):
        self.assertTrue(server.queue_character_video_lipsync(self.job_id)["ok"])
        claim = server.claim_character_video_colab_job(f"Bearer {self.token}")
        source = character_video_store.job_output_dir(self.job_id) / "final.mp4"
        original = source.read_bytes()
        payload = bytearray(b"x" * 2048)
        payload[4:8] = b"ftyp"
        upload = SimpleNamespace(filename="lipsynced.mp4", file=io.BytesIO(payload))

        with patch.object(server, "_validate_colab_lipsync_video",
                          return_value={"safe": True, "frame_count": 4}):
            result = server.complete_character_video_colab_job(
                self.job_id, upload, claim["task_token"])

        self.assertTrue(result["ok"])
        self.assertEqual(source.read_bytes(), bytes(payload))
        self.assertNotEqual(source.read_bytes(), original)
        self.assertEqual(character_video_store.get_job(self.job_id)["status"], "preview_ready")

    def test_failed_validation_preserves_original_preview(self):
        self.assertTrue(server.queue_character_video_lipsync(self.job_id)["ok"])
        claim = server.claim_character_video_colab_job(f"Bearer {self.token}")
        source = character_video_store.job_output_dir(self.job_id) / "final.mp4"
        original = source.read_bytes()
        payload = bytearray(b"x" * 2048)
        payload[4:8] = b"ftyp"
        upload = SimpleNamespace(filename="lipsynced.mp4", file=io.BytesIO(payload))

        with patch.object(server, "_validate_colab_lipsync_video",
                          side_effect=RuntimeError("scan failed")):
            result = server.complete_character_video_colab_job(
                self.job_id, upload, claim["task_token"])

        self.assertEqual(result.status_code, 400)
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(character_video_store.get_job(self.job_id)["status"], "lipsync_failed")


if __name__ == "__main__":
    unittest.main()