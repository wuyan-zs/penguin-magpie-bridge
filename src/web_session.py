"""Manage multiple Penguin Go browser sessions, balance checks and daily check-in."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
import struct
import urllib.parse
from pathlib import Path
from typing import Any, Callable

from bridge import claim_penguin_daily_checkin, fetch_penguin_web_session

PENGUIN_HOME = "https://go.penguin.ooo/"
LOGIN_HOSTS = {"go.penguin.ooo", "qying.site"}
HEARTBEAT_SECONDS = 300
LOGIN_TIMEOUT_SECONDS = 600


class DuplicateWebAccountError(ValueError):
    """Raised when two browser sessions resolve to the same Penguin Go identity."""


def _browser_candidates() -> list[Path]:
    candidates: list[Path] = []
    for name in ("chrome.exe", "msedge.exe"):
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))
    roots = [Path(os.environ.get("PROGRAMFILES(X86)", "")), Path(os.environ.get("PROGRAMFILES", "")), Path(os.environ.get("LOCALAPPDATA", ""))]
    for root in roots:
        if not str(root):
            continue
        candidates.extend([
            root / "Google" / "Chrome" / "Application" / "chrome.exe",
            root / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        ])
    unique: list[Path] = []
    for candidate in candidates:
        if candidate.is_file() and candidate not in unique:
            unique.append(candidate)
    return unique


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class _DevTools:
    def __init__(self, endpoint: str) -> None:
        from urllib.parse import urlsplit

        parsed = urlsplit(endpoint)
        if parsed.scheme != "ws" or parsed.hostname not in {"127.0.0.1", "localhost"}:
            raise RuntimeError("浏览器调试连接地址无效。")
        self.sock = socket.create_connection((parsed.hostname, parsed.port or 80), timeout=4)
        self.sock.settimeout(4)
        self._buffer = bytearray()
        nonce = base64.b64encode(os.urandom(16)).decode("ascii")
        request = (
            f"GET {parsed.path or '/'} HTTP/1.1\r\n"
            f"Host: {parsed.netloc}\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {nonce}\r\nSec-WebSocket-Version: 13\r\n"
            "Origin: http://127.0.0.1\r\n\r\n"
        ).encode("ascii")
        self.sock.sendall(request)
        response = self._read_until_headers()
        expected = base64.b64encode(hashlib.sha1((nonce + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()).decode("ascii")
        response_headers = {}
        for line in response.decode("latin-1").split("\r\n")[1:]:
            if ":" in line:
                name, value = line.split(":", 1)
                response_headers[name.strip().lower()] = value.strip()
        if not response.startswith(b"HTTP/1.1 101") or response_headers.get("sec-websocket-accept") != expected:
            self.sock.close()
            raise RuntimeError("浏览器调试 WebSocket 握手失败。")
        self.next_id = 0

    def _read_until_headers(self) -> bytes:
        while b"\r\n\r\n" not in self._buffer:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise RuntimeError("浏览器关闭了调试连接。")
            self._buffer.extend(chunk)
        end = self._buffer.index(b"\r\n\r\n") + 4
        result = bytes(self._buffer[:end])
        del self._buffer[:end]
        return result

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        length = len(payload)
        if length < 126:
            header = bytes((0x80 | opcode, 0x80 | length))
        elif length <= 0xFFFF:
            header = bytes((0x80 | opcode, 0x80 | 126)) + struct.pack("!H", length)
        else:
            header = bytes((0x80 | opcode, 0x80 | 127)) + struct.pack("!Q", length)
        mask = os.urandom(4)
        masked = bytes(value ^ mask[index % 4] for index, value in enumerate(payload))
        self.sock.sendall(header + mask + masked)

    def _read_exact(self, size: int) -> bytes:
        while len(self._buffer) < size:
            chunk = self.sock.recv(max(4096, size - len(self._buffer)))
            if not chunk:
                raise RuntimeError("浏览器关闭了调试连接。")
            self._buffer.extend(chunk)
        result = bytes(self._buffer[:size])
        del self._buffer[:size]
        return result

    def _recv_message(self) -> str:
        chunks: list[bytes] = []
        while True:
            header = self._read_exact(2)
            fin = bool(header[0] & 0x80)
            opcode = header[0] & 0x0F
            length = header[1] & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._read_exact(8))[0]
            mask = self._read_exact(4) if header[1] & 0x80 else b""
            payload = self._read_exact(length)
            if mask:
                payload = bytes(value ^ mask[index % 4] for index, value in enumerate(payload))
            if opcode == 0x8:
                raise RuntimeError("浏览器关闭了调试连接。")
            if opcode == 0x9:
                self._send_frame(0xA, payload)
                continue
            if opcode in {0x1, 0x2, 0x0}:
                chunks.append(payload)
            if fin:
                return b"".join(chunks).decode("utf-8")

    def call(self, method: str, params: dict[str, Any] | None = None, *, session_id: str | None = None, timeout: float = 4) -> dict[str, Any]:
        self.next_id += 1
        command_id = self.next_id
        command: dict[str, Any] = {"id": command_id, "method": method, "params": params or {}}
        if session_id:
            command["sessionId"] = session_id
        self.sock.settimeout(timeout)
        self._send_frame(0x1, json.dumps(command).encode("utf-8"))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            message = json.loads(self._recv_message())
            if message.get("id") != command_id:
                continue
            if "error" in message:
                raise RuntimeError(message["error"].get("message", "浏览器 DevTools 请求失败。"))
            return message.get("result", {})
        raise TimeoutError("等待浏览器 DevTools 响应超时。")

    def close(self) -> None:
        try:
            self.sock.close()
        except Exception:
            pass


class PenguinWebSession:
    """Manage multiple independent Penguin Go browser sessions and check-in states."""

    def __init__(self, sessions: list[dict[str, str]] | str, persist_sessions: Callable[[list[dict[str, str]]], None], *, heartbeat_seconds: int = HEARTBEAT_SECONDS, start_heartbeat: bool = True) -> None:
        self._persist_sessions = persist_sessions
        self._heartbeat_seconds = max(60, heartbeat_seconds)
        self._lock = threading.RLock()
        self._persist_lock = threading.Lock()
        self._stop = threading.Event()
        if isinstance(sessions, str):
            sessions = [{"id": "legacy-web-session", "name": "网页登录账号 1", "cookie": sessions}] if sessions.strip() else []
        self._sessions: dict[str, dict[str, Any]] = {}
        for raw in sessions:
            cookie = str(raw.get("cookie") or "").strip()
            session_id = str(raw.get("id") or secrets.token_hex(8))
            self._sessions[session_id] = self._new_entry(session_id, str(raw.get("name") or "Penguin Go"), cookie)
        self._heartbeat_thread: threading.Thread | None = None
        if start_heartbeat:
            self._heartbeat_thread = threading.Thread(target=self._heartbeat_loop, name="penguin-web-session-heartbeat", daemon=True)
            self._heartbeat_thread.start()

    @staticmethod
    def _new_entry(session_id: str, name: str, cookie: str = "") -> dict[str, Any]:
        state = "checking" if cookie else "not_connected"
        return {
            "id": session_id,
            "name": name,
            "cookie": cookie,
            "snapshot": {
                "id": session_id,
                "name": name,
                "connected": False,
                "state": state,
                "message": "正在检查已保存的网页登录会话…" if cookie else "等待登录。",
                "username": None,
                "google_credit": None,
                "general_balance": None,
                "checked_in_today": None,
                "checkin_date": None,
                "last_checked_at": None,
                "checkin_busy": False,
            },
            "refresh_lock": threading.Lock(),
            "cancel": threading.Event(),
            "login_thread": None,
            "refresh_thread": None,
            "reauthenticating": False,
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {"sessions": [dict(entry["snapshot"]) for entry in self._sessions.values()]}

    def persisted_sessions(self) -> list[dict[str, str]]:
        with self._lock:
            return [{"id": entry["id"], "name": entry["name"], "cookie": entry["cookie"]} for entry in self._sessions.values()]

    def get_status(self, session_id: str) -> dict[str, Any]:
        with self._lock:
            entry = self._sessions.get(session_id)
            if not entry:
                raise ValueError("找不到这个网页登录账号。")
            return dict(entry["snapshot"])

    def start_login(self, session_id: str | None = None) -> dict[str, Any]:
        with self._lock:
            if session_id:
                entry = self._sessions.get(session_id)
                if entry is None:
                    raise ValueError("找不到这个网页登录账号。")
                if entry["login_thread"] is not None and entry["login_thread"].is_alive():
                    return dict(entry["snapshot"])
                entry["reauthenticating"] = True
                entry["snapshot"].update(name=entry["name"], state="launching", message="正在打开 Penguin Go 安全登录窗口…", connected=False)
                entry["cancel"] = threading.Event()
            else:
                session_id = secrets.token_hex(8)
                entry = self._new_entry(session_id, "等待识别账号")
                entry["reauthenticating"] = True
                entry["snapshot"].update(state="launching", message="正在打开 Penguin Go 安全登录窗口…")
                self._sessions[session_id] = entry
            entry["snapshot"]["login_attempt"] = secrets.token_hex(8)
            worker = threading.Thread(target=self._login_worker, args=(session_id,), name=f"penguin-web-login-{session_id}", daemon=True)
            entry["login_thread"] = worker
            worker.start()
            snapshot = dict(entry["snapshot"])
        self._persist_all()
        return snapshot

    def refresh(self, session_id: str) -> dict[str, Any]:
        entry = self._entry(session_id)
        with entry["refresh_lock"]:
            with self._lock:
                if entry["reauthenticating"]:
                    return dict(entry["snapshot"])
                cookie = entry["cookie"]
                if not cookie:
                    return dict(entry["snapshot"])
            self._refresh_cookie(session_id, cookie, lock_held=True)
        with self._lock:
            return dict(entry["snapshot"])

    def refresh_async(self, session_id: str) -> dict[str, Any]:
        entry = self._entry(session_id)
        with self._lock:
            if entry["reauthenticating"]:
                return dict(entry["snapshot"])
            cookie = entry["cookie"]
            if not cookie:
                return dict(entry["snapshot"])
            if entry["snapshot"].get("state") != "checking":
                entry["snapshot"].update(state="checking", message="正在检查 Penguin Go 登录状态与余额…")
            worker = entry.get("refresh_thread")
            if worker is None or not worker.is_alive():
                worker = threading.Thread(target=self._refresh_cookie, args=(session_id, cookie), name=f"penguin-web-refresh-{session_id}", daemon=True)
                entry["refresh_thread"] = worker
                worker.start()
            return dict(entry["snapshot"])

    def claim_checkin(self, session_id: str) -> dict[str, Any]:
        entry = self._entry(session_id)
        if not entry["refresh_lock"].acquire(blocking=False):
            raise ValueError("账号正在刷新，请稍后再签到。")
        try:
            with self._lock:
                cookie = entry["cookie"]
                snapshot = entry["snapshot"]
                if not cookie or not snapshot.get("connected"):
                    raise ValueError("请先登录并确认该网页登录账号有效。")
                if snapshot.get("checked_in_today") is True:
                    return {"already_checked_in": True, "session": dict(snapshot)}
                if snapshot.get("checked_in_today") is not False:
                    raise ValueError("当前签到状态未知，请先点击“立即检查”。")
                if snapshot.get("checkin_busy"):
                    raise ValueError("签到请求正在处理中，请稍候。")
                snapshot["checkin_busy"] = True
                snapshot["message"] = "正在提交今日签到…"
            try:
                result = claim_penguin_daily_checkin(cookie)
                refreshed = result["session"]
                rotated_cookie = str(refreshed.get("cookie") or cookie)
                with self._lock:
                    if entry["cookie"] != cookie:
                        raise ValueError("网页登录账号已变更，签到结果未应用。")
                    self._adopt_identity(entry, refreshed.get("username"))
                    entry["cookie"] = rotated_cookie
                    self._replace_snapshot(entry, refreshed, message="今日已签到。" if not result.get("already_checked_in") else "今日已签到。")
                    entry["snapshot"]["checkin_busy"] = False
                self._persist_all()
                return {"already_checked_in": bool(result.get("already_checked_in")), "session": self.get_status(entry["id"])}
            except Exception as error:
                with self._lock:
                    entry["snapshot"]["checkin_busy"] = False
                    entry["snapshot"]["checked_in_today"] = None
                    entry["snapshot"]["message"] = str(error)
                    entry["snapshot"]["last_checked_at"] = time.time()
                raise
        finally:
            entry["refresh_lock"].release()

    def disconnect(self, session_id: str) -> dict[str, Any]:
        entry = self._entry(session_id)
        entry["cancel"].set()
        with self._lock:
            self._sessions.pop(session_id, None)
        self._persist_all()
        return {"id": session_id, "removed": True}

    def cancel_login(self, session_id: str) -> dict[str, Any]:
        entry = self._entry(session_id)
        entry["cancel"].set()
        with self._lock:
            entry["reauthenticating"] = False
            if entry["cookie"]:
                entry["snapshot"].update(connected=False, state="checking", message="重新登录已取消，正在恢复之前的网页登录会话。")
            else:
                entry["snapshot"].update(state="not_connected", message="网页登录已取消。")
            return dict(entry["snapshot"])

    def close(self) -> None:
        self._stop.set()
        with self._lock:
            entries = list(self._sessions.values())
        for entry in entries:
            entry["cancel"].set()

    def _entry(self, session_id: str) -> dict[str, Any]:
        with self._lock:
            entry = self._sessions.get(session_id)
            if entry is None:
                raise ValueError("找不到这个网页登录账号。")
            return entry

    def _adopt_identity(self, entry: dict[str, Any], username: Any) -> bool:
        identity = str(username or "").strip()[:128]
        if not identity:
            return False
        folded = identity.casefold()
        for existing in self._sessions.values():
            existing_identity = str(existing["snapshot"].get("username") or existing["name"] or existing["id"]).strip()
            if existing is not entry and existing_identity.casefold() == folded:
                raise DuplicateWebAccountError("这个 Penguin Go 账号名称已经存在于列表中；请先移除重复的网页登录账号。")
        old_id = entry["id"]
        changed = old_id != identity or entry["name"] != identity
        if old_id != identity:
            if self._sessions.get(old_id) is entry:
                self._sessions.pop(old_id)
            entry["id"] = identity
            self._sessions[identity] = entry
        entry["name"] = identity
        return changed

    def _persist_all(self) -> None:
        with self._persist_lock:
            with self._lock:
                sessions = [{"id": entry["id"], "name": entry["name"], "cookie": entry["cookie"]} for entry in self._sessions.values()]
            self._persist_sessions(sessions)

    def _heartbeat_loop(self) -> None:
        while not self._stop.is_set():
            with self._lock:
                session_ids = [session_id for session_id, entry in self._sessions.items() if entry["cookie"] and not entry["reauthenticating"]]
            for session_id in session_ids:
                if self._stop.is_set():
                    return
                try:
                    self.refresh(session_id)
                except (ValueError, KeyError):
                    pass
            if self._stop.wait(self._heartbeat_seconds):
                return

    def _refresh_cookie(self, session_id: str, cookie: str, *, lock_held: bool = False) -> None:
        with self._lock:
            entry = self._sessions.get(session_id)
        if entry is None:
            return
        acquired = lock_held or entry["refresh_lock"].acquire(blocking=False)
        if not acquired:
            return
        try:
            with self._lock:
                if self._sessions.get(session_id) is not entry or cookie != entry["cookie"] or entry["reauthenticating"]:
                    return
            result = fetch_penguin_web_session(cookie)
            rotated_cookie = str(result.get("cookie") or cookie)
            with self._lock:
                if self._sessions.get(session_id) is not entry or cookie != entry["cookie"] or entry["reauthenticating"]:
                    return
                identity_changed = self._adopt_identity(entry, result.get("username"))
                if rotated_cookie != cookie:
                    entry["cookie"] = rotated_cookie
                self._replace_snapshot(entry, result, message="网页登录有效，余额状态已更新。")
            if rotated_cookie != cookie or identity_changed:
                self._persist_all()
        except Exception as error:
            with self._lock:
                if self._sessions.get(session_id) is not entry or cookie != entry["cookie"] or entry["reauthenticating"]:
                    return
                expired = "失效" in str(error) or "无效" in str(error)
                entry["snapshot"].update(
                    connected=False,
                    state="expired" if expired else "error",
                    message=str(error),
                    last_checked_at=time.time(),
                )
        finally:
            if not lock_held:
                entry["refresh_lock"].release()

    @staticmethod
    def _replace_snapshot(entry: dict[str, Any], result: dict[str, Any], *, message: str) -> None:
        entry["snapshot"] = {
            "id": entry["id"],
            "name": entry["name"],
            "login_attempt": entry["snapshot"].get("login_attempt"),
            "connected": True,
            "state": "connected",
            "message": message,
            "username": result.get("username"),
            "google_credit": result.get("google_credit"),
            "general_balance": result.get("general_balance"),
            "checked_in_today": result.get("checked_in_today"),
            "checkin_date": result.get("checkin_date"),
            "last_checked_at": result.get("last_checked_at"),
            "checkin_busy": False,
        }

    def _login_worker(self, session_id: str) -> None:
        try:
            entry = self._entry(session_id)
        except ValueError:
            return
        cancel = entry["cancel"]
        browser = next(iter(_browser_candidates()), None)
        if browser is None:
            self._set_error(session_id, "未找到 Microsoft Edge 或 Google Chrome，无法打开网页登录窗口。")
            return
        profile = Path(tempfile.mkdtemp(prefix="penguin-go-web-login-"))
        process: subprocess.Popen[Any] | None = None
        devtools: _DevTools | None = None
        try:
            port = _free_port()
            process = subprocess.Popen(
                [str(browser), f"--user-data-dir={profile}", f"--remote-debugging-port={port}", "--remote-allow-origins=http://127.0.0.1", "--no-first-run", "--no-default-browser-check", "--new-window", PENGUIN_HOME],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            version_url = f"http://127.0.0.1:{port}/json/version"
            version: dict[str, Any] | None = None
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline and not cancel.is_set():
                if process.poll() is not None:
                    raise RuntimeError("网页登录窗口已关闭。")
                try:
                    with urllib.request.urlopen(version_url, timeout=1) as response:
                        version = json.loads(response.read(64 * 1024))
                    break
                except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
                    time.sleep(0.25)
            if not version:
                raise RuntimeError("无法连接登录窗口，请重试。")
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
            browser_process = process
            devtools = _DevTools(str(version["webSocketDebuggerUrl"]))
            with self._lock:
                if self._sessions.get(session_id) is not entry:
                    return
                entry["snapshot"].update(state="waiting_login", message="请在打开的 Penguin Go 窗口中登录；登录完成后会自动保存会话。")
            login_deadline = time.monotonic() + LOGIN_TIMEOUT_SECONDS
            while not cancel.is_set() and time.monotonic() < login_deadline:
                targets = devtools.call("Target.getTargets").get("targetInfos", [])
                pages = [
                    target for target in targets
                    if target.get("type") == "page"
                    and urllib.parse.urlsplit(str(target.get("url", ""))).scheme in {"http", "https"}
                    and urllib.parse.urlsplit(str(target.get("url", ""))).hostname in LOGIN_HOSTS | {urllib.parse.urlsplit(PENGUIN_HOME).hostname}
                ]
                for target in pages:
                    attached = devtools.call("Target.attachToTarget", {"targetId": target["targetId"], "flatten": True})
                    devtools_session_id = attached.get("sessionId")
                    if not devtools_session_id:
                        continue
                    try:
                        if urllib.parse.urlsplit(str(target.get("url", ""))).hostname != urllib.parse.urlsplit(PENGUIN_HOME).hostname:
                            continue
                        expression = """(async()=>{const [s,b,h]=await Promise.all([fetch('/api/session',{credentials:'include'}),fetch('/api/me/balance',{credentials:'include'}),fetch('/api/me/shell',{credentials:'include'})]);const [session,balance,shell]=await Promise.all([s.json(),b.json(),h.json()]);return JSON.stringify({session,balance,shell})})()"""
                        evaluated = devtools.call(
                            "Runtime.evaluate",
                            {"expression": expression, "awaitPromise": True, "returnByValue": True},
                            session_id=devtools_session_id,
                            timeout=12,
                        )
                        value = evaluated.get("result", {}).get("value")
                        payload = json.loads(value) if isinstance(value, str) else {}
                        session = payload.get("session") if isinstance(payload.get("session"), dict) else {}
                        user = session.get("user") if isinstance(session.get("user"), dict) else {}
                        balance = payload.get("balance") if isinstance(payload.get("balance"), dict) else {}
                        shell = payload.get("shell") if isinstance(payload.get("shell"), dict) else {}
                        user_id = user.get("id")
                        if not session.get("csrfToken") or user_id is None:
                            continue
                        if balance.get("userId") != user_id or shell.get("userId") != user_id:
                            continue
                        cookie_result = devtools.call("Network.getCookies", {"urls": [PENGUIN_HOME]}, session_id=devtools_session_id)
                        # Network.getCookies was scoped to the Penguin Go URL, so every
                        # returned cookie already applies to this site origin.
                        relevant = cookie_result.get("cookies", [])
                        cookie_header = "; ".join(f"{cookie['name']}={cookie['value']}" for cookie in relevant if cookie.get("name"))
                        if not cookie_header:
                            continue
                        verification = fetch_penguin_web_session(cookie_header)
                        persisted_cookie = str(verification.get("cookie") or cookie_header)
                        with self._lock:
                            if cancel.is_set() or self._sessions.get(session_id) is not entry:
                                continue
                            self._adopt_identity(entry, verification.get("username"))
                            entry["cookie"] = persisted_cookie
                            entry["reauthenticating"] = False
                            self._replace_snapshot(entry, verification, message="网页登录成功，会话已加密保存并启用定时余额检查。")
                        self._persist_all()
                        try:
                            devtools.call("Browser.close")
                        except Exception:
                            pass
                        return
                    except DuplicateWebAccountError as error:
                        self._set_error(session_id, str(error))
                        return
                    except (RuntimeError, TimeoutError, json.JSONDecodeError, KeyError, TypeError, OSError, ValueError):
                        continue
                    finally:
                        try:
                            devtools.call("Target.detachFromTarget", {"sessionId": devtools_session_id})
                        except Exception:
                            pass
                time.sleep(2)
            if cancel.is_set():
                with self._lock:
                    previous_cookie = entry["cookie"] if self._sessions.get(session_id) is entry else ""
                    entry["reauthenticating"] = False
                if previous_cookie:
                    self._refresh_cookie(session_id, previous_cookie)
                else:
                    self._set_error(session_id, "网页登录已取消。", state="not_connected")
            elif time.monotonic() >= login_deadline:
                raise RuntimeError("等待登录超时，请重新点击网页登录。")
            else:
                raise RuntimeError("登录窗口已关闭，网页登录尚未完成。")
        except Exception as error:
            self._set_error(session_id, str(error) or "网页登录失败，请重试。")
        finally:
            if devtools:
                try:
                    devtools.call("Browser.close")
                except Exception:
                    pass
                devtools.close()
            if process is not None:
                try:
                    subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=False)
                except Exception:
                    try:
                        process.terminate()
                    except Exception:
                        pass
            try:
                shutil.rmtree(profile, ignore_errors=True)
            except Exception:
                pass

    def _set_error(self, session_id: str, message: str, *, state: str = "error") -> None:
        with self._lock:
            entry = self._sessions.get(session_id)
            if entry is not None:
                entry["reauthenticating"] = False
                entry["snapshot"].update(connected=False, state=state, message=message, last_checked_at=time.time())
