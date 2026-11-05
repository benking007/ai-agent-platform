# -*- coding: utf-8 -*-
"""app.llm 单元测试：优先级 / extra_config / 错误映射（不打真实上游）。"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ["DB_PATH"] = _db.name
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from app import llm


def _row(**overrides):
    base = {
        "key": "pro",
        "name": "DeepSeek Pro",
        "backend": "deepseek-v4-pro",
        "base_url": "https://api.deepseek.com/v1",
        "api_key": "sk-test",
        "timeout_sec": 60.0,
        "max_tokens": None,
        "temperature": 0.3,
        "extra_config": "{}",
        "thinking_level": "high",
        "step_reflect": 1,
        "enabled": 1,
        "is_default": 0,
    }
    base.update(overrides)
    return base


class FakeResp:
    def __init__(self, status_code: int, payload):
        self.status_code = status_code
        self._payload = payload
        self.text = json.dumps(payload) if not isinstance(payload, str) else payload

    def json(self):
        if isinstance(self._payload, str):
            raise ValueError("not json")
        return self._payload


class FakeClient:
    def __init__(self, resp: FakeResp):
        self.resp = resp
        self.is_closed = False
        self.last = None

    async def post(self, url, json=None, headers=None, timeout=None):
        self.last = {"url": url, "json": json, "headers": headers, "timeout": timeout}
        return self.resp


class FakeStreamResp:
    def __init__(self, lines, status_code=200, error_payload=None):
        self.status_code = status_code
        self._lines = lines
        self._error_payload = error_payload

    async def aiter_lines(self):
        for line in self._lines:
            yield line

    async def aread(self):
        return json.dumps(self._error_payload or {"error": {"message": "bad"}}).encode()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class TestBuildBody(unittest.TestCase):
    def test_explicit_overrides_table_and_extra(self):
        row = _row(
            temperature=0.3,
            max_tokens=100,
            extra_config=json.dumps(
                {"temperature": 0.9, "max_tokens": 50, "response_format": {"type": "json_object"}}
            ),
        )
        body = llm._build_body(
            row,
            [{"role": "user", "content": "hi"}],
            stream=False,
            tools=None,
            temperature=0.1,
            max_tokens=20,
        )
        self.assertEqual(body["temperature"], 0.1)
        self.assertEqual(body["max_tokens"], 20)
        self.assertEqual(body["model"], "deepseek-v4-pro")
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertNotIn("stream", body)

    def test_table_overrides_extra_when_no_explicit(self):
        row = _row(temperature=0.3, max_tokens=None, extra_config='{"temperature": 0.9}')
        body = llm._build_body(
            row,
            [{"role": "user", "content": "hi"}],
            stream=False,
            tools=None,
            temperature=None,
            max_tokens=None,
        )
        self.assertEqual(body["temperature"], 0.3)
        self.assertNotIn("max_tokens", body)

    def test_omit_when_nowhere_set(self):
        row = _row(temperature=None, max_tokens=None, extra_config="{}")
        body = llm._build_body(
            row,
            [{"role": "user", "content": "hi"}],
            stream=True,
            tools=[{"type": "function", "function": {"name": "x"}}],
            temperature=None,
            max_tokens=None,
        )
        self.assertNotIn("temperature", body)
        self.assertNotIn("max_tokens", body)
        self.assertTrue(body["stream"])
        self.assertEqual(body["tools"][0]["function"]["name"], "x")

    def test_bad_extra_config_raises(self):
        with self.assertRaises(llm.LLMError):
            llm._build_body(
                _row(extra_config="not-json"),
                [{"role": "user", "content": "hi"}],
                stream=False,
                tools=None,
                temperature=None,
                max_tokens=None,
            )

    def test_creator_enables_json_object_response_format(self):
        body = llm._build_body(
            _row(extra_config="{}"),
            [{"role": "user", "content": "build task"}],
            stream=False,
            tools=None,
            temperature=None,
            max_tokens=None,
            role="creator",
        )

        self.assertEqual(body["response_format"], {"type": "json_object"})


class TestUnify(unittest.TestCase):
    def test_extracts_usage_and_aliases(self):
        payload = {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"content": "1", "role": "assistant"},
                }
            ],
            "usage": {
                "prompt_tokens": 8,
                "completion_tokens": 1,
                "total_tokens": 9,
            },
        }
        out = llm._unify_response(payload, _row())
        self.assertEqual(out["content"], "1")
        self.assertEqual(out["finish_reason"], "stop")
        self.assertEqual(
            out["usage"],
            {
                "prompt_tokens": 8,
                "completion_tokens": 1,
                "total_tokens": 9,
                "cached_tokens": 0,
                "cached_input_tokens": 0,
                "input_tokens": 8,
                "output_tokens": 1,
            },
        )
        self.assertEqual(out["model"], "deepseek-v4-pro")
        self.assertEqual(out["key"], "pro")

    def test_preserves_reasoning_content_presence_and_value(self):
        payload = {
            "choices": [
                {
                    "finish_reason": "tool_calls",
                    "message": {
                        "content": "查行情",
                        "reasoning_content": "upstream-reasoning-token",
                        "tool_calls": [{"id": "call_1", "type": "function"}],
                    },
                }
            ]
        }

        out = llm._unify_response(payload, _row())

        self.assertEqual(out["reasoning_content"], "upstream-reasoning-token")
        without_reasoning = llm._unify_response(
            {
                "choices": [
                    {"finish_reason": "stop", "message": {"content": "ok"}}
                ]
            },
            _row(),
        )
        self.assertNotIn("reasoning_content", without_reasoning)

    def test_preserves_deepseek_cache_usage_and_openai_details(self):
        deepseek = llm._extract_usage(
            {
                "usage": {
                    "prompt_tokens": 100,
                    "completion_tokens": 5,
                    "prompt_cache_hit_tokens": 70,
                    "prompt_cache_miss_tokens": 30,
                }
            }
        )
        self.assertEqual(deepseek["cached_input_tokens"], 70)
        self.assertEqual(deepseek["prompt_cache_hit_tokens"], 70)
        self.assertEqual(deepseek["prompt_cache_miss_tokens"], 30)

        openai = llm._extract_usage(
            {
                "usage": {
                    "prompt_tokens": 80,
                    "completion_tokens": 4,
                    "prompt_tokens_details": {"cached_tokens": 55},
                }
            }
        )
        self.assertEqual(openai["cached_tokens"], 55)
        self.assertEqual(openai["cached_input_tokens"], 55)
        self.assertEqual(
            openai["prompt_tokens_details"], {"cached_tokens": 55}
        )


class TestChatCompletion(unittest.IsolatedAsyncioTestCase):
    async def test_non_stream_posts_and_unifies(self):
        resp = FakeResp(
            200,
            {
                "choices": [{"finish_reason": "stop", "message": {"content": "ok"}}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
            },
        )
        client = FakeClient(resp)
        with (
            patch.object(llm, "_load_model", return_value=_row()),
            patch.object(llm, "_client", return_value=client),
        ):
            out = await llm.chat_completion(
                "pro", [{"role": "user", "content": "ping"}]
            )
        self.assertEqual(out["content"], "ok")
        self.assertEqual(client.last["url"], "https://api.deepseek.com/v1/chat/completions")
        self.assertEqual(client.last["json"]["model"], "deepseek-v4-pro")
        self.assertEqual(client.last["headers"]["Authorization"], "Bearer sk-test")
        self.assertEqual(client.last["json"]["temperature"], 0.3)

    async def test_http_error_raises_llm_error(self):
        resp = FakeResp(401, {"error": {"message": "Invalid API key"}})
        client = FakeClient(resp)
        with (
            patch.object(llm, "_load_model", return_value=_row()),
            patch.object(llm, "_client", return_value=client),
            self.assertRaises(llm.LLMError) as ctx,
        ):
            await llm.chat_completion("pro", [{"role": "user", "content": "x"}])
        self.assertEqual(ctx.exception.status_code, 401)
        self.assertIn("Invalid API key", ctx.exception.reason)

    async def test_context_error_preserves_structured_code_without_changing_public_text(self):
        from app.mybot_context_overflow import classify_context_overflow

        payload = {"error": {"message": "Request rejected", "code": "context_length_exceeded",
                             "type": "invalid_request_error"}, "private_metadata": "DO_NOT_RETAIN"}
        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                client = FakeClient(FakeResp(400, payload))
                if streaming:
                    client.stream = lambda *_args, **_kwargs: FakeStreamResp([], 400, payload)
                with (
                    patch.object(llm, "_load_model", return_value=_row()),
                    patch.object(llm, "_client", return_value=client),
                    self.assertRaises(llm.LLMError) as raised,
                ):
                    await llm.chat_completion("pro", [{"role": "user", "content": "x"}],
                                              on_delta=(lambda _text: None) if streaming else None)
                error = raised.exception
                self.assertEqual(error.error_code, "context_length_exceeded")
                self.assertEqual(error.error_type, "invalid_request_error")
                self.assertEqual(str(error), "LLMError 400: Request rejected")
                self.assertTrue(classify_context_overflow(error))
                self.assertNotIn("DO_NOT_RETAIN", repr(vars(error)))

    async def test_stream_yields_text_deltas(self):
        stream = FakeStreamResp(
            [
                'data: {"choices":[{"delta":{"content":"你"}}]}',
                'data: {"choices":[{"delta":{"content":"好"}}]}',
                "data: [DONE]",
            ]
        )

        class StreamClient:
            is_closed = False

            def stream(self, method, url, json=None, headers=None, timeout=None):
                return stream

        with (
            patch.object(llm, "_load_model", return_value=_row()),
            patch.object(llm, "_client", return_value=StreamClient()),
        ):
            gen = await llm.chat_completion(
                "pro", [{"role": "user", "content": "hi"}], stream=True
            )
            chunks = [item async for item in gen]
        self.assertEqual(chunks, ["你", "好"])

    async def test_stream_callback_returns_unified_terminal_payload(self):
        stream = FakeStreamResp(
            [
                'data: {"choices":[{"delta":{"content":"结论"}}]}',
                'data: {"choices":[{"delta":{"content":"完成"},"finish_reason":"stop"}]}',
                'data: {"choices":[],"usage":{"prompt_tokens":8,"completion_tokens":2,"total_tokens":10}}',
                "data: [DONE]",
            ]
        )

        class StreamClient:
            is_closed = False

            def __init__(self):
                self.body = None

            def stream(self, _method, _url, json=None, **_kwargs):
                self.body = json
                return stream

        client = StreamClient()
        deltas: list[str] = []
        with (
            patch.object(llm, "_load_model", return_value=_row()),
            patch.object(llm, "_client", return_value=client),
        ):
            result = await llm.chat_completion(
                "pro",
                [{"role": "user", "content": "hi"}],
                on_delta=deltas.append,
            )

        self.assertEqual(deltas, ["结论", "完成"])
        self.assertEqual(result["content"], "结论完成")
        self.assertEqual(result["finish_reason"], "stop")
        self.assertEqual(result["usage"]["total_tokens"], 10)
        self.assertEqual(client.body["stream_options"], {"include_usage": True})

    async def test_stream_callback_rejects_incomplete_terminal_marker(self):
        stream = FakeStreamResp(
            [
                'data: {"choices":[{"delta":{"content":"半截"}}]}',
                "data: [DONE]",
            ]
        )

        class StreamClient:
            is_closed = False

            def stream(self, _method, _url, **_kwargs):
                return stream

        with (
            patch.object(llm, "_load_model", return_value=_row()),
            patch.object(llm, "_client", return_value=StreamClient()),
            self.assertRaises(llm.LLMError) as raised,
        ):
            await llm.chat_completion(
                "pro",
                [{"role": "user", "content": "hi"}],
                on_delta=lambda _text: None,
            )

        self.assertEqual(raised.exception.status_code, 502)
        self.assertIn("终止标记", raised.exception.reason)


def _ok_payload(content: str = "ok") -> dict:
    return {
        "choices": [{"finish_reason": "stop", "message": {"content": content}}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }


class _TransportClient(httpx.AsyncClient):
    def __init__(self, handler, *args, **kwargs):
        kwargs.setdefault("transport", httpx.MockTransport(handler))
        super().__init__(*args, **kwargs)


class TestLoopIsolatedClient(unittest.IsolatedAsyncioTestCase):
    def tearDown(self):
        llm._reset_clients_for_tests()

    async def test_same_loop_reuses_client(self):
        first = llm._client()
        second = llm._client()
        self.assertIs(first, second)
        await llm.close_http_client()


class TestLoopIsolatedClientSync(unittest.TestCase):
    def tearDown(self):
        llm._reset_clients_for_tests()

    def test_two_asyncio_run_do_not_share_client(self):
        seen: list[httpx.AsyncClient] = []

        async def grab():
            seen.append(llm._client())

        asyncio.run(grab())
        asyncio.run(grab())
        self.assertEqual(len(seen), 2)
        self.assertIsNot(seen[0], seen[1])

    def test_chat_completion_two_asyncio_run_no_closed_loop(self):
        def handler(_request):
            return httpx.Response(200, json=_ok_payload("pong"))

        async def once():
            return await llm.chat_completion("pro", [{"role": "user", "content": "ping"}])

        with (
            patch.object(llm, "_load_model", return_value=_row()),
            patch.object(
                llm._pool, "_factory", side_effect=lambda: _TransportClient(handler)
            ),
        ):
            first = asyncio.run(once())
            second = asyncio.run(once())
        self.assertEqual(first["content"], "pong")
        self.assertEqual(second["content"], "pong")

    def test_thread_loop_does_not_reuse_live_main_client(self):
        """模拟 uvicorn 主 loop 仍存活时，build 线程 asyncio.run 不得复用其 client。"""
        ready = threading.Event()
        release = threading.Event()
        main_client: list[httpx.AsyncClient] = []
        thread_client: list[httpx.AsyncClient] = []
        errors: list[BaseException] = []

        def hold_loop():
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)

            async def hold():
                main_client.append(llm._client())
                ready.set()
                await loop.run_in_executor(None, release.wait)

            try:
                loop.run_until_complete(hold())
            finally:
                loop.close()

        holder = threading.Thread(target=hold_loop)
        holder.start()
        self.assertTrue(ready.wait(5))

        async def other():
            thread_client.append(llm._client())

        try:
            asyncio.run(other())
        except BaseException as exc:  # noqa: BLE001 — 断言跨 loop 不得抛
            errors.append(exc)
        finally:
            release.set()
            holder.join(5)

        self.assertEqual(errors, [])
        self.assertEqual(len(main_client), 1)
        self.assertEqual(len(thread_client), 1)
        self.assertIsNot(main_client[0], thread_client[0])


if __name__ == "__main__":
    unittest.main()
