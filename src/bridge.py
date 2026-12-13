"""Loopback-only OpenAI Chat Completions adapter backed by Penguin Go MMSP."""

from __future__ import annotations

import json
import http.cookiejar
from http.cookies import SimpleCookie
import queue
import random
import secrets
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Iterable

from urllib.parse import urlsplit


DEFAULT_BASE_URL = "https://go.penguin.ooo/api/v1"
MAX_BODY_BYTES = 4 * 1024 * 1024
_STREAM_END = object()
BALANCE_URL = "https://go.penguin.ooo/api/me/by-key"
SESSION_BALANCE_URL = "https://go.penguin.ooo/api/me/balance"
SESSION_STATUS_URL = "https://go.penguin.ooo/api/me/shell"
LOGIN_COMPLETE_URL = "https://go.penguin.ooo/api/session"
DAILY_CHECKIN_URL = "https://go.penguin.ooo/api/me/daily-checkin"
WEB_SESSION_REFRESH_SECONDS = 300
BALANCE_CACHE_SECONDS = 60


def fetch_penguin_web_session(web_cookie: str, *, timeout: int = 15) -> dict[str, Any]:
    """Fetch the logged-in browser session and private balances using its Cookie header."""
    cookie = web_cookie.strip()
    if not cookie or len(cookie) > 32_768 or "\r" in cookie or "\n" in cookie:
        raise ValueError("网页登录会话 Cookie 无效。")
    jar = _penguin_cookie_jar(cookie)
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    headers = {"Accept": "application/json", "Cache-Control": "no-cache"}
    session_request = urllib.request.Request(LOGIN_COMPLETE_URL, headers=headers)
    try:
        with opener.open(session_request, timeout=timeout) as response:
            session = json.loads(response.read(256 * 1024))
        user = session.get("user") if isinstance(session, dict) else None
        user_id = user.get("id") if isinstance(user, dict) else None
        if user_id is None:
            raise RuntimeError("Penguin Go 网页登录会话已失效，请重新登录。")
        username = str(user.get("username") or user.get("displayName") or "").strip()
        if not username:
            raise RuntimeError("Penguin Go 没有返回账号名称，无法安全添加到网页登录列表。")
        balance_request = urllib.request.Request(SESSION_BALANCE_URL, headers=headers)
        with opener.open(balance_request, timeout=timeout) as response:
            balance = json.loads(response.read(256 * 1024))
        if not isinstance(balance, dict) or balance.get("userId") != user_id:
            raise RuntimeError("余额响应与登录会话账号不匹配。")
        google_units = balance.get("googleCreditUnits")
        if not isinstance(google_units, str) or not google_units.lstrip("-").isdigit():
            raise RuntimeError("Penguin Go 没有返回有效的 Gemini 专用额度。")
        shell_request = urllib.request.Request(SESSION_STATUS_URL, headers=headers)
        with opener.open(shell_request, timeout=timeout) as response:
            shell = json.loads(response.read(256 * 1024))
        if not isinstance(shell, dict) or shell.get("userId") != user_id:
            raise RuntimeError("登录会话状态响应与账号不匹配。")
        checkin = shell.get("dailyCheckin") if isinstance(shell.get("dailyCheckin"), dict) else {}
        rotated_cookie = _cookie_header(jar)
        return {
            "user_id": user_id,
            "username": username,
            "google_credit": str(Decimal(google_units) / Decimal(1_000_000_000_000)),
            "general_balance": str(Decimal(str(balance.get("accountUnits", "0"))) / Decimal(1_000_000_000_000)),
            "checkin_date": str(checkin.get("date") or ""),
            "checked_in_today": bool(checkin.get("claimedToday")) if isinstance(checkin.get("claimedToday"), bool) else None,
            "last_checked_at": time.time(),
            "error": None,
            "cookie": rotated_cookie or cookie,
        }
    except urllib.error.HTTPError as error:
        if error.code in {401, 403}:
            raise RuntimeError("Penguin Go 登录已过期或 Cookie 无效，请重新登录。") from None
        raise RuntimeError(f"Penguin Go 网页余额接口返回 HTTP {error.code}。") from None
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as error:
        raise RuntimeError("无法连接 Penguin Go 网页会话接口。") from error


def _penguin_cookie_jar(cookie: str) -> http.cookiejar.CookieJar:
    jar = http.cookiejar.CookieJar()
    parsed_cookie = SimpleCookie()
    try:
        parsed_cookie.load(cookie)
    except Exception as error:
        raise ValueError("网页登录会话 Cookie 格式无效。") from error
    if not parsed_cookie:
        raise ValueError("网页登录会话 Cookie 格式无效。")
    cookie_host = urlsplit(LOGIN_COMPLETE_URL).hostname or "go.penguin.ooo"
    for name, morsel in parsed_cookie.items():
        jar.set_cookie(http.cookiejar.Cookie(
            version=0,
            name=name,
            value=morsel.value,
            port=None,
            port_specified=False,
            domain=cookie_host,
            domain_specified=False,
            domain_initial_dot=False,
            path="/",
            path_specified=True,
            secure=urlsplit(LOGIN_COMPLETE_URL).scheme == "https",
            expires=None,
            discard=True,
            comment=None,
            comment_url=None,
            rest={"HttpOnly": None},
            rfc2109=False,
        ))
    return jar


def _cookie_header(jar: http.cookiejar.CookieJar) -> str:
    cookie_host = urlsplit(LOGIN_COMPLETE_URL).hostname or "go.penguin.ooo"
    return "; ".join(
        f"{item.name}={item.value}"
        for item in jar
        if (cookie_host == item.domain.lstrip(".") or cookie_host.endswith("." + item.domain.lstrip(".")))
        and item.value is not None
    )


def claim_penguin_daily_checkin(web_cookie: str, *, timeout: int = 15) -> dict[str, Any]:
    """Claim today's web check-in once, after verifying the logged-in session and CSRF token."""
    cookie = web_cookie.strip()
    if not cookie or len(cookie) > 32_768 or "\r" in cookie or "\n" in cookie:
        raise ValueError("网页登录会话 Cookie 无效。")
    jar = _penguin_cookie_jar(cookie)
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    headers = {"Accept": "application/json", "Cache-Control": "no-cache"}
    try:
        with opener.open(urllib.request.Request(LOGIN_COMPLETE_URL, headers=headers), timeout=timeout) as response:
            session = json.loads(response.read(256 * 1024))
        user = session.get("user") if isinstance(session, dict) else None
        user_id = user.get("id") if isinstance(user, dict) else None
        csrf_token = session.get("csrfToken") if isinstance(session, dict) else None
        if user_id is None or not isinstance(csrf_token, str) or not csrf_token:
            raise RuntimeError("Penguin Go 登录已失效或缺少签到验证信息，请重新登录。")
        with opener.open(urllib.request.Request(SESSION_STATUS_URL, headers=headers), timeout=timeout) as response:
            shell = json.loads(response.read(256 * 1024))
        if not isinstance(shell, dict) or shell.get("userId") != user_id:
            raise RuntimeError("登录会话状态与当前账号不匹配，未发送签到请求。")
        daily = shell.get("dailyCheckin") if isinstance(shell.get("dailyCheckin"), dict) else {}
        claimed = daily.get("claimedToday")
        if claimed is True:
            refreshed = fetch_penguin_web_session(_cookie_header(jar) or cookie, timeout=timeout)
            return {"already_checked_in": True, "session": refreshed}
        if claimed is not False:
            raise RuntimeError("无法确认今日签到状态，为避免重复操作，没有发送签到请求。")
        request = urllib.request.Request(
            DAILY_CHECKIN_URL,
            data=b"{}",
            headers={**headers, "Content-Type": "application/json", "X-CSRF-Token": csrf_token},
            method="POST",
        )
        checkin_response: dict[str, Any] = {}
        with opener.open(request, timeout=timeout) as response:
            response_payload = response.read(256 * 1024)
            if response_payload:
                parsed_response = json.loads(response_payload)
                if isinstance(parsed_response, dict):
                    checkin_response = parsed_response
        refreshed = fetch_penguin_web_session(_cookie_header(jar) or cookie, timeout=timeout)
        if refreshed.get("user_id") != user_id:
            raise RuntimeError("签到后返回的登录账号不匹配。")
        if refreshed.get("checked_in_today") is not True:
            raise RuntimeError("签到请求已发送，但 Penguin Go 尚未确认签到状态；请先刷新状态，不要重复点击。")
        refreshed["checkin_result"] = checkin_response
        return {"already_checked_in": False, "session": refreshed}
    except urllib.error.HTTPError as error:
        if error.code in {401, 403}:
            raise RuntimeError("Penguin Go 登录已过期，或签到请求未通过网站验证；请重新登录后再试。") from None
        raise RuntimeError(f"Penguin Go 签到接口返回 HTTP {error.code}，请刷新状态后再试。") from None
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as error:
        raise RuntimeError("无法连接 Penguin Go 签到接口。") from error


@dataclass
class Account:
    """One Penguin Go identity and the last service-owned view of its status."""

    account_id: str
    name: str
    api_key: str = field(repr=False)
    enabled: bool = True
    upstream: Any = field(default=None, repr=False)
    models: tuple[str, ...] = ()
    balance: Decimal | None = None
    balance_currency: str | None = None
    balance_updated_at: float | None = None
    balance_error: str | None = None
    models_error: str | None = None

    def status(self) -> dict[str, Any]:
        return {
            "id": self.account_id,
            "name": self.name,
            "enabled": self.enabled,
            "models": list(self.models),
            "balance": str(self.balance) if self.balance is not None else None,
            "currency": self.balance_currency,
            "balance_updated_at": self.balance_updated_at,
            "balance_error": self.balance_error,
            "models_error": self.models_error,
        }


def parse_penguin_balance(payload: Any) -> tuple[Decimal, str]:
    """Read the CNY ledger units returned by Penguin Go's existing by-key endpoint."""
    wallet = payload.get("balance") if isinstance(payload, dict) else None
    if not isinstance(wallet, dict) or wallet.get("currency") != "CNY":
        raise ValueError("Penguin Go did not return a CNY account balance.")
    units = wallet.get("units")
    if not isinstance(units, str):
        raise ValueError("Penguin Go returned an invalid account balance.")
    digits = units[1:] if units.startswith("-") else units
    if not digits.isdigit():
        raise ValueError("Penguin Go returned an invalid account balance.")
    return Decimal(int(units)) / Decimal(1_000_000_000_000), "CNY"


class RequestError(ValueError):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


class UpstreamError(RuntimeError):
    def __init__(self, status: int | None) -> None:
        super().__init__(f"Penguin Go MMSP request failed{f' (HTTP {status})' if status else ''}.")
        self.status = status


def new_bridge_key() -> str:
    return secrets.token_urlsafe(32)


def _as_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            str(part.get("text", ""))
            for part in content
            if isinstance(part, dict) and part.get("type") in {"text", "input_text"}
        )
    return ""


def _convert_message(message: Any) -> tuple[str | None, dict[str, Any] | None]:
    if not isinstance(message, dict):
        raise RequestError("Each message must be an object.")

    role = message.get("role")
    if role in {"system", "developer"}:
        return _as_text(message.get("content")), None

    if role in {"tool", "function"}:
        call_id = message.get("tool_call_id") or message.get("name")
        if not call_id:
            raise RequestError("A tool result is missing tool_call_id.")
        return None, {
            "role": "user",
            "content_items": [
                {"type": "tool_result.done", "text": _as_text(message.get("content")), "tool_call_id": call_id}
            ],
        }

    parts = message.get("content")
    if isinstance(parts, str):
        parts = [{"type": "text", "text": parts}]
    items: list[dict[str, Any]] = []
    if isinstance(parts, list):
        for part in parts:
            if not isinstance(part, dict):
                continue
            if part.get("type") in {"text", "input_text"}:
                items.append({"type": "text.done", "text": str(part.get("text", ""))})
            elif part.get("type") == "image_url":
                image = part.get("image_url")
                url = image if isinstance(image, str) else image.get("url") if isinstance(image, dict) else None
                if not url:
                    raise RequestError("An image_url content item is missing its URL.")
                items.append({"type": "image_url.done", "image_url": url})

    if role == "assistant":
        for call in message.get("tool_calls") or []:
            function = call.get("function") if isinstance(call, dict) else None
            if not isinstance(function, dict) or not function.get("name"):
                raise RequestError("Assistant tool calls must contain a function name.")
            arguments = function.get("arguments", "{}")
            if not isinstance(arguments, str):
                arguments = json.dumps(arguments, ensure_ascii=False)
            items.append(
                {
                    "type": "tool_call.done",
                    "name": function["name"],
                    "arguments": arguments,
                    "tool_call_id": call.get("id") or f"call_{secrets.token_hex(8)}",
                }
            )
        return None, {"role": "assistant", "content_items": items} if items else None

    if role != "user":
        raise RequestError(f"Unsupported message role: {role!s}.")
    return None, {"role": "user", "content_items": items} if items else None


def convert_request(body: Any, available_models: Iterable[str]) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise RequestError("The request body must be a JSON object.")
    model = body.get("model")
    if not isinstance(model, str) or model not in available_models:
        raise RequestError("The requested model is not in the latest list loaded from Penguin Go.")
    messages_raw = body.get("messages")
    if not isinstance(messages_raw, list) or not messages_raw:
        raise RequestError("messages must be a non-empty array.")
    if body.get("n", 1) != 1:
        raise RequestError("This bridge supports one response at a time (n=1).")

    unsupported = {
        name
        for name in (
            "top_p",
            "stop",
            "presence_penalty",
            "frequency_penalty",
            "seed",
            "logit_bias",
            "logprobs",
        )
        if name in body and body[name] not in (None, 0, 1, False, [], {})
    }
    if unsupported:
        raise RequestError(f"These OpenAI options are not supported by the MMSP bridge: {', '.join(sorted(unsupported))}.")

    messages: list[dict[str, Any]] = []
    system_prompts: list[str] = []
    for raw_message in messages_raw:
        prompt, message = _convert_message(raw_message)
        if prompt:
            system_prompts.append(prompt)
        if message:
            messages.append(message)
    if not messages or not any(message["role"] == "user" for message in messages):
        raise RequestError("messages must include at least one user or tool-result message.")

    config: dict[str, Any] = {}
    if system_prompts:
        config["system_prompt"] = "\n\n".join(system_prompts)
    max_tokens = body.get("max_completion_tokens", body.get("max_tokens"))
    if max_tokens is not None:
        if not isinstance(max_tokens, int) or isinstance(max_tokens, bool) or max_tokens < 1:
            raise RequestError("max_tokens must be a positive integer.")
        config["max_tokens"] = max_tokens
    if "temperature" in body:
        temperature = body["temperature"]
        if not isinstance(temperature, (int, float)) or isinstance(temperature, bool) or not 0 <= temperature <= 2:
            raise RequestError("temperature must be a number from 0 to 2.")
        # Omit OpenAI's default. Some providers deliberately reject temperature as a field,
        # including the Gemini endpoint, although their normal/default sampling is supported.
        if temperature != 1:
            config["temperature"] = float(temperature)
    effort = body.get("reasoning_effort")
    if effort is not None:
        if not isinstance(effort, str) or effort not in {"none", "low", "medium", "high", "xhigh", "max"}:
            raise RequestError("reasoning_effort must be none, low, medium, high, xhigh, or max.")
        config["thinking_level"] = effort
    tools = body.get("tools")
    if tools is not None:
        if not isinstance(tools, list):
            raise RequestError("tools must be an array of function tools.")
        converted_tools = []
        for tool in tools:
            function = tool.get("function") if isinstance(tool, dict) else None
            if not isinstance(function, dict) or tool.get("type") != "function" or not function.get("name"):
                raise RequestError("Only OpenAI function tools are supported.")
            converted_tools.append(
                {
                    "name": function["name"],
                    "description": function.get("description", ""),
                    "parameters": function.get("parameters", {"type": "object", "properties": {}}),
                }
            )
        config["tools"] = converted_tools
    choice = body.get("tool_choice")
    if isinstance(choice, str):
        if choice not in {"auto", "none", "required"}:
            raise RequestError("tool_choice must be auto, none, required, or a named function.")
        config["tool_choice"] = choice
    elif isinstance(choice, dict) and choice.get("type") == "function":
        function_name = choice.get("function", {}).get("name")
        if not function_name:
            raise RequestError("A named tool_choice must include a function name.")
        config["tool_choice"] = [function_name]
    elif choice is not None:
        raise RequestError("tool_choice must be auto, none, required, or a named function.")
    response_format = body.get("response_format")
    if isinstance(response_format, dict):
        if response_format.get("type") == "json_object":
            config["system_prompt"] = "\n\n".join(
                part
                for part in [
                    config.get("system_prompt", ""),
                    "Return only a valid JSON object, without Markdown fences.",
                ]
                if part
            )
        elif response_format.get("type") != "text":
            raise RequestError("response_format supports text and best-effort json_object only.")

    include_usage = body.get("stream_options", {}).get("include_usage", False) if isinstance(body.get("stream_options", {}), dict) else False
    return {
        "model": model,
        "messages": messages,
        "config": config,
        "stream": body.get("stream") is True,
        "include_usage": include_usage is True,
    }


def _usage(metadata: dict[str, Any] | None) -> dict[str, int]:
    prompt = (metadata or {}).get("prompt_tokens") or 0
    completion = (metadata or {}).get("response_tokens") or 0
    return {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion}


def _finish_reason(reason: str | None, has_tools: bool = False) -> str:
    if has_tools or reason == "tool_call":
        return "tool_calls"
    return "length" if reason == "length" else "stop"


def _completion_id() -> str:
    return f"chatcmpl-{secrets.token_hex(12)}"


class MMSPUpstream:
    """Send the small subset of the MMSP HTTP protocol used by the bridge."""

    def __init__(self, api_key: str, base_url: str = DEFAULT_BASE_URL) -> None:
        self.api_key = api_key
        self.base_url = base_url

    def list_models(self) -> list[str]:
        request = urllib.request.Request(
            f"{self.base_url.rstrip('/')}/models",
            headers={"Authorization": f"Bearer {self.api_key}", "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                payload = json.loads(response.read(1024 * 1024))
        except urllib.error.HTTPError as error:
            raise UpstreamError(error.code) from None
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise UpstreamError(None) from error
        except (AttributeError, json.JSONDecodeError) as error:
            raise RuntimeError("Penguin Go returned an invalid MMSP model list.") from error
        models = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(models, list):
            raise RuntimeError("Penguin Go returned an invalid MMSP model list.")
        model_ids = [model["id"] for model in models if isinstance(model, dict) and isinstance(model.get("id"), str) and model["id"]]
        if not model_ids:
            raise RuntimeError("Penguin Go returned an empty MMSP model list.")
        return model_ids

    def _events(self, request: dict[str, Any], abort: threading.Event | None = None):
        payload = {"model": request["model"], "messages": request["messages"], "config": request["config"]}
        upstream_request = urllib.request.Request(
            f"{self.base_url.rstrip('/')}/stream",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Accept": "text/event-stream",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            response = urllib.request.urlopen(upstream_request, timeout=None)
        except urllib.error.HTTPError as error:
            raise UpstreamError(error.code) from None
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise RuntimeError("Unable to connect to Penguin Go MMSP.") from error

        data_lines: list[str] = []
        stopped = False
        with response:
            while True:
                raw_line = response.readline()
                if not raw_line:
                    break
                if abort is not None and abort.is_set():
                    return
                line = raw_line.decode("utf-8").rstrip("\r\n")
                if line.startswith(":"):
                    continue
                if line.startswith("data:"):
                    data_lines.append(line[5:].removeprefix(" "))
                    continue
                if line or not data_lines:
                    continue
                data = "\n".join(data_lines)
                data_lines.clear()
                if data == "[DONE]":
                    break
                event = self._parse_stream_event(data)
                stopped = stopped or event.get("event_type") == "stop"
                yield event
            if data_lines:
                data = "\n".join(data_lines)
                if data != "[DONE]" and not (abort is not None and abort.is_set()):
                    event = self._parse_stream_event(data)
                    stopped = event.get("event_type") == "stop"
                    yield event
        if not stopped and not (abort is not None and abort.is_set()):
            raise RuntimeError("Penguin Go ended the MMSP stream before its stop event.")

    @staticmethod
    def _parse_stream_event(data: str) -> dict[str, Any]:
        try:
            event = json.loads(data)
        except json.JSONDecodeError:
            raise RuntimeError("Penguin Go returned an invalid MMSP stream event.") from None
        if isinstance(event, dict) and "error" in event:
            error = event["error"]
            status = error.get("status") if isinstance(error, dict) else None
            raise UpstreamError(status if isinstance(status, int) else None)
        if not isinstance(event, dict) or not isinstance(event.get("content_items", []), list):
            raise RuntimeError("Penguin Go returned an invalid MMSP stream event.")
        return event

    def complete(self, request: dict[str, Any]) -> list[dict[str, Any]]:
        return list(self._events(request))

    def stream(self, request: dict[str, Any], emit: Callable[[dict[str, Any]], None], abort: threading.Event) -> None:
        for event in self._events(request, abort):
            if abort.is_set():
                return
            emit(event)


class BridgeService:
    """Own accounts, model snapshots, and balance-weighted routing for one local bridge."""

    def __init__(
        self,
        api_key: str,
        bridge_key: str,
        base_url: str = DEFAULT_BASE_URL,
        upstream: Any = None,
        accounts: Iterable[Account] | None = None,
        *,
        fetch_balance: Callable[[str], tuple[Decimal, str]] | None = None,
        clock: Callable[[], float] = time.time,
        chooser: Callable[[list[Account]], Account] | None = None,
    ) -> None:
        if len(bridge_key) < 24:
            raise ValueError("The local bridge API key must be at least 24 characters.")
        parsed = urlsplit(base_url)
        if parsed.scheme != "https" or parsed.netloc != "go.penguin.ooo" or parsed.path.rstrip("/") != "/api/v1":
            raise ValueError("Penguin Go base URL must be https://go.penguin.ooo/api/v1.")
        self.bridge_key = bridge_key
        self.base_url = base_url
        initial_accounts = list(accounts or [])
        if accounts is None:
            if not api_key.strip():
                raise ValueError("Add at least one Penguin Go account first.")
            initial_accounts = [
                Account(
                    account_id=secrets.token_hex(8),
                    name="Penguin Go",
                    api_key=api_key.strip(),
                    upstream=upstream,
                )
            ]
        self._accounts = {account.account_id: account for account in initial_accounts}
        self._accounts_lock = threading.RLock()
        self._router = threading.Lock()
        self._balance_refresh_lock = threading.Lock()
        self._fallback_cursor = 0
        self._fetch_balance = fetch_balance or self._read_remote_balance
        self._clock = clock
        self._chooser = chooser or self._weighted_choice

    @staticmethod
    def _read_remote_balance(api_key: str) -> tuple[Decimal, str]:
        request = urllib.request.Request(
            BALANCE_URL,
            headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                payload = json.loads(response.read(1024 * 1024))
        except urllib.error.HTTPError as error:
            raise RuntimeError(f"余额接口返回 HTTP {error.code}") from None
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as error:
            raise RuntimeError("无法读取 Penguin Go 余额") from error
        return parse_penguin_balance(payload)

    @staticmethod
    @staticmethod
    def _weighted_choice(candidates: list[Account]) -> Account:
        total = sum((account.balance or Decimal(0) for account in candidates), Decimal(0))
        point = Decimal(str(random.random())) * total
        for account in candidates:
            point -= account.balance or Decimal(0)
            if point < 0:
                return account
        return candidates[-1]

    def add_account(self, name: str, api_key: str, *, upstream: Any = None) -> str:
        if not api_key.strip():
            raise ValueError("Enter a Penguin Go API key first.")
        account_id = secrets.token_hex(8)
        account = Account(account_id, name.strip() or f"账号 {account_id[:4]}", api_key.strip(), upstream=upstream)
        with self._accounts_lock:
            self._accounts[account_id] = account
        return account_id

    def update_account(
        self,
        account_id: str,
        *,
        name: str | None = None,
        enabled: bool | None = None,
    ) -> dict[str, Any]:
        with self._accounts_lock:
            account = self._accounts.get(account_id)
            if account is None:
                raise KeyError(f"Unknown account: {account_id}")
            if name is not None:
                account.name = name.strip() or account.name
            if enabled is not None:
                account.enabled = bool(enabled)
            return account.status()

    def remove_account(self, account_id: str) -> None:
        with self._accounts_lock:
            if account_id not in self._accounts:
                raise KeyError(f"Unknown account: {account_id}")
            del self._accounts[account_id]

    def replace_accounts(self, accounts: Iterable[Account]) -> None:
        with self._accounts_lock:
            self._accounts = {account.account_id: account for account in accounts}

    def account_settings(self) -> list[dict[str, Any]]:
        with self._accounts_lock:
            return [
                {
                    "id": account.account_id,
                    "name": account.name,
                    "enabled": account.enabled,
                    "api_key": account.api_key,
                }
                for account in self._accounts.values()
            ]

    def account_snapshot(self) -> list[dict[str, Any]]:
        with self._accounts_lock:
            return [account.status() for account in self._accounts.values()]

    def refresh_models(self, account_id: str | None = None) -> list[str]:
        with self._accounts_lock:
            accounts = [self._accounts[account_id]] if account_id else list(self._accounts.values())
        for account in accounts:
            if not account.enabled:
                continue
            upstream = account.upstream or MMSPUpstream(account.api_key, self.base_url)
            try:
                models = upstream.list_models()
                if not models or any(not isinstance(model, str) or not model for model in models):
                    raise RuntimeError("Penguin Go returned an empty or invalid model list.")
            except Exception as error:
                account.models_error = str(error)
                account.models = ()
                continue
            with self._accounts_lock:
                account.upstream = upstream
                account.models = tuple(dict.fromkeys(models))
                account.models_error = None
        if not self.model_snapshot():
            errors = [account.models_error for account in accounts if account.models_error]
            raise RuntimeError("No account returned usable models." + (f" {'; '.join(errors)}" if errors else ""))
        return self.model_snapshot()

    def model_snapshot(self) -> tuple[str, ...]:
        with self._accounts_lock:
            return tuple(dict.fromkeys(model for account in self._accounts.values() if account.enabled for model in account.models))

    def refresh_balances(self, *, force: bool = False) -> list[dict[str, Any]]:
        with self._balance_refresh_lock:
            with self._accounts_lock:
                accounts = list(self._accounts.values())
            for account in accounts:
                if not account.enabled:
                    continue
                now = self._clock()
                if not force and account.balance_updated_at is not None and now - account.balance_updated_at < BALANCE_CACHE_SECONDS:
                    continue
                try:
                    amount, currency = self._fetch_balance(account.api_key)
                    with self._accounts_lock:
                        account.balance = amount
                        account.balance_currency = currency
                        account.balance_error = None
                except Exception as error:
                    with self._accounts_lock:
                        account.balance = None
                        account.balance_currency = None
                        account.balance_error = str(error)
                with self._accounts_lock:
                    account.balance_updated_at = now
        return self.account_snapshot()

    def _select_account(self, model: str) -> Account:
        with self._accounts_lock:
            if not any(account.enabled and model in account.models for account in self._accounts.values()):
                raise RequestError("No enabled Penguin Go account provides this model.", 503)
        # Cached in the normal case; a previously failed balance is retried before this model's
        # next request, while parallel requests share one upstream refresh.
        self.refresh_balances()
        with self._router:
            with self._accounts_lock:
                candidates = [account for account in self._accounts.values() if account.enabled and model in account.models]
            if not candidates:
                raise RequestError("No enabled Penguin Go account provides this model.", 503)
            known_positive = [account for account in candidates if account.balance is not None and account.balance > 0]
            if known_positive:
                selected = self._chooser(known_positive)
            else:
                unknown = [account for account in candidates if account.balance is None]
                if unknown:
                    selected = unknown[self._fallback_cursor % len(unknown)]
                    self._fallback_cursor += 1
                else:
                    selected = None
            if selected is None:
                raise RequestError("All accounts for this model have zero balance.", 503)
            return selected

    def complete(self, request: dict[str, Any]) -> list[dict[str, Any]]:
        account = self._select_account(request["model"])
        upstream = self._upstream_for(account)
        try:
            return upstream.complete(request)
        except Exception:
            self._mark_failed_balance(account)
            raise

    def select_account(self, model: str) -> Account:
        return self._select_account(model)

    def stream(
        self,
        request: dict[str, Any],
        emit: Callable[[dict[str, Any]], None],
        abort: threading.Event,
        *,
        account: Account | None = None,
    ) -> None:
        account = account or self._select_account(request["model"])
        upstream = self._upstream_for(account)
        try:
            upstream.stream(request, emit, abort)
        except Exception:
            self._mark_failed_balance(account)
            raise

    def _mark_failed_balance(self, account: Account) -> None:
        # An upstream failure means its cached balance is no longer a safe routing weight.
        # The next request refreshes it before selecting an account; never replay this request.
        with self._accounts_lock:
            account.balance = None
            account.balance_currency = None
            account.balance_error = "上游请求失败，余额将在下一次刷新时更新"
            account.balance_updated_at = None

    def _upstream_for(self, account: Account) -> Any:
        with self._accounts_lock:
            if account.upstream is None:
                account.upstream = MMSPUpstream(account.api_key, self.base_url)
            return account.upstream


def create_server(service: BridgeService, port: int = 3425) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "PenguinMagpieBridge/1.0"

        def log_message(self, _format: str, *_args: Any) -> None:
            # Default BaseHTTPRequestHandler logs request lines; omit prompts and query strings entirely.
            return

        def _json(self, status: int, payload: Any) -> None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _error(self, status: int, message: str, error_type: str = "invalid_request_error") -> None:
            self._json(status, {"error": {"message": message, "type": error_type, "code": None}})

        def _local_request(self) -> bool:
            try:
                host, port = self.headers.get("Host", "").rsplit(":", 1)
                valid_host = host.strip("[]").lower() in {"127.0.0.1", "localhost"} and int(port) == self.server.server_port
            except (AttributeError, ValueError):
                valid_host = False
            origin = self.headers.get("Origin")
            valid_origin = origin is None or origin in {
                f"http://127.0.0.1:{self.server.server_port}",
                f"http://localhost:{self.server.server_port}",
            }
            if valid_host and valid_origin:
                return True
            self._error(403, "This local bridge accepts requests only from this computer.", "access_denied")
            return False

        def do_GET(self) -> None:
            if not self._local_request():
                return
            route = urlsplit(self.path).path
            if route == "/health":
                self._json(200, {"status": "ok"})
                return
            if route != "/v1/models":
                self._error(404, "Route not found.", "not_found_error")
                return
            models = service.model_snapshot()
            self._json(
                200,
                {
                    "object": "list",
                    "data": [{"id": model, "object": "model", "created": 0, "owned_by": "penguin-go"} for model in models],
                },
            )

        def do_POST(self) -> None:
            if not self._local_request():
                return
            route = urlsplit(self.path).path
            if route != "/v1/chat/completions":
                self._error(404, "Route not found.", "not_found_error")
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._error(400, "Invalid Content-Length.")
                return
            if length < 1 or length > MAX_BODY_BYTES:
                self._error(413, "Request body is empty or exceeds the 4 MiB limit.")
                return
            raw = self.rfile.read(length)
            try:
                body = json.loads(raw)
            except (json.JSONDecodeError, UnicodeDecodeError):
                self._error(400, "Request body is not valid JSON.")
                return
            try:
                request = convert_request(body, service.model_snapshot())
                if request["stream"]:
                    self._stream(request)
                else:
                    self._complete(request)
            except RequestError as error:
                self._error(error.status, str(error))
            except Exception as error:
                status = getattr(error, "status", None)
                self._error(502, f"Penguin Go MMSP request failed{f' (HTTP {status})' if isinstance(status, int) else ''}.", "server_error")

        def _complete(self, request: dict[str, Any]) -> None:
            try:
                events = service.complete(request)
            except RequestError as error:
                self._error(error.status, str(error))
                return
            except Exception as error:
                status = getattr(error, "status", None)
                self._error(502, f"Penguin Go MMSP request failed{f' (HTTP {status})' if isinstance(status, int) else ''}.", "server_error")
                return
            text: list[str] = []
            tools: list[dict[str, Any]] = []
            stop = None
            for event in events:
                for item in event.get("content_items", []):
                    if item.get("type") == "text.done":
                        text.append(item.get("text", ""))
                    elif item.get("type") == "tool_call.done":
                        args = item.get("arguments", "{}")
                        try:
                            args = json.dumps(json.loads(args), ensure_ascii=False, separators=(",", ":"))
                        except (ValueError, TypeError):
                            pass
                        tools.append(
                            {
                                "id": item.get("tool_call_id"),
                                "type": "function",
                                "function": {"name": item.get("name"), "arguments": args},
                            }
                        )
                if event.get("event_type") == "stop":
                    stop = event
            message: dict[str, Any] = {"role": "assistant", "content": "".join(text) or None}
            if tools:
                message["tool_calls"] = tools
            self._json(
                200,
                {
                    "id": _completion_id(),
                    "object": "chat.completion",
                    "created": int(time.time()),
                    "model": request["model"],
                    "choices": [{"index": 0, "message": message, "finish_reason": _finish_reason((stop or {}).get("finish_reason"), bool(tools))}],
                    "usage": _usage((stop or {}).get("usage_metadata")),
                },
            )

        def _write_sse(self, payload: Any) -> None:
            self.wfile.write(f"data: {json.dumps(payload, ensure_ascii=False, separators=(',', ':'))}\n\n".encode("utf-8"))
            self.wfile.flush()

        def _stream(self, request: dict[str, Any]) -> None:
            account = service.select_account(request["model"])
            response_id = _completion_id()
            created = int(time.time())
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-transform")
            self.send_header("Connection", "close")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            events: queue.Queue[Any] = queue.Queue()
            disconnected = threading.Event()
            result: dict[str, Any] = {}

            def emit(event: dict[str, Any]) -> None:
                events.put(event)

            def run() -> None:
                try:
                    service.stream(request, emit, disconnected, account=account)
                except Exception as error:
                    status = getattr(error, "status", None)
                    result["error"] = f"Penguin Go MMSP request failed{f' (HTTP {status})' if isinstance(status, int) else ''}."
                finally:
                    events.put(_STREAM_END)

            worker = threading.Thread(target=run, daemon=True)
            worker.start()
            tool_indexes: dict[str, int] = {}
            next_index = 0
            finish = "stop"
            usage = None
            try:
                self._write_sse(
                    {
                        "id": response_id,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": request["model"],
                        "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}],
                    }
                )
                while True:
                    event = events.get()
                    if event is _STREAM_END:
                        break
                    for item in event.get("content_items", []):
                        item_type = item.get("type")
                        if item_type == "text.delta":
                            delta = {"content": item.get("text", "")}
                        elif item_type == "tool_call.delta":
                            call_id = item.get("tool_call_id") or ""
                            if call_id and call_id not in tool_indexes:
                                tool_indexes[call_id] = next_index
                                next_index += 1
                            index = tool_indexes.get(call_id, max(0, next_index - 1))
                            call: dict[str, Any] = {"index": index, "type": "function", "function": {}}
                            if call_id:
                                call["id"] = call_id
                            if item.get("name"):
                                call["function"]["name"] = item["name"]
                            if "arguments" in item:
                                call["function"]["arguments"] = item["arguments"]
                            delta = {"tool_calls": [call]}
                        else:
                            continue
                        self._write_sse(
                            {
                                "id": response_id,
                                "object": "chat.completion.chunk",
                                "created": created,
                                "model": request["model"],
                                "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
                            }
                        )
                    if event.get("event_type") == "stop":
                        finish = _finish_reason(event.get("finish_reason"), event.get("finish_reason") == "tool_call")
                        usage = _usage(event.get("usage_metadata"))
            except (BrokenPipeError, ConnectionResetError, OSError):
                disconnected.set()
                self.close_connection = True
                return
            self._write_sse(
                {
                    "id": response_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": request["model"],
                    "choices": [{"index": 0, "delta": {}, "finish_reason": finish if not result.get("error") else "stop"}],
                }
            )
            if request["include_usage"]:
                self._write_sse({"id": response_id, "object": "chat.completion.chunk", "created": created, "model": request["model"], "choices": [], "usage": usage or _usage(None)})
            if result.get("error"):
                self._write_sse({"error": {"message": result["error"], "type": "server_error"}})
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()

    class LoopbackServer(ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = True

    return LoopbackServer(("127.0.0.1", port), Handler)


def create_management_server(
    service: BridgeService,
    port: int = 38766,
    *,
    bridge_key: str,
    settings_path: str,
    program_directory: str,
    renderer_path: str,
    proxy_port: int = 38765,
    client_token: str,
    on_exit: Callable[[], None] | None = None,
    web_session: Any = None,
) -> ThreadingHTTPServer:
    """Serve a localhost-only control API and an origin check for the browser UI."""
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, _format: str, *_args: Any) -> None:
            return

        def _json(self, status: int, payload: Any) -> None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Access-Control-Allow-Origin", f"http://127.0.0.1:{self.server.server_port}")
            self.send_header("Vary", "Origin")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _persist(self) -> None:
            from settings_store import save_settings

            web_session = getattr(self.server, "web_session", None)
            save_settings(
                settings_path,
                bridge_key=bridge_key,
                base_url=DEFAULT_BASE_URL,
                accounts=service.account_settings(),
                proxy_port=self.server.proxy_port,
                web_sessions=web_session.persisted_sessions() if web_session is not None else None,
                include_empty_accounts=True,
            )

        def _read_static(self, relative: str) -> bool:
            from pathlib import Path

            root = Path(renderer_path).resolve()
            target = (root / relative).resolve()
            if not target.is_relative_to(root) or not target.is_file():
                return False
            content_type = {
                ".html": "text/html; charset=utf-8",
                ".css": "text/css; charset=utf-8",
                ".js": "text/javascript; charset=utf-8",
                ".svg": "image/svg+xml",
            }.get(target.suffix.lower(), "application/octet-stream")
            data = target.read_bytes()
            if target.name == "index.html":
                marker = b"</head>"
                client_meta = f'<meta name="penguin-client" content="{client_token}">'.encode("ascii")
                data = data.replace(marker, client_meta + marker, 1)
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(data)
            return True

        def _allowed(self) -> bool:
            host = self.headers.get("Host", "")
            try:
                host_name, host_port = host.rsplit(":", 1)
                port_matches = int(host_port) == self.server.server_port
            except (ValueError, AttributeError):
                return False
            if host_name.strip("[]").lower() not in {"127.0.0.1", "localhost"} or not port_matches:
                self._json(403, {"error": "Local management API only."})
                return False
            origin = self.headers.get("Origin")
            expected_origin = f"http://127.0.0.1:{self.server.server_port}"
            supplied_token = self.headers.get("X-Penguin-Client", "")
            route = urlsplit(self.path).path
            if self.command == "GET" and origin is None and route in {"/", "/index.html", "/style.css", "/app.js", "/penguin-mark.svg"}:
                return True
            if (origin is not None and origin != expected_origin) or not secrets.compare_digest(
                supplied_token.encode("utf-8"), client_token.encode("utf-8")
            ):
                self._json(403, {"error": "Blocked browser origin."})
                return False
            return True

        def _body(self) -> dict[str, Any]:
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                raise RequestError("Invalid Content-Length.") from None
            if length > 1024 * 1024:
                raise RequestError("Request body exceeds 1 MiB.", 413)
            if length == 0:
                return {}
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise RequestError("Request body must be a JSON object.")
            return payload

        def do_OPTIONS(self) -> None:
            if not self._allowed():
                return
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", f"http://127.0.0.1:{self.server.server_port}")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PATCH, DELETE, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Penguin-Client")
            self.send_header("Access-Control-Max-Age", "600")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:
            if not self._allowed():
                return
            route = urlsplit(self.path).path
            if route == "/api/status":
                web_session = getattr(self.server, "web_session", None)
                self._json(200, {
                    "accounts": service.account_snapshot(),
                    "models": service.model_snapshot(),
                    "proxyPort": self.server.proxy_port,
                    "proxyRunning": self.server.app_proxy is not None,
                    "webSession": web_session.status() if web_session is not None else {"sessions": []},
                })
            elif route == "/health":
                origin = self.headers.get("Origin")
                supplied = self.headers.get("X-Penguin-Client", "")
                if origin is not None or not secrets.compare_digest(supplied.encode("utf-8"), client_token.encode("utf-8")):
                    self._json(403, {"error": "Blocked browser origin."})
                    return
                self._json(200, {"status": "ok", "client": client_token})
            elif route == "/api/accounts":
                self._json(200, {"accounts": service.account_snapshot()})
            elif route == "/api/models":
                self._json(200, {"models": service.model_snapshot()})
            elif route == "/api/accounts/settings":
                self._json(403, {"error": "Account secrets are intentionally unavailable to the renderer."})
            elif route == "/api/web-session":
                web_session = getattr(self.server, "web_session", None)
                self._json(200, web_session.status() if web_session is not None else {"sessions": []})
            elif route == "/" or route in {"/index.html", "/app.js", "/style.css", "/penguin-mark.svg"}:
                relative = "index.html" if route == "/" else route.lstrip("/")
                if not self._read_static(relative):
                    self._json(404, {"error": "UI asset is missing."})
            else:
                self._json(404, {"error": "Route not found."})

        def do_POST(self) -> None:
            if not self._allowed():
                return
            route = urlsplit(self.path).path
            try:
                if route == "/api/accounts":
                    data = self._body()
                    name = str(data.get("name", "")).strip()
                    api_key = str(data.get("apiKey", "")).strip()
                    if not name or len(name) > 48 or not api_key.startswith("ep_"):
                        raise RequestError("请输入名称和以 ep_ 开头的 Penguin Go API Key。")
                    BridgeService._read_remote_balance(api_key)
                    account_id = service.add_account(name, api_key)
                    self._persist()
                    self._json(201, {"id": account_id, "accounts": service.account_snapshot()})
                elif route == "/api/accounts/refresh":
                    data = self._body()
                    account_id = str(data["id"]) if data.get("id") else None
                    models = service.refresh_models(account_id)
                    accounts = service.refresh_balances(force=True)
                    self._json(200, {"accounts": accounts, "models": models})
                elif route == "/api/web-session/login":
                    if getattr(self.server, "web_session", None) is None:
                        raise RequestError("网页登录服务尚未就绪。", 503)
                    data = self._body()
                    self._json(202, self.server.web_session.start_login(str(data.get("sessionId") or "") or None))
                elif route == "/api/web-session/refresh":
                    if getattr(self.server, "web_session", None) is None:
                        raise RequestError("网页登录服务尚未就绪。", 503)
                    data = self._body()
                    session_id = str(data.get("sessionId") or "")
                    if data.get("wait") is True:
                        self._json(200, self.server.web_session.refresh(session_id))
                    else:
                        self._json(202, self.server.web_session.refresh_async(session_id))
                elif route == "/api/web-session/checkin":
                    if getattr(self.server, "web_session", None) is None:
                        raise RequestError("网页登录服务尚未就绪。", 503)
                    data = self._body()
                    result = self.server.web_session.claim_checkin(str(data.get("sessionId") or ""))
                    self._json(200, result)
                elif route == "/api/web-session/cancel":
                    if getattr(self.server, "web_session", None) is None:
                        raise RequestError("网页登录服务尚未就绪。", 503)
                    data = self._body()
                    self._json(200, self.server.web_session.cancel_login(str(data.get("sessionId") or "")))
                elif route == "/api/web-session/disconnect":
                    if getattr(self.server, "web_session", None) is None:
                        raise RequestError("网页登录服务尚未就绪。", 503)
                    data = self._body()
                    result = self.server.web_session.disconnect(str(data.get("sessionId") or ""))
                    self._persist()
                    self._json(200, result)
                elif route == "/api/proxy/start":
                    data = self._body()
                    if not service.model_snapshot():
                        raise RequestError("请先读取至少一个账号的可用模型。", 409)
                    proxy_port = data.get("port", 38765)
                    if not isinstance(proxy_port, int) or isinstance(proxy_port, bool) or not 1 <= proxy_port <= 65535:
                        raise RequestError("Port must be between 1 and 65535.")
                    proxy_server = create_server(service, proxy_port)
                    worker = threading.Thread(target=proxy_server.serve_forever, name="penguin-magpie-openai", daemon=True)
                    worker.start()
                    if not worker.is_alive():
                        proxy_server.server_close()
                        raise RuntimeError("Proxy server failed to start.")
                    self.server.app_proxy = proxy_server
                    self.server.proxy_port = proxy_server.server_address[1]
                    self._persist()
                    self._json(200, {"running": True, "port": self.server.proxy_port, "address": f"http://127.0.0.1:{self.server.proxy_port}/v1"})
                elif route == "/api/proxy/validate":
                    data = self._body()
                    proxy_port = data.get("port", 38765)
                    if not isinstance(proxy_port, int) or isinstance(proxy_port, bool) or not 1 <= proxy_port <= 65535:
                        raise RequestError("端口必须为 1 到 65535 的整数。")
                    if self.server.app_proxy is None:
                        probe = create_server(service, proxy_port)
                        probe.server_close()
                        self.server.proxy_port = proxy_port
                        self._persist()
                    self._json(200, {"port": self.server.proxy_port, "available": True})
                elif route == "/api/proxy/stop":
                    proxy_server = getattr(self.server, "app_proxy", None)
                    if proxy_server is not None:
                        self.server.app_proxy = None
                        proxy_server.shutdown()
                        proxy_server.server_close()
                    self._persist()
                    self._json(200, {"running": False})
                elif route == "/api/open-directory":
                    import os

                    if os.name == "nt":
                        os.startfile(self.server.program_directory)
                    else:
                        raise RequestError("打开程序目录仅支持 Windows。", 501)
                    self._json(200, {"opened": True})
                elif route == "/api/app/exit" and self.server.on_exit is not None:
                    self._json(200, {"closing": True})
                    threading.Thread(target=self.server.on_exit, name="penguin-quit", daemon=True).start()
                else:
                    self._json(404, {"error": "Route not found."})
            except RequestError as error:
                self._json(error.status, {"error": str(error)})
            except ValueError as error:
                self._json(400, {"error": str(error)})
            except Exception as error:
                self._json(502, {"error": str(error) if not isinstance(error, (KeyError, ValueError)) else str(error)})

        def do_PATCH(self) -> None:
            if not self._allowed():
                return
            route = urlsplit(self.path).path.strip("/").split("/")
            if len(route) != 3 or route[0] != "api" or route[1] != "accounts":
                self._json(404, {"error": "Route not found."})
                return
            try:
                data = self._body()
                if "enabled" in data and not isinstance(data["enabled"], bool):
                    raise RequestError("Account enabled state must be a boolean.")
                account = service.update_account(route[2], name=data.get("name"), enabled=data.get("enabled"))
                self._persist()
                self._json(200, account)
            except Exception as error:
                self._json(400, {"error": str(error)})

        def do_DELETE(self) -> None:
            if not self._allowed():
                return
            route = urlsplit(self.path).path.strip("/").split("/")
            if len(route) != 3 or route[0] != "api" or route[1] != "accounts":
                self._json(404, {"error": "Route not found."})
                return
            try:
                service.remove_account(route[2])
                self._persist()
                self._json(200, {"accounts": service.account_snapshot()})
            except Exception as error:
                self._json(400, {"error": str(error)})

    class LoopbackControlServer(ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = True

    server = LoopbackControlServer(("127.0.0.1", port), Handler)
    server.proxy_port = proxy_port
    server.app_proxy = None
    server.program_directory = program_directory
    server.on_exit = on_exit
    server.web_session = web_session
    return server
