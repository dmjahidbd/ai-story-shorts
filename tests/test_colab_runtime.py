import base64
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

APP_DIR = Path(__file__).parent.parent / "app"
sys.path.insert(0, str(APP_DIR))

import colab_runtime


class ColabRuntimeTests(unittest.TestCase):
    def test_decodes_mcp_event_stream_structured_content(self):
        response = SimpleNamespace(
            ok=True,
            headers={"content-type": "text/event-stream"},
            text='event: message\ndata: {"jsonrpc":"2.0","id":"request-1","result":{"structuredContent":{"runtimes":[]}}}\n\n',
        )

        result = colab_runtime._decode_mcp_response(response, "request-1")

        self.assertEqual(result, {"runtimes": []})

    def test_tool_call_sends_authorized_json_rpc_request(self):
        response = SimpleNamespace(
            ok=True,
            headers={"content-type": "application/json"},
            json=lambda: {"id": "request-id", "result": {"structuredContent": {"ok": True}}},
        )
        with patch.object(colab_runtime.uuid, "uuid4", return_value="request-id"), \
                patch.object(colab_runtime.requests, "post", return_value=response) as post:
            result = colab_runtime.call_tool("oauth-access-token", "list_runtimes")

        self.assertEqual(result, {"ok": True})
        self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer oauth-access-token")
        self.assertEqual(post.call_args.kwargs["json"]["method"], "tools/call")
        self.assertEqual(post.call_args.kwargs["json"]["params"]["name"], "list_runtimes")

    def test_selects_an_eligible_gpu_and_prefers_t4(self):
        result = colab_runtime.choose_gpu_spec({"runtimeSpecs": [
            {"eligible": False, "key": {"variant": "VARIANT_GPU", "accelerator": "T4"}},
            {"eligible": True, "key": {"variant": "VARIANT_GPU", "accelerator": "L4"}},
            {"eligible": True, "key": {"variant": "VARIANT_GPU", "accelerator": "T4",
                                         "shape": "SHAPE_STANDARD"}},
            {"eligible": True, "key": {"variant": "VARIANT_CPU", "accelerator": "CPU"}},
        ]})

        self.assertEqual(result["accelerator"], "T4")
        self.assertEqual(result["shape"], "SHAPE_STANDARD")

    def test_no_eligible_gpu_returns_actionable_error(self):
        with self.assertRaisesRegex(colab_runtime.ColabApiError, "no eligible Colab GPU"):
            colab_runtime.choose_gpu_spec({"runtimeSpecs": [
                {"eligible": False, "key": {"variant": "VARIANT_GPU", "accelerator": "T4"}},
            ]})

    def test_uploads_worker_source_as_base64_file(self):
        response = SimpleNamespace(ok=True)
        with patch.object(colab_runtime.requests, "put", return_value=response) as put:
            colab_runtime.upload_text_file(
                {"url": "https://runtime.example", "token": "proxy-token"},
                "content/worker.py", "print('hello')")

        self.assertEqual(put.call_args.args[0], "https://runtime.example/api/contents/content/worker.py")
        self.assertEqual(put.call_args.kwargs["headers"]["X-Colab-Runtime-Proxy-Token"], "proxy-token")
        payload = put.call_args.kwargs["json"]
        self.assertEqual(base64.b64decode(payload["content"]).decode(), "print('hello')")

    def test_musetalk_worker_source_is_valid_python(self):
        source = (Path(__file__).parent.parent / "colab" / "musetalk_worker.py").read_text(encoding="utf-8")

        compile(source, "musetalk_worker.py", "exec")
        self.assertIn("/api/character-videos/colab/worker/claim", source)
        self.assertIn("/api/character-videos/colab/worker/jobs/", source)


if __name__ == "__main__":
    unittest.main()