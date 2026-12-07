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
    def __init__(self, exit_code, lines=(), on_wait=None):
        self.stdout = iter(lines)
        self.exit_code = exit_code
        self.on_wait = on_wait

    def wait(self):
        if self.on_wait:
            self.on_wait()
        return self.exit_code


class FailureRecoveryTests(unittest.TestCase):
    def tearDown(self):
        server.S.running = False
        server.S.uploading = False
        server.S.last_upload_error = ""
        server.S.last_outcome = None
        server.S.next_upload_retry = 0

    def test_script_fallback_tries_freemodel_after_nvidia_failure(self):
        def keys(provider):
            return {"nvidia": ["nvidia-test"], "freemodel": ["freemodel-test"]}.get(provider, [])

        with mock.patch.object(pipeline, "provider_keys", side_effect=keys), \
             mock.patch.object(pipeline, "nvidia_chat_completion",
                               side_effect=RuntimeError("NVIDIA unavailable")), \
             mock.patch.object(pipeline, "freemodel_chat_completion",
                               return_value='{"title":"recovered"}') as freemodel, \
             mock.patch.object(pipeline, "record_usage"):
            result = pipeline.llm_json(
                {"script_provider": "nvidia", "script_fallback": True,
                 "script_models": {"freemodel": "gpt-6-luna"}},
                "Return a JSON object.", check=lambda data: bool(data.get("title")))

        self.assertEqual(result, {"title": "recovered"})
        self.assertEqual(freemodel.call_args.args[0], "freemodel-test")

    def test_invalid_provider_json_also_falls_through_to_next_provider(self):
        def keys(provider):
            return {"nvidia": ["nvidia-test"], "freemodel": ["freemodel-test"]}.get(provider, [])

        with mock.patch.object(pipeline, "provider_keys", side_effect=keys), \
             mock.patch.object(pipeline, "nvidia_chat_completion", return_value="not-json"), \
             mock.patch.object(pipeline, "freemodel_chat_completion",
                               return_value='{"topics":["recovered topic"]}'), \
             mock.patch.object(pipeline, "record_usage"):
            result = pipeline.llm_json(
                {"script_provider": "nvidia", "script_fallback": True},
                "Return topics.", check=lambda data: isinstance(data, dict) and bool(data.get("topics")))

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
            run = output / "2026-12-03_0000_test"
            run.mkdir(parents=True)
            (run / "run_state.json").write_text(json.dumps({"completed": False, "stage": "render"}))
            process_codes = [1, 1, 0]
            commands = []
            pending_saved = {}
            channel = {"id": "test", "name": "Channel", "enabled": True,
                       "youtube": True, "interval_minutes": 60}

            def start_process(command, **_kwargs):
                commands.append(command)
                code = process_codes.pop(0)
                run_dir = output / command[-1]

                def complete_success():
                    run_dir.mkdir(parents=True, exist_ok=True)
                    (run_dir / "final.mp4").write_bytes(b"valid test video")
                    (run_dir / "metadata.json").write_text(json.dumps({"title": "Recovered"}))

                return FakeProcess(code, [f"attempt {3 - len(process_codes)}\n"],
                                   complete_success if code == 0 else None)

            def save_pending(pending):
                pending_saved.update(pending)

            with mock.patch.object(server, "OUT", output), \
                 mock.patch.object(server, "ROOT", Path(temp_dir)), \
                 mock.patch.object(server, "get_channel", return_value=channel), \
                 mock.patch.object(server, "load_pending_uploads", return_value={}), \
                 mock.patch.object(server, "save_pending_uploads", side_effect=save_pending), \
                 mock.patch.object(server, "set_next_run"), \
                 mock.patch.object(server, "_calc_next_run_time", return_value=1000), \
                 mock.patch.object(server.drive_backup, "backup_to_drive", return_value=None), \
                 mock.patch.object(server.subprocess, "Popen", side_effect=start_process), \
                 mock.patch.object(server, "_clear_notification"), \
                 mock.patch.object(server.time, "sleep"):
                server.run_pipeline("test", "scheduled")

            self.assertEqual(len(commands), 3)
            self.assertTrue(all(command[-2:] == ["--date", run.name] for command in commands))
            self.assertEqual(server.S.last_outcome, "ok")
            self.assertIn(run.name, pending_saved)

    def test_pipeline_resume_reuses_saved_topic_script_voice_and_images(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "output"
            state_file = Path(temp_dir) / "state.json"
            config = json.loads((APP_DIR / "config.defaults.json").read_text())
            config.update({"niches": ["history"], "niche_prompts": {"history": "history"},
                           "scene_count": 6, "language": "en"})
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

            def render_scene(*args, **_kwargs):
                scene_path = args[2]
                Path(scene_path).write_bytes(b"scene video")

            def render_final(*args, **_kwargs):
                Path(args[6]).write_bytes(b"final video")
                return "local"

            def write_ass(_caption, _video, _words, _slots, path):
                Path(path).write_text("captions")

            try:
                with mock.patch.object(pipeline, "OUT_ROOT", output), \
                     mock.patch.object(pipeline, "ROOT", Path(temp_dir)), \
                     mock.patch.object(pipeline, "STATE_FILE", state_file), \
                     mock.patch.object(pipeline, "load_config", return_value=config), \
                     mock.patch.object(pipeline, "pick_topic", return_value=("history", "saved topic")) as pick_topic, \
                     mock.patch.object(pipeline, "make_script", return_value=script) as make_script, \
                     mock.patch.object(pipeline, "make_tts", side_effect=write_tts) as make_tts, \
                     mock.patch.object(pipeline.content_safety, "inspect_image",
                                       return_value={"safe": True, "findings": []}), \
                     mock.patch.object(pipeline.content_safety, "inspect_scene_images", return_value={
                         "safe": True, "image_count": 6, "findings": [],
                     }), \
                     mock.patch.object(server.render_backends, "backend_order", return_value=["local"]), \
                     mock.patch.object(pipeline, "ffprobe_duration", return_value=1.0):
                    with mock.patch.object(pipeline, "scene_video",
                                           side_effect=RuntimeError("temporary render error")):
                        with self.assertRaisesRegex(RuntimeError, "temporary render error"):
                            pipeline.main()

                    run_state = json.loads((output / "2026-12-03" / "run_state.json").read_text())
                    self.assertEqual(run_state["topic"], "saved topic")
                    self.assertFalse(run_state["completed"])

                    with mock.patch.object(pipeline, "scene_video", side_effect=render_scene), \
                         mock.patch.object(pipeline, "join_scenes",
                                           side_effect=lambda *_args: Path(_args[3]).write_bytes(b"silent")), \
                         mock.patch.object(pipeline, "concat_audio",
                                           side_effect=lambda _files, gap, out_path: Path(out_path).write_bytes(b"audio")), \
                         mock.patch.object(pipeline, "apply_voice_audio_style",
                                           side_effect=lambda audio, *_args: audio), \
                         mock.patch.object(pipeline, "add_music",
                                           side_effect=lambda _cfg, audio, *_args: (audio, None)), \
                         mock.patch.object(pipeline, "build_ass", side_effect=write_ass), \
                         mock.patch.object(server.render_backends, "render_final", side_effect=render_final), \
                         mock.patch.object(pipeline, "record_usage"):
                        pipeline.main()

                self.assertEqual(pick_topic.call_count, 1)
                self.assertEqual(make_script.call_count, 1)
                self.assertEqual(make_tts.call_count, 6)
                self.assertEqual(json.loads((output / "2026-12-03" / "run_state.json").read_text())["image_sources"],
                                 ["placeholder"] * 6)
                self.assertTrue((output / "2026-12-03" / "metadata.json").exists())
                self.assertTrue(json.loads((output / "2026-12-03" / "run_state.json").read_text())["completed"])
            finally:
                sys.argv = original_argv

    def test_upload_queue_stops_at_first_failed_video(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir)
            for name in ("2026-12-01", "2026-12-02"):
                (output / name).mkdir()
            with mock.patch.object(server, "OUT", output), \
                 mock.patch.object(server, "upload_one", return_value=False) as upload:
                self.assertEqual(server.upload_pending(), 0)
            upload.assert_called_once()

    def test_invalid_grant_keeps_video_pending_and_notifies_reconnect_action(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            date_dir = root / "output" / "2026-12-03"
            date_dir.mkdir(parents=True)
            (date_dir / "final.mp4").write_bytes(b"video")
            (date_dir / "metadata.json").write_text(json.dumps({"title": "Test", "tags": []}))
            channel = {"id": "channel", "name": "My Channel", "token_file": "token_channel.json",
                       "youtube": True, "privacy": "public"}
            fake_youtube = SimpleNamespace(
                upload_video=mock.Mock(side_effect=RuntimeError("invalid_grant: Token revoked")))
            with mock.patch.object(server, "get_channel", return_value=channel), \
                 mock.patch.object(server, "is_connected", return_value=True), \
                 mock.patch.object(server, "UPLOADS_FILE", root / "uploads.json"), \
                 mock.patch.object(server, "KEYS_FILE", root / "keys.json"), \
                 mock.patch.object(server, "NOTIFICATIONS_FILE", root / "notifications.json"), \
                 mock.patch.object(server.content_safety, "inspect_scene_images", return_value={
                     "safe": True, "image_count": 1, "findings": [],
                 }), \
                 mock.patch.object(server, "notify_failure") as notify, \
                 mock.patch.dict(sys.modules, {"youtube": fake_youtube}):
                result = server.upload_one(date_dir, force_channel="channel")

            self.assertEqual(result, "failed")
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