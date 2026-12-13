from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from bridge import new_bridge_key
from settings_store import save_settings


def available_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def send(url: str, *, method: str = "GET", token: str | None = None, body: dict | None = None, timeout: int = 20):
    headers = {}
    if token:
        headers["X-Penguin-Client"] = token
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.status, response.headers, response.read()


def run(executable: Path, api_key: str) -> dict:
    with tempfile.TemporaryDirectory(prefix="PenguinGoMagpie-url-only-") as temporary:
        root = Path(temporary)
        data_directory = root / "data"
        settings_path = data_directory / "PenguinGoMagpie.settings.json"
        save_settings(
            settings_path,
            bridge_key=new_bridge_key(),
            base_url="https://go.penguin.ooo/api/v1",
            accounts=[{"id": "url-only", "name": "临时验证", "api_key": api_key, "enabled": True}],
            include_empty_accounts=True,
        )
        control_port = available_port()
        proxy_port = available_port()
        environment = os.environ.copy()
        environment["PENGUIN_MAGPIE_DATA_DIR"] = str(data_directory)
        environment["PENGUIN_MAGPIE_PROGRAM_DIR"] = str(root)
        process = subprocess.Popen(
            [str(executable), "--port", str(control_port), "--no-browser"],
            cwd=root,
            env=environment,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        base = f"http://127.0.0.1:{control_port}"
        token = ""
        try:
            deadline = time.monotonic() + 40
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError("The packaged executable exited during startup.")
                try:
                    status, _, page = send(base + "/")
                    match = re.search(rb'name="penguin-client" content="([a-f0-9]{64})"', page)
                    if status == 200 and match:
                        token = match.group(1).decode("ascii")
                        break
                except (OSError, TimeoutError):
                    time.sleep(0.25)
            if not token:
                raise RuntimeError("The packaged management page did not start.")

            refresh_status, _, refresh_data = send(
                base + "/api/accounts/refresh", method="POST", token=token, body={}, timeout=90
            )
            refreshed = json.loads(refresh_data)
            models = refreshed.get("models") or []
            if refresh_status != 200 or not models:
                raise RuntimeError("The packaged service did not load any upstream models.")

            start_status, _, start_data = send(
                base + "/api/proxy/start",
                method="POST",
                token=token,
                body={"port": proxy_port},
            )
            started = json.loads(start_data)
            if start_status != 200 or not started.get("running"):
                raise RuntimeError("The packaged local proxy did not start.")

            proxy = f"http://127.0.0.1:{proxy_port}/v1"
            models_status, _, models_data = send(proxy + "/models")
            model_ids = [item.get("id") for item in json.loads(models_data).get("data", [])]
            if models_status != 200 or not model_ids:
                raise RuntimeError("The no-key local models endpoint did not return models.")
            model = next((item for item in model_ids if item.lower() == "deepseek-flash"), None)
            if model is None:
                model = next((item for item in model_ids if "flash" in item.lower() and "image" not in item.lower() and "tts" not in item.lower()), model_ids[0])
            chat_body = {
                "model": model,
                "messages": [{"role": "user", "content": "请只回复：测试成功"}],
                "max_tokens": 16,
                "stream": True,
            }
            _, chat_headers, chat_data = send(
                proxy + "/chat/completions",
                method="POST",
                body=chat_body,
                timeout=90,
            )
            chunks = [
                json.loads(line[6:])
                for line in chat_data.decode("utf-8").splitlines()
                if line.startswith("data: {")
            ]
            reply = "".join(
                choice.get("delta", {}).get("content", "")
                for chunk in chunks
                for choice in (chunk.get("choices") or [])
            )
            if not chat_headers.get_content_type().startswith("text/event-stream"):
                raise RuntimeError("The local chat endpoint did not return a streaming response.")
            if not reply.strip() or not chat_data.endswith(b"data: [DONE]\n\n"):
                raise RuntimeError("The no-key local chat request did not finish with a model reply.")

            send(base + "/api/proxy/stop", method="POST", token=token, body={})
            send(base + "/api/app/exit", method="POST", token=token, body={})
            process.wait(timeout=20)
            try:
                send(proxy + "/models", timeout=2)
            except (urllib.error.URLError, TimeoutError, OSError):
                pass
            else:
                raise RuntimeError("The local proxy is still serving after application exit.")
            return {
                "management_http": status,
                "upstream_models": len(models),
                "local_models_without_authorization": len(model_ids),
                "model": model,
                "chat_content_type": chat_headers.get_content_type(),
                "reply": reply,
                "stream_finished": True,
                "application_exit": process.returncode == 0,
            }
        finally:
            if process.poll() is None and token:
                try:
                    send(base + "/api/app/exit", method="POST", token=token, body={}, timeout=3)
                    process.wait(timeout=10)
                except (OSError, subprocess.TimeoutExpired, TimeoutError):
                    pass
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


if __name__ == "__main__":
    executable = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "release-browser" / "PenguinGo-Magpie-2.2.5-portable.exe").resolve()
    secret = os.environ.pop("PENGUIN_MAGPIE_SMOKE_KEY", "")
    if not executable.is_file() or not secret.startswith("ep_"):
        raise SystemExit("Provide an existing packaged EXE and PENGUIN_MAGPIE_SMOKE_KEY in the environment.")
    print(json.dumps(run(executable, secret), ensure_ascii=False))
