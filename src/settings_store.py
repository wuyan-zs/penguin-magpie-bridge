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
        "version": 2,
        "base_url": base_url,
        "proxy_port": proxy_port,
        "bridge_key_dpapi": protect_secret(bridge_key),
        "accounts": saved_accounts,
    }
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


def load_settings(path: str | Path) -> dict[str, str]:
    """Read and decrypt only the path the user explicitly selected in the UI."""
    source = Path(path).expanduser().resolve()
    try:
        payload: Any = json.loads(source.read_text(encoding="utf-8"))
        if not isinstance(payload, dict) or payload.get("version") not in {1, 2}:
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
                })
            api_key = accounts[0]["api_key"] if accounts else ""
        bridge_key = unprotect_secret(payload["bridge_key_dpapi"])
        if len(bridge_key) < 24:
            raise ValueError("The settings file is missing a required key.")
        proxy_port = payload.get("proxy_port", 38765)
        if not isinstance(proxy_port, int) or isinstance(proxy_port, bool) or not 1 <= proxy_port <= 65535:
            proxy_port = 38765
        return {"api_key": api_key, "accounts": accounts, "bridge_key": bridge_key, "base_url": base_url, "proxy_port": proxy_port}
    except (KeyError, TypeError, json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ValueError("The selected file is not a valid Penguin Magpie Bridge settings file.") from error
