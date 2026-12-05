"""Small client for FreeModel's OpenAI-compatible chat-completions API."""
import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


FREEMODEL_CHAT_URL = "https://freemodel.in/v1/chat/completions"
DEFAULT_FREEMODEL_MODEL = "gpt-6-luna"


def chat_completion(api_key, model, messages, max_tokens=1024, timeout=120):
    if not api_key:
        raise RuntimeError("FreeModel API key is not configured")
    if not model:
        raise RuntimeError("FreeModel model ID is required")

    payload = json.dumps({
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
    }).encode("utf-8")
    request = Request(
        FREEMODEL_CHAT_URL,
        data=payload,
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
        raise RuntimeError(f"FreeModel API returned HTTP {exc.code}: {str(message)[:240]}") from exc
    except URLError as exc:
        raise RuntimeError(f"FreeModel API request failed: {exc.reason}") from exc
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise RuntimeError("FreeModel API returned an invalid response") from exc

    if not isinstance(data, dict):
        raise RuntimeError("FreeModel API returned an invalid response")
    if data.get("error"):
        error = data["error"]
        message = error.get("message", str(error)) if isinstance(error, dict) else str(error)
        raise RuntimeError(f"FreeModel API error: {message[:240]}")
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError("FreeModel API response did not contain a completion") from exc
    if not isinstance(content, str) or not content.strip():
        raise RuntimeError("FreeModel API returned an empty completion")
    return content