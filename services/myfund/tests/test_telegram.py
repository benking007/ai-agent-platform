# -*- coding: utf-8 -*-
"""Telegram 通道适配器：HTML 转义 / 分段 / token·chat 优先级 / 错误码映射。httpx 全 mock。"""

from __future__ import annotations

import os
import unittest
from unittest.mock import MagicMock, patch

from app.notify import (
    Binding,
    Channel,
    Message,
    TelegramAdapter,
    TELEGRAM_NO_CHAT_HINT,
    TELEGRAM_NO_TOKEN_HINT,
    _telegram_html_escape,
    _telegram_split_text,
    _validate_config,
    config_meta,
)


def _channel(config=None) -> Channel:
    return Channel(
        id=1,
        user_id=1,
        platform="telegram",
        enabled=True,
        config=dict(config or {}),
    )


def _binding(chat_id="bind-chat") -> Binding:
    return Binding(
        id=1,
        channel_id=1,
        platform="telegram",
        platform_user_id=chat_id,
        display_name="u",
    )


class _Resp:
    def __init__(self, status=200, payload=None, text=""):
        self.status_code = status
        self.text = text
        self._payload = (
            payload
            if payload is not None
            else {"ok": True, "result": {"message_id": 42}}
        )

    def json(self):
        return self._payload


def _fake_client(side_effect):
    fake = MagicMock()
    fake.__enter__.return_value = fake
    fake.post.side_effect = side_effect
    return fake


class TelegramHtmlAndSplitTests(unittest.TestCase):
    def test_html_escape_amp_lt_gt(self):
        self.assertEqual(
            _telegram_html_escape("a&b <c> d"),
            "a&amp;b &lt;c&gt; d",
        )

    def test_split_keeps_newlines_under_limit(self):
        text = "one\ntwo\nthree"
        self.assertEqual(_telegram_split_text(text, 4096), [text])

    def test_split_over_4096_by_lines(self):
        line_a = "A" * 3000
        line_b = "B" * 3000
        text = f"{line_a}\n{line_b}"
        chunks = _telegram_split_text(text, 4096)
        self.assertEqual(chunks, [line_a, line_b])
        self.assertTrue(all(len(c) <= 4096 for c in chunks))


class TelegramAdapterTests(unittest.TestCase):
    def setUp(self):
        self.adapter = TelegramAdapter()
        self.message = Message("T", "hello & <world>", "")
        self.env = patch.dict(
            os.environ,
            {"MYFUND_TELEGRAM_BOT_TOKEN": "", "MYFUND_TELEGRAM_CHAT_ID": ""},
            clear=False,
        )
        self.env.start()
        os.environ.pop("MYFUND_TELEGRAM_BOT_TOKEN", None)
        os.environ.pop("MYFUND_TELEGRAM_CHAT_ID", None)

    def tearDown(self):
        self.env.stop()
        os.environ.pop("MYFUND_TELEGRAM_BOT_TOKEN", None)
        os.environ.pop("MYFUND_TELEGRAM_CHAT_ID", None)

    def test_html_escape_in_send_payload(self):
        fake = _fake_client([_Resp()])
        channel = _channel({"botToken": "tok", "chatId": "100"})
        with patch("app.notify.httpx.Client", return_value=fake):
            result = self.adapter.send(channel, None, self.message)
        self.assertTrue(result.ok)
        body = fake.post.call_args[1]["json"]
        self.assertEqual(body["text"], "hello &amp; &lt;world&gt;")
        self.assertEqual(body["parse_mode"], "HTML")
        self.assertTrue(body["disable_web_page_preview"])
        self.assertEqual(body["chat_id"], "100")
        self.assertEqual(
            fake.post.call_args[0][0],
            "https://api.telegram.org/bottok/sendMessage",
        )
        self.assertEqual(result.detail["status_code"], 200)
        self.assertEqual(result.detail["message_id"], 42)

    def test_split_over_4096_sends_each_chunk(self):
        line_a = "A" * 3000
        line_b = "B" * 3000
        fake = _fake_client(
            [
                _Resp(payload={"ok": True, "result": {"message_id": 1}}),
                _Resp(payload={"ok": True, "result": {"message_id": 2}}),
            ]
        )
        channel = _channel({"botToken": "tok", "chatId": "100"})
        msg = Message("T", f"{line_a}\n{line_b}", "")
        with patch("app.notify.httpx.Client", return_value=fake):
            result = self.adapter.send(channel, None, msg)
        self.assertTrue(result.ok)
        self.assertEqual(fake.post.call_count, 2)
        texts = [c[1]["json"]["text"] for c in fake.post.call_args_list]
        self.assertEqual(texts, [line_a, line_b])
        self.assertEqual(result.detail["message_id"], 2)

    def test_partial_chunk_failure_is_not_ok(self):
        line_a = "A" * 3000
        line_b = "B" * 3000
        fake = _fake_client(
            [
                _Resp(payload={"ok": True, "result": {"message_id": 1}}),
                _Resp(
                    status=403,
                    payload={
                        "ok": False,
                        "error_code": 403,
                        "description": "Forbidden",
                    },
                ),
            ]
        )
        channel = _channel({"botToken": "tok", "chatId": "100"})
        msg = Message("T", f"{line_a}\n{line_b}", "")
        with patch("app.notify.httpx.Client", return_value=fake):
            result = self.adapter.send(channel, None, msg)
        self.assertFalse(result.ok)
        self.assertEqual(result.error, "机器人被拉黑或用户未开始会话")

    def test_token_prefers_botToken_over_bot_token_over_env(self):
        os.environ["MYFUND_TELEGRAM_BOT_TOKEN"] = "env-tok"
        fake = _fake_client([_Resp()])
        channel = _channel(
            {"botToken": "cfg-camel", "bot_token": "cfg-snake", "chatId": "1"}
        )
        with patch("app.notify.httpx.Client", return_value=fake):
            self.adapter.send(channel, None, self.message)
        self.assertIn("/botcfg-camel/sendMessage", fake.post.call_args[0][0])

        fake2 = _fake_client([_Resp()])
        channel2 = _channel({"bot_token": "cfg-snake", "chatId": "1"})
        with patch("app.notify.httpx.Client", return_value=fake2):
            self.adapter.send(channel2, None, self.message)
        self.assertIn("/botcfg-snake/sendMessage", fake2.post.call_args[0][0])

        fake3 = _fake_client([_Resp()])
        channel3 = _channel({"chatId": "1"})
        with patch("app.notify.httpx.Client", return_value=fake3):
            self.adapter.send(channel3, None, self.message)
        self.assertIn("/botenv-tok/sendMessage", fake3.post.call_args[0][0])

    def test_chat_prefers_chatId_then_chat_id_then_binding_then_env(self):
        os.environ["MYFUND_TELEGRAM_CHAT_ID"] = "env-chat"
        fake = _fake_client([_Resp()])
        channel = _channel(
            {"botToken": "tok", "chatId": "camel", "chat_id": "snake"}
        )
        with patch("app.notify.httpx.Client", return_value=fake):
            self.adapter.send(channel, _binding("bind"), self.message)
        self.assertEqual(fake.post.call_args[1]["json"]["chat_id"], "camel")

        fake2 = _fake_client([_Resp()])
        channel2 = _channel({"botToken": "tok", "chat_id": "snake"})
        with patch("app.notify.httpx.Client", return_value=fake2):
            self.adapter.send(channel2, _binding("bind"), self.message)
        self.assertEqual(fake2.post.call_args[1]["json"]["chat_id"], "snake")

        fake3 = _fake_client([_Resp()])
        channel3 = _channel({"botToken": "tok"})
        with patch("app.notify.httpx.Client", return_value=fake3):
            self.adapter.send(channel3, _binding("bind"), self.message)
        self.assertEqual(fake3.post.call_args[1]["json"]["chat_id"], "bind")

        fake4 = _fake_client([_Resp()])
        channel4 = _channel({"botToken": "tok"})
        with patch("app.notify.httpx.Client", return_value=fake4):
            self.adapter.send(channel4, None, self.message)
        self.assertEqual(fake4.post.call_args[1]["json"]["chat_id"], "env-chat")

    def test_missing_token(self):
        result = self.adapter.send(_channel({}), None, self.message)
        self.assertFalse(result.ok)
        self.assertEqual(result.error, TELEGRAM_NO_TOKEN_HINT)
        self.assertEqual(result.error, "缺少 Bot Token")

    def test_missing_chat(self):
        result = self.adapter.send(
            _channel({"botToken": "tok"}), None, self.message
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.error, TELEGRAM_NO_CHAT_HINT)
        self.assertEqual(result.error, "未识别会话（chat id），请先连接 Telegram")

    def test_401_invalid_token(self):
        fake = _fake_client(
            [
                _Resp(
                    status=401,
                    payload={
                        "ok": False,
                        "error_code": 401,
                        "description": "Unauthorized",
                    },
                )
            ]
        )
        channel = _channel({"botToken": "bad", "chatId": "1"})
        with patch("app.notify.httpx.Client", return_value=fake):
            result = self.adapter.send(channel, None, self.message)
        self.assertFalse(result.ok)
        self.assertEqual(result.error, "Bot Token 无效")

    def test_403_blocked(self):
        fake = _fake_client(
            [
                _Resp(
                    status=403,
                    payload={
                        "ok": False,
                        "error_code": 403,
                        "description": "Forbidden: bot was blocked by the user",
                    },
                )
            ]
        )
        channel = _channel({"botToken": "tok", "chatId": "1"})
        with patch("app.notify.httpx.Client", return_value=fake):
            result = self.adapter.send(channel, None, self.message)
        self.assertFalse(result.ok)
        self.assertEqual(result.error, "机器人被拉黑或用户未开始会话")

    def test_400_chat_not_found(self):
        fake = _fake_client(
            [
                _Resp(
                    status=400,
                    payload={
                        "ok": False,
                        "error_code": 400,
                        "description": "Bad Request: chat not found",
                    },
                )
            ]
        )
        channel = _channel({"botToken": "tok", "chatId": "1"})
        with patch("app.notify.httpx.Client", return_value=fake):
            result = self.adapter.send(channel, None, self.message)
        self.assertFalse(result.ok)
        self.assertEqual(result.error, "会话不存在，请重新连接")

    def test_409_webhook_conflict(self):
        fake = _fake_client(
            [
                _Resp(
                    status=409,
                    payload={
                        "ok": False,
                        "error_code": 409,
                        "description": "Conflict: can't use getUpdates method while webhook is active",
                    },
                )
            ]
        )
        channel = _channel({"botToken": "tok", "chatId": "1"})
        with patch("app.notify.httpx.Client", return_value=fake):
            result = self.adapter.send(channel, None, self.message)
        self.assertFalse(result.ok)
        self.assertEqual(result.error, "机器人已设置 webhook，无法通过 getUpdates 读取")

    def test_exception_fallback(self):
        fake = MagicMock()
        fake.__enter__.side_effect = RuntimeError("network down")
        channel = _channel({"botToken": "tok", "chatId": "1"})
        with patch("app.notify.httpx.Client", return_value=fake):
            result = self.adapter.send(channel, None, self.message)
        self.assertFalse(result.ok)
        self.assertEqual(result.error, "network down")


class TelegramValidateAndMetaTests(unittest.TestCase):
    def test_validate_empty_config_is_ok(self):
        _validate_config("telegram", {})

    def test_config_meta_fields(self):
        os.environ.pop("MYFUND_TELEGRAM_BOT_TOKEN", None)
        meta = config_meta(
            "telegram",
            {"botUsername": "demo_bot", "botToken": "secret", "chatId": "99"},
        )
        self.assertEqual(
            meta,
            {
                "supported": True,
                "bot_username": "demo_bot",
                "has_bot_token": True,
                "chat_id": "99",
                "has_chat_id": True,
                "recipient_count": 1,
                "has_webhook": False,
            },
        )
        empty = config_meta("telegram", {})
        self.assertEqual(empty["bot_username"], "")
        self.assertFalse(empty["has_bot_token"])
        self.assertEqual(empty["chat_id"], "")
        self.assertFalse(empty["has_chat_id"])
        self.assertEqual(empty["recipient_count"], 0)
        self.assertFalse(empty["has_webhook"])
        self.assertTrue(empty["supported"])


if __name__ == "__main__":
    unittest.main()
