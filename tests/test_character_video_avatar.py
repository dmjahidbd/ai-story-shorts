import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

APP_DIR = Path(__file__).parent.parent / "app"
sys.path.insert(0, str(APP_DIR))

import character_video_pipeline
import character_video_store
import content_safety
import pipeline


def avatar_profile(**overrides):
    profile = character_video_store.validate_profile({
        "name": "Relationship advice host",
        "content_mode": "avatar_advice",
        "visual_source": "uploaded_clips",
        "niche": "relationships",
        "target_runtime_minutes": 1,
        "scene_duration_seconds": 10,
        "aspect_ratio": "9:16",
    })
    profile.update(overrides)
    return profile


class CharacterVideoAvatarTests(unittest.TestCase):
    def test_profile_accepts_uploaded_avatar_mode_but_not_for_story_mode(self):
        profile = avatar_profile()
        self.assertEqual(profile["content_mode"], "avatar_advice")
        self.assertEqual(profile["visual_source"], "uploaded_clips")
        with self.assertRaisesRegex(character_video_store.StoreError, "cinematic stories require"):
            character_video_store.validate_profile({
                "name": "Invalid story", "content_mode": "cinematic_story",
                "visual_source": "uploaded_clips",
            })

    def test_advice_prompts_are_direct_to_camera_and_not_fictional(self):
        profile = avatar_profile(niche="psychology", story_instructions="Gentle practical advice")
        blueprint = character_video_pipeline.build_blueprint_prompt(profile)
        scene_prompt = character_video_pipeline.build_scene_batch_prompt(
            profile,
            {"characters": [{"name": "Ava"}], "continuity_rules": ["Keep the host consistent"]},
            1, 2, [],
        )

        self.assertIn("advice or podcast", blueprint)
        self.assertIn("avoid diagnosis", blueprint)
        self.assertIn("not a fictional story", scene_prompt)
        self.assertIn("practical points", scene_prompt)
        self.assertIn("avatar_advice", scene_prompt)

    def test_advice_blueprint_rejects_multiple_host_characters(self):
        character = {
            "name": "Ava", "visual_identity": "A presenter", "personality": "Warm",
            "voice_notes": "Calm", "default_wardrobe": "Blue shirt", "mannerisms": "Smiles",
        }
        blueprint = {
            "title": "Advice", "genre": "Podcast", "logline": "A host shares advice",
            "synopsis": "One host gives practical guidance", "characters": [character, {
                **character, "name": "Sam",
            }], "continuity_rules": ["Keep the host consistent"],
        }

        with self.assertRaisesRegex(character_video_pipeline.StoryPlanError, "exactly one presenter"):
            character_video_pipeline.create_story_blueprint(
                avatar_profile(), json_generator=lambda _prompt, _check: (blueprint, "mock:free"))

    def test_uploaded_avatar_name_is_used_as_the_presenter_identity(self):
        character = {
            "name": "Generated name", "visual_identity": "A presenter", "personality": "Warm",
            "voice_notes": "Calm", "default_wardrobe": "Blue shirt", "mannerisms": "Smiles",
        }
        blueprint = {
            "title": "Advice", "genre": "Podcast", "logline": "A host shares advice",
            "synopsis": "One host gives practical guidance", "characters": [character],
            "continuity_rules": ["Keep the host consistent"],
        }
        profile = avatar_profile(references=[{
            "id": "clip", "kind": "video", "character_name": "My Avatar", "authorized": True,
        }])

        result = character_video_pipeline.create_story_blueprint(
            profile, json_generator=lambda _prompt, _check: (blueprint, "mock:free"))

        self.assertEqual(result["characters"][0]["name"], "My Avatar")

    def test_advice_scene_requires_speech_and_one_presenter(self):
        profile = avatar_profile(references=[
            {"id": "avatar-image", "kind": "image", "authorized": True},
        ])
        blueprint = {"characters": [{"name": "Ava"}]}
        scene = {
            "index": 1, "duration_seconds": 10, "scene_title": "A quiet opening",
            "location": "Studio", "time_of_day": "Day", "environment": "A calm room",
            "action": "The host looks toward the viewer", "emotion": "Warm",
            "camera_direction": "Medium shot", "dialogue": [], "narration": "",
            "visual_prompt": "A presenter in a bright studio", "characters_present": ["Ava"],
            "reference_asset_ids": [], "continuity_constraints": ["Keep the same host"],
            "transition": "Cut",
        }

        with self.assertRaisesRegex(character_video_pipeline.StoryPlanError, "must contain spoken advice"):
            character_video_pipeline.validate_scene_batch(
                {"scenes": [scene]}, profile, blueprint, 1, 1)

    def test_movement_clip_selection_prefers_scene_action(self):
        profile = avatar_profile(references=[
            {"id": "walk", "kind": "video", "movement_type": "walking", "authorized": True},
            {"id": "sit", "kind": "video", "movement_type": "seated", "authorized": True},
        ])

        selected = character_video_pipeline.select_uploaded_movement_reference(
            profile, {"action": "The host is walking toward the camera"}, 1)

        self.assertEqual(selected["id"], "walk")

    def test_movement_clip_selection_cycles_when_no_action_match_exists(self):
        profile = avatar_profile(references=[
            {"id": "sit", "kind": "video", "movement_type": "seated", "authorized": True},
            {"id": "walk", "kind": "video", "movement_type": "walking", "authorized": True},
        ])

        selected = character_video_pipeline.select_uploaded_movement_reference(
            profile, {"action": "Host explains a communication tip"}, 2)

        self.assertEqual(selected["id"], "walk")

    def test_uploaded_movement_normalization_loops_video_and_drops_source_audio(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "avatar.mp4"
            output = Path(temp_dir) / "normalized.mp4"
            source.write_bytes(b"video")
            with mock.patch.object(pipeline, "sh") as run_ffmpeg:
                character_video_pipeline.normalize_scene_video(
                    source, output, "9:16", 10, loop_input=True)

        command = run_ffmpeg.call_args.args[0]
        self.assertEqual(command[2:4], ["-stream_loop", "-1"])
        self.assertIn("-an", command)
        self.assertIn("-t", command)

    def test_advice_voiceover_does_not_speak_the_speaker_label(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "scene.mp4"
            output = Path(temp_dir) / "scene-final.mp4"
            source.write_bytes(b"video")

            def fake_tts(text, _voice, audio_path, boundary_path):
                Path(audio_path).write_bytes(b"audio")
                Path(boundary_path).write_text("[]")

            def fake_ffmpeg(command):
                Path(command[-1]).write_bytes(b"video with voiceover")

            with mock.patch.object(pipeline, "make_tts", side_effect=fake_tts) as make_tts, \
                    mock.patch.object(pipeline, "apply_voice_audio_style", return_value=Path(temp_dir) / "styled.m4a"), \
                    mock.patch.object(pipeline, "sh", side_effect=fake_ffmpeg):
                result = character_video_pipeline.add_scene_voiceover(
                    source,
                    {"duration_seconds": 10, "dialogue": [
                        {"speaker": "Ava", "line": "You deserve kindness", "delivery": "warm"}],
                        "narration": ""},
                    avatar_profile(), output,
                )

        self.assertEqual(make_tts.call_args.args[0], "You deserve kindness")
        self.assertEqual(result["audio_mode"], "single_narrator_voiceover_not_lipsynced")

    def test_burns_existing_timed_captions_into_preview(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "final.mp4"
            output = Path(temp_dir) / "captioned.mp4"
            source.write_bytes(b"video")

            def fake_build_ass(_caption, _video, _words, _slots, ass_path):
                Path(ass_path).write_text("[Events]\n")

            def fake_ffmpeg(command):
                Path(command[-1]).write_bytes(b"captioned video")

            with mock.patch.object(pipeline, "load_config", return_value={"caption": {"font": "Arial"}}), \
                    mock.patch.object(pipeline, "build_ass", side_effect=fake_build_ass), \
                    mock.patch.object(pipeline, "sh", side_effect=fake_ffmpeg) as run_ffmpeg:
                result = character_video_pipeline.burn_scene_captions(
                    source, [[{"t": 0, "d": 1, "w": "Advice"}]],
                    [{"duration_seconds": 10}], output, aspect_ratio="9:16")
                self.assertTrue(output.is_file())

        self.assertEqual(result, output)
        self.assertIn("ass=", " ".join(run_ffmpeg.call_args.args[0]))

    def test_uploaded_clips_require_authorized_saved_assets(self):
        profile = avatar_profile(id="profile-id", references=[
            {"id": "clip-id", "kind": "video", "authorized": True, "movement_type": "walking"},
        ])
        with mock.patch.object(character_video_store, "reference_path", return_value=Path("avatar.mp4")):
            clips = character_video_pipeline.validate_uploaded_movement_clips(profile)

        self.assertEqual(clips[0]["id"], "clip-id")

    def test_video_frame_scanning_reports_nudity_and_cleans_temporary_frames(self):
        class Capture:
            def isOpened(self):
                return True

            def get(self, _property):
                return 3

            def set(self, _property, _value):
                return True

            def read(self):
                return True, object()

            def release(self):
                return None

        def write_frame(path, _frame):
            Path(path).write_bytes(b"frame")
            return True

        fake_cv2 = types.SimpleNamespace(
            CAP_PROP_FRAME_COUNT=1,
            CAP_PROP_POS_FRAMES=2,
            VideoCapture=lambda _path: Capture(),
            imwrite=write_frame,
        )

        class Detector:
            @staticmethod
            def detect(_path):
                return [{"class": "FEMALE_BREAST_EXPOSED", "score": 0.9}]

        with tempfile.TemporaryDirectory() as temp_dir:
            video = Path(temp_dir) / "avatar.mp4"
            video.write_bytes(b"video")
            with mock.patch.dict(sys.modules, {"cv2": fake_cv2}), \
                    mock.patch.object(content_safety, "_get_detector", return_value=Detector()):
                result = content_safety.inspect_video_frames(video, sample_count=3)
            remaining = list(Path(temp_dir).iterdir())

        self.assertFalse(result["safe"])
        self.assertEqual(result["frame_count"], 3)
        self.assertEqual(len(result["findings"]), 3)
        self.assertEqual(remaining, [video])


if __name__ == "__main__":
    unittest.main()