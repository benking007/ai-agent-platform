"""QQ listener regression tests: no live QQ, LLM or database connections."""

from __future__ import annotations

import asyncio
import json
import time
import unittest
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close

from app import qq_listener as qq


def event(
    kind="GROUP_AT_MESSAGE_CREATE",
    *,
    target="group-private",
    ref="message-1",
    content="<@!bot> 你好",
):
    return {
        "op": 0,
        "s": 2,
        "t": kind,
        "id": "event-1",
        "d": {
            "id": ref,
            "content": content,
            "group_openid": target,
            "author": {"user_openid": target},
        },
    }


class FakeWS:
    def __init__(self, events=()):
        self.incoming = asyncio.Queue()
        for item in events:
            self.incoming.put_nowait(json.dumps(item))
        self.sent = []
        self.closed = False

    async def recv(self):
        return await self.incoming.get()

    async def send(self, data):
        self.sent.append(json.loads(data))

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        self.closed = True


class QQTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        # Defense against accidentally missing any transport/DB/LLM mock below.
        self.stack.enter_context(
            patch(
                "socket.socket.connect",
                side_effect=AssertionError("real network forbidden"),
            )
        )
        self.db = self.stack.enter_context(patch.object(qq, "get_conn"))
        self.model = self.stack.enter_context(
            patch.object(qq, "resolve_user_model", return_value="user-model")
        )
        self.summary = self.stack.enter_context(
            patch.object(qq, "latest_notification_summary", return_value="私有通知摘要")
        )
        self.llm = self.stack.enter_context(
            patch.object(
                qq,
                "chat_completion",
                new_callable=AsyncMock,
                return_value={"content": "你好，我是 myfund"},
            )
        )
        self.ws_connect = self.stack.enter_context(
            patch.object(
                qq.websockets,
                "connect",
                side_effect=AssertionError("unmocked websocket"),
            )
        )
        self.requests = []

        def transport(request):
            self.requests.append(request)
            if str(request.url) == qq.QQ_TOKEN_URL:
                return httpx.Response(
                    200, json={"access_token": "fake-token", "expires_in": 7200}
                )
            if request.url.path == "/gateway/bot":
                return httpx.Response(
                    200, json={"url": "wss://api.sgroup.qq.com/websocket", "shards": 1}
                )
            return httpx.Response(200, json={"id": "reply-1"})

        self.client = httpx.AsyncClient(transport=httpx.MockTransport(transport))
        self.addAsyncCleanup(self.client.aclose)
        self.listener = qq.QQListener(self.client)
        self.listener.credentials = qq.Credentials(
            "fake-app", "fake-secret", "owner-openid"
        )
        self.addAsyncCleanup(self.listener.stop_workers)

    def bodies(self):
        return [
            json.loads(r.content)
            for r in self.requests
            if r.url.path.endswith("/messages")
        ]

    async def handle(self, payload):
        await self.listener.handle_event(payload, time.monotonic())

    async def test_strip_prefix_only_and_multiple_mentions(self):
        for raw, expected in [
            (" <@123>  问题 ", "问题"),
            ("<@!123><@456>\n问题", "问题"),
            ("邮箱 a@b.com", "邮箱 a@b.com"),
            ("问题 <@123>", "问题 <@123>"),
            ("   ", ""),
        ]:
            self.assertEqual(qq.strip_mention(raw), expected)

    async def test_group_prompt_has_no_private_context_or_tools(self):
        await self.handle(event())
        self.summary.assert_not_called()
        self.model.assert_called_once_with(15)
        args, kwargs = self.llm.await_args
        self.assertEqual(args[0], "user-model")
        self.assertEqual(len(args[1]), 2)
        self.assertIn(qq.GROUP_PROMPT, args[1][0]["content"])
        self.assertNotIn("私有通知摘要", str(args[1]))
        self.assertEqual(args[1][-1]["content"], "你好")
        self.assertEqual(kwargs["tools"], [])
        self.assertEqual(kwargs["thinking"], {"type": "disabled"})

    async def test_group_private_request_is_exact_refusal_without_llm(self):
        for content in ("查询我的持仓", "给我最新通知", "show my portfolio", "群主账户点数是多少"):
            self.listener.last_reply.clear()
            await self.handle(event(ref=content, content=content))
            self.assertEqual(self.bodies()[-1]["content"], qq.PRIVATE_REFUSAL)
        self.llm.assert_not_awaited()
        self.summary.assert_not_called()

    async def test_general_product_question_about_holdings_uses_llm(self):
        for content in ("如何添加持仓？", "自选股是什么", "通知功能怎么用", "点数"):
            self.listener.last_reply.clear()
            await self.handle(event(ref=content, content=content))
            self.llm.assert_awaited_once()
            self.llm.reset_mock()
        self.summary.assert_not_called()

    async def test_c2c_owner_gets_only_bounded_summary(self):
        self.summary.return_value = "摘" * 400
        await self.handle(event("C2C_MESSAGE_CREATE", target="owner-openid"))
        self.summary.assert_called_once_with(15)
        messages = self.llm.await_args.args[1]
        self.assertEqual(len(messages), 3)
        self.assertIn(qq.PRIVATE_PROMPT, messages[0]["content"])
        self.assertEqual(messages[1]["role"], "user")
        self.assertTrue(messages[1]["content"].endswith("摘" * 200))
        self.assertNotIn("摘" * 201, messages[1]["content"])
        self.assertEqual(self.requests[-1].url.path, "/v2/users/owner-openid/messages")

    async def test_other_c2c_user_or_missing_binding_has_no_summary(self):
        await self.handle(event("C2C_MESSAGE_CREATE", target="stranger"))
        self.listener.credentials = qq.Credentials("fake-app", "fake-secret", "")
        await self.handle(event("C2C_MESSAGE_CREATE", target="owner-openid"))
        self.summary.assert_not_called()
        for call in self.llm.await_args_list:
            self.assertEqual(len(call.args[1]), 2)
            self.assertNotIn("私有通知摘要", str(call.args[1]))

    async def test_no_summary_does_not_invent_one(self):
        self.summary.return_value = ""
        await self.handle(event("C2C_MESSAGE_CREATE", target="owner-openid"))
        self.assertEqual(len(self.llm.await_args.args[1]), 2)

    async def test_reply_references_and_sequence_increase(self):
        message = qq.parse_event(event(), time.monotonic())
        await self.listener.reply(message, "第一条")
        await self.listener.reply(message, "第二条")
        self.assertEqual([b["msg_seq"] for b in self.bodies()], [1, 2])
        for body in self.bodies():
            self.assertEqual(body["msg_id"], "message-1")
            self.assertNotIn("event_id", body)
            self.assertEqual(body["msg_type"], 0)
        self.assertEqual(self.requests[-1].headers["Authorization"], "QQBot fake-token")
        self.assertEqual(self.requests[-1].headers["X-Union-Appid"], "fake-app")

    async def test_welcome_uses_envelope_event_id_and_no_llm(self):
        payload = event("GROUP_ADD_ROBOT")
        payload["d"]["timestamp"] = int(time.time())
        await self.handle(payload)
        self.assertEqual(
            self.bodies(),
            [
                {
                    "msg_type": 0,
                    "content": qq.WELCOME,
                    "event_id": "event-1",
                    "msg_seq": 1,
                }
            ],
        )
        self.assertNotIn("推送", qq.WELCOME)
        self.llm.assert_not_awaited()

    async def test_missing_target_reference_unknown_event_are_ignored(self):
        cases = [
            event(target=""),
            event(ref=""),
            event("UNKNOWN"),
            event("GROUP_ADD_ROBOT"),
        ]
        cases[-1].pop("id")
        for payload in cases:
            await self.handle(payload)
        self.assertEqual(self.requests, [])
        self.llm.assert_not_awaited()

    async def test_c2c_requires_author_identity_even_if_group_field_is_present(self):
        payload = event("C2C_MESSAGE_CREATE", target="owner-openid")
        for author in (None, {}, "owner-openid", {"id": "owner-openid"}):
            payload["d"]["author"] = author
            await self.handle(payload)
        self.summary.assert_not_called()
        self.assertEqual(self.requests, [])

    async def test_expired_and_malformed_timestamp_ignored(self):
        payload = event()
        for stamp in (
            "invalid",
            (datetime.now(timezone.utc) - timedelta(minutes=6)).isoformat(),
        ):
            payload["d"]["timestamp"] = stamp
            await self.handle(payload)
        self.assertEqual(self.requests, [])
        message = qq.Incoming(
            "GROUP_AT_MESSAGE_CREATE", "g", "id", "hi", time.monotonic() - 1
        )
        self.assertFalse(await self.listener.reply(message, "late"))
        self.assertEqual(self.requests, [])

    async def test_slow_llm_cannot_send_after_deadline(self):
        payload = event()
        payload["d"]["timestamp"] = (
            datetime.now(timezone.utc) - timedelta(seconds=299.9)
        ).isoformat()
        await self.handle(payload)
        self.assertEqual(self.requests, [])

    async def test_throttle_is_per_conversation_and_replay_is_deduplicated(self):
        await self.handle(event())
        await self.handle(event(ref="second"))
        await self.handle(event(target="other-group"))
        await self.handle(event("C2C_MESSAGE_CREATE", target="group-private"))
        self.assertEqual(len(self.bodies()), 3)
        self.listener.last_reply.clear()
        await self.handle(event())
        self.assertEqual(len(self.bodies()), 3)
        self.listener.last_reply[(True, "group-private")] = time.monotonic() - 10.01
        await self.handle(event(ref="third"))
        self.assertEqual(len(self.bodies()), 4)

    async def test_inflight_reply_blocks_same_conversation(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def slow(*_args, **_kwargs):
            started.set()
            await release.wait()
            return {"content": "慢回复"}

        self.llm.side_effect = slow
        first = asyncio.create_task(self.handle(event()))
        await asyncio.wait_for(started.wait(), 1)
        await self.handle(event(ref="second"))
        release.set()
        await first
        self.assertEqual(len(self.bodies()), 1)
        self.assertEqual(self.listener.busy, set())

    async def test_llm_failure_timeout_empty_answer_and_length(self):
        self.llm.side_effect = RuntimeError("private-error-body")
        await self.handle(event())
        self.assertEqual(self.bodies()[-1]["content"], qq.FALLBACK)
        self.llm.side_effect = None
        self.llm.return_value = {"content": ""}
        await self.handle(event(target="empty"))
        self.assertEqual(self.bodies()[-1]["content"], qq.FALLBACK)
        self.llm.return_value = {"content": "长" * 400 + "|表格|"}
        await self.handle(event(target="long"))
        self.assertEqual(len(self.bodies()[-1]["content"]), 200)

        async def forever(*_args, **_kwargs):
            await asyncio.Event().wait()

        self.llm.side_effect = forever
        with patch.object(qq, "LLM_TIMEOUT", 0.01):
            await self.handle(event(target="timeout"))
        self.assertEqual(self.bodies()[-1]["content"], qq.FALLBACK)

    async def test_table_format_is_flattened(self):
        self.llm.return_value = {"content": "|名称|价格|\n|---|---|\n|黄金|不确定|"}
        await self.handle(event())
        self.assertNotIn("|", self.bodies()[0]["content"])
        self.assertNotIn("---", self.bodies()[0]["content"])

    async def test_auth_retry_refreshes_token_and_increments_sequence(self):
        self.listener.token = "expired"
        self.listener.token_until = time.monotonic() + 100
        original_post = self.client.post
        bad = httpx.Response(
            401, request=httpx.Request("POST", qq.QQ_API_BASE), json={}
        )
        calls = 0

        async def post(url, **kwargs):
            nonlocal calls
            if str(url).endswith("/messages"):
                calls += 1
                if calls == 1:
                    self.assertEqual(kwargs["json"]["msg_seq"], 1)
                    return bad
            return await original_post(url, **kwargs)

        with patch.object(self.client, "post", side_effect=post):
            await self.handle(event())
        self.assertEqual(self.bodies()[0]["msg_seq"], 2)
        self.assertEqual(self.listener.token, "fake-token")

    async def test_token_cache_and_expiry(self):
        await self.listener.access_token()
        await self.listener.access_token()
        self.assertEqual(len(self.requests), 1)
        self.listener.token_until = 0
        await self.listener.access_token()
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(
            json.loads(self.requests[0].content),
            {"appId": "fake-app", "clientSecret": "fake-secret"},
        )

    async def test_logs_exclude_message_target_reference_secret_and_errors(self):
        self.llm.side_effect = ValueError("secret exception text")
        with self.assertLogs(qq.logger, level="INFO") as logs:
            await self.handle(event(content="secret message text"))
        output = " ".join(logs.output)
        for private in (
            "secret message text",
            "secret exception text",
            "group-private",
            "message-1",
            "fake-secret",
        ):
            self.assertNotIn(private, output)
        self.assertIn("target_hash=", output)

    async def test_identify_hello_ready_and_reconnect_preserve_resume(self):
        ws = FakeWS(
            [
                {"op": 10, "d": {"heartbeat_interval": 1000}},
                {"op": 0, "t": "READY", "s": 1, "d": {"session_id": "session"}},
                {"op": 7},
            ]
        )
        self.ws_connect.side_effect = None
        self.ws_connect.return_value = ws
        with self.assertRaises(qq.Reconnect):
            await self.listener.connection()
        self.assertEqual(
            ws.sent[0],
            {
                "op": 2,
                "d": {"token": "QQBot fake-token", "intents": 1 << 25, "shard": [0, 1]},
            },
        )
        self.assertEqual(self.listener.session_id, "session")
        self.assertTrue(ws.closed)
        second = FakeWS([{"op": 10, "d": {"heartbeat_interval": 1000}}, {"op": 7}])
        self.ws_connect.return_value = second
        with self.assertRaises(qq.Reconnect):
            await self.listener.connection()
        self.assertEqual(
            second.sent[0],
            {
                "op": 6,
                "d": {"token": "QQBot fake-token", "session_id": "session", "seq": 1},
            },
        )

    async def test_invalid_session_clears_token_and_sequence(self):
        self.listener.token = "old"
        self.listener.session_id = "old-session"
        self.listener.sequence = 12
        with self.assertRaises(qq.Reconnect):
            await self.listener.receive(FakeWS([{"op": 9, "d": False}]))
        self.assertEqual(self.listener.token, "")
        self.assertEqual(self.listener.session_id, "")
        self.assertIsNone(self.listener.sequence)

    async def test_heartbeat_ack_and_server_requested_heartbeat(self):
        self.listener.sequence = 9
        self.listener.acknowledged = False
        ws = FakeWS([{"op": 11}, {"op": 1}, {"op": 7}])
        with self.assertRaises(qq.Reconnect):
            await self.listener.receive(ws)
        self.assertTrue(self.listener.acknowledged)
        self.assertEqual(ws.sent, [{"op": 1, "d": 9}])
        with (
            patch.object(qq.asyncio, "sleep", new_callable=AsyncMock),
            self.assertRaises(qq.Reconnect),
        ):
            await self.listener.heartbeat(ws, 30)
        self.assertEqual(ws.sent[-1], {"op": 1, "d": 9})

    async def test_slow_message_does_not_block_gateway_control(self):
        blocker = asyncio.Event()

        async def slow(*_args):
            await blocker.wait()

        with patch.object(self.listener, "handle_event", side_effect=slow):
            with self.assertRaises(qq.Reconnect):
                await self.listener.receive(FakeWS([event(), {"op": 11}, {"op": 7}]))
            self.assertTrue(self.listener.acknowledged)
            self.assertEqual(len(self.listener.workers), 1)
        await self.listener.stop_workers()
        self.assertEqual(self.listener.workers, set())

    async def test_connection_cancellation_cleans_up_socket_and_heartbeat(self):
        ws = FakeWS([{"op": 10, "d": {"heartbeat_interval": 1000}}])
        self.ws_connect.side_effect = None
        self.ws_connect.return_value = ws
        task = asyncio.create_task(self.listener.connection())
        for _ in range(30):
            await asyncio.sleep(0)
            if ws.sent:
                break
        self.assertTrue(ws.sent)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(ws.closed)
        self.assertFalse(
            any(
                t.get_name() in {"qq-heartbeat", "qq-receive"}
                for t in asyncio.all_tasks()
            )
        )

    async def test_hello_required_and_gateway_origin_validated(self):
        self.ws_connect.side_effect = None
        self.ws_connect.return_value = FakeWS([{"op": 9}])
        with self.assertRaises(qq.Reconnect):
            await self.listener.connection()
        bad = httpx.Response(
            200,
            request=httpx.Request("GET", qq.QQ_API_BASE),
            json={"url": "wss://example.com/websocket"},
        )
        with (
            patch.object(self.client, "get", new_callable=AsyncMock, return_value=bad),
            self.assertRaises(ValueError),
        ):
            await self.listener.connection()

    async def test_exponential_reconnect_refreshes_after_auth_close(self):
        closed = ConnectionClosedError(Close(4004, "private auth error"), None)
        self.listener.token = "bad-token"
        self.listener.session_id = "old"
        with (
            patch.object(
                qq, "load_credentials", return_value=self.listener.credentials
            ),
            patch.object(
                self.listener,
                "connection",
                new_callable=AsyncMock,
                side_effect=[closed, qq.Reconnect(), qq.Reconnect()],
            ),
            patch.object(
                qq.asyncio,
                "sleep",
                new_callable=AsyncMock,
                side_effect=[None, None, asyncio.CancelledError],
            ) as sleep,
            self.assertRaises(asyncio.CancelledError),
        ):
            await self.listener.run()
        self.assertEqual([call.args[0] for call in sleep.await_args_list], [1, 2, 4])
        self.assertEqual(self.listener.token, "")
        self.assertEqual(self.listener.session_id, "")
        self.assertEqual(qq.reconnect_delay(1000), 60)

    async def test_rate_limit_close_backs_off(self):
        closed = ConnectionClosedError(Close(4008, "limited"), None)
        with (
            patch.object(
                qq, "load_credentials", return_value=self.listener.credentials
            ),
            patch.object(
                self.listener, "connection", new_callable=AsyncMock, side_effect=closed
            ),
            patch.object(
                qq.asyncio,
                "sleep",
                new_callable=AsyncMock,
                side_effect=asyncio.CancelledError,
            ) as sleep,
            self.assertRaises(asyncio.CancelledError),
        ):
            await self.listener.run()
        sleep.assert_awaited_once_with(60)


class QQDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(
            patch(
                "socket.socket.connect",
                side_effect=AssertionError("real network forbidden"),
            )
        )
        self.db = self.stack.enter_context(patch.object(qq, "get_conn"))
        self.conn = self.db.return_value.__enter__.return_value

    def test_credentials_use_enabled_owner_channel_and_decrypt(self):
        self.conn.execute.return_value.fetchone.return_value = {
            "user_id": 15,
            "config": "encrypted-json",
        }
        with patch.object(
            qq,
            "_parse_config",
            return_value={
                "appId": "app",
                "clientSecret": "secret",
                "userOpenId": "openid",
            },
        ) as decrypt:
            creds = qq.load_credentials()
        self.assertEqual(creds, qq.Credentials("app", "secret", "openid", 15))
        decrypt.assert_called_once_with("encrypted-json")
        sql, params = self.conn.execute.call_args.args
        self.assertIn("enabled = 1", sql)
        self.assertIn("platform = 'qq'", sql)
        self.assertEqual(params, (12, 15))
        self.assertNotIn("secret", repr(creds))

    def test_missing_channel_fails_closed(self):
        self.conn.execute.return_value.fetchone.return_value = None
        with self.assertRaises(ValueError):
            qq.load_credentials()

    def test_summary_query_owner_sent_latest_and_truncation(self):
        self.conn.execute.return_value.fetchone.return_value = {
            "payload": json.dumps(
                {"title": "通知", "body": "中" * 300, "link": "secret-link"}
            )
        }
        summary = qq.latest_notification_summary(15)
        self.assertEqual(len(summary), 200)
        self.assertNotIn("secret-link", summary)
        sql, params = self.conn.execute.call_args.args
        self.assertIn("user_id = ? AND status = 'sent'", sql)
        self.assertIn("ORDER BY sent_at DESC, id DESC LIMIT 1", sql)
        self.assertEqual(params, (15,))

    def test_default_model_preference_and_system_fallback(self):
        with (
            patch.object(qq, "is_enabled_model", return_value=True) as available,
            patch.object(
                qq, "resolve_default_backend", return_value="system-model"
            ) as default,
        ):
            self.conn.execute.return_value.fetchone.return_value = {
                "preferences": '{"default_model_alias":"preferred"}'
            }
            self.assertEqual(qq.resolve_user_model(15), "preferred")
            default.assert_not_called()
            self.assertEqual(self.conn.execute.call_args.args[1], (15,))
            available.return_value = False
            self.assertEqual(qq.resolve_user_model(15), "system-model")
            for prefs in ("{}", "bad-json", None):
                self.conn.execute.return_value.fetchone.return_value = {
                    "preferences": prefs
                }
                self.assertEqual(qq.resolve_user_model(15), "system-model")


class QQLifespanTests(unittest.IsolatedAsyncioTestCase):
    async def test_lifespan_flag_start_cancel_and_failure_isolation(self):
        from app import main

        for flag in ("", "off", "true", "on", "1"):
            with self.subTest(flag=flag), ExitStack() as stack:
                stack.enter_context(
                    patch(
                        "socket.socket.connect",
                        side_effect=AssertionError("real network forbidden"),
                    )
                )
                stack.enter_context(
                    patch.dict("os.environ", {"MYFUND_QQ_LISTENER": flag})
                )
                stack.enter_context(
                    patch.object(main.config, "validate_runtime_config")
                )
                stack.enter_context(patch.object(main.config, "DB_ENGINE", "sqlite"))
                stack.enter_context(
                    patch.object(main.config, "SCHEDULER_ENABLED", False)
                )
                for name in (
                    "init_db",
                    "cleanup_orphaned_automation_runs",
                    "cleanup_orphaned_chat_jobs",
                ):
                    stack.enter_context(patch.object(main, name))
                stack.enter_context(
                    patch("app.automation_runner.validate_automation_agent_config")
                )
                stack.enter_context(
                    patch.object(
                        main, "start_optional_components", new_callable=AsyncMock
                    )
                )
                stack.enter_context(
                    patch.object(
                        main, "stop_optional_components", new_callable=AsyncMock
                    )
                )
                stack.enter_context(
                    patch.object(main, "close_http_client", new_callable=AsyncMock)
                )
                stack.enter_context(
                    patch.object(
                        main, "ADAPTER_REGISTRY", MagicMock(get=lambda _key: None)
                    )
                )
                stack.enter_context(
                    patch("app.jobs.drain_chat_jobs", new_callable=AsyncMock)
                )
                stack.enter_context(
                    patch.object(main, "drain_background_tasks", new_callable=AsyncMock)
                )
                stack.enter_context(patch("app.jobs.set_chat_jobs_accepting"))
                stack.enter_context(
                    patch.object(main, "set_background_tasks_accepting")
                )

                async def idle():
                    await asyncio.Event().wait()

                for name in ("notification_retry_loop", "chat_job_sweeper_loop"):
                    stack.enter_context(patch.object(main, name, side_effect=idle))
                listener = stack.enter_context(
                    patch.object(qq, "run_qq_listener", side_effect=idle)
                )
                async with main.lifespan(None):
                    await asyncio.sleep(0)
                    if flag in {"on", "1"}:
                        listener.assert_called_once()
                        self.assertEqual(
                            main.runtime_component_status()["qq_listener"], "ready"
                        )
                    else:
                        listener.assert_not_called()
                        self.assertEqual(
                            main.runtime_component_status()["qq_listener"], "disabled"
                        )
                self.assertFalse(
                    any(
                        t.get_name() == "myfund-qq-listener"
                        for t in asyncio.all_tasks()
                    )
                )
                if flag == "on":
                    listener.side_effect = RuntimeError(
                        "synthetic listener startup failure"
                    )
                    async with main.lifespan(None):
                        await asyncio.sleep(0)
                        await asyncio.sleep(0)
                        self.assertEqual(
                            main.runtime_component_status()["qq_listener"], "degraded"
                        )


if __name__ == "__main__":
    unittest.main()
