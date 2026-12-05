import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

APP_DIR = Path(__file__).parent.parent / "app"
sys.path.insert(0, str(APP_DIR))

import pipeline


class PipelineConfigTests(unittest.TestCase):
    def test_machine_overrides_preserve_shared_pipeline_defaults(self):
        defaults = {
            "niches": ["history"],
            "niche_prompts": {"history": "history explainers"},
            "scene_count": 6,
            "script_models": {"gemini": "flash", "openai": "small"},
        }
        overrides = {
            "language": "bn",
            "script_models": {"openai": "custom"},
        }

        with tempfile.TemporaryDirectory() as temp_dir:
            defaults_path = Path(temp_dir) / "config.defaults.json"
            overrides_path = Path(temp_dir) / "config.json"
            defaults_path.write_text(json.dumps(defaults))
            overrides_path.write_text(json.dumps(overrides))

            with mock.patch.object(pipeline, "DEFAULTS_FILE", defaults_path), \
                 mock.patch.object(pipeline, "CONFIG_FILE", overrides_path):
                config = pipeline.load_config()

        self.assertEqual(config["niches"], ["history"])
        self.assertEqual(config["scene_count"], 6)
        self.assertEqual(config["language"], "bn")
        self.assertEqual(config["script_models"], {"gemini": "flash", "openai": "custom"})


if __name__ == "__main__":
    unittest.main()