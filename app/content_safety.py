"""Fail-closed nudity checks for scene images used in generated videos."""
import re
import tempfile
import threading
from pathlib import Path


EXPLICIT_LABELS = {
    "ANUS_EXPOSED",
    "BUTTOCKS_EXPOSED",
    "FEMALE_BREAST_EXPOSED",
    "FEMALE_GENITALIA_EXPOSED",
    "MALE_GENITALIA_EXPOSED",
}

_detector = None
_detector_lock = threading.Lock()


class ContentSafetyError(RuntimeError):
    pass


def _get_detector():
    global _detector
    if _detector is None:
        with _detector_lock:
            if _detector is None:
                try:
                    from nudenet import NudeDetector
                    _detector = NudeDetector()
                except Exception as exc:
                    raise ContentSafetyError(
                        "nudity scanner is unavailable; install the app requirements before generating or uploading"
                    ) from exc
    return _detector


def inspect_image(image_path):
    """Return detected explicit nudity; scanner errors are never treated as safe."""
    image_path = Path(image_path)
    if not image_path.is_file():
        raise ContentSafetyError(f"scene image is missing: {image_path.name}")
    try:
        detections = _get_detector().detect(str(image_path))
    except ContentSafetyError:
        raise
    except Exception as exc:
        raise ContentSafetyError(f"could not scan scene image {image_path.name}") from exc
    if not isinstance(detections, list):
        raise ContentSafetyError(f"nudity scanner returned an invalid result for {image_path.name}")

    findings = []
    for detection in detections:
        if not isinstance(detection, dict):
            raise ContentSafetyError(f"nudity scanner returned an invalid result for {image_path.name}")
        label = str(detection.get("class") or detection.get("label") or "").upper()
        if label in EXPLICIT_LABELS:
            try:
                score = float(detection.get("score", 0))
            except (TypeError, ValueError):
                score = 0.0
            findings.append({"image": image_path.name, "label": label, "score": score})
    return {"safe": not findings, "findings": findings}


def inspect_scene_images(directory, expected_count=None):
    """Scan every still image used by a run; fail closed if assets are missing."""
    directory = Path(directory)
    if expected_count is not None:
        try:
            expected_count = int(expected_count)
        except (TypeError, ValueError) as exc:
            raise ContentSafetyError("video metadata has an invalid scene count") from exc
        if expected_count < 1:
            raise ContentSafetyError("video metadata has an invalid scene count")
        image_paths = [directory / f"img_{index}.png" for index in range(expected_count)]
        missing_images = [path.name for path in image_paths if not path.is_file()]
        if missing_images:
            raise ContentSafetyError(f"scene images are missing: {', '.join(missing_images)}")
    else:
        image_paths = sorted(
            path for path in directory.glob("img_*")
            if path.is_file() and path.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}
        )
    if not image_paths:
        raise ContentSafetyError("no scene images are available to verify")

    findings = []
    for image_path in image_paths:
        findings.extend(inspect_image(image_path)["findings"])
    return {"safe": not findings, "image_count": len(image_paths), "findings": findings}


def inspect_video_frames(video_path, sample_count=12):
    """Scan evenly spaced frames from a video; unreadable media or scanner errors fail closed."""
    video_path = Path(video_path)
    if not video_path.is_file():
        raise ContentSafetyError(f"video file is missing: {video_path.name}")
    try:
        import cv2
    except ImportError as exc:
        raise ContentSafetyError("OpenCV is required to scan video frames") from exc
    capture = cv2.VideoCapture(str(video_path))
    try:
        frame_count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
        if not capture.isOpened() or frame_count < 1:
            raise ContentSafetyError(f"video has no readable frames: {video_path.name}")
        count = min(max(1, int(sample_count)), frame_count)
        indices = sorted({round(index * (frame_count - 1) / max(1, count - 1))
                          for index in range(count)})
        findings = []
        scanned = 0
        with tempfile.TemporaryDirectory(prefix="safety-frames-", dir=str(video_path.parent)) as temp_dir:
            for frame_index in indices:
                capture.set(cv2.CAP_PROP_POS_FRAMES, frame_index)
                ok, frame = capture.read()
                if not ok or frame is None:
                    continue
                frame_path = Path(temp_dir) / f"frame-{frame_index}.png"
                if not cv2.imwrite(str(frame_path), frame):
                    raise ContentSafetyError(f"could not prepare video frame {frame_index} for scanning")
                for finding in inspect_image(frame_path)["findings"]:
                    findings.append({**finding, "frame": frame_index})
                scanned += 1
        if not scanned:
            raise ContentSafetyError(f"video frames could not be decoded: {video_path.name}")
        return {"safe": not findings, "frame_count": scanned,
                "total_frames": frame_count, "findings": findings}
    except ContentSafetyError:
        raise
    except Exception as exc:
        raise ContentSafetyError(f"could not scan video frames in {video_path.name}") from exc
    finally:
        capture.release()


def map_video_findings_to_scenes(report, scene_count):
    """Map sampled unsafe frames to their nearest source scene for safe repair."""
    try:
        scene_count = int(scene_count)
        total_frames = max(1, int(report.get("total_frames") or 1))
    except (TypeError, ValueError, AttributeError) as exc:
        raise ContentSafetyError("video scan results cannot be mapped to source scenes") from exc
    if scene_count < 1:
        raise ContentSafetyError("video metadata has an invalid scene count")
    mapped = []
    for finding in report.get("findings") or []:
        try:
            frame_index = int(finding.get("frame"))
        except (TypeError, ValueError):
            match = re.search(r"frame-(\d+)", Path(str(finding.get("image") or "")).stem)
            if not match:
                raise ContentSafetyError("a flagged video frame could not be matched to a scene")
            frame_index = int(match.group(1))
        scene_index = min(scene_count - 1,
                          max(0, int(frame_index / max(1, total_frames) * scene_count)))
        mapped.append({"image": f"img_{scene_index}.png",
                       "label": str(finding.get("label") or "UNKNOWN"),
                       "score": finding.get("score", 0), "frame": frame_index})
    return mapped