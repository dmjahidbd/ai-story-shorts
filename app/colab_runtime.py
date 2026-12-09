"""Small client for Google's managed Colab runtime MCP API."""

import base64
import json
import uuid
from urllib.parse import quote

import requests


MCP_URL = "https://colaboratory.googleapis.com/mcp"


class ColabApiError(RuntimeError):
    pass


def _decode_mcp_response(response, request_id):
    if not response.ok:
        detail = response.text[:500]
        raise ColabApiError(f"Colab API returned HTTP {response.status_code}: {detail}")

    packets = []
    content_type = response.headers.get("content-type", "")
    if "text/event-stream" in content_type:
        for line in response.text.splitlines():
            if line.startswith("data:"):
                payload = line[5:].strip()
                if payload and payload != "[DONE]":
                    try:
                        packets.append(json.loads(payload))
                    except json.JSONDecodeError:
                        continue
    else:
        try:
            packets.append(response.json())
        except (ValueError, json.JSONDecodeError) as exc:
            raise ColabApiError("Colab API returned an unreadable response") from exc

    packet = next((item for item in packets if item.get("id") == request_id), None)
    if packet is None:
        packet = next((item for item in reversed(packets) if "result" in item or "error" in item), None)
    if not packet:
        raise ColabApiError("Colab API returned no result")
    if packet.get("error"):
        error = packet["error"]
        message = error.get("message", "request failed") if isinstance(error, dict) else str(error)
        raise ColabApiError(f"Colab API error: {message[:500]}")

    result = packet.get("result") or {}
    if result.get("isError"):
        content = result.get("content") or []
        message = " ".join(str(item.get("text", "")) for item in content if isinstance(item, dict))
        raise ColabApiError(f"Colab API error: {(message or 'tool call failed')[:500]}")
    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        return structured
    for item in result.get("content") or []:
        if isinstance(item, dict) and item.get("text"):
            try:
                decoded = json.loads(item["text"])
            except json.JSONDecodeError:
                continue
            if isinstance(decoded, dict):
                return decoded
    return result


def call_tool(access_token, name, arguments=None, *, timeout=60):
    request_id = str(uuid.uuid4())
    try:
        response = requests.post(
            MCP_URL,
            headers={
                "Authorization": f"Bearer {access_token}",
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
            },
            json={
                "jsonrpc": "2.0",
                "id": request_id,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments or {}},
            },
            timeout=(15, timeout),
        )
    except requests.RequestException as exc:
        raise ColabApiError(f"Could not reach Colab: {type(exc).__name__}") from exc
    return _decode_mcp_response(response, request_id)


def choose_gpu_spec(response):
    specs = response.get("runtimeSpecs") or response.get("runtime_specs") or []
    eligible = []
    for item in specs:
        if not isinstance(item, dict) or item.get("eligible") is not True:
            continue
        key = item.get("key") or item.get("runtimeSpec") or {}
        if key.get("variant") == "VARIANT_GPU" and key.get("accelerator"):
            eligible.append(dict(key))
    if not eligible:
        raise ColabApiError("This Google account currently has no eligible Colab GPU runtime. Check its plan, quota, and GPU availability.")
    priority = {"T4": 0, "L4": 1, "G4": 2}
    return min(eligible, key=lambda item: (priority.get(item.get("accelerator"), 10),
                                           item.get("shape") != "SHAPE_STANDARD"))


def runtime_id(runtime):
    name = str(runtime.get("name") or "")
    return name.rsplit("/", 1)[-1] if name.startswith("runtimes/") else ""


def upload_text_file(connection_info, path, text):
    url = str(connection_info.get("url") or "").rstrip("/")
    token = str(connection_info.get("token") or "")
    if not url or not token:
        raise ColabApiError("Colab did not provide runtime file-transfer credentials")
    payload = {
        "type": "file",
        "format": "base64",
        "content": base64.b64encode(text.encode("utf-8")).decode("ascii"),
    }
    try:
        response = requests.put(
            f"{url}/api/contents/{quote(path.lstrip('/'), safe='/')}",
            headers={"X-Colab-Runtime-Proxy-Token": token}, json=payload, timeout=(15, 60),
        )
    except requests.RequestException as exc:
        raise ColabApiError(f"Could not transfer the worker to Colab: {type(exc).__name__}") from exc
    if not response.ok:
        raise ColabApiError(f"Colab rejected the worker file (HTTP {response.status_code})")
