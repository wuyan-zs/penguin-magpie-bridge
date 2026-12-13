import json
import sys
import threading
import unittest
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from bridge import Account, BridgeService, create_server, new_bridge_key, parse_penguin_balance
from settings_store import default_settings_path, load_settings, save_settings


BRIDGE_KEY = "bridge-test-key-that-is-at-least-24-chars"


class FakeUpstream:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []

    def list_models(self) -> list[str]:
        return ["gemini-3.8-flash", "claude-opus-5-5"]

    def complete(self, request: dict[str, Any]) -> list[dict[str, Any]]:
        self.requests.append(request)
        user_text = "".join(
            item.get("text", "")
            for message in request["messages"]
            for item in message["content_items"]
            if item["type"] == "text.done"
        )
        if user_text == "tool-case":
            return [
                {
                    "event_type": "delta",
                    "content_items": [
                        {"type": "tool_call.done", "name": "weather", "arguments": "{\"city\":\"上海\"}", "tool_call_id": "call_weather"}
                    ],
                },
                {"event_type": "stop", "finish_reason": "tool_call", "usage_metadata": None, "content_items": []},
            ]
        return [
            {"event_type": "delta", "content_items": [{"type": "text.done", "text": "你好，Magpie"}]},
            {
                "event_type": "stop",
                "finish_reason": "stop",
                "usage_metadata": {"prompt_tokens": 7, "response_tokens": 3},
                "content_items": [],
            },
        ]

    def stream(self, request: dict[str, Any], emit, _abort: threading.Event) -> None:
        self.requests.append(request)
        user_text = "".join(
            item.get("text", "")
            for message in request["messages"]
            for item in message["content_items"]
            if item["type"] == "text.done"
        )
        if user_text == "stream-tool":
            emit({"event_type": "delta", "content_items": [{"type": "tool_call.delta", "name": "weather", "arguments": "", "tool_call_id": "call_stream"}]})
            emit({"event_type": "delta", "content_items": [{"type": "tool_call.delta", "name": "", "arguments": "{\"city\":", "tool_call_id": ""}]})
            emit({"event_type": "delta", "content_items": [{"type": "tool_call.done", "name": "weather", "arguments": "{\"city\":\"上海\"}", "tool_call_id": "call_stream"}]})
            emit({"event_type": "stop", "finish_reason": "tool_call", "usage_metadata": None, "content_items": []})
            return
        emit({"event_type": "delta", "content_items": [{"type": "text.delta", "text": "逐"}]})
        emit({"event_type": "delta", "content_items": [{"type": "text.delta", "text": "字"}]})
        emit(
            {
                "event_type": "stop",
                "finish_reason": "tool_call",
                "usage_metadata": {"prompt_tokens": 9, "response_tokens": 5},
                "content_items": [],
            }
        )


class BridgeHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.upstream = FakeUpstream()
        cls.service = BridgeService(
            "unit-test-upstream-secret",
            BRIDGE_KEY,
            upstream=cls.upstream,
            fetch_balance=lambda _key: (Decimal("50"), "CNY"),
        )
        cls.service.refresh_models()
        cls.server = create_server(cls.service, 0)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=3)

    def request(self, method: str, path: str, body: Any = None, *, key: str | None = BRIDGE_KEY):
        headers = {}
        data = None
        if key is not None:
            headers["Authorization"] = f"Bearer {key}"
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = Request(self.base_url + path, data=data, headers=headers, method=method)
        try:
            response = urlopen(request, timeout=4)
            return response.status, response.headers, response.read()
        except HTTPError as error:
            return error.code, error.headers, error.read()

    def test_health_is_available_without_exposing_secrets(self) -> None:
        status, _, raw = self.request("GET", "/health", key=None)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw), {"status": "ok"})
        self.assertNotIn(b"unit-test-upstream-secret", raw)

    def test_magpie_can_discover_models_and_complete_chat_without_a_key(self) -> None:
        status, _, raw = self.request("GET", "/v1/models", key=None)
        self.assertEqual(status, 200)
        data = json.loads(raw)["data"]
        self.assertEqual([item["id"] for item in data], ["gemini-3.8-flash", "claude-opus-5-5"])
        self.assertTrue(all(item["owned_by"] == "penguin-go" for item in data))
        chat_status, _, chat_raw = self.request("POST", "/v1/chat/completions", {
            "model": "gemini-3.8-flash",
            "messages": [{"role": "user", "content": "test"}],
            "max_tokens": 8,
        }, key=None)
        self.assertEqual(chat_status, 200)
        self.assertEqual(json.loads(chat_raw)["choices"][0]["message"]["content"], "你好，Magpie")

    def test_invalid_local_key_is_ignored_to_allow_url_only_clients(self) -> None:
        status, _, raw = self.request("GET", "/v1/models", key="not-needed")
        self.assertEqual(status, 200)
        self.assertEqual(len(json.loads(raw)["data"]), 2)

    def test_magpie_model_discovery_tolerates_query_parameters(self) -> None:
        status, _, raw = self.request("GET", "/v1/models?limit=20")
        self.assertEqual(status, 200)
        self.assertEqual(len(json.loads(raw)["data"]), 2)

    def test_non_streaming_chat_converts_system_image_tool_and_usage(self) -> None:
        body = {
            "model": "gemini-3.8-flash",
            "messages": [
                {"role": "system", "content": "用中文回答"},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "看看这张图"},
                        {"type": "image_url", "image_url": {"url": "https://example.test/image.png"}},
                    ],
                },
            ],
            "max_tokens": 128,
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": "weather",
                        "description": "看天气",
                        "parameters": {"type": "object", "properties": {"city": {"type": "string"}}},
                    },
                }
            ],
        }
        status, _, raw = self.request("POST", "/v1/chat/completions", body)
        payload = json.loads(raw)
        self.assertEqual(status, 200)
        self.assertEqual(payload["choices"][0]["message"]["content"], "你好，Magpie")
        self.assertEqual(payload["choices"][0]["finish_reason"], "stop")
        self.assertEqual(payload["usage"], {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10})
        converted = self.upstream.requests[-1]
        self.assertEqual(converted["config"]["system_prompt"], "用中文回答")
        self.assertEqual(converted["config"]["max_tokens"], 128)
        self.assertEqual(converted["config"]["tools"][0]["name"], "weather")
        items = converted["messages"][0]["content_items"]
        self.assertEqual(items[0], {"type": "text.done", "text": "看看这张图"})
        self.assertEqual(items[1], {"type": "image_url.done", "image_url": "https://example.test/image.png"})
        self.assertNotIn("temperature", converted["config"])

    def test_tool_results_return_as_user_messages(self) -> None:
        body = {
            "model": "claude-opus-5-5",
            "messages": [
                {"role": "assistant", "content": None, "tool_calls": [{"id": "call_1", "type": "function", "function": {"name": "weather", "arguments": "{\"city\":\"上海\"}"}}]},
                {"role": "tool", "tool_call_id": "call_1", "content": "晴天"},
                {"role": "user", "content": "总结一下"},
            ],
        }
        status, _, _ = self.request("POST", "/v1/chat/completions", body)
        self.assertEqual(status, 200)
        messages = self.upstream.requests[-1]["messages"]
        self.assertEqual(messages[0]["content_items"][0]["type"], "tool_call.done")
        self.assertEqual(messages[1]["role"], "user")
        self.assertEqual(messages[1]["content_items"][0]["type"], "tool_result.done")
        self.assertEqual(messages[1]["content_items"][0]["tool_call_id"], "call_1")

    def test_non_streaming_tool_calls_return_as_openai_function_calls(self) -> None:
        status, _, raw = self.request(
            "POST",
            "/v1/chat/completions",
            {"model": "gemini-3.8-flash", "messages": [{"role": "user", "content": "tool-case"}]},
        )
        payload = json.loads(raw)
        call = payload["choices"][0]["message"]["tool_calls"][0]
        self.assertEqual(status, 200)
        self.assertEqual(payload["choices"][0]["finish_reason"], "tool_calls")
        self.assertEqual(call["id"], "call_weather")
        self.assertEqual(call["function"]["name"], "weather")
        self.assertEqual(json.loads(call["function"]["arguments"]), {"city": "上海"})

    def test_streaming_chat_returns_openai_sse_chunks_and_usage(self) -> None:
        status, headers, raw = self.request(
            "POST",
            "/v1/chat/completions",
            {
                "model": "gemini-3.8-flash",
                "messages": [{"role": "user", "content": "流式测试"}],
                "stream": True,
                "stream_options": {"include_usage": True},
            },
        )
        text = raw.decode("utf-8")
        chunks = [json.loads(line[6:]) for line in text.splitlines() if line.startswith("data: {")]
        self.assertEqual(status, 200)
        self.assertTrue(headers.get_content_type().startswith("text/event-stream"))
        self.assertEqual(chunks[0]["choices"][0]["delta"]["role"], "assistant")
        self.assertEqual(chunks[1]["choices"][0]["delta"]["content"], "逐")
        self.assertEqual(chunks[2]["choices"][0]["delta"]["content"], "字")
        self.assertEqual(chunks[3]["choices"][0]["finish_reason"], "tool_calls")
        self.assertEqual(chunks[4]["usage"]["total_tokens"], 14)
        self.assertTrue(text.endswith("data: [DONE]\n\n"))

    def test_streaming_chat_works_without_authorization_header(self) -> None:
        status, _, raw = self.request(
            "POST",
            "/v1/chat/completions",
            {"model": "gemini-3.8-flash", "messages": [{"role": "user", "content": "url-only"}], "stream": True},
            key=None,
        )
        chunks = [json.loads(line[6:]) for line in raw.decode().splitlines() if line.startswith("data: {")]
        text = "".join(
            chunk["choices"][0].get("delta", {}).get("content", "")
            for chunk in chunks if chunk.get("choices")
        )
        self.assertEqual(status, 200)
        self.assertIn("逐字", text)
        self.assertTrue(raw.decode().endswith("data: [DONE]\n\n"))

    def test_streaming_tool_calls_preserve_id_name_and_argument_fragments(self) -> None:
        _, _, raw = self.request(
            "POST",
            "/v1/chat/completions",
            {"model": "gemini-3.8-flash", "messages": [{"role": "user", "content": "stream-tool"}], "stream": True},
        )
        chunks = [json.loads(line[6:]) for line in raw.decode().splitlines() if line.startswith("data: {")]
        calls = [chunk["choices"][0]["delta"]["tool_calls"][0] for chunk in chunks if chunk.get("choices") and chunk["choices"][0].get("delta", {}).get("tool_calls")]
        self.assertEqual(calls[0]["id"], "call_stream")
        self.assertEqual(calls[0]["function"]["name"], "weather")
        self.assertEqual(calls[0]["function"]["arguments"], "")
        self.assertEqual(calls[1]["function"]["arguments"], "{\"city\":")
        self.assertEqual([chunk["choices"][0]["finish_reason"] for chunk in chunks if chunk.get("choices") and chunk["choices"][0].get("finish_reason")], ["tool_calls"])

    def test_unknown_model_and_invalid_sampling_options_are_clear_client_errors(self) -> None:
        base = {"model": "not-enabled", "messages": [{"role": "user", "content": "hello"}]}
        status, _, raw = self.request("POST", "/v1/chat/completions", base)
        self.assertEqual(status, 400)
        self.assertIn("latest list", json.loads(raw)["error"]["message"])

        base["model"] = "gemini-3.8-flash"
        base["top_p"] = 0.3
        status, _, raw = self.request("POST", "/v1/chat/completions", base)
        self.assertEqual(status, 400)
        self.assertIn("top_p", json.loads(raw)["error"]["message"])


class SettingsTests(unittest.TestCase):
    def test_default_settings_are_next_to_the_application_file(self) -> None:
        executable = Path("E:/portable/PenguinMagpieBridge.exe")
        self.assertEqual(
            default_settings_path(executable),
            executable.parent / "PenguinMagpieBridge.settings.json",
        )

    def test_save_round_trips_windows_dpapi_secrets_without_plaintext(self) -> None:
        import os

        if os.name != "nt":
            self.skipTest("DPAPI persistence is Windows-specific.")
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as directory:
            path = Path(directory) / "selected settings.json"
            expected_bridge_key = new_bridge_key()
            expected_cookie = "browser-session-cookie-secret"
            save_settings(path, api_key="fresh-upstream-secret", bridge_key=expected_bridge_key, base_url="https://go.penguin.ooo/api/v1", web_cookie=expected_cookie)
            raw = path.read_text(encoding="utf-8")
            self.assertNotIn("fresh-upstream-secret", raw)
            self.assertNotIn(expected_cookie, raw)
            settings = load_settings(path)
            self.assertEqual(settings["api_key"], "fresh-upstream-secret")
            self.assertEqual(settings["accounts"][0]["api_key"], "fresh-upstream-secret")
            self.assertEqual(settings["bridge_key"], expected_bridge_key)
            self.assertEqual(settings["base_url"], "https://go.penguin.ooo/api/v1")
            self.assertEqual(settings["web_cookie"], expected_cookie)
            self.assertEqual(settings["web_sessions"][0]["cookie"], expected_cookie)

    def test_save_load_round_trips_multiple_web_sessions_encrypted(self) -> None:
        import os

        if os.name != "nt":
            self.skipTest("DPAPI persistence is Windows-specific.")
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as directory:
            path = Path(directory) / "multi web sessions.json"
            sessions = [
                {"id": "one", "name": "主账号", "cookie": "first-session-secret"},
                {"id": "two", "name": "备用账号", "cookie": "second-session-secret"},
            ]
            save_settings(path, bridge_key=new_bridge_key(), base_url="https://go.penguin.ooo/api/v1", web_sessions=sessions, include_empty_accounts=True)
            raw = path.read_text(encoding="utf-8")
            self.assertNotIn("first-session-secret", raw)
            self.assertNotIn("second-session-secret", raw)
            loaded = load_settings(path)
            self.assertEqual(loaded["web_sessions"], sessions)

    def test_loader_migrates_version_one_settings_to_one_account(self) -> None:
        import os

        if os.name != "nt":
            self.skipTest("DPAPI persistence is Windows-specific.")
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as directory:
            path = Path(directory) / "legacy settings.json"
            bridge_key = new_bridge_key()
            save_settings(path, api_key="legacy-key-secret", bridge_key=bridge_key, base_url="https://go.penguin.ooo/api/v1")
            payload = json.loads(path.read_text(encoding="utf-8"))
            payload["version"] = 1
            payload["api_key_dpapi"] = payload["accounts"][0]["api_key_dpapi"]
            payload.pop("accounts")
            path.write_text(json.dumps(payload), encoding="utf-8")
            loaded = load_settings(path)
            self.assertEqual(loaded["api_key"], "legacy-key-secret")
            self.assertEqual(len(loaded["accounts"]), 1)


class MultiAccountTests(unittest.TestCase):
    def setUp(self) -> None:
        self.first_upstream = FakeUpstream()
        self.second_upstream = FakeUpstream()
        self.third_upstream = FakeUpstream()
        self.accounts = [
            Account("a", "first", "first-key", upstream=self.first_upstream, models=("shared-model", "first-only")),
            Account("b", "second", "second-key", upstream=self.second_upstream, models=("shared-model", "second-only")),
            Account("c", "third", "third-key", upstream=self.third_upstream, models=("second-only",)),
        ]
        self.selected_pool: list[str] = []
        self.service = BridgeService(
            "",
            BRIDGE_KEY,
            accounts=self.accounts,
            fetch_balance=lambda _key: (Decimal("1"), "CNY"),
            clock=lambda: 100.0,
            chooser=self._choose_first,
        )

    @staticmethod
    def _request() -> dict[str, Any]:
        return {"model": "shared-model", "messages": [{"role": "user", "content_items": [{"type": "text.done", "text": "routing-test"}]}]}

    def _choose_first(self, accounts: list[Account]) -> Account:
        self.selected_pool = [account.account_id for account in accounts]
        return accounts[0]

    def test_models_are_the_union_of_enabled_accounts(self) -> None:
        self.assertEqual(self.service.model_snapshot(), ("shared-model", "first-only", "second-only"))
        self.service.update_account("a", enabled=False)
        self.assertEqual(self.service.model_snapshot(), ("shared-model", "second-only"))

    def test_routing_uses_only_accounts_that_provide_the_requested_model(self) -> None:
        self.accounts[0].balance = Decimal("25")
        self.accounts[0].balance_updated_at = 100.0
        self.accounts[1].balance = Decimal("75")
        self.accounts[1].balance_updated_at = 100.0
        self.service.complete(self._request())
        self.assertEqual(self.selected_pool, ["a", "b"])
        self.assertEqual(len(self.first_upstream.requests), 1)
        self.assertEqual(len(self.second_upstream.requests), 0)
        self.assertEqual(len(self.third_upstream.requests), 0)

    def test_unavailable_model_returns_a_clear_service_error(self) -> None:
        with self.assertRaisesRegex(Exception, "No enabled Penguin Go account provides this model"):
            self.service.complete({"model": "missing", "messages": []})

    def test_zero_balance_account_is_excluded_when_another_has_credit(self) -> None:
        self.accounts[0].balance = Decimal("0")
        self.accounts[0].balance_updated_at = 100.0
        self.accounts[1].balance = Decimal("3")
        self.accounts[1].balance_updated_at = 100.0
        self.service.complete(self._request())
        self.assertEqual(self.selected_pool, ["b"])
        self.assertEqual(len(self.second_upstream.requests), 1)

    def test_unknown_balance_uses_round_robin_only_when_no_positive_balance_is_known(self) -> None:
        self.accounts[0].balance_error = "offline"
        self.accounts[1].balance_error = "offline"
        self.service._fetch_balance = lambda _key: (_ for _ in ()).throw(RuntimeError("offline"))
        self.service.complete(self._request())
        self.service.complete(self._request())
        self.assertEqual(len(self.first_upstream.requests), 1)
        self.assertEqual(len(self.second_upstream.requests), 1)

    def test_balance_reader_parses_penguin_go_ledger_units(self) -> None:
        amount, currency = parse_penguin_balance({"balance": {"currency": "CNY", "units": "12500000000000"}})
        self.assertEqual(amount, Decimal("12.5"))
        self.assertEqual(currency, "CNY")

    def test_balance_reader_rejects_unverifiable_payloads(self) -> None:
        with self.assertRaises(ValueError):
            parse_penguin_balance({"balance": {"currency": "USD", "units": "100"}})

    def test_balance_reader_uses_general_balance_only(self) -> None:
        amount, currency = parse_penguin_balance({
            "balance": {"currency": "CNY", "units": "2000000000000"},
            "googleCreditUnits": "3500000000000",
        })
        self.assertEqual((amount, currency), (Decimal("2"), "CNY"))

    def test_balance_refresh_is_cached_and_does_not_expose_keys_in_account_snapshot(self) -> None:
        calls: list[str] = []
        service = BridgeService(
            "",
            BRIDGE_KEY,
            accounts=self.accounts,
            fetch_balance=lambda key: (calls.append(key) or Decimal("9"), "CNY"),
            clock=lambda: 200.0,
        )
        snapshot = service.refresh_balances()
        service.refresh_balances()
        self.assertEqual(len(calls), 3)
        self.assertEqual(snapshot[0]["balance"], "9")
        self.assertNotIn("api_key", snapshot[0])
        self.assertNotIn("first-key", json.dumps(snapshot))


if __name__ == "__main__":
    unittest.main(verbosity=2)
