"""Anthropic Claude provider for script writing (official `anthropic` SDK).

Used by pipeline.py when the script provider is "anthropic". Keys come from
keys.json entries with provider == "anthropic"; on auth/rate-limit/server
errors the next key is tried.
"""
import json
import re

DEFAULT_MODEL = "claude-opus-5-5"
# Always talk to Anthropic directly with the user's own key, even if the
# environment (e.g. an IDE) sets ANTHROPIC_BASE_URL to some proxy.
API_BASE = "https://api.anthropic.com"


def _extract_json(text):
    text = re.sub(r"^```[a-z]*\n?|\n?```$", "", text.strip())
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end != -1:
        text = text[start:end + 1]
    return json.loads(text)


def generate_json(keys, prompt, system=None, model=None, on_result=None):
    """Return the model's reply parsed as JSON. `keys` is a list of API keys.
    `on_result(key_index, ok, error)` is called after each attempt (usage stats)."""
    import anthropic

    if not keys:
        raise RuntimeError("no Anthropic API key added")
    model = model or DEFAULT_MODEL
    sys_prompt = (system or "") + "\nReply with a single JSON object only — no prose, no code fences."
    last_err = None
    for idx, key in enumerate(keys):
        client = anthropic.Anthropic(api_key=key, base_url=API_BASE, max_retries=2, timeout=600)
        try:
            # Streaming avoids HTTP timeouts on long generations; fallbacks="default"
            # lets the API re-run a declined request on a suitable fallback model.
            with client.beta.messages.stream(
                model=model,
                max_tokens=16000,
                system=sys_prompt.strip(),
                messages=[{"role": "user", "content": prompt}],
                output_config={"effort": "medium"},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            ) as stream:
                msg = stream.get_final_message()
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError,
                anthropic.RateLimitError, anthropic.APIConnectionError) as e:
            last_err = f"key {idx + 1}: {type(e).__name__}: {str(e)[:150]}"
            if on_result:
                on_result(idx, False, last_err)
            continue  # try the next key
        except anthropic.APIStatusError as e:
            if e.status_code >= 500:
                last_err = f"key {idx + 1}: server error {e.status_code}"
                if on_result:
                    on_result(idx, False, last_err)
                continue
            if on_result:
                on_result(idx, False, str(e)[:150])
            raise RuntimeError(f"Claude API error: {str(e)[:300]}")

        if msg.stop_reason == "refusal":
            if on_result:
                on_result(idx, False, "refusal")
            raise RuntimeError("Claude declined this request (refusal)")
        if msg.stop_reason == "max_tokens":
            if on_result:
                on_result(idx, False, "max_tokens")
            raise RuntimeError("Claude reply was cut off (max_tokens)")
        text = "".join(b.text for b in msg.content if b.type == "text")
        if on_result:
            on_result(idx, True, "")
        return _extract_json(text)
    raise RuntimeError(f"all Anthropic keys failed; last error: {last_err}")


def test_key(key):
    """Cheap validity check: list one model. Returns (ok, error)."""
    import anthropic
    try:
        anthropic.Anthropic(api_key=key, base_url=API_BASE, max_retries=0, timeout=30).models.list(limit=1)
        return True, ""
    except anthropic.AuthenticationError:
        return False, "invalid API key"
    except anthropic.PermissionDeniedError as e:
        return False, f"permission denied: {str(e)[:150]}"
    except anthropic.APIStatusError as e:
        return False, str(e)[:200]
    except anthropic.APIConnectionError:
        return False, "network error — could not reach api.anthropic.com"
