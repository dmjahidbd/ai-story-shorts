"""Small client for NVIDIA's OpenAI-compatible NIM chat API."""
import base64
import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


NVIDIA_CHAT_URL = "https://integrate.api.nvidia.com/v1/chat/completions"
NVIDIA_IMAGE_URL = "https://ai.api.nvidia.com/v1/images/generations"
DEFAULT_NVIDIA_MODEL = "nvidia/nemotron-3.5-bolt-e4b"
DEFAULT_NVIDIA_IMAGE_MODEL = "black-forest-labs/flux.1-schnell"


def chat_completion(api_key, model, messages, max_tokens=1024, timeout=120):
    if not api_key:
        raise RuntimeError("NVIDIA API key is not configured")
    payload = json.dumps({
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": 0.2,
        "stream": False,
    }).encode("utf-8")
    request = Request(
        NVIDIA_CHAT_URL,
        data=payload,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        try:
            body = json.loads(exc.read().decode("utf-8"))
            if isinstance(body, dict):
                error = body.get("error")
                message = (body.get("detail")
                           or (error.get("message") if isinstance(error, dict) else error)
                           or str(body))
            else:
                message = str(body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            message = str(exc.reason)
        raise RuntimeError(f"NVIDIA API returned HTTP {exc.code}: {str(message)[:240]}") from exc
    except URLError as exc:
        raise RuntimeError(f"NVIDIA API request failed: {exc.reason}") from exc
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise RuntimeError("NVIDIA API returned an invalid response") from exc

    if not isinstance(data, dict):
        raise RuntimeError("NVIDIA API returned an invalid response")
    if data.get("error"):
        error = data["error"]
        message = error.get("message", str(error)) if isinstance(error, dict) else str(error)
        raise RuntimeError(f"NVIDIA API error: {message[:240]}")
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError("NVIDIA API response did not contain a completion") from exc
    if not isinstance(content, str) or not content.strip():
        raise RuntimeError("NVIDIA API returned an empty completion")
    return content


def generate_image(api_key, model, prompt, timeout=300):
    if not api_key:
        raise RuntimeError("NVIDIA API key is not configured")
    payload = {
        "model": model,
        "prompt": prompt,
        "n": 1,
        "response_format": "b64_json",
    }
    model_id = model.lower()
    if "flux.1-schnell" in model_id:
        payload["steps"] = 4
    elif "flux.1-dev" in model_id:
        payload["steps"] = 50
    elif "flux-3-image-klein" in model_id:
        payload.update({"steps": 50, "cfg_scale": 3.5})

    request = Request(
        NVIDIA_IMAGE_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        try:
            body = json.loads(exc.read().decode("utf-8"))
            if isinstance(body, dict):
                error = body.get("error")
                message = (body.get("detail")
                           or (error.get("message") if isinstance(error, dict) else error)
                           or str(body))
            else:
                message = str(body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            message = str(exc.reason)
        raise RuntimeError(f"NVIDIA image API returned HTTP {exc.code}: {str(message)[:240]}") from exc
    except URLError as exc:
        raise RuntimeError(f"NVIDIA image API request failed: {exc.reason}") from exc
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise RuntimeError("NVIDIA image API returned an invalid response") from exc

    if not isinstance(data, dict):
        raise RuntimeError("NVIDIA image API returned an invalid response")
    if data.get("error"):
        error = data["error"]
        message = error.get("message", str(error)) if isinstance(error, dict) else str(error)
        raise RuntimeError(f"NVIDIA image API error: {message[:240]}")
    try:
        encoded_image = data["data"][0]["b64_json"]
        image_bytes = base64.b64decode(encoded_image, validate=True)
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise RuntimeError("NVIDIA image API response did not contain a valid base64 image") from exc
    if not image_bytes:
        raise RuntimeError("NVIDIA image API returned an empty image")
    return image_bytes