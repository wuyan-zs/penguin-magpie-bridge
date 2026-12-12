import os
import json
import socket
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from browser_backend import data_paths
from bridge import Account, BridgeService, MMSPUpstream, create_management_server, new_bridge_key
from settings_store import load_settings, save_settings


class FakeMMSPServer(ThreadingHTTPServer):
    def __init__(self, address):
        super().__init__(address, FakeMMSPHandler)
        self.requests = []


class FakeMMSPHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.requests.append((self.path, self.headers.get("Authorization")))
        data = b'{"data":[{"id":"gemini-test"}]}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        self.server.requests.append((self.path, self.headers.get("Authorization"), self.rfile.read(int(self.headers.get("Content-Length", "0")))))
        events = [
            {"event_type": "delta", "content_items": [{"type": "text.done", "text": "你好"}]},
            {"event_type": "stop", "finish_reason": "stop", "usage_metadata": None, "content_items": []},
        ]
        data = "".join(f"data: {json.dumps(event, ensure_ascii=False)}\n\n" for event in events).encode("utf-8") + b"data: [DONE]\n\n"
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args):
        return


class LightweightBackendTests(unittest.TestCase):
    def test_streaming_proxy_uses_only_the_mmsps_models_and_stream_routes(self):
        upstream_server = FakeMMSPServer(("127.0.0.1", 0))
        upstream_thread = threading.Thread(target=upstream_server.serve_forever, daemon=True)
        upstream_thread.start()
        try:
            upstream = MMSPUpstream("ep_test-secret", f"http://127.0.0.1:{upstream_server.server_port}/v1")
            self.assertEqual(upstream.list_models(), ["gemini-test"])
            request = {"model": "gemini-test", "messages": [{"role": "user", "content_items": [{"type": "text.done", "text": "你好"}]}], "config": {"temperature": 0.4}}
            emitted = []
            upstream.stream(request, emitted.append, threading.Event())
            self.assertEqual(emitted[-1]["event_type"], "stop")
            self.assertEqual([entry[0] for entry in upstream_server.requests], ["/v1/models", "/v1/stream"])
            self.assertTrue(all(entry[1] == "Bearer ep_test-secret" for entry in upstream_server.requests))
        finally:
            upstream_server.shutdown()
            upstream_server.server_close()
            upstream_thread.join(timeout=2)

    def test_browser_backend_keeps_the_user_selected_program_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "PenguinGoMagpie.data").mkdir()
            with patch.dict(os.environ, {"PENGUIN_MAGPIE_DATA_DIR": str(root / "PenguinGoMagpie.data"), "PENGUIN_MAGPIE_PROGRAM_DIR": str(root)}):
                settings_path, renderer_path, program_directory = data_paths()
            self.assertEqual(settings_path.parent, root / "PenguinGoMagpie.data")
            self.assertEqual(program_directory, root)
            self.assertEqual(renderer_path, root / "src" / "renderer")

    def test_old_web_session_fields_are_ignored_and_not_rewritten(self):
        if os.name != "nt":
            self.skipTest("DPAPI persistence is Windows-specific.")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "PenguinGoMagpie.settings.json"
            save_settings(path, bridge_key=new_bridge_key(), base_url="https://go.penguin.ooo/api/v1", accounts=[{
                "id": "saved", "name": "保留账号", "api_key": "secret-api-key", "enabled": True,
            }], include_empty_accounts=True)
            payload = json.loads(path.read_text(encoding="utf-8"))
            payload["accounts"][0]["daily_checkin_date"] = "2026-12-12"
            path.write_text(json.dumps(payload), encoding="utf-8")
            loaded = load_settings(path)
            self.assertEqual(loaded["accounts"][0]["api_key"], "secret-api-key")
            self.assertNotIn("daily_checkin_date", loaded["accounts"][0])
            save_settings(path, bridge_key=loaded["bridge_key"], base_url=loaded["base_url"], accounts=loaded["accounts"], proxy_port=loaded["proxy_port"], include_empty_accounts=True)
            after = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(after["accounts"][0]["id"], "saved")
            self.assertNotIn("daily_checkin_date", after["accounts"][0])

    def test_local_page_and_api_reject_other_origins(self):
        port = socket.socket()
        port.bind(("127.0.0.1", 0))
        control_port = port.getsockname()[1]
        port.close()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            renderer = root / "renderer"
            renderer.mkdir()
            (renderer / "index.html").write_text("<!doctype html><head></head>", encoding="utf-8")
            app_script = Path(__file__).resolve().parents[1] / "src" / "renderer" / "app.js"
            (renderer / "app.js").write_text(app_script.read_text(encoding="utf-8"), encoding="utf-8")
            (renderer / "style.css").write_text("body{}", encoding="utf-8")
            settings_directory = root / "PenguinGoMagpie.data"
            settings_directory.mkdir()
            settings_path = settings_directory / "PenguinGoMagpie.settings.json"
            service = BridgeService("", new_bridge_key(), accounts=[Account("one", "测试", "secret")])
            server = create_management_server(service, control_port, bridge_key=service.bridge_key, settings_path=str(settings_path), program_directory=str(root), renderer_path=str(renderer), client_token="a" * 64)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{control_port}"
            try:
                with urlopen(base + "/") as response:
                    html = response.read()
                    self.assertIn(b'name="penguin-client"', html)
                    self.assertNotIn(b'ep_test-secret', html)
                    self.assertNotIn(b'google_credit_balance', html)
                    self.assertNotIn('专用额度'.encode(), html)
                    self.assertNotIn('桥接 API Key'.encode(), html)
                    self.assertIn("default-src 'self'", response.headers["Content-Security-Policy"])
                with urlopen(base + "/app.js") as response:
                    app_script = response.read()
                self.assertIn(b"$('.add-account-button', accountForm)", app_script)
                headers = {"X-Penguin-Client": "a" * 64}
                request = Request(base + "/api/status", headers=headers)
                with urlopen(request) as response:
                    status = json.loads(response.read())
                self.assertEqual(len(status["accounts"]), 1)
                bridge_key_request = Request(base + "/api/bridge-key", headers=headers)
                with self.assertRaises(Exception):
                    urlopen(bridge_key_request)
                denied = Request(base + "/api/status", headers={**headers, "Origin": "http://127.0.0.1:9"})
                with self.assertRaises(Exception):
                    urlopen(denied)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
