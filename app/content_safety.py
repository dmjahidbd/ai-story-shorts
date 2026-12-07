"""Fail-closed nudity checks for scene images used in generated videos."""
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