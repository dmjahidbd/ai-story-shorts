import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import pipeline


class ShortsAudioTests(unittest.TestCase):
    def test_voice_options_include_multiple_verified_voices(self):
        self.assertIn("en-US-AriaNeural", pipeline.VOICE_OPTIONS)
        self.assertIn("en-US-AvaNeural", pipeline.VOICE_OPTIONS)
        self.assertIn("bn-BD-NabanitaNeural", pipeline.VOICE_OPTIONS)
        self.assertGreaterEqual(len(pipeline.VOICE_OPTIONS), 60)

    def test_retired_german_voice_names_map_to_available_voices(self):
        self.assertEqual(pipeline.VOICE_ALIASES["de-DE-ConradNeural"], "de-DE-ChristophNeural")
        self.assertEqual(pipeline.VOICE_ALIASES["de-DE-KatjaNeural"], "de-DE-TanjaNeural")

    def test_original_style_does_not_run_ffmpeg(self):
        with patch.object(pipeline, "sh") as run:
            result = pipeline.apply_voice_audio_style("voice.mp3", "styled.m4a", "original")
        self.assertEqual(result, Path("voice.mp3"))
        run.assert_not_called()

    def test_selected_style_runs_ffmpeg_audio_filter(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "voice.mp3"
            output = Path(temp_dir) / "voice_styled.m4a"
            with patch.object(pipeline, "sh") as run:
                result = pipeline.apply_voice_audio_style(source, output, "deeper")
        self.assertEqual(result, output)
        command = run.call_args.args[0]
        self.assertIn("-af", command)
        self.assertEqual(command[command.index("-af") + 1], pipeline.VOICE_STYLE_FILTERS["deeper"])

    def test_channel_voice_style_only_applies_to_shorts(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            channels_file = Path(temp_dir) / "channels.json"
            channels_file.write_text(json.dumps([
                {"id": "shorts", "type": "shorts", "voice": "en-US-AvaNeural", "voice_style": "warm"},
                {"id": "long", "type": "long_video", "voice": "de-DE-ConradNeural", "voice_style": "radio"},
            ]))
            with patch.object(pipeline, "CHANNELS_FILE", channels_file):
                shorts_cfg = {"niche_prompts": {"history_disasters": "history"}}
                pipeline.apply_channel(shorts_cfg, "shorts")
                long_cfg = {"niche_prompts": {"history_disasters": "history"}}
                pipeline.apply_channel(long_cfg, "long")

        self.assertEqual(shorts_cfg["voice"], "en-US-AvaNeural")
        self.assertEqual(shorts_cfg["voice_style"], "warm")
        self.assertEqual(long_cfg["voice"], "de-DE-ChristophNeural")
        self.assertEqual(long_cfg["voice_style"], "original")


if __name__ == "__main__":
    unittest.main()