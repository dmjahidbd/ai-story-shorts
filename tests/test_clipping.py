import asyncio
import io
import json
import shutil
import sys
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

import clipping_pipeline
import server


class ClippingPipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp_logs = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_logs.cleanup)
        log_patch = patch.object(server, "CLIP_LOG_FILE", Path(self.temp_logs.name) / "clip_logs.json")
        log_patch.start()
        self.addCleanup(log_patch.stop)

    def test_pyav_version_is_pinned_for_faster_whisper_compatibility(self):
        requirements = (APP_DIR.parent / "requirements.txt").read_text().splitlines()
        av_requirement = next((line.replace(" ", "") for line in requirements
                               if line.lower().startswith("av")), "")

        self.assertIn("<19", av_requirement)

    def test_downloader_uses_python_package_and_reports_download_progress(self):
        progress_updates = []

        class FakeYoutubeDL:
            last_options = None

            def __init__(self, options):
                self.options = options
                type(self).last_options = options

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def download(self, urls):
                self.asserted_urls = urls
                self.options["progress_hooks"][0]({
                    "status": "downloading",
                    "downloaded_bytes": 50,
                    "total_bytes": 100,
                })
                output_path = self.options["outtmpl"].replace("%(id)s.%(ext)s", "source.mp4")
                Path(output_path).write_bytes(b"video")
                self.options["progress_hooks"][0]({"status": "finished"})

        fake_module = __import__("types").ModuleType("yt_dlp")
        fake_module.YoutubeDL = FakeYoutubeDL
        with tempfile.TemporaryDirectory() as temp_dir, \
             patch.dict(sys.modules, {"yt_dlp": fake_module}):
            video_path = clipping_pipeline.download_video(
                "https://example.com/video", temp_dir,
                cookies_file="/private/youtube_cookies.txt",
                progress_cb=lambda status, message, **kwargs:
                    progress_updates.append((status, message, kwargs)),
            )

        self.assertTrue(video_path.endswith("source.mp4"))
        self.assertEqual(FakeYoutubeDL.last_options["cookiefile"], "/private/youtube_cookies.txt")
        self.assertEqual(FakeYoutubeDL.last_options["remote_components"], ["ejs:github"])
        self.assertEqual(
            FakeYoutubeDL.last_options["extractor_args"],
            {"youtube": {"player_js_variant": ["tv"]}},
        )
        self.assertTrue(any("50%" in message for _, message, _ in progress_updates))
        self.assertTrue(any(kwargs.get("stage_percent") == 50 for _, _, kwargs in progress_updates))

    def test_downloader_uses_uploaded_local_file_without_yt_dlp(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "uploaded-source.mp4"
            source_path.write_bytes(b"video")
            with patch.dict(sys.modules, {"yt_dlp": None}):
                result = clipping_pipeline.download_video(str(source_path), temp_dir)

        self.assertEqual(Path(result), source_path.resolve())

    def test_downloader_retries_with_general_format_when_preferred_formats_are_unavailable(self):
        formats = []

        class FakeYoutubeDL:
            def __init__(self, options):
                self.options = options
                formats.append(options["format"])

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def download(self, _urls):
                if len(formats) == 1:
                    raise RuntimeError("Requested format is not available")
                output_path = self.options["outtmpl"].replace("%(id)s.%(ext)s", "source.webm")
                Path(output_path).write_bytes(b"video")
                return 0

        fake_module = __import__("types").ModuleType("yt_dlp")
        fake_module.YoutubeDL = FakeYoutubeDL
        with tempfile.TemporaryDirectory() as temp_dir, \
             patch.dict(sys.modules, {"yt_dlp": fake_module}):
            video_path = clipping_pipeline.download_video("https://example.com/video", temp_dir)

        self.assertEqual(formats, ["bestvideo*+bestaudio/best", "best"])
        self.assertTrue(video_path.endswith("source.webm"))

    def test_unavailable_formats_explain_youtube_javascript_requirements(self):
        class FakeYoutubeDL:
            def __init__(self, _options):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def download(self, _urls):
                raise RuntimeError("Requested format is not available")

        fake_module = __import__("types").ModuleType("yt_dlp")
        fake_module.YoutubeDL = FakeYoutubeDL
        with tempfile.TemporaryDirectory() as temp_dir, \
             patch.dict(sys.modules, {"yt_dlp": fake_module}):
            with self.assertRaisesRegex(RuntimeError, r"yt-dlp\[default\].*Deno"):
                clipping_pipeline.download_video("https://example.com/video", temp_dir)

    def test_clipping_cookie_upload_is_private_and_not_returned(self):
        cookie_content = (
            "# Netscape HTTP Cookie File\n"
            ".youtube.com\tTRUE\t/\tTRUE\t0\tSID\tprivate-cookie-value\n"
        ).encode()
        upload = server.UploadFile(filename="youtube_cookies.txt", file=io.BytesIO(cookie_content))
        with tempfile.TemporaryDirectory() as temp_dir:
            cookie_path = Path(temp_dir) / "youtube_cookies.txt"
            with patch.object(server, "CLIP_COOKIES_FILE", cookie_path):
                result = asyncio.run(server.upload_clipping_cookies(upload))

            self.assertTrue(result["ok"])
            self.assertEqual(cookie_path.read_bytes(), cookie_content)
            self.assertEqual(cookie_path.stat().st_mode & 0o777, 0o600)
            self.assertNotIn("private-cookie-value", str(result))

    def test_clipping_cookie_upload_rejects_non_youtube_cookie_file(self):
        upload = server.UploadFile(filename="cookies.txt", file=io.BytesIO(b"not a cookie file"))
        with tempfile.TemporaryDirectory() as temp_dir:
            cookie_path = Path(temp_dir) / "youtube_cookies.txt"
            with patch.object(server, "CLIP_COOKIES_FILE", cookie_path):
                result = asyncio.run(server.upload_clipping_cookies(upload))

            self.assertFalse(result["ok"])
            self.assertFalse(cookie_path.exists())

    def test_clipping_activity_uses_its_own_log(self):
        with patch.object(server.S, "log") as studio_log:
            server._clip_log("clip event")
            response = server.get_clipping_logs()

        studio_log.assert_not_called()
        self.assertEqual(response["logs"][-1]["message"], "clip event")

    def test_exact_clip_duration_source_produces_a_highlight(self):
        segments = [
            {"start": 0.0, "end": 20.0, "text": "A surprising start to this story."},
            {"start": 20.0, "end": 60.0, "text": "The hidden truth is finally revealed!"},
        ]
        clips = clipping_pipeline.find_highlights(segments, num_clips=1, clip_duration=60)
        self.assertEqual(len(clips), 1)
        self.assertEqual(clips[0]["start"], 0)
        self.assertEqual(clips[0]["end"], 60)

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg is required for the local pipeline smoke test")
    def test_pipeline_renders_a_real_clip_from_a_local_test_video(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "source.mp4"
            subprocess.run([
                "ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                "color=c=blue:s=640x360:d=10", "-f", "lavfi", "-i",
                "sine=frequency=440:duration=10", "-shortest", "-c:v", "libx264",
                "-pix_fmt", "yuv420p", "-c:a", "aac", str(source_path),
            ], check=True, capture_output=True)
            segments = [
                {"start": 0.0, "end": 5.0, "text": "An incredible start to this story!"},
                {"start": 5.0, "end": 10.0, "text": "And here is the surprising ending."},
            ]
            with patch.object(clipping_pipeline, "download_video", return_value=str(source_path)), \
                 patch.object(clipping_pipeline, "transcribe_video", return_value=segments):
                clips = clipping_pipeline.process_video(
                    "https://example.com/test", temp_dir, num_clips=1, clip_duration=5,
                    auto_reframe=True,
                )

            self.assertEqual(len(clips), 1)
            self.assertTrue(Path(clips[0]["path"]).is_file())
            self.assertGreater(Path(clips[0]["path"]).stat().st_size, 0)

    def test_clip_filter_scales_before_center_crop(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            input_path = Path(temp_dir) / "source.mp4"
            output_path = Path(temp_dir) / "clip.mp4"
            input_path.touch()

            with patch.object(clipping_pipeline.subprocess, "run",
                              return_value=SimpleNamespace(returncode=0, stderr="")) as run:
                clipping_pipeline.clip_video(str(input_path), 0, 10, str(output_path))

            command = run.call_args.args[0]
            video_filter = command[command.index("-vf") + 1]
            self.assertIn("scale=1080:1920:force_original_aspect_ratio=increase", video_filter)
            self.assertIn("crop=1080:1920", video_filter)
            self.assertNotIn("iw*2", video_filter)

    def test_auto_reframe_crop_tracks_face_position_and_stays_inside_frame(self):
        center = clipping_pipeline._crop_geometry(1920, 1080)
        left = clipping_pipeline._crop_geometry(1920, 1080, (200, 540))
        right = clipping_pipeline._crop_geometry(1920, 1080, (1700, 540))

        self.assertEqual(center[:2], left[:2])
        self.assertEqual(center[:2], right[:2])
        self.assertLess(left[2], center[2])
        self.assertGreater(right[2], center[2])
        self.assertGreaterEqual(left[2], 0)
        self.assertLessEqual(right[2] + right[0], 1920)

    def test_clip_video_builds_auto_reframe_voice_music_and_transition_filters(self):
        fake_cv2 = __import__("types").ModuleType("cv2")
        fake_cv2.CAP_PROP_FRAME_WIDTH = 3
        fake_cv2.CAP_PROP_FRAME_HEIGHT = 4
        fake_cv2.VideoCapture = lambda _path: SimpleNamespace(
            get=lambda prop: 1920 if prop == fake_cv2.CAP_PROP_FRAME_WIDTH else 1080,
            release=lambda: None,
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            input_path = Path(temp_dir) / "source.mp4"
            music_path = Path(temp_dir) / "music.mp3"
            output_path = Path(temp_dir) / "clip.mp4"
            input_path.touch()
            music_path.touch()
            with patch.dict(sys.modules, {"cv2": fake_cv2}), \
                 patch.object(clipping_pipeline, "_detect_face_center", return_value=(200, 540)), \
                 patch.object(clipping_pipeline.subprocess, "run",
                              return_value=SimpleNamespace(returncode=0, stderr="")) as run:
                clipping_pipeline.clip_video(
                    str(input_path), 0, 10, str(output_path), auto_reframe=True,
                    voice_style="clear", music_path=str(music_path), transition_effect="flash",
                )

        command = run.call_args.args[0]
        video_filter = command[command.index("-vf") + 1]
        audio_graph = command[command.index("-filter_complex") + 1]
        self.assertIn("crop=606:1080:0:0", video_filter)
        self.assertIn("fade=t=in", video_filter)
        self.assertIn("color=white", video_filter)
        self.assertIn("sidechaincompress", audio_graph)
        self.assertIn("amix=inputs=2", audio_graph)
        self.assertIn("highpass=f=90", audio_graph)

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg is required for the effects smoke test")
    def test_clip_video_renders_music_voice_treatment_and_fade(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "source.mp4"
            music_path = Path(temp_dir) / "music.wav"
            output_path = Path(temp_dir) / "clip.mp4"
            subprocess.run([
                "ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                "color=c=blue:s=640x360:d=3", "-f", "lavfi", "-i",
                "sine=frequency=440:duration=3", "-shortest", "-c:v", "libx264",
                "-pix_fmt", "yuv420p", "-c:a", "aac", str(source_path),
            ], check=True, capture_output=True)
            subprocess.run([
                "ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                "sine=frequency=220:duration=2", "-c:a", "pcm_s16le", str(music_path),
            ], check=True, capture_output=True)

            result = clipping_pipeline.clip_video(
                str(source_path), 0, 2, str(output_path), voice_style="clear",
                music_path=str(music_path), transition_effect="flash",
            )
            self.assertEqual(result, str(output_path))
            self.assertTrue(output_path.is_file())
            self.assertGreater(output_path.stat().st_size, 0)

    def test_worker_persists_progress_and_completed_clips(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            jobs_file = Path(temp_dir) / "clip_jobs.json"
            job = {"id": "test-job", "status": "starting", "clips": []}

            job.update({"auto_reframe": True, "voice_style": "warm", "transition_effect": "flash"})
            process_options = []

            def fake_process_video(url, output_dir, num_clips, clip_duration, language,
                                   llm_json=None, progress_cb=None, cookies_file=None, **options):
                process_options.append(options)
                progress_cb("transcribing", "Transcribing audio...")
                progress_cb("clipping", "Clipping clip 2", clip_current=2, clip_total=5)
                return [{"path": "/tmp/clip.mp4", "title": "Test clip",
                         "start": 0, "end": 60, "score": 0.9}]

            with patch.object(server, "CLIP_JOBS_FILE", jobs_file):
                server.save_clip_jobs({job["id"]: job})
                saved_progress = []
                persist_clip_job = server._persist_clip_job

                def capture_progress(job_id, job_data):
                    saved_progress.append(dict(job_data))
                    persist_clip_job(job_id, job_data)

                with patch.object(server, "load_config", return_value={}), \
                     patch.object(clipping_pipeline, "process_video", side_effect=fake_process_video), \
                     patch.object(server, "_persist_clip_job", side_effect=capture_progress):
                    server._clip_worker(job["id"], ["https://example.com/video"], 1, 60,
                                        "", "", job, "save")

                saved_job = server.load_clip_jobs()[job["id"]]
                clipping_update = next(p for p in saved_progress if p.get("progress_stage") == "clipping")
                self.assertEqual(clipping_update["clip_current"], 2)
                self.assertEqual(clipping_update["clip_total"], 5)
                self.assertEqual(clipping_update["progress_percent"], 77)
                self.assertEqual(saved_job["status"], "done")
                self.assertEqual(saved_job["progress_percent"], 100)
                self.assertEqual(saved_job["message"], "Created 1 clips from 1 video(s)")
                self.assertEqual(len(saved_job["clips"]), 1)
                self.assertEqual(saved_job["clips"][0]["path"], "/tmp/clip.mp4")
                self.assertEqual(process_options[0]["auto_reframe"], True)
                self.assertEqual(process_options[0]["voice_style"], "warm")
                self.assertEqual(process_options[0]["transition_effect"], "flash")

    def test_restart_marks_active_clipping_jobs_interrupted(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            jobs_file = Path(temp_dir) / "clip_jobs.json"
            jobs = {
                "active": {"id": "active", "status": "transcribing", "clips": []},
                "done": {"id": "done", "status": "done", "clips": []},
            }
            with patch.object(server, "CLIP_JOBS_FILE", jobs_file):
                server.save_clip_jobs(jobs)
                server.recover_interrupted_clip_jobs()
                saved_jobs = server.load_clip_jobs()

            self.assertEqual(saved_jobs["active"]["status"], "error")
            self.assertIn("server restart", saved_jobs["active"]["message"])
            self.assertEqual(saved_jobs["done"]["status"], "done")

    def test_worker_exposes_source_failure_in_job(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            jobs_file = Path(temp_dir) / "clip_jobs.json"
            job = {"id": "failed-job", "status": "queued", "clips": []}

            with patch.object(server, "CLIP_JOBS_FILE", jobs_file), \
                 patch.object(server, "load_config", return_value={}), \
                 patch.object(clipping_pipeline, "process_video",
                              side_effect=RuntimeError("yt-dlp source unavailable")):
                server._clip_worker(job["id"], ["https://example.com/video"], 1, 60,
                                    "", "", job, "save")
                saved_job = server.load_clip_jobs()[job["id"]]

            self.assertEqual(saved_job["status"], "error")
            self.assertIn("yt-dlp source unavailable", saved_job["message"])
            self.assertEqual(saved_job["errors"][0]["message"], "yt-dlp source unavailable")

    def test_clipping_job_is_added_to_its_own_queue(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            jobs_file = Path(temp_dir) / "clip_jobs.json"
            queue_file = Path(temp_dir) / "clip_queue.json"
            with patch.object(server, "CLIP_JOBS_FILE", jobs_file), \
                 patch.object(server, "CLIP_QUEUE_FILE", queue_file), \
                 patch.object(server.threading, "Thread") as thread:
                response = server.start_clipping(server.ClipJobIn(
                    urls=["https://example.com/video"], upload_mode="save"))
                jobs = server.load_clip_jobs()
                queue = server.load_clip_queue()

            self.assertTrue(response["ok"])
            self.assertEqual(jobs[response["job_id"]]["status"], "queued")
            self.assertEqual(queue, [response["job_id"]])
            thread.assert_not_called()

    def test_clipping_job_saves_selected_effect_settings(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch.object(server, "CLIP_JOBS_FILE", Path(temp_dir) / "jobs.json"), \
                 patch.object(server, "CLIP_QUEUE_FILE", Path(temp_dir) / "queue.json"), \
                 patch.object(server, "music_tracks", return_value=["royalty-free.mp3"]), \
                 patch.object(server.threading, "Thread"):
                response = server.start_clipping(server.ClipJobIn(
                    urls=["https://example.com/video"], upload_mode="save",
                    auto_reframe=True, voice_style="warm", music_track="royalty-free.mp3",
                    transition_effect="flash",
                ))
                saved_job = server.load_clip_jobs()[response["job_id"]]

        self.assertTrue(response["ok"])
        self.assertTrue(saved_job["auto_reframe"])
        self.assertEqual(saved_job["voice_style"], "warm")
        self.assertEqual(saved_job["music_track"], "royalty-free.mp3")
        self.assertEqual(saved_job["transition_effect"], "flash")

    def test_uploaded_clip_source_is_saved_and_queued_without_a_url(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            channels_file = temp_path / "channels.json"
            channels_file.write_text(json.dumps([
                {"id": "clip-1", "name": "Clips", "type": "clipping", "clip_sources": []}
            ]))
            source_id = "a" * 32
            source_dir = temp_path / "sources"
            source_dir.mkdir()
            source_path = source_dir / f"{source_id}.mp4"
            source_path.write_bytes(b"video")
            (source_dir / f"{source_id}.json").write_text(json.dumps({
                "extension": ".mp4", "filename": "source.mp4",
            }))

            with patch.object(server, "CHANNELS_FILE", channels_file), \
                 patch.object(server, "CLIP_SOURCE_DIR", source_dir), \
                 patch.object(server, "CLIP_JOBS_FILE", temp_path / "jobs.json"), \
                 patch.object(server, "CLIP_QUEUE_FILE", temp_path / "queue.json"), \
                 patch.object(server.threading, "Thread"):
                response = server.start_clipping(server.ClipJobIn(
                    source_file_id=source_id, source_id="source-1", channel_id="clip-1",
                    num_clips=4, clip_duration=60, upload_mode="schedule",
                ))
                job = server.load_clip_jobs()[response["job_id"]]
                saved_channel = server.load_channels()[0]

            self.assertTrue(response["ok"])
            self.assertEqual(job["urls"], [f"uploaded://{source_id}"])
            self.assertEqual(job["source_labels"], ["source.mp4"])
            self.assertEqual(saved_channel["clip_sources"][0]["source_file_id"], source_id)
            self.assertEqual(saved_channel["clip_sources"][0]["num_clips"], 4)

    def test_clipping_source_upload_assembles_chunks_and_sets_private_permissions(self):
        video_bytes = b"uploaded video source"
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            with patch.object(server, "CLIP_SOURCE_DIR", temp_path / "sources"), \
                 patch.object(server, "CLIP_SOURCE_UPLOADS_DIR", temp_path / "uploads"), \
                 patch.object(server, "get_channel", return_value={"id": "clip-1", "type": "clipping"}), \
                 patch.object(server.S, "log"):
                started = server.start_clip_source_upload(server.ClipSourceUploadIn(
                    channel_id="clip-1", source_id="source-1", filename="source.mp4",
                    size=len(video_bytes),
                ))
                uploaded = asyncio.run(server.upload_clip_source_chunk(
                    started["upload_id"], 0,
                    server.UploadFile(filename="source.mp4", file=io.BytesIO(video_bytes)),
                ))
                completed = server.complete_clip_source_upload(started["upload_id"])
                source_path = server._clip_source_path(completed["source_file_id"])

            self.assertTrue(started["ok"])
            self.assertTrue(uploaded["ok"])
            self.assertTrue(completed["ok"])
            self.assertEqual(source_path.read_bytes(), video_bytes)
            self.assertEqual(source_path.stat().st_mode & 0o777, 0o600)

    def test_clipping_worker_processes_uploaded_source_as_local_file(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            source_id = "b" * 32
            source_dir = temp_path / "sources"
            source_dir.mkdir()
            source_path = source_dir / f"{source_id}.mp4"
            source_path.write_bytes(b"video")
            (source_dir / f"{source_id}.json").write_text(json.dumps({"extension": ".mp4"}))
            job = {"id": "uploaded-job", "status": "queued", "clips": [],
                   "source_labels": ["uploaded-source.mp4"]}
            received = []

            def fake_process_video(path, *_args, **_kwargs):
                received.append(path)
                return [{"path": "/tmp/clip.mp4", "title": "Clip", "start": 0, "end": 60}]

            with patch.object(server, "CLIP_SOURCE_DIR", source_dir), \
                 patch.object(server, "CLIP_JOBS_FILE", temp_path / "jobs.json"), \
                 patch.object(server, "load_config", return_value={}), \
                 patch.object(clipping_pipeline, "process_video", side_effect=fake_process_video):
                server._clip_worker(job["id"], [f"uploaded://{source_id}"], 1, 60,
                                    "", "", job, "save")
                saved_job = server.load_clip_jobs()[job["id"]]

            self.assertEqual(received, [str(source_path)])
            self.assertEqual(saved_job["status"], "done")
            self.assertEqual(saved_job["clips"][0]["source_url"], "uploaded-source.mp4")

    def test_failed_clipping_job_can_be_restarted_with_saved_settings(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            jobs_file = Path(temp_dir) / "clip_jobs.json"
            queue_file = Path(temp_dir) / "clip_queue.json"
            failed_job = {
                "id": "failed-job",
                "status": "error",
                "urls": ["https://example.com/source"],
                "num_clips": 7,
                "clip_duration": 90,
                "language": "en",
                "channel_id": "clip-channel",
                "source_id": "saved-source",
                "auto_source_key": "source-key",
                "upload_mode": "schedule",
                "message": "Original failure reason",
                "clips": [],
            }
            with patch.object(server, "CLIP_JOBS_FILE", jobs_file), \
                 patch.object(server, "CLIP_QUEUE_FILE", queue_file), \
                 patch.object(server, "_clip_log"):
                server.save_clip_jobs({failed_job["id"]: failed_job})
                response = server.retry_clipping_job(failed_job["id"])
                jobs = server.load_clip_jobs()
                queue = server.load_clip_queue()

            self.assertTrue(response["ok"])
            self.assertNotEqual(response["job_id"], failed_job["id"])
            retried_job = jobs[response["job_id"]]
            self.assertEqual(retried_job["status"], "queued")
            self.assertEqual(retried_job["urls"], failed_job["urls"])
            self.assertEqual(retried_job["num_clips"], 7)
            self.assertEqual(retried_job["clip_duration"], 90)
            self.assertEqual(retried_job["language"], "en")
            self.assertEqual(retried_job["channel_id"], "clip-channel")
            self.assertEqual(retried_job["source_id"], "saved-source")
            self.assertEqual(retried_job["auto_source_key"], "source-key")
            self.assertEqual(retried_job["upload_mode"], "schedule")
            self.assertEqual(jobs[failed_job["id"]]["status"], "error")
            self.assertEqual(jobs[failed_job["id"]]["message"], "Original failure reason")
            self.assertEqual(jobs[failed_job["id"]]["retry_job_id"], response["job_id"])
            self.assertEqual(queue, [response["job_id"]])

    def test_retry_reuses_active_attempt_and_rejects_non_failed_job(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            jobs_file = Path(temp_dir) / "clip_jobs.json"
            queue_file = Path(temp_dir) / "clip_queue.json"
            jobs = {
                "failed-job": {
                    "id": "failed-job", "status": "error",
                    "urls": ["https://example.com/source"], "num_clips": 5,
                    "clip_duration": 60,
                    "retry_job_id": "retry-job",
                },
                "retry-job": {"id": "retry-job", "status": "queued"},
                "done-job": {"id": "done-job", "status": "done"},
            }
            with patch.object(server, "CLIP_JOBS_FILE", jobs_file), \
                 patch.object(server, "CLIP_QUEUE_FILE", queue_file), \
                 patch.object(server, "_clip_log"):
                server.save_clip_jobs(jobs)
                server.save_clip_queue(["retry-job"])
                active_response = server.retry_clipping_job("failed-job")
                done_response = server.retry_clipping_job("done-job")
                queue = server.load_clip_queue()

            self.assertTrue(active_response["ok"])
            self.assertTrue(active_response["existing"])
            self.assertEqual(active_response["job_id"], "retry-job")
            self.assertFalse(done_response["ok"])
            self.assertEqual(queue, ["retry-job"])

    def test_clipping_channel_facebook_page_is_persisted(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            channels_file = Path(temp_dir) / "channels.json"
            channels_file.write_text(json.dumps([
                {"id": "clip-1", "name": "Clips", "type": "clipping", "fb_page_id": ""}
            ]))
            with patch.object(server, "CHANNELS_FILE", channels_file):
                response = server.set_channel_fb_page("clip-1", server.FbPageIn(fb_page_id="page-1"))
                saved = server.load_channels()[0]

            self.assertTrue(response["ok"])
            self.assertEqual(saved["fb_page_id"], "page-1")
            self.assertTrue(saved["post_to_facebook"])

    def test_existing_clipping_quota_is_migrated_without_reset(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            channels_file = Path(temp_dir) / "channels.json"
            channels_file.write_text(json.dumps([
                {"id": "clip-1", "name": "Clips", "type": "clipping", "daily_video_count": 20}
            ]))
            with patch.object(server, "CHANNELS_FILE", channels_file):
                channel = server.load_channels()[0]

            self.assertEqual(channel["clip_uploads_per_day"], 20)

    def test_partial_channel_save_preserves_clipping_and_social_settings(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            channels_file = Path(temp_dir) / "channels.json"
            channels_file.write_text(json.dumps([
                {"id": "clip-1", "name": "Clips", "type": "clipping", "enabled": True,
                 "fb_page_id": "page-1", "clip_sources": [{"id": "source-1", "url": "https://example.com/video",
                                                                "num_clips": 4}]}
            ]))
            settings = server.ChannelSettings(name="Updated Clips", daily_video_count=3,
                                              fb_page_id="page-2", clip_sources=[])
            with patch.object(server, "CHANNELS_FILE", channels_file):
                response = server.update_channel("clip-1", settings)
                saved = server.load_channels()[0]

            self.assertTrue(response["ok"])
            self.assertEqual(saved["fb_page_id"], "page-2")
            self.assertEqual(saved["type"], "clipping")
            self.assertEqual(saved["clip_sources"], [])

    def test_saved_enabled_sources_enter_clip_queue_only_once(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            channels_file = Path(temp_dir) / "channels.json"
            channels_file.write_text(json.dumps([
                {"id": "clip-1", "name": "Clips", "type": "clipping", "enabled": True,
                  "clip_duration": 60, "clip_sources": [{"id": "source-1",
                    "url": "https://example.com/video", "num_clips": 4,
                    "auto_reframe": True, "voice_style": "clear",
                    "music_track": "royalty-free.mp3", "transition_effect": "fade"}]}
            ]))
            jobs_file = Path(temp_dir) / "clip_jobs.json"
            queue_file = Path(temp_dir) / "clip_queue.json"
            with patch.object(server, "CHANNELS_FILE", channels_file), \
                 patch.object(server, "CLIP_JOBS_FILE", jobs_file), \
                 patch.object(server, "CLIP_QUEUE_FILE", queue_file), \
                 patch.object(server, "music_tracks", return_value=["royalty-free.mp3"]):
                self.assertEqual(server.queue_saved_clip_sources_once(), 1)
                self.assertEqual(server.queue_saved_clip_sources_once(), 0)
                saved_channels = server.load_channels()
                saved_jobs = server.load_clip_jobs()
                queue = server.load_clip_queue()

            self.assertEqual(len(queue), 1)
            self.assertEqual(len(saved_jobs), 1)
            self.assertEqual(saved_jobs[queue[0]]["status"], "queued")
            self.assertTrue(saved_jobs[queue[0]]["auto_reframe"])
            self.assertEqual(saved_jobs[queue[0]]["voice_style"], "clear")
            self.assertEqual(saved_jobs[queue[0]]["music_track"], "royalty-free.mp3")
            self.assertEqual(saved_jobs[queue[0]]["transition_effect"], "fade")
            self.assertTrue(saved_channels[0]["clip_sources"][0]["queued_key"])

    def test_scheduled_clips_use_separate_upload_queue(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            channels_file = Path(temp_dir) / "channels.json"
            channels_file.write_text(json.dumps([
                {"id": "clip-1", "name": "Clips", "type": "clipping", "enabled": True,
                 "clip_uploads_per_day": 24}
            ]))
            clip_pending_file = Path(temp_dir) / "clip_pending_uploads.json"
            regular_pending_file = Path(temp_dir) / "pending_uploads.json"
            with patch.object(server, "CHANNELS_FILE", channels_file), \
                 patch.object(server, "CLIP_PENDING_FILE", clip_pending_file), \
                 patch.object(server, "PENDING_UPLOADS_FILE", regular_pending_file), \
                 patch.object(server, "CLIP_JOBS_FILE", Path(temp_dir) / "clip_jobs.json"):
                clips = [
                    {"path": "/tmp/a.mp4", "title": "Clip A", "created_at": 1},
                    {"path": "/tmp/b.mp4", "title": "Clip B", "created_at": 2},
                ]
                server._schedule_clip_uploads("clip-1", clips, job_id="job-1")
                clipping_pending = server.load_clip_pending_uploads()
                regular_pending = server.load_pending_uploads()

            self.assertEqual(len(clipping_pending), 2)
            self.assertEqual(regular_pending, {})
            self.assertTrue(all(clip["scheduled_time"] for clip in clips))
            upload_times = sorted(clip["scheduled_time"] for clip in clips)
            self.assertGreaterEqual(upload_times[1] - upload_times[0], (17 * 60 * 60 / 24) * 0.9)

    def test_upload_single_clip_uses_existing_youtube_upload_helper(self):
        upload_calls = []

        def fake_upload_video(*args, **kwargs):
            upload_calls.append((args, kwargs))
            return "youtube-video-id"

        channel = {
            "id": "clip-1", "name": "Clips", "type": "clipping",
            "token_file": "token_clip-1.json", "privacy": "unlisted",
            "made_for_kids": False,
        }
        clip = {"path": "unused.mp4", "title": "Test clip"}

        with tempfile.TemporaryDirectory() as temp_dir:
            video_path = Path(temp_dir) / "clip.mp4"
            video_path.write_bytes(b"video")
            clip["path"] = str(video_path)
            fake_youtube = __import__("types").SimpleNamespace(upload_video=fake_upload_video)
            with patch.dict(sys.modules, {"youtube": fake_youtube}), \
                 patch.object(server, "get_channel", return_value=channel), \
                 patch.object(server, "is_connected", return_value=True), \
                 patch.object(server, "_post_clip_to_social"), \
                 patch.object(server, "_update_clip_jobs", side_effect=lambda update: update({})), \
                 patch.object(server, "_clip_log"):
                result = server._upload_single_clip("clip-1", clip)

        self.assertEqual(result, "youtube-video-id")
        self.assertEqual(len(upload_calls), 1)
        args, kwargs = upload_calls[0]
        self.assertEqual(args, (str(video_path), "Test clip", "Test clip", ["shorts"]))
        self.assertEqual(kwargs, {
            "token_file": "token_clip-1.json",
            "privacy": "unlisted",
            "made_for_kids": False,
        })
        self.assertTrue(clip["uploaded"])


if __name__ == "__main__":
    unittest.main()