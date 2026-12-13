from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from bridge import new_bridge_key
from settings_store import save_settings


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def request(url: str, *, token: str, method: str = "GET", body: dict | None = None):
    payload = json.dumps(body or {}).encode("utf-8") if method != "GET" else None
    req = urllib.request.Request(url, data=payload, method=method, headers={"X-Penguin-Client": token, **({"Content-Type": "application/json"} if payload else {})})
    with urllib.request.urlopen(req, timeout=10) as response:
        return response.status, json.loads(response.read()) if response.headers.get_content_type() == "application/json" else response.read()


def request_status(url: str, *, token: str, method: str, body: dict | None = None):
    try:
        return request(url, token=token, method=method, body=body)
    except urllib.error.HTTPError as error:
        payload = json.loads(error.read() or b"{}")
        return error.code, payload


def run(executable: Path) -> dict:
    with tempfile.TemporaryDirectory(prefix="PenguinGoMagpie-web-session-smoke-") as temporary:
        root = Path(temporary)
        data = root / "PenguinGoMagpie.data"
        save_settings(data / "PenguinGoMagpie.settings.json", bridge_key=new_bridge_key(), base_url="https://go.penguin.ooo/api/v1", accounts=[], include_empty_accounts=True)
        port = free_port()
        env = os.environ.copy()
        env["PENGUIN_MAGPIE_DATA_DIR"] = str(data)
        env["PENGUIN_MAGPIE_PROGRAM_DIR"] = str(root)
        process = subprocess.Popen([str(executable), "--port", str(port), "--no-browser"], cwd=root, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        base = f"http://127.0.0.1:{port}"
        try:
            deadline = time.monotonic() + 30
            token = ""
            html = b""
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError("Packaged executable exited during startup.")
                try:
                    with urllib.request.urlopen(base + "/", timeout=2) as response:
                        html = response.read()
                    match = re.search(rb'name="penguin-client" content="([a-f0-9]{64})"', html)
                    if match:
                        token = match.group(1).decode("ascii")
                        break
                except OSError:
                    time.sleep(0.2)
            if not token:
                raise RuntimeError("Packaged management page did not start.")
            status_code, status = request(base + "/api/status", token=token)
            session_code, session = request(base + "/api/web-session", token=token)
            refresh_code, refresh = request_status(base + "/api/web-session/refresh", token=token, method="POST", body={"sessionId": "missing-session"})
            cancel_code, cancelled = request_status(base + "/api/web-session/cancel", token=token, method="POST", body={"sessionId": "missing-session"})
            if status_code != 200 or session_code != 200 or refresh_code != 400 or cancel_code != 400:
                raise RuntimeError("Packaged web session API returned an unexpected status.")
            required_ui = (b"web-session-list", b"web-session-add", b"web-sessions-checkin", b"web-sessions-refresh", b"models-table-body", b"proxy-info-grid", b"account-add-toggle")
            if any(marker not in html for marker in required_ui):
                raise RuntimeError("Packaged UI is missing one of the updated three-page controls.")
            if b"PENGUIN GO WEB SESSIONS" in html or b"API KEY VAULT" in html:
                raise RuntimeError("Packaged UI still contains the verbose legacy headings.")
            if session.get("sessions") != [] or status.get("webSession", {}).get("sessions") != [] or "cookie" in json.dumps(status.get("webSession", {})).lower():
                raise RuntimeError("Empty packaged profile returned an unexpected session state or secret.")
            request(base + "/api/app/exit", token=token, method="POST")
            process.wait(timeout=15)
            if process.returncode != 0:
                raise RuntimeError("Packaged application did not exit cleanly.")
            return {"management": status_code, "session": session_code, "manual_refresh": refresh_code, "cancel_login": cancel_code, "empty_session_list": True, "cookie_exposed": False, "application_exit": process.returncode == 0}
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


if __name__ == "__main__":
    executable = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "release-browser" / "PenguinGo-Magpie-2.2.5-portable.exe").resolve()
    if not executable.is_file():
        raise SystemExit(f"Packaged EXE not found: {executable}")
    print(json.dumps(run(executable), ensure_ascii=False))
