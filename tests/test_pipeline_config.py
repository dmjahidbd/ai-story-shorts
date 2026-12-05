import json
import sys
import tempfile
import unittest
from pathlib import Path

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

            config = pipeline.load_config(defaults_path, overrides_path)

        self.assertEqual(config["niches"], ["history"])
        self.assertEqual(config["scene_count"], 6)
        self.assertEqual(config["language"], "bn")
        self.assertEqual(config["script_models"], {"gemini": "flash", "openai": "custom"})
        self.assertEqual(
            pipeline.pick_topic(config, {"run_count": 0, "used_topics": []}, mock=True),
            ("history", "mock topic: the lost city of Atlantis"),
        )


if __name__ == "__main__":
    unittest.main()