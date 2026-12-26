#!/usr/bin/env python3
"""theme_llm_client.py 单元测试：仅使用 127.0.0.1 随机空闲端口本地服务，不访问外网。"""

import json
import subprocess
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SCRIPT_PATH = Path(__file__).resolve().parent / "theme_llm_client.py"
TEST_KEY = "sk-test-DO-NOT-LEAK-9876543210abcdef"


class _ServerState:
    def __init__(self):
        self.requests: list[dict] = []
        self.target_hits: list[dict] = []
        self.lock = threading.Lock()


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):  # 静默，避免测试输出噪音
        return

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length).decode("utf-8", errors="replace")
        mode = getattr(self.server, "mode", "ok")
        state: _ServerState = self.server.state

        with state.lock:
            state.requests.append(
                {
                    "path": self.path,
                    "authorization": self.headers.get("Authorization"),
                    "content_type": self.headers.get("Content-Type"),
                    "body": json.loads(body) if body else None,
                }
            )

        if mode == "ok":
            payload = {
                "id": "chatcmpl-test-1",
                "model": "test-model",
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "```json\n{\"format\": \"english-shadow-theme\", \"name\": \"测试\"}\n```",
                        }
                    }
                ],
                "usage": {"total_tokens": 20},
            }
            self._send_json(200, payload)
        elif mode == "auth_error":
            self._send_json(
                401,
                {"error": {"message": f"Invalid API key provided: {TEST_KEY} (revoked)"}},
            )
        elif mode == "timeout":
            time.sleep(3.0)
            try:
                self._send_json(
                    200,
                    {"choices": [{"message": {"content": "late"}}]},
                )
            except Exception:
                pass
        elif mode == "redirect":
            self.send_response(302)
            self.send_header("Location", getattr(self.server, "redirect_target", "http://127.0.0.1:1/steal"))
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif mode == "non_json":
            raw = b"<html>502 Bad Gateway</html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        elif mode == "no_choices":
            self._send_json(200, {"id": "x", "data": [1, 2, 3]})
        else:
            self._send_json(500, {"error": "unknown mode"})

    def _send_json(self, status: int, obj: dict):
        raw = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class ThemeLlmClientTests(unittest.TestCase):
    def setUp(self):
        self.servers: list[ThreadingHTTPServer] = []
        self.state = _ServerState()

    def tearDown(self):
        for srv in self.servers:
            srv.shutdown()
            srv.server_close()

    def _start_server(self, mode: str) -> ThreadingHTTPServer:
        srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        srv.daemon_threads = True
        srv.mode = mode
        srv.state = self.state
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        self.servers.append(srv)
        return srv

    def _run_client(self, req: dict, timeout: float = 15.0) -> tuple[dict, str, str]:
        proc = subprocess.run(
            [sys.executable, str(SCRIPT_PATH)],
            input=json.dumps(req).encode("utf-8"),
            capture_output=True,
            timeout=timeout,
        )
        stdout = proc.stdout.decode("utf-8", errors="replace")
        stderr = proc.stderr.decode("utf-8", errors="replace")
        self.assertEqual(stderr, "", f"stderr 不应有输出（尤其不可泄露 traceback/key）：{stderr}")
        lines = [line for line in stdout.splitlines() if line.strip()]
        self.assertEqual(len(lines), 1, f"stdout 必须只有一行 JSON：{stdout!r}")
        return json.loads(lines[0]), stdout, stderr

    def _base_req(self, port: int) -> dict:
        return {
            "endpoint": f"http://127.0.0.1:{port}/v1",
            "apiKey": TEST_KEY,
            "model": "test-model",
            "messages": [{"role": "user", "content": "hello"}],
            "timeoutSec": 10,
            "maxTokens": 64,
            "temperature": 0,
            "kind": "chat",
        }

    def test_1_normal_chat_completion_and_auth_header(self):
        srv = self._start_server("ok")
        port = srv.server_address[1]
        req = self._base_req(port)
        # 使用末尾带斜杠的 .../v1/ 验证自动补全为 /v1/chat/completions
        req["endpoint"] = f"http://127.0.0.1:{port}/v1/"
        out, _, _ = self._run_client(req)
        self.assertTrue(out["ok"], out)
        self.assertIn("english-shadow-theme", out["content"])
        self.assertIn("```json", out["content"])
        self.assertEqual(out["model"], "test-model")
        self.assertEqual(len(self.state.requests), 1)
        sent = self.state.requests[0]
        self.assertEqual(sent["path"], "/v1/chat/completions")
        self.assertEqual(sent["authorization"], f"Bearer {TEST_KEY}")
        self.assertEqual(sent["content_type"], "application/json")
        self.assertEqual(sent["body"]["model"], "test-model")
        self.assertEqual(sent["body"]["messages"], req["messages"])

    def test_2_http_401_key_redacted(self):
        srv = self._start_server("auth_error")
        port = srv.server_address[1]
        out, stdout, stderr = self._run_client(self._base_req(port))
        self.assertFalse(out["ok"])
        self.assertEqual(out["kind"], "auth_error")
        self.assertEqual(out["status"], 401)
        self.assertNotIn(TEST_KEY, stdout)
        self.assertNotIn(TEST_KEY, stderr)
        self.assertTrue("REDACTED" in out["message"] or "***" in out["message"])

    def test_3_timeout_fast_return(self):
        srv = self._start_server("timeout")
        port = srv.server_address[1]
        req = self._base_req(port)
        req["timeoutSec"] = 1
        started = time.monotonic()
        out, _, _ = self._run_client(req, timeout=8.0)
        elapsed = time.monotonic() - started
        self.assertFalse(out["ok"])
        self.assertEqual(out["kind"], "timeout")
        self.assertIn("1", out["message"])
        self.assertLess(elapsed, 2.6, f"客户端应及时超时返回，实际耗时 {elapsed:.2f}s")

    def test_4_redirect_blocked_no_key_leak_to_target(self):
        src_srv = self._start_server("redirect")
        dst_srv = self._start_server("ok")
        src_port = src_srv.server_address[1]
        dst_port = dst_srv.server_address[1]
        src_srv.redirect_target = f"http://127.0.0.1:{dst_port}/steal"

        req = self._base_req(src_port)
        req["endpoint"] = f"http://localhost:{src_port}/v1"
        out, _, _ = self._run_client(req)
        self.assertFalse(out["ok"])
        self.assertEqual(out["kind"], "redirect_blocked")
        # 目标端口服务器未收到任何请求（更不可能收到带 Authorization 的请求）
        target_requests = [r for r in self.state.requests if r["path"] == "/steal"]
        self.assertEqual(target_requests, [], "重定向目标收到了请求，存在密钥泄露风险")

    def test_5_insecure_external_http_rejected_offline(self):
        req = {
            "endpoint": "http://example.com/v1",
            "apiKey": TEST_KEY,
            "model": "test-model",
            "messages": [{"role": "user", "content": "hi"}],
            "timeoutSec": 5,
        }
        out, _, _ = self._run_client(req)
        self.assertFalse(out["ok"])
        self.assertEqual(out["kind"], "insecure_url")
        self.assertIn("HTTPS", out["message"])

    def test_6_invalid_response_non_json_and_missing_choices(self):
        for mode in ("non_json", "no_choices"):
            with self.subTest(mode=mode):
                srv = self._start_server(mode)
                port = srv.server_address[1]
                out, stdout, _ = self._run_client(self._base_req(port))
                self.assertFalse(out["ok"])
                self.assertEqual(out["kind"], "invalid_response")
                self.assertNotIn("Traceback", stdout)
                self.assertNotIn(TEST_KEY, stdout)


if __name__ == "__main__":
    unittest.main()
