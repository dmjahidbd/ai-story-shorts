import sys
import unittest
from pathlib import Path

APP_DIR = Path(__file__).parent.parent / "app"
sys.path.insert(0, str(APP_DIR))

import character_video_colab
import character_video_store


class CharacterVideoColabTests(unittest.TestCase):
    def test_worker_token_is_verified_by_hash_only(self):
        token = character_video_colab.create_worker_token()
        token_hash = character_video_colab.token_hash(token)

        self.assertTrue(character_video_colab.verify_worker_token(token, token_hash))
        self.assertFalse(character_video_colab.verify_worker_token("wrong", token_hash))
        self.assertNotEqual(token, token_hash)

    def test_claim_returns_only_one_queued_job_and_keeps_task_secret_separate(self):
        jobs = {
            "a" * 32: {"id": "a" * 32, "created_at": 10, "status": "lipsync_queued",
                       "preview_file": "final.mp4"},
            "b" * 32: {"id": "b" * 32, "created_at": 20, "status": "lipsync_queued",
                       "preview_file": "final.mp4"},
        }
        job_tokens = {}

        claim = character_video_colab.claim_next_job(jobs, job_tokens, now=100)

        self.assertEqual(claim["job"]["id"], "a" * 32)
        self.assertEqual(claim["job"]["status"], "lipsync_processing")
        self.assertNotIn("task_token", claim["job"])
        self.assertTrue(character_video_colab.verify_job_token(
            claim["job"]["id"], claim["task_token"], job_tokens, now=101))
        self.assertFalse(character_video_colab.verify_job_token(
            claim["job"]["id"], "invalid", job_tokens, now=101))

    def test_expired_claim_can_be_reclaimed_and_old_task_token_expires(self):
        jobs = {"a" * 32: {"id": "a" * 32, "created_at": 10,
                            "status": "lipsync_processing", "lipsync_claimed_at": 1}}
        job_tokens = {"a" * 32: {"token_hash": character_video_colab.token_hash("old"),
                                  "expires_at": 20}}

        self.assertFalse(character_video_colab.verify_job_token(
            "a" * 32, "old", job_tokens, now=100))
        claim = character_video_colab.claim_next_job(jobs, job_tokens, now=100)

        self.assertIsNotNone(claim)
        self.assertNotEqual(claim["task_token"], "old")
        self.assertTrue(character_video_colab.verify_job_token(
            "a" * 32, claim["task_token"], job_tokens, now=101))

    def test_lipsync_option_is_limited_to_avatar_advice_profiles(self):
        with self.assertRaisesRegex(character_video_store.StoreError, "avatar advice"):
            character_video_store.validate_profile({
                "name": "Story", "content_mode": "cinematic_story", "use_colab_lipsync": True,
            })

        profile = character_video_store.validate_profile({
            "name": "Presenter", "content_mode": "avatar_advice", "use_colab_lipsync": True,
        })
        self.assertTrue(profile["use_colab_lipsync"])


if __name__ == "__main__":
    unittest.main()