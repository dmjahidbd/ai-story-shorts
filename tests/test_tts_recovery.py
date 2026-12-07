import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

APP_DIR = Path(__file__).parent.parent / "app"
sys.path.insert(0, str(APP_DIR))

import pipeline


BENGALI_TEXT = "আপনি কি জানেন এই দুটি শব্দ আপনার জীবন বাঁচাতে পারে?"


class TTSRecoveryTests(unittest.TestCase):
    def test_selects_voice_matching_bengali_script(self):
        self.assertEqual(
            pipeline._tts_voice_for_text(BENGALI_TEXT, "en-US-ChristopherNeural"),
            "bn-BD-PradeepNeural",
        )
        self.assertEqual(
            pipeline._tts_voice_for_text("An English sentence.", "en-US-ChristopherNeural"),
            "en-US-ChristopherNeural",
        )

    def test_retries_failed_stream_and_removes_partial_audio(self):
        calls = []

        async def flaky_tts(text, voice, out_mp3, boundaries_path):
            calls.append(voice)
            Path(out_mp3).write_bytes(b"partial audio")
            if len(calls) == 1:
                raise RuntimeError("simulated empty stream")
            Path(out_mp3).write_bytes(b"mock mp3 audio")
            pipeline.save_json(boundaries_path, [{"t": 0.0, "d": 0.5, "w": "test"}])

        with tempfile.TemporaryDirectory() as temp_dir:
            mp3 = Path(temp_dir) / "voice.mp3"
            boundaries = Path(temp_dir) / "voice.words.json"
            with mock.patch.object(pipeline, "tts_scene", new=flaky_tts), \
                    mock.patch("time.sleep"):
                pipeline.make_tts(BENGALI_TEXT, "en-US-ChristopherNeural", mp3, boundaries)

            self.assertEqual(calls, ["bn-BD-PradeepNeural", "bn-BD-PradeepNeural"])
            self.assertEqual(mp3.read_bytes(), b"mock mp3 audio")
            self.assertEqual(json.loads(boundaries.read_text())[0]["w"], "test")

    def test_clears_outputs_after_all_retries_fail(self):
        async def failed_tts(text, voice, out_mp3, boundaries_path):
            Path(out_mp3).write_bytes(b"partial audio")
            raise RuntimeError("simulated TTS outage")

        with tempfile.TemporaryDirectory() as temp_dir:
            mp3 = Path(temp_dir) / "voice.mp3"
            boundaries = Path(temp_dir) / "voice.words.json"
            with mock.patch.object(pipeline, "tts_scene", new=failed_tts), \
                    mock.patch("time.sleep") as sleep:
                with self.assertRaisesRegex(RuntimeError, "failed after 3 attempts"):
                    pipeline.make_tts(BENGALI_TEXT, "en-US-ChristopherNeural", mp3, boundaries)

            self.assertEqual(sleep.call_count, 2)
            self.assertFalse(mp3.exists())
            self.assertFalse(boundaries.exists())


if __name__ == "__main__":
    unittest.main()