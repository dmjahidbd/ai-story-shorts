"""Fail-closed video-provider discovery and OpenRouter async video adapter.

Video generation is never submitted unless live model metadata explicitly
reports every price SKU as zero and advertises the requested capabilities.
"""

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal, InvalidOperation
from pathlib import Path


OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
VIDEO_MODELS_PATH = "/videos/models"
MAX_VIDEO_DOWNLOAD_BYTES = 1024 * 1024 * 1024


class VideoProviderError(RuntimeError):
    pass


class ProviderHTTPError(VideoProviderError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class SubmissionOutcomeUnknown(VideoProviderError):
    """The provider may have accepted a submit request; do not blindly retry."""


def _request_json(method, path, api_key=None, payload=None, timeout=30):
    headers = {"Accept": "application/json", "User-Agent": "AIStoryShorts/character-video"}
    body = None
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        f"{OPENROUTER_BASE_URL}{path}", data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:500]
        except Exception:
            detail = ""
        raise ProviderHTTPError(exc.code, f"OpenRouter returned HTTP {exc.code}: {detail}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise VideoProviderError(f"OpenRouter request failed: {exc}") from exc
    try:
        result = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise VideoProviderError("OpenRouter returned invalid JSON") from exc
    if not isinstance(result, dict):
        raise VideoProviderError("OpenRouter returned an unexpected response")
    return result


def discover_openrouter_video_models(api_key=None):
    """Return the provider's current video catalog; do not cache pricing."""
    result = _request_json("GET", VIDEO_MODELS_PATH, api_key=api_key)
    models = result.get("data")
    if not isinstance(models, list):
        raise VideoProviderError("OpenRouter video catalog has no model list")
    return [model for model in models if isinstance(model, dict) and model.get("id")]


def verified_zero_cost(model):
    """True only when every advertised pricing SKU parses as numeric zero."""
    if not isinstance(model, dict):
        return False
    prices = model.get("pricing_skus")
    if not isinstance(prices, dict) or not prices:
        return False
    for raw_price in prices.values():
        if isinstance(raw_price, bool) or raw_price is None:
            return False
        try:
            price = Decimal(str(raw_price))
        except (InvalidOperation, ValueError):
            return False
        if not price.is_finite() or price != 0:
            return False
    return True


def verified_pricing(model):
    """True when every advertised pricing SKU is a known, non-negative number."""
    if not isinstance(model, dict):
        return False
    prices = model.get("pricing_skus")
    if not isinstance(prices, dict) or not prices:
        return False
    for raw_price in prices.values():
        if isinstance(raw_price, bool) or raw_price is None:
            return False
        try:
            price = Decimal(str(raw_price))
        except (InvalidOperation, ValueError):
            return False
        if not price.is_finite() or price < 0:
            return False
    return True


def model_capabilities(model):
    """Expose only capabilities explicitly declared by provider metadata."""
    if not isinstance(model, dict):
        return {}
    frame_types = model.get("supported_frame_images")
    reference_modes = model.get("supported_input_references")
    return {
        "text_to_video": True,
        "image_to_video": isinstance(frame_types, list) and "first_frame" in frame_types,
        "reference_to_video": (
            model.get("supports_reference_to_video") is True
            or isinstance(reference_modes, list) and bool(reference_modes)
        ),
        "reference_conditioning": (
            model.get("supports_reference_to_video") is True
            or isinstance(reference_modes, list) and bool(reference_modes)
            or isinstance(frame_types, list) and "first_frame" in frame_types
        ),
        "supported_frame_images": frame_types if isinstance(frame_types, list) else [],
        "supported_durations": model.get("supported_durations"),
        "supported_aspect_ratios": model.get("supported_aspect_ratios"),
        "supported_resolutions": model.get("supported_resolutions"),
        "generate_audio": model.get("generate_audio") is True,
        "pricing_skus": model.get("pricing_skus"),
        "pricing_verified": verified_pricing(model),
        "cost_verified_zero": verified_zero_cost(model),
    }


def eligible_models(models, *, require_reference=False, allow_paid=False):
    """Filter out priced/unknown models and any model lacking required input support."""
    result = []
    for model in models:
        capabilities = model_capabilities(model)
        if capabilities.get("cost_verified_zero"):
            pass
        elif not allow_paid or not capabilities.get("pricing_verified"):
            continue
        if require_reference and not (capabilities.get("reference_to_video")
                                      or capabilities.get("image_to_video")):
            continue
        result.append(model)
    return result


def _find_model(model_id, models):
    return next((model for model in models if model.get("id") == model_id), None)


def _validate_image_inputs(entries, *, frame_images=False):
    if not isinstance(entries, list) or not entries:
        raise VideoProviderError("image inputs must be a non-empty list")
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("type") != "image_url":
            raise VideoProviderError("image inputs must use the image_url format")
        image_url = entry.get("image_url")
        url = image_url.get("url") if isinstance(image_url, dict) else None
        parsed = urllib.parse.urlparse(str(url or ""))
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            raise VideoProviderError("reference images must use a public HTTPS URL")
        if frame_images and entry.get("frame_type") not in {"first_frame", "last_frame"}:
            raise VideoProviderError("frame image must specify first_frame or last_frame")


def _validate_video_request(model, *, duration, aspect_ratio, resolution,
                            frame_images, input_references, generate_audio):
    durations = model.get("supported_durations")
    normalized_durations = set()
    if isinstance(durations, list):
        for value in durations:
            if not isinstance(value, bool) and str(value).isdigit():
                normalized_durations.add(int(value))
    if duration not in normalized_durations:
        raise VideoProviderError("requested duration is not explicitly supported by this model")
    ratios = model.get("supported_aspect_ratios")
    if not isinstance(ratios, list) or aspect_ratio not in ratios:
        raise VideoProviderError("requested aspect ratio is not explicitly supported by this model")
    if resolution:
        resolutions = model.get("supported_resolutions")
        if not isinstance(resolutions, list) or resolution not in resolutions:
            raise VideoProviderError("requested resolution is not explicitly supported by this model")
    if frame_images:
        supported_frames = model.get("supported_frame_images")
        if not isinstance(supported_frames, list):
            raise VideoProviderError("this model does not advertise frame-image support")
        _validate_image_inputs(frame_images, frame_images=True)
        if len(frame_images) > 2:
            raise VideoProviderError("the provider supports at most two frame images per scene")
        if any(image.get("frame_type") not in supported_frames for image in frame_images):
            raise VideoProviderError("this model does not support the requested frame type")
    if input_references:
        capabilities = model_capabilities(model)
        if not capabilities.get("reference_to_video"):
            raise VideoProviderError("this model does not explicitly advertise reference-to-video support")
        _validate_image_inputs(input_references)
    if generate_audio and model.get("generate_audio") is not True:
        raise VideoProviderError("this model does not advertise generated-audio support")


def submit_openrouter_video(api_key, model_id, prompt, *, duration, aspect_ratio,
                            resolution=None, frame_images=None, input_references=None,
                            generate_audio=False, allow_paid=False):
    """Submit only after fresh price/capability discovery and explicit cost opt-in."""
    if not api_key:
        raise VideoProviderError("an OpenRouter API key is required to submit a video job")
    if not model_id or not isinstance(prompt, str) or not prompt.strip():
        raise VideoProviderError("model and non-empty prompt are required")

    models = discover_openrouter_video_models(api_key)
    model = _find_model(model_id, models)
    if model is None:
        raise VideoProviderError("model is missing from the current OpenRouter video catalog")
    if not verified_zero_cost(model) and not (allow_paid and verified_pricing(model)):
        raise VideoProviderError("free-only mode rejected this model: price is non-zero or unverified")

    frame_images = frame_images or []
    input_references = input_references or []
    _validate_video_request(
        model, duration=duration, aspect_ratio=aspect_ratio, resolution=resolution,
        frame_images=frame_images, input_references=input_references,
        generate_audio=generate_audio)
    request_payload = {"model": model_id, "prompt": prompt.strip(), "duration": duration,
                       "aspect_ratio": aspect_ratio}
    if resolution:
        request_payload["resolution"] = resolution
    if frame_images:
        request_payload["frame_images"] = frame_images
    if input_references:
        request_payload["input_references"] = input_references
    if generate_audio:
        request_payload["generate_audio"] = True

    try:
        result = _request_json("POST", "/videos", api_key=api_key, payload=request_payload,
                               timeout=60)
    except ProviderHTTPError as exc:
        if exc.status >= 500:
            raise SubmissionOutcomeUnknown(
                "OpenRouter returned a server error; the job may have started, so check activity before retrying"
            ) from exc
        raise
    except VideoProviderError as exc:
        raise SubmissionOutcomeUnknown(
            "submit response was lost or invalid; the job may have started, so do not retry blindly"
        ) from exc
    if not result.get("id"):
        raise SubmissionOutcomeUnknown(
            "OpenRouter accepted an unclear response; check provider activity before retrying")
    return result


def poll_openrouter_video(api_key, job_id):
    if not api_key:
        raise VideoProviderError("an OpenRouter API key is required to poll a video job")
    job_id = str(job_id or "")
    if not re.fullmatch(r"[A-Za-z0-9._:-]{1,200}", job_id):
        raise VideoProviderError("invalid OpenRouter video job id")
    return _request_json("GET", f"/videos/{urllib.parse.quote(job_id, safe='')}", api_key=api_key)


def download_openrouter_video(api_key, job_id, output_path, *, max_bytes=MAX_VIDEO_DOWNLOAD_BYTES):
    """Download a completed job's authenticated content to a local checkpoint file."""
    if not api_key:
        raise VideoProviderError("an OpenRouter API key is required to download a video")
    job_id = str(job_id or "")
    if not re.fullmatch(r"[A-Za-z0-9._:-]{1,200}", job_id):
        raise VideoProviderError("invalid OpenRouter video job id")
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(
        f"{OPENROUTER_BASE_URL}/videos/{urllib.parse.quote(job_id, safe='')}/content?index=0",
        headers={"Authorization": f"Bearer {api_key}", "Accept": "video/*"}, method="GET")
    partial_path = output_path.with_name(output_path.name + ".part")
    received = 0
    try:
        with urllib.request.urlopen(request, timeout=120) as response, partial_path.open("wb") as target:
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                received += len(chunk)
                if received > max_bytes:
                    raise VideoProviderError("generated video exceeds the configured download limit")
                target.write(chunk)
        if received == 0:
            raise VideoProviderError("OpenRouter returned an empty video")
        partial_path.replace(output_path)
    except urllib.error.HTTPError as exc:
        partial_path.unlink(missing_ok=True)
        raise ProviderHTTPError(exc.code, f"OpenRouter content endpoint returned HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        partial_path.unlink(missing_ok=True)
        raise VideoProviderError(f"OpenRouter video download failed: {exc}") from exc
    except VideoProviderError:
        partial_path.unlink(missing_ok=True)
        raise
    return output_path