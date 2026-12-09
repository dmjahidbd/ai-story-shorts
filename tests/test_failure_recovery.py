import json
import os
import sys
import tempfile
from types import SimpleNamespace
import unittest
from pathlib import Path
from unittest import mock

APP_DIR = Path(__file__).parent.parent / "app"
sys.path.insert(0, str(APP_DIR))

import notifications
import pipeline
import server


class FakeProcess:
    def __init__(self, exit_code, lines=()):
        self.stdout = iter(lines)
        self.exit_code = exit_code

    def wait(self):
        return self.exit_code


class FailureRecoveryTests(unittest.TestCase):
    def tearDown(self):
        server.S.running = False
        server.S.uploading = False
        server.S.last_upload_error = ""
        server.S.last_outcome = None

    def test_text_generation_tries_another_configured_provider(self):
        with mock.patch.dict(os.environ, {
                "GEMINI_KEYS": "", "NVIDIA_API_KEY": "nvidia-test",
                "FREEMODEL_API_KEY": "freemodel-test"}), \
             mock.patch.object(pipeline, "chat_completion",
                               side_effect=RuntimeError("NVIDIA unavailable")), \
             mock.patch.object(pipeline, "freemodel_chat_completion",
                               return_value='{"title":"recovered"}') as freemodel:
            result = pipeline.text_json_any(
                {"script_provider": "nvidia", "script_fallback": True,
                 "script_models": {"freemodel": "gpt-6-luna"}},
                "Return a JSON object.", validate=lambda data: bool(data.get("title")))

        self.assertEqual(result, {"title": "recovered"})
        self.assertEqual(freemodel.call_args.args[0], "freemodel-test")

    def test_invalid_provider_json_also_falls_through_to_next_provider(self):
        with mock.patch.dict(os.environ, {
                "GEMINI_KEYS": "", "NVIDIA_API_KEY": "nvidia-test",
                "FREEMODEL_API_KEY": "freemodel-test"}), \
             mock.patch.object(pipeline, "chat_completion", return_value="not-json"), \
             mock.patch.object(pipeline, "freemodel_chat_completion",
                               return_value='{"topics":["recovered topic"]}'):
            result = pipeline.text_json_any(
                {"script_provider": "nvidia", "script_fallback": True},
                "Return topics.", validate=lambda data: bool(data.get("topics")))

        self.assertEqual(result["topics"], ["recovered topic"])

    def test_unfinished_run_is_prioritized_over_new_generation(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir)
            old_run = output / "2026-12-03"
            old_run.mkdir()
            (old_run / "run_state.json").write_text(json.dumps({"completed": False, "stage": "render"}))
            finished = output / "2026-12-04"
            finished.mkdir()
            (finished / "run_state.json").write_text(json.dumps({"completed": True}))
            with mock.patch.object(server, "OUT", output):
                self.assertEqual(server.find_unfinished_run_date(), "2026-12-03")

    def test_pipeline_retries_same_resumable_date_before_reporting_success(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "output"
            run = output / "2026-12-03"
            run.mkdir(parents=True)
            (run / "run_state.json").write_text(json.dumps({"completed": False, "stage": "render"}))
            processes = [FakeProcess(1, ["attempt failed\n"]),
                         FakeProcess(1, ["attempt failed again\n"]),
                         FakeProcess(0, ["DONE\n"])]
            with mock.patch.object(server, "OUT", output), \
                 mock.patch.object(server, "ROOT", Path(temp_dir)), \
                 mock.patch.object(server, "cfg", return_value={"script_provider": "nvidia", "interval_minutes": 60}), \
                 mock.patch.object(server, "active_keys", return_value=[]), \
                 mock.patch.object(server, "nvidia_key", return_value="nvidia-test"), \
                 mock.patch.object(server, "freemodel_key", return_value=""), \
                 mock.patch.object(server.subprocess, "Popen", side_effect=processes) as popen, \
                 mock.patch.object(server, "upload_pending"), \
                 mock.patch.object(server, "_clear_notification"), \
                 mock.patch.object(server.time, "sleep"):
                server.run_pipeline("test")

            self.assertEqual(popen.call_count, 3)
            commands = [call.args[0] for call in popen.call_args_list]
            self.assertTrue(all(command[-2:] == ["--date", "2026-12-03"] for command in commands))
            self.assertEqual(server.S.last_outcome, "ok")

    def test_pipeline_resume_reuses_saved_topic_script_voice_and_images(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "output"
            state_file = Path(temp_dir) / "state.json"
            config = {
                "niches": ["history"], "niche_prompts": {"history": "history"},
                "scene_count": 6, "voice": "voice", "video": {}, "caption": {},
                "language": "en",
            }
            script = {
                "title": "A saved story", "description": "A description", "tags": ["history"],
                "scenes": [{"narration": f"Scene {index}", "image_prompt": "scene",
                            "search_query": "scene"} for index in range(6)],
            }
            original_argv = sys.argv
            sys.argv = ["pipeline.py", "--mock", "--date", "2026-12-03"]

            def write_tts(_text, _voice, mp3, words):
                Path(mp3).write_bytes(b"audio")
                Path(words).write_text('[{"word":"saved"}]')

            def render_scene(_image, _duration, scene_path, _config, zoom_in=True):
                Path(scene_path).write_bytes(b"scene video")

            def write_output(_cmd):
                Path(_cmd[-1]).write_bytes(b"final video")

            try:
                with mock.patch.object(pipeline, "OUT_ROOT", output), \
                     mock.patch.object(pipeline, "STATE_FILE", state_file), \
                     mock.patch.object(pipeline, "load_config", return_value=config), \
                     mock.patch.object(pipeline, "pick_topic", return_value=("history", "saved topic")) as pick_topic, \
                     mock.patch.object(pipeline, "make_script", return_value=script) as make_script, \
                     mock.patch.object(pipeline, "make_tts", side_effect=write_tts) as make_tts, \
                     mock.patch.object(pipeline.content_safety, "inspect_image",
                                       return_value={"safe": True, "findings": []}), \
                     mock.patch.object(pipeline.content_safety, "inspect_scene_images",
                                       return_value={"safe": True, "image_count": 6, "findings": []}), \
                     mock.patch.object(pipeline, "ffprobe_duration", return_value=1.0):
                    with mock.patch.object(pipeline, "scene_video",
                                           side_effect=RuntimeError("temporary render error")):
                        with self.assertRaisesRegex(RuntimeError, "temporary render error"):
                            pipeline.main()

                    run_state = json.loads((output / "2026-12-03" / "run_state.json").read_text())
                    self.assertEqual(run_state["topic"], "saved topic")
                    self.assertFalse(run_state["completed"])

                    with mock.patch.object(pipeline, "scene_video", side_effect=render_scene), \
                     mock.patch.object(pipeline, "concat_videos", side_effect=lambda _files, path: Path(path).write_bytes(b"silent")), \
                     mock.patch.object(pipeline, "concat_audio", side_effect=lambda _files, gap, out_path: Path(out_path).write_bytes(b"audio")), \
                     mock.patch.object(pipeline, "build_ass", side_effect=lambda _caption, _video, _words, _durations, path: Path(path).write_text("captions")), \
                     mock.patch.object(pipeline, "sh", side_effect=write_output):
                        pipeline.main()

                self.assertEqual(pick_topic.call_count, 1)
                self.assertEqual(make_script.call_count, 1)
                self.assertEqual(make_tts.call_count, 6)
                self.assertTrue((output / "2026-12-03" / "metadata.json").exists())
                self.assertTrue(json.loads((output / "2026-12-03" / "run_state.json").read_text())["completed"])
            finally:
                sys.argv = original_argv

    def test_upload_queue_continues_after_failed_video(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir)
            for name in ("2026-12-01", "2026-12-02"):
                (output / name).mkdir()
            with mock.patch.object(server, "OUT", output), \
                 mock.patch.object(server, "upload_one", return_value=False) as upload:
                self.assertEqual(server.upload_pending(), 0)
            self.assertEqual(upload.call_count, 2)

    def test_invalid_grant_keeps_video_pending_and_notifies_reconnect_action(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            date_dir = root / "output" / "2026-12-03"
            date_dir.mkdir(parents=True)
            (date_dir / "final.mp4").write_bytes(b"video")
            (date_dir / "metadata.json").write_text(json.dumps({"title": "Test", "tags": []}))
            (root / "token_channel.json").write_text("{}")
            (root / "channels.json").write_text(json.dumps([
                {"id": "channel", "name": "My Channel", "token_file": "token_channel.json"}
            ]))
            fake_youtube = SimpleNamespace(
                upload_video=mock.Mock(side_effect=RuntimeError("invalid_grant: Token revoked")))
            with mock.patch.object(server, "ROOT", root), \
                 mock.patch.object(server, "CHANNELS_FILE", root / "channels.json"), \
                 mock.patch.object(server, "UPLOADS_FILE", root / "uploads.json"), \
                 mock.patch.object(server, "cfg", return_value={"upload_mode": "channel"}), \
                 mock.patch.object(server, "active_keys", return_value=[]), \
                 mock.patch.object(server, "nvidia_key", return_value=""), \
                 mock.patch.object(server, "freemodel_key", return_value=""), \
                 mock.patch.object(server.content_safety, "inspect_scene_images", return_value={
                     "safe": True, "image_count": 1, "findings": [],
                 }), \
                 mock.patch.object(server, "notify_failure") as notify, \
                 mock.patch.dict(sys.modules, {"youtube": fake_youtube}):
                result = server.upload_one(date_dir)

            self.assertFalse(result)
            self.assertFalse((root / "uploads.json").exists())
            self.assertIn("invalid_grant", server.S.last_upload_error)
            self.assertIn("Reconnect this specific YouTube channel", notify.call_args.args[2])

    def test_notification_sends_to_configured_channels_only(self):
        settings = {
            "email": {"enabled": True},
            "telegram": {"enabled": True},
            "whatsapp": {"enabled": False},
        }
        with mock.patch.object(notifications, "_send_email") as send_email, \
             mock.patch.object(notifications, "_send_telegram") as send_telegram, \
             mock.patch.object(notifications, "_send_whatsapp") as send_whatsapp:
            results = notifications.send_alert(settings, "failure", "details")

        self.assertEqual([item["channel"] for item in results], ["email", "telegram"])
        self.assertTrue(all(item["ok"] for item in results))
        send_email.assert_called_once()
        send_telegram.assert_called_once()
        send_whatsapp.assert_not_called()

    def test_notification_secrets_are_saved_restrictively_and_not_returned(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "notifications.json"
            config = notifications.load_settings(path)
            config["telegram"].update({"enabled": True, "bot_token": "secret-token", "chat_id": "123"})
            notifications.save_settings(path, config)
            status = notifications.public_status(notifications.load_settings(path))

            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertTrue(status["telegram"]["configured"])
            self.assertNotIn("secret-token", json.dumps(status))

    def test_notification_settings_preserve_blank_secret_fields(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "notifications.json"
            notifications.save_settings(path, {
                "email": {},
                "telegram": {"enabled": False, "bot_token": "existing-secret", "chat_id": "123"},
                "whatsapp": {},
            })
            request = server.NotificationSettingsIn(telegram={
                "enabled": True, "bot_token": "", "chat_id": "123"})
            with mock.patch.object(server, "NOTIFICATIONS_FILE", path):
                result = server.set_notification_settings(request)
            saved = notifications.load_settings(path)

            self.assertTrue(result["ok"])
            self.assertTrue(saved["telegram"]["enabled"])
            self.assertEqual(saved["telegram"]["bot_token"], "existing-secret")
            self.assertNotIn("existing-secret", json.dumps(result))


if __name__ == "__main__":
    unittest.main()