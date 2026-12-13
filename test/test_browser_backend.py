import os
import json
import socket
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from browser_backend import data_paths
from bridge import Account, BridgeService, MMSPUpstream, claim_penguin_daily_checkin, create_management_server, fetch_penguin_web_session, new_bridge_key
from settings_store import load_settings, save_settings
from web_session import PenguinWebSession
from web_session import _browser_candidates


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


class FakePenguinWebHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        cookie_header = self.headers.get("Cookie") or ""
        self.server.requests.append((self.path, cookie_header))
        user_id = 41 if "account=one" in cookie_header else 42
        if self.path == "/expired":
            self.send_response(401)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path == "/session":
            user = {"id": user_id}
            if not getattr(self.server, "missing_username", False):
                user["username"] = f"test-user-{user_id}"
            payload = {"user": user, "csrfToken": "csrf-test-token"}
        elif self.path == "/balance":
            payload = {"userId": user_id, "currency": "CNY", "accountUnits": "5000000000000", "googleCreditUnits": "299500000000000"}
        elif self.path in {"/shell", "/unknown-shell"}:
            daily = {"date": "2026-12-12"}
            if self.path == "/shell":
                daily["claimedToday"] = getattr(self.server, "claimed", True)
            payload = {"userId": user_id, "dailyCheckin": daily}
        else:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        data = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        if self.path == "/session" and "penguin_session" in cookie_header:
            self.send_header("Set-Cookie", "rotated=updated; Path=/; HttpOnly")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args):
        return

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        self.server.checkin_requests.append((self.path, self.headers.get("Cookie"), self.headers.get("X-CSRF-Token"), body))
        if self.path != "/checkin" or self.headers.get("X-CSRF-Token") != "csrf-test-token":
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.server.claimed = True
        data = b'{"success":true}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class FakeWebSession:
    def status(self):
        return {"sessions": []}

    def start_login(self, name="", session_id=None):
        return {"id": session_id or "test-session", "name": name or "等待识别账号", "connected": False, "state": "launching", "message": "starting"}

    def refresh_async(self, _session_id):
        return {"id": _session_id, "connected": False, "state": "checking"}

    def refresh(self, session_id):
        return {"id": session_id, "connected": True, "state": "connected", "checked_in_today": False}

    def cancel_login(self, _session_id):
        return {"id": _session_id, "connected": False, "state": "not_connected"}

    def disconnect(self, _session_id):
        return {"id": _session_id, "removed": True}

    def persisted_sessions(self):
        return []

    def claim_checkin(self, _session_id):
        return {"already_checked_in": False, "session": {"id": _session_id, "checked_in_today": True}}


class LightweightBackendTests(unittest.TestCase):
    def test_web_session_accounts_appear_before_api_key_accounts_without_alias_field(self):
        root = Path(__file__).resolve().parents[1] / "src" / "renderer"
        html = (root / "index.html").read_text(encoding="utf-8")
        app = (root / "app.js").read_text(encoding="utf-8")
        self.assertLess(html.index("id=\"web-session-list\""), html.index("id=\"account-section-heading\""))
        self.assertIn('id="web-session-add"', html)
        self.assertNotIn('id="web-session-form"', html)
        self.assertIn('id="models-table-body"', html)
        self.assertIn('id="proxy-info-grid"', html)
        self.assertIn('id="account-add-toggle"', html)
        self.assertIn("class=\"web-session-pending\"", app)
        self.assertIn("if (!sessions.length) {\n    root.innerHTML = ''", app)
        self.assertIn("for (const account of (currentStatus.accounts || []).filter((item) => item.enabled))", app)

    def test_login_browser_candidates_prioritize_chrome_before_edge(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            chrome = root / "chrome.exe"
            edge = root / "msedge.exe"
            chrome.touch()
            edge.touch()
            with patch("web_session.shutil.which", side_effect=lambda name: str(edge if name == "msedge.exe" else chrome) if name in {"msedge.exe", "chrome.exe"} else None), patch("web_session.os.environ", {
                "PROGRAMFILES(X86)": str(root), "PROGRAMFILES": str(root), "LOCALAPPDATA": str(root),
            }), patch("web_session.Path.is_file", autospec=True, side_effect=lambda path: str(path) in {str(chrome), str(edge)}):
                candidates = _browser_candidates()
            self.assertEqual(candidates[0], chrome)
            self.assertEqual(candidates[1], edge)

    def test_web_balance_reader_uses_read_only_gets_and_parses_gemini_credit(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), FakePenguinWebHandler)
        server.requests = []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"
        try:
            with patch("bridge.LOGIN_COMPLETE_URL", base + "/session"), patch("bridge.SESSION_BALANCE_URL", base + "/balance"), patch("bridge.SESSION_STATUS_URL", base + "/shell"):
                result = fetch_penguin_web_session("penguin_session=secret-cookie")
            self.assertEqual(result["user_id"], 42)
            self.assertEqual(result["google_credit"], "299.5")
            self.assertEqual(result["general_balance"], "5")
            self.assertTrue(result["checked_in_today"])
            self.assertEqual([path for path, _ in server.requests], ["/session", "/balance", "/shell"])
            self.assertEqual(server.requests[0][1], "penguin_session=secret-cookie")
            self.assertIn("rotated=updated", server.requests[1][1])
            self.assertIn("rotated=updated", result["cookie"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_web_balance_reader_requires_penguin_username_for_unique_account_identity(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), FakePenguinWebHandler)
        server.requests = []
        server.missing_username = True
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"
        try:
            with patch("bridge.LOGIN_COMPLETE_URL", base + "/session"):
                with self.assertRaisesRegex(RuntimeError, "没有返回账号名称"):
                    fetch_penguin_web_session("penguin_session=secret-cookie")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_web_balance_reader_rejects_expired_cookie_without_echoing_cookie(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), FakePenguinWebHandler)
        server.requests = []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with patch("bridge.LOGIN_COMPLETE_URL", f"http://127.0.0.1:{server.server_port}/expired"):
                with self.assertRaisesRegex(RuntimeError, "登录已过期") as raised:
                    fetch_penguin_web_session("penguin_session=sensitive-cookie-value")
            self.assertNotIn("sensitive-cookie-value", str(raised.exception))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_web_session_snapshot_never_exposes_cookie(self):
        session = PenguinWebSession([], lambda _sessions: None, start_heartbeat=False)
        try:
            session._sessions["test"] = PenguinWebSession._new_entry("test", "测试", "private-session-cookie")
            finished = threading.Event()

            def fake_fetch(cookie):
                self.assertEqual(cookie, "private-session-cookie")
                finished.set()
                return {"google_credit": "299.5", "general_balance": "5", "checked_in_today": True, "checkin_date": "2026-12-12", "last_checked_at": 123.0}

            with patch("web_session.fetch_penguin_web_session", side_effect=fake_fetch):
                session.refresh_async("test")
                self.assertTrue(finished.wait(2))
                deadline = time.monotonic() + 2
                while session.get_status("test")["state"] != "connected" and time.monotonic() < deadline:
                    time.sleep(0.01)
                snapshot = session.get_status("test")
            self.assertEqual(snapshot["state"], "connected")
            self.assertEqual(snapshot["google_credit"], "299.5")
            self.assertNotIn("private-session-cookie", json.dumps(snapshot))
        finally:
            session.close()

    def test_web_session_persists_rotated_cookie_without_exposing_it(self):
        persisted = []
        session = PenguinWebSession([{"id": "main", "name": "主账号", "cookie": "old-cookie"}], persisted.append, start_heartbeat=False)
        try:
            with patch("web_session.fetch_penguin_web_session", return_value={
                "cookie": "rotated-cookie", "google_credit": "299.5", "general_balance": "5",
                "checked_in_today": True, "checkin_date": "2026-12-12", "last_checked_at": 123.0,
            }):
                snapshot = session.refresh("main")
            self.assertTrue(snapshot["connected"])
            self.assertEqual(persisted[0], [{"id": "main", "name": "主账号", "cookie": "rotated-cookie"}])
            self.assertNotIn("rotated-cookie", json.dumps(snapshot))
        finally:
            session.close()

    def test_multiple_web_sessions_keep_independent_status_and_cookies(self):
        persisted = []
        session = PenguinWebSession([
            {"id": "one", "name": "主账号", "cookie": "account=one"},
            {"id": "two", "name": "备用账号", "cookie": "account=two"},
        ], persisted.append, start_heartbeat=False)
        try:
            with patch("web_session.fetch_penguin_web_session", side_effect=lambda cookie: {
                "cookie": cookie, "username": "user-" + cookie[-3:], "google_credit": "299.5" if cookie.endswith("one") else "80",
                "general_balance": "5", "checked_in_today": False, "checkin_date": "2026-12-12", "last_checked_at": 123,
            }):
                first = session.refresh("one")
                second = session.refresh("two")
            self.assertEqual(first["google_credit"], "299.5")
            self.assertEqual(second["google_credit"], "80")
            self.assertEqual([entry["id"] for entry in session.status()["sessions"]], ["user-one", "user-two"])
            self.assertEqual([entry["cookie"] for entry in session.persisted_sessions()], ["account=one", "account=two"])
            self.assertEqual([entry["id"] for entry in session.persisted_sessions()], ["user-one", "user-two"])
            self.assertNotIn("account=one", json.dumps(session.status()))
        finally:
            session.close()

    def test_login_uses_penguin_returned_username_as_unique_session_id(self):
        session = PenguinWebSession([], lambda _sessions: None, start_heartbeat=False)
        try:
            with patch.object(session, "_login_worker"):
                created = session.start_login()
            placeholder_id = created["id"]
            entry = session._sessions[placeholder_id]
            result = {"cookie": "account-cookie", "username": "real.penguin.user", "google_credit": "199.86", "general_balance": "5", "checked_in_today": False, "checkin_date": "", "last_checked_at": 123.0}
            with session._lock:
                session._adopt_identity(entry, result["username"])
                entry["cookie"] = result["cookie"]
                entry["reauthenticating"] = False
                session._replace_snapshot(entry, result, message="logged in")

            self.assertNotIn(placeholder_id, session._sessions)
            self.assertIn("real.penguin.user", session._sessions)
            snapshot = session.get_status("real.penguin.user")
            self.assertEqual(snapshot["id"], "real.penguin.user")
            self.assertTrue(created["login_attempt"])
            self.assertEqual(snapshot["login_attempt"], created["login_attempt"])
            self.assertEqual(snapshot["name"], "real.penguin.user")
            self.assertEqual(session.persisted_sessions()[0]["id"], "real.penguin.user")
        finally:
            session.close()

    def test_duplicate_penguin_usernames_are_rejected(self):
        session = PenguinWebSession([
            {"id": "first", "name": "same-user", "cookie": "cookie-one"},
            {"id": "second", "name": "other-user", "cookie": "cookie-two"},
        ], lambda _sessions: None, start_heartbeat=False)
        try:
            with session._lock:
                with self.assertRaisesRegex(ValueError, "已经存在"):
                    session._adopt_identity(session._sessions["second"], "SAME-USER")
            self.assertEqual(set(session._sessions), {"first", "second"})
            self.assertEqual(session._sessions["second"]["name"], "other-user")
        finally:
            session.close()

    def test_reauthentication_does_not_let_old_cookie_heartbeat_override_login_state(self):
        session = PenguinWebSession([{"id": "main", "name": "主账号", "cookie": "existing-cookie"}], lambda _sessions: None, start_heartbeat=False)
        try:
            entry = session._sessions["main"]
            entry["reauthenticating"] = True
            entry["snapshot"].update(state="waiting_login", message="等待重新登录", connected=False)
            with patch("web_session.fetch_penguin_web_session") as fetch:
                snapshot = session.refresh_async("main")
                session._refresh_cookie("main", "existing-cookie")
                fetch.assert_not_called()
            self.assertEqual(snapshot["state"], "waiting_login")
            cancelled = session.cancel_login("main")
            self.assertEqual(cancelled["state"], "checking")
            self.assertFalse(entry["reauthenticating"])
            with patch("web_session.fetch_penguin_web_session", return_value={
                "cookie": "existing-cookie", "username": "test-user", "google_credit": "299.5",
                "general_balance": "5", "checked_in_today": True, "checkin_date": "2026-12-12", "last_checked_at": 123,
            }):
                refreshed = session.refresh("main")
            self.assertTrue(refreshed["connected"])
            self.assertTrue(refreshed["checked_in_today"])
        finally:
            session.close()

    def test_checkin_is_scoped_to_selected_web_session_and_rotates_only_that_cookie(self):
        first = {"id": "one", "name": "主账号", "cookie": "account=one"}
        second = {"id": "two", "name": "备用账号", "cookie": "account=two"}
        persisted = []
        session = PenguinWebSession([first, second], persisted.append, start_heartbeat=False)
        try:
            for session_id in ("one", "two"):
                entry = session._sessions[session_id]
                entry["snapshot"].update(connected=True, state="connected", checked_in_today=False)

            with patch("web_session.claim_penguin_daily_checkin", return_value={
                "already_checked_in": False,
                "session": {"cookie": "account=one-rotated", "username": "user-one", "google_credit": "299.5", "general_balance": "5", "checked_in_today": True, "checkin_date": "2026-12-12", "last_checked_at": 123},
            }) as claim:
                result = session.claim_checkin("one")

            claim.assert_called_once_with("account=one")
            self.assertTrue(result["session"]["checked_in_today"])
            self.assertEqual(session._sessions["user-one"]["cookie"], "account=one-rotated")
            self.assertEqual(session._sessions["two"]["cookie"], "account=two")
            self.assertEqual({item["id"]: item["cookie"] for item in persisted[-1]}, {"user-one": "account=one-rotated", "two": "account=two"})
            session._sessions["user-one"]["snapshot"]["checked_in_today"] = True
            with patch("web_session.claim_penguin_daily_checkin") as claim:
                self.assertTrue(session.claim_checkin("user-one")["already_checked_in"])
                claim.assert_not_called()
        finally:
            session.close()

    def test_concurrent_checkins_keep_each_accounts_result_when_one_fails(self):
        accounts = [
            {"id": name, "name": name, "cookie": f"fixture={name}"}
            for name in ("first", "second")
        ]
        sessions = PenguinWebSession(accounts, lambda _accounts: None, start_heartbeat=False)
        self.addCleanup(sessions.close)
        with patch("web_session.fetch_penguin_web_session", return_value={"checked_in_today": False}):
            for account in accounts:
                sessions.refresh(account["id"])

        simultaneous_requests = threading.Barrier(2, timeout=5)

        def claim(cookie):
            simultaneous_requests.wait()
            if cookie == "fixture=second":
                raise RuntimeError("HTTP 503")
            return {"already_checked_in": False, "session": {"checked_in_today": True}}

        with patch("web_session.claim_penguin_daily_checkin", side_effect=claim) as upstream:
            with ThreadPoolExecutor(max_workers=2) as workers:
                first = workers.submit(sessions.claim_checkin, "first")
                second = workers.submit(sessions.claim_checkin, "second")
                self.assertTrue(first.result(timeout=8)["session"]["checked_in_today"])
                with self.assertRaisesRegex(RuntimeError, "503"):
                    second.result(timeout=8)
            self.assertTrue(sessions.claim_checkin("first")["already_checked_in"])
            self.assertEqual(upstream.call_count, 2)
        self.assertIsNone(sessions.get_status("second")["checked_in_today"])
        self.assertFalse(sessions.get_status("second")["checkin_busy"])

    def test_web_checkin_posts_csrf_once_and_refreshes_balance_and_status(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), FakePenguinWebHandler)
        server.requests = []
        server.checkin_requests = []
        server.claimed = False
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"
        try:
            with patch("bridge.LOGIN_COMPLETE_URL", base + "/session"), patch("bridge.SESSION_BALANCE_URL", base + "/balance"), patch("bridge.SESSION_STATUS_URL", base + "/shell"), patch("bridge.DAILY_CHECKIN_URL", base + "/checkin"):
                result = claim_penguin_daily_checkin("account=one")
                self.assertFalse(result["already_checked_in"])
                self.assertTrue(result["session"]["checked_in_today"])
                already = claim_penguin_daily_checkin("account=one")
            self.assertTrue(already["already_checked_in"])
            self.assertEqual(len(server.checkin_requests), 1)
            path, cookie, csrf, body = server.checkin_requests[0]
            self.assertEqual((path, csrf, body), ("/checkin", "csrf-test-token", b"{}"))
            self.assertIn("account=one", cookie)
            self.assertEqual([item[0] for item in server.requests].count("/balance"), 2)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_web_checkin_requires_explicit_false_status_and_does_not_leak_tokens(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), FakePenguinWebHandler)
        server.requests = []
        server.checkin_requests = []
        server.claimed = False
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"
        try:
            with patch("bridge.LOGIN_COMPLETE_URL", base + "/session"), patch("bridge.SESSION_STATUS_URL", base + "/unknown-shell"), patch("bridge.DAILY_CHECKIN_URL", base + "/checkin"):
                with self.assertRaisesRegex(RuntimeError, "没有发送签到请求") as raised:
                    claim_penguin_daily_checkin("account=one")
            self.assertEqual(server.checkin_requests, [])
            self.assertNotIn("csrf-test-token", str(raised.exception))
            self.assertNotIn("account=one", str(raised.exception))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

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
            }], web_sessions=[{"id": "web-one", "name": "网页登录主账号", "cookie": "secret-cookie-one"}, {"id": "web-two", "name": "网页登录备用账号", "cookie": "secret-cookie-two"}], include_empty_accounts=True)
            payload = json.loads(path.read_text(encoding="utf-8"))
            payload["accounts"][0]["daily_checkin_date"] = "2026-12-12"
            path.write_text(json.dumps(payload), encoding="utf-8")
            loaded = load_settings(path)
            self.assertEqual(loaded["accounts"][0]["api_key"], "secret-api-key")
            self.assertEqual([item["cookie"] for item in loaded["web_sessions"]], ["secret-cookie-one", "secret-cookie-two"])
            self.assertNotIn("secret-cookie-one", path.read_text(encoding="utf-8"))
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
            server = create_management_server(service, control_port, bridge_key=service.bridge_key, settings_path=str(settings_path), program_directory=str(root), renderer_path=str(renderer), client_token="a" * 64, web_session=FakeWebSession())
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
                self.assertNotIn("cookie", json.dumps(status.get("webSession", {})).lower())
                web_session_refresh = Request(base + "/api/web-session/refresh", data=b'{"sessionId":"test-session"}', headers={**headers, "Content-Type": "application/json"}, method="POST")
                with urlopen(web_session_refresh) as response:
                    self.assertEqual(response.status, 202)
                    self.assertEqual(json.loads(response.read())["state"], "checking")
                completed_check = Request(base + "/api/web-session/refresh", data=b'{"sessionId":"test-session","wait":true}', headers=headers, method="POST")
                with urlopen(completed_check) as response:
                    self.assertEqual(response.status, 200)
                    self.assertEqual(json.loads(response.read())["state"], "connected")
                web_session_login = Request(base + "/api/web-session/login", data='{"name":"不应使用的别名"}'.encode(), headers={**headers, "Content-Type": "application/json"}, method="POST")
                with urlopen(web_session_login) as response:
                    login_result = json.loads(response.read())
                    self.assertEqual(login_result["name"], "等待识别账号")
                    session_id = login_result["id"]
                web_session_checkin = Request(base + "/api/web-session/checkin", data=json.dumps({"sessionId": session_id}).encode(), headers={**headers, "Content-Type": "application/json"}, method="POST")
                with urlopen(web_session_checkin) as response:
                    self.assertEqual(json.loads(response.read())["session"]["checked_in_today"], True)
                web_session_disconnect = Request(base + "/api/web-session/disconnect", data=json.dumps({"sessionId": session_id}).encode(), headers={**headers, "Content-Type": "application/json"}, method="POST")
                with urlopen(web_session_disconnect) as response:
                    self.assertEqual(response.status, 200)
                cancel_login = Request(base + "/api/web-session/cancel", data=json.dumps({"sessionId": session_id}).encode(), headers={**headers, "Content-Type": "application/json"}, method="POST")
                with urlopen(cancel_login) as response:
                    self.assertEqual(response.status, 200)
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
