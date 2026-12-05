import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

APP_DIR = Path(__file__).parent.parent / "app"
sys.path.insert(0, str(APP_DIR))

import render_backends


class RenderBackendTests(unittest.TestCase):
    def test_render_final_burns_channel_watermark_into_captions(self):
        ass_content = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,Arial,60,&H00FFFFFF,&H000000FF,&H80000000,&H80000000,-1,0,0,0,100,100,0,0,1,3,1,2,80,80,80,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.00,0:00:01.00,Cap,,0,0,0,,Caption text
"""
        with tempfile.TemporaryDirectory() as temp_dir:
            ass_path = Path(temp_dir) / "captions.ass"
            ass_path.write_text(ass_content)
            captured = {}

            def capture_command(command, **_kwargs):
                captured["command"] = command
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            with mock.patch.object(render_backends, "backend_order", return_value=["local"]), \
                 mock.patch.object(render_backends.subprocess, "run", side_effect=capture_command):
                backend = render_backends.render_final(
                    {"render_backend": "local"}, "ffmpeg", [], "video.mp4", "audio.mp3",
                    ass_path, "final.mp4", "test", watermark_text="My channel",
                )

            self.assertEqual(backend, "local")
            command = captured["command"]
            filter_value = command[command.index("-vf") + 1]
            self.assertIn(f"ass={ass_path}", filter_value)
            self.assertIn("drawtext=text='My channel'", filter_value)
            self.assertIn("Caption text", ass_path.read_text())
            self.assertNotIn("My channel", ass_path.read_text())


if __name__ == "__main__":
    unittest.main()