"""User-selected exports and automatic app-local settings with DPAPI secrets."""

from __future__ import annotations

import base64
import ctypes
import json
import os
import sys
import tempfile
from ctypes import wintypes
from pathlib import Path
from typing import Any


def default_settings_path(application_path: Path | None = None) -> Path:
    """Keep automatic encrypted settings beside the executable."""
    if application_path is not None:
        root = application_path.resolve().parent
    elif getattr(sys, "frozen", False):
        root = Path(sys.executable).resolve().parent
    else:
        root = Path(__file__).resolve().parents[1]
    return root / "PenguinMagpieBridge.settings.json"


class DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]


def _dpapi(data: bytes, *, protect: bool) -> bytes:
    if os.name != "nt":
        raise OSError("Encrypted settings are supported only on Windows.")

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
    kernel32.LocalFree.restype = wintypes.HLOCAL
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(DataBlob), wintypes.LPCWSTR, ctypes.POINTER(DataBlob),
        wintypes.LPVOID, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(DataBlob),
    ]
    crypt32.CryptProtectData.restype = wintypes.BOOL
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(DataBlob), ctypes.POINTER(wintypes.LPWSTR), ctypes.POINTER(DataBlob),
        wintypes.LPVOID, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(DataBlob),
    ]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    source_buffer = ctypes.create_string_buffer(data)
    source = DataBlob(len(data), ctypes.cast(source_buffer, ctypes.POINTER(ctypes.c_byte)))
    destination = DataBlob()
    if protect:
        ok = crypt32.CryptProtectData(
            ctypes.byref(source),
            "Penguin Go to Magpie local bridge",
            None,
            None,
            None,
            0x1,  # CRYPTPROTECT_UI_FORBIDDEN
            ctypes.byref(destination),
        )
    else:
        description = wintypes.LPWSTR()
        ok = crypt32.CryptUnprotectData(
            ctypes.byref(source),
            ctypes.byref(description),
            None,
            None,
            None,
            0x1,  # CRYPTPROTECT_UI_FORBIDDEN
            ctypes.byref(destination),
        )
        if description:
            kernel32.LocalFree(description)

    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(destination.pbData, destination.cbData)
    finally:
        kernel32.LocalFree(destination.pbData)


def protect_secret(value: str) -> str:
    return base64.b64encode(_dpapi(value.encode("utf-8"), protect=True)).decode("ascii")


def unprotect_secret(value: str) -> str:
    encrypted = base64.b64decode(value, validate=True)
    return _dpapi(encrypted, protect=False).decode("utf-8")


def save_settings(
    path: str | Path,
    *,
    api_key: str | None = None,
    bridge_key: str,
    base_url: str,
    accounts: list[dict[str, Any]] | None = None,
    proxy_port: int = 38765,
    web_cookie: str | None = None,
    web_sessions: list[dict[str, Any]] | None = None,
    include_empty_accounts: bool = False,
) -> None:
    """Atomically save a selected file; secret values are unreadable outside this Windows user."""
    target = Path(path).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    if accounts is None and api_key:
        stored_accounts = [{"id": "legacy", "name": "Penguin Go", "api_key": api_key, "enabled": True}]
    else:
        stored_accounts = accounts or []
    if not stored_accounts and not include_empty_accounts:
        raise ValueError("Keep an account before saving the settings file.")
    saved_accounts = []
    for account in stored_accounts:
        saved = {
            "id": str(account["id"]),
            "name": str(account["name"]),
            "enabled": bool(account.get("enabled", True)),
            "api_key_dpapi": protect_secret(str(account["api_key"])),
        }
        saved_accounts.append(saved)
    payload = {
        "version": 4,
        "base_url": base_url,
        "proxy_port": proxy_port,
        "bridge_key_dpapi": protect_secret(bridge_key),
        "accounts": saved_accounts,
    }
    if web_sessions is not None:
        saved_sessions = []
        for session in web_sessions:
            cookie = str(session.get("cookie") or "")
            saved = {
                "id": str(session["id"]),
                "name": str(session.get("name") or "Penguin Go"),
            }
            if cookie:
                saved["cookie_dpapi"] = protect_secret(cookie)
            saved_sessions.append(saved)
        if saved_sessions:
            payload["web_sessions"] = saved_sessions
    elif web_cookie:
        payload["web_cookie_dpapi"] = protect_secret(web_cookie)
    elif web_cookie is None and web_sessions is None:
        # Preserve the existing web session during unrelated settings writes.
        try:
            previous = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(previous, dict):
                protected_cookie = previous.get("web_cookie_dpapi")
                if protected_cookie:
                    payload["web_cookie_dpapi"] = protected_cookie
                protected_sessions = previous.get("web_sessions")
                if isinstance(protected_sessions, list) and protected_sessions:
                    payload["web_sessions"] = protected_sessions
        except (OSError, json.JSONDecodeError):
            pass
    fd, temporary_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, target)
    except BaseException:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass
        raise


def load_settings(path: str | Path) -> dict[str, Any]:
    """Read and decrypt only the path the user explicitly selected in the UI."""
    source = Path(path).expanduser().resolve()
    try:
        payload: Any = json.loads(source.read_text(encoding="utf-8"))
        if not isinstance(payload, dict) or payload.get("version") not in {1, 2, 3, 4}:
            raise ValueError("This settings file version is unsupported.")
        base_url = payload.get("base_url")
        if not isinstance(base_url, str) or not base_url.startswith("https://"):
            raise ValueError("The settings file has an invalid Penguin Go URL.")
        if payload.get("version") == 1:
            api_key = unprotect_secret(payload["api_key_dpapi"])
            accounts = [{"id": "legacy", "name": "Penguin Go", "api_key": api_key, "enabled": True}]
        else:
            stored_accounts = payload.get("accounts")
            if not isinstance(stored_accounts, list):
                raise ValueError("The settings file has an invalid account list.")
            accounts = []
            for account in stored_accounts:
                if not isinstance(account, dict):
                    raise ValueError("The settings file has an invalid account entry.")
                api_key = unprotect_secret(account["api_key_dpapi"])
                if not api_key:
                    raise ValueError("An account in the settings file is missing its API key.")
                accounts.append({
                    "id": str(account["id"]),
                    "name": str(account["name"]),
                    "enabled": bool(account.get("enabled", True)),
                    "api_key": api_key,
                    "web_cookie": unprotect_secret(account["web_cookie_dpapi"]) if account.get("web_cookie_dpapi") else "",
                })
            api_key = accounts[0]["api_key"] if accounts else ""
        bridge_key = unprotect_secret(payload["bridge_key_dpapi"])
        if len(bridge_key) < 24:
            raise ValueError("The settings file is missing a required key.")
        proxy_port = payload.get("proxy_port", 38765)
        if not isinstance(proxy_port, int) or isinstance(proxy_port, bool) or not 1 <= proxy_port <= 65535:
            proxy_port = 38765
        web_cookie = unprotect_secret(payload["web_cookie_dpapi"]) if payload.get("web_cookie_dpapi") else ""
        web_sessions = []
        stored_sessions = payload.get("web_sessions", [])
        if not isinstance(stored_sessions, list):
            raise ValueError("The settings file has an invalid web session list.")
        for index, session in enumerate(stored_sessions):
            if not isinstance(session, dict):
                continue
            web_sessions.append({
                "id": str(session.get("id") or f"legacy-{index + 1}"),
                "name": str(session.get("name") or f"网页登录账号 {index + 1}"),
                "cookie": unprotect_secret(session["cookie_dpapi"]) if session.get("cookie_dpapi") else "",
            })
        if web_cookie and not web_sessions:
            web_sessions.append({"id": "legacy-web-session", "name": "网页登录账号 1", "cookie": web_cookie})
        return {"api_key": api_key, "accounts": accounts, "bridge_key": bridge_key, "base_url": base_url, "proxy_port": proxy_port, "web_cookie": web_cookie, "web_sessions": web_sessions}
    except (KeyError, TypeError, json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ValueError("The selected file is not a valid Penguin Magpie Bridge settings file.") from error
