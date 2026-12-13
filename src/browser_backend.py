"""Lightweight Penguin Go to Magpie desktop launcher and local web interface."""

from __future__ import annotations

import argparse
import ctypes
import os
import sys
import threading
import time
import webbrowser
from ctypes import wintypes
from pathlib import Path
from typing import Sequence

from bridge import Account, DEFAULT_BASE_URL, BridgeService, create_management_server, new_bridge_key
from settings_store import load_settings, save_settings
from web_session import PenguinWebSession


def data_paths() -> tuple[Path, Path, Path]:
    state_override = os.environ.get("PENGUIN_MAGPIE_DATA_DIR")
    program_override = os.environ.get("PENGUIN_MAGPIE_PROGRAM_DIR")
    if state_override:
        state_directory = Path(state_override).resolve()
        program_directory = Path(program_override or state_override).resolve()
    elif getattr(sys, "frozen", False):
        program_directory = Path(sys.executable).resolve().parent
        state_directory = program_directory / "PenguinGoMagpie.data"
    else:
        program_directory = Path(__file__).resolve().parents[1]
        state_directory = program_directory / "PenguinGoMagpie.data"
    state_directory.mkdir(parents=True, exist_ok=True)
    renderer = program_directory / "src" / "renderer"
    if not renderer.is_dir() and getattr(sys, "frozen", False):
        renderer = Path(getattr(sys, "_MEIPASS", "")) / "renderer"
    settings_path = state_directory / "PenguinGoMagpie.settings.json"
    legacy_path = program_directory / "PenguinGoMagpie.settings.json"
    if not settings_path.is_file() and legacy_path.is_file():
        settings_path = legacy_path
    return settings_path, renderer, program_directory


class TrayController:
    def __init__(self, url: str, icon_path: Path, stop: threading.Event) -> None:
        self.url = url
        self.icon_path = icon_path
        self.stop = stop
        self.ready = threading.Event()
        self.error: Exception | None = None
        self.thread_id = 0
        self.window = None
        self.notify_data = None
        self.window_proc = None

    def _open(self) -> None:
        if not webbrowser.open(self.url):
            raise RuntimeError("无法打开系统默认浏览器。")

    def _exit(self, *_args) -> None:
        self.stop.set()
        if self.thread_id:
            ctypes.WinDLL("user32", use_last_error=True).PostThreadMessageW(self.thread_id, 0x0012, 0, 0)

    def run(self) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        user32.RegisterClassW.argtypes = [ctypes.c_void_p]
        user32.RegisterClassW.restype = wintypes.ATOM
        user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
        user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, wintypes.INT, wintypes.INT, wintypes.UINT]
        user32.LoadImageW.restype = wintypes.HANDLE
        user32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT]
        user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        user32.GetMessageW.restype = ctypes.c_int
        user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.CreatePopupMenu.restype = wintypes.HMENU
        user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
        user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.TrackPopupMenu.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.LPVOID]
        user32.TrackPopupMenu.restype = wintypes.UINT
        user32.DestroyMenu.argtypes = [wintypes.HMENU]
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.DefWindowProcW.restype = ctypes.c_ssize_t
        user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.PostQuitMessage.argtypes = [ctypes.c_int]
        shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.c_void_p]
        shell32.Shell_NotifyIconW.restype = wintypes.BOOL
        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD

        class NotifyIconData(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uID", wintypes.UINT),
                ("uFlags", wintypes.UINT), ("uCallbackMessage", wintypes.UINT),
                ("hIcon", wintypes.HICON), ("szTip", wintypes.WCHAR * 128),
                ("dwState", wintypes.DWORD), ("dwStateMask", wintypes.DWORD),
                ("szInfo", wintypes.WCHAR * 256), ("uTimeoutOrVersion", wintypes.UINT),
                ("szInfoTitle", wintypes.WCHAR * 64), ("dwInfoFlags", wintypes.DWORD),
                ("guidItem", ctypes.c_byte * 16), ("hBalloonIcon", wintypes.HICON),
            ]

        class WindowClass(ctypes.Structure):
            _fields_ = [
                ("style", wintypes.UINT), ("lpfnWndProc", ctypes.c_void_p),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR),
            ]

        callback_message = 0x8001
        window_class_name = f"PenguinGoMagpieTray-{os.getpid()}"
        menu_ids = {1: self._open, 2: self._exit}
        self.thread_id = kernel32.GetCurrentThreadId()
        user32.PeekMessageW(ctypes.byref(wintypes.MSG()), None, 0, 0, 0)
        self.window_proc = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)(
            lambda hwnd, message, wparam, lparam: self._window_message(user32, shell32, hwnd, message, wparam, lparam, callback_message, menu_ids)
        )
        try:
            module = kernel32.GetModuleHandleW(None)
            class_info = WindowClass(0, ctypes.cast(self.window_proc, ctypes.c_void_p), 0, 0, module, None, None, None, None, window_class_name)
            if not user32.RegisterClassW(ctypes.byref(class_info)):
                raise ctypes.WinError(ctypes.get_last_error())
            self.window = user32.CreateWindowExW(0, window_class_name, "", 0, 0, 0, 0, 0, None, None, module, None)
            if not self.window:
                raise ctypes.WinError(ctypes.get_last_error())
            icon = user32.LoadImageW(None, str(self.icon_path), 1, 0, 0, 0x00000040 | 0x00000010)
            if not icon:
                raise ctypes.WinError(ctypes.get_last_error())
            self.notify_data = NotifyIconData()
            self.notify_data.cbSize = ctypes.sizeof(NotifyIconData)
            self.notify_data.hWnd = self.window
            self.notify_data.uID = 1
            self.notify_data.uFlags = 0x00000001 | 0x00000002 | 0x00000004
            self.notify_data.uCallbackMessage = callback_message
            self.notify_data.hIcon = icon
            self.notify_data.szTip = "Penguin Go → Magpie"
            if not shell32.Shell_NotifyIconW(0, ctypes.byref(self.notify_data)):
                raise ctypes.WinError(ctypes.get_last_error())
            self.ready.set()
            message = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(message))
                user32.DispatchMessageW(ctypes.byref(message))
        except Exception as error:
            self.error = error
            self.ready.set()
            self.stop.set()
        finally:
            if self.notify_data is not None:
                shell32.Shell_NotifyIconW(2, ctypes.byref(self.notify_data))
            self.thread_id = 0

    def _window_message(self, user32, shell32, hwnd, message, wparam, lparam, callback_message, menu_ids) -> int:
        if message == callback_message:
            event = lparam & 0xFFFF
            if event in (0x0202, 0x0203):
                try:
                    self._open()
                except Exception as error:
                    self.error = error
                return 0
            if event in (0x0205, 0x007B):
                menu = user32.CreatePopupMenu()
                user32.AppendMenuW(menu, 0, 1, "打开管理界面")
                user32.AppendMenuW(menu, 0x00000800, 0, None)
                user32.AppendMenuW(menu, 0, 2, "关闭代理并退出")
                point = wintypes.POINT()
                user32.GetCursorPos(ctypes.byref(point))
                user32.SetForegroundWindow(hwnd)
                command = user32.TrackPopupMenu(menu, 0x0100 | 0x0002, point.x, point.y, 0, hwnd, None)
                user32.DestroyMenu(menu)
                callback = menu_ids.get(command)
                if callback:
                    try:
                        callback()
                    except Exception as error:
                        self.error = error
                return 0
        if message == 0x0010:
            self.stop.set()
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, message, wparam, lparam)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=38766)
    parser.add_argument("--check", action="store_true", help="validate configuration without starting the service")
    parser.add_argument("--no-browser", action="store_true", help="start services without opening the management page")
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")

    settings_path, renderer_path, program_directory = data_paths()
    if settings_path.is_file():
        settings = load_settings(settings_path)
        bridge_key = settings["bridge_key"]
        saved_accounts = settings["accounts"]
        proxy_port = settings["proxy_port"]
        web_cookie = settings.get("web_cookie", "")
        web_sessions = settings.get("web_sessions") or ([{"id": "legacy-web-session", "name": "网页登录账号 1", "cookie": web_cookie}] if web_cookie else [])
    else:
        bridge_key = new_bridge_key()
        saved_accounts = []
        proxy_port = 38765
        web_cookie = ""
        web_sessions = []

    accounts = [Account(account["id"], account["name"], account["api_key"], enabled=bool(account.get("enabled", True))) for account in saved_accounts]
    service = BridgeService("", bridge_key, accounts=accounts)
    if not settings_path.is_file():
        save_settings(settings_path, bridge_key=bridge_key, base_url=DEFAULT_BASE_URL, accounts=[], proxy_port=proxy_port, include_empty_accounts=True)
    if args.check:
        for asset in ("index.html", "app.js", "style.css", "penguin-mark.svg"):
            if not (renderer_path / asset).is_file():
                raise FileNotFoundError(f"管理页面文件缺失：{asset}")
        return 0

    server = create_management_server(
        service,
        args.port,
        bridge_key=bridge_key,
        settings_path=str(settings_path),
        program_directory=str(program_directory),
        renderer_path=str(renderer_path),
        proxy_port=proxy_port,
        client_token=os.environ.get("PENGUIN_MAGPIE_CLIENT_TOKEN", "") or os.urandom(32).hex(),
    )

    def persist_web_sessions(sessions: list[dict[str, str]]) -> None:
        save_settings(
            settings_path,
            bridge_key=bridge_key,
            base_url=DEFAULT_BASE_URL,
            accounts=service.account_settings(),
            proxy_port=server.proxy_port,
            web_sessions=sessions,
            include_empty_accounts=True,
        )

    server.web_sessions = web_sessions
    server.web_session = PenguinWebSession(web_sessions, persist_web_sessions)

    url = f"http://127.0.0.1:{server.server_port}/"
    stop = threading.Event()
    server.on_exit = stop.set
    server_thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.2}, name="penguin-control", daemon=True)
    server_thread.start()
    if getattr(sys, "frozen", False):
        icon_path = program_directory / "penguin-magpie.ico"
        if not icon_path.is_file():
            icon_path = Path(getattr(sys, "_MEIPASS", "")) / "penguin-magpie.ico"
    else:
        icon_path = program_directory / "src" / "assets" / "penguin-magpie.ico"

    tray = TrayController(url, icon_path, stop)
    tray_thread = threading.Thread(target=tray.run, name="penguin-tray", daemon=True)
    tray_thread.start()
    try:
        for _ in range(100):
            if tray.ready.is_set():
                break
            if stop.is_set():
                break
            time.sleep(0.1)
        if tray.error:
            raise RuntimeError(f"系统托盘启动失败：{tray.error}")
        if not stop.is_set() and not args.no_browser:
            webbrowser.open(url)
        while not stop.wait(0.5):
            if not server_thread.is_alive():
                raise RuntimeError("本地管理服务意外退出。")
    finally:
        server.web_session.close()
        proxy = getattr(server, "app_proxy", None)
        if proxy is not None:
            server.app_proxy = None
            proxy.shutdown()
            proxy.server_close()
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=3)
        tray._exit()
        tray_thread.join(timeout=2)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        if getattr(sys, "frozen", False):
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, str(error), "Penguin Go → Magpie", 0x10)
        else:
            raise
