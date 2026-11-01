# -*- coding: utf-8 -*-
"""本地 light agent 用工具派专家，不改路由入口。"""
from __future__ import annotations

import json
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.agent_tool_registry import TOOL_REGISTRY, bind_tool_context_args
from app.agent_types import AgentResult
from app.automation_policy import AUTOMATION_CHILD_DENIED_TOOLS, child_tools_for
from app.db import get_conn, init_db
from app.mybot_dispatch import DispatchBrief
from app.mybot_local import bot_chat_tool_allowlist, execute_local_turn
from app.mybot_route import classify_mybot_intent
from app.tests import patch_mybot_local_billing, set_points_balance


def _unique(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _seed_run(text: str, *, expert_mounted: int = 1) -> tuple[int, int, int]:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO user (username, password_hash) VALUES (?, ?)",
            (_unique("dispatch_user"), "unused"),
        )
        user_id = int(cur.lastrowid)
        cur = conn.execute(
            "INSERT INTO mybot (user_id, name, persona, enabled, expert_mounted) "
            "VALUES (?, ?, ?, 1, ?)",
            (user_id, "牛马", "研究助手", int(expert_mounted)),
        )
        bot_id = int(cur.lastrowid)
        cur = conn.execute(
            "INSERT INTO mybot_run (user_id, bot_id, status, user_message, origin) "
            "VALUES (?, ?, 'running', ?, 'message')",
            (user_id, bot_id, text),
        )
        return int(cur.lastrowid), bot_id, user_id


def _brief(text: str) -> DispatchBrief:
    return DispatchBrief(
        text="## 需求内容\n写一份茅台深度研报",
        fallback=True,
        user_text=text,
        exec_text="写一份茅台深度研报，覆盖估值和风险",
        symbols=("600519",),
    )


class DispatchToolContractTests(unittest.TestCase):
    def test_description_forbids_local_work_and_hides_call_id(self):
        spec = TOOL_REGISTRY["dispatch_to_expert"]
        props = spec.schema["parameters"]["properties"]
        self.assertEqual(spec.access, "write")
        self.assertEqual(spec.schema["parameters"]["required"], ["task"])
        self.assertNotIn("call_id", props)
        self.assertNotIn("user_id", props)
        self.assertNotIn("bot_id", props)
        for word in (
            "研报",
            "尽调",
            "麦复",
            "现价",
            "日线",
            "估值",
            "持仓",
            "自选",
            "到价",
            "闲聊",
            "定时提醒",
            "看起来专业",
            "自动外发",
        ):
            self.assertIn(word, spec.description, word)
        self.assertIn("dispatch_to_expert", AUTOMATION_CHILD_DENIED_TOOLS)
        self.assertNotIn("dispatch_to_expert", child_tools_for())

    def test_bind_keeps_runtime_identity_and_drops_model_call_id(self):
        args = bind_tool_context_args(
            "dispatch_to_expert",
            {
                "task": "写研报",
                "call_id": "model-forged",
                "_run_id": 999,
                "_user_id": 8,
            },
            {
                "user_id": 7,
                "bot_id": 3,
                "run_id": 11,
                "surface": "mybot_local",
                "_agent_run": {"surface": "mybot_local"},
                "_image_paths": ["/tmp/a.png", ""],
            },
        )
        self.assertEqual(args["task"], "写研报")
        self.assertEqual(args["call_id"], "model-forged")
        self.assertEqual(args["_user_id"], 7)
        self.assertEqual(args["_bot_id"], 3)
        self.assertEqual(args["_run_id"], 11)
        self.assertEqual(args["_surface"], "mybot_local")
        self.assertEqual(args["_image_paths"], ["/tmp/a.png"])
        self.assertEqual(args["_dispatch_context"]["run_id"], 11)


class LightPromptTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        init_db()

    async def test_allowlist_and_system_extra(self):
        decision = classify_mybot_intent("你好")
        light = AsyncMock(return_value=AgentResult(answer="在。"))
        with patch("app.agent_runtime.run_agent", new=light), patch_mybot_local_billing():
            await execute_local_turn(
                decision,
                user_id=4,
                bot_id=2,
                text="你好",
                run_id=42,
                schedule_wake=True,
            )
        extra = light.await_args.kwargs["system_extra"]
        allow = light.await_args.kwargs["tools_allowlist"]
        self.assertEqual(light.await_args.kwargs["context"]["run_id"], 42)
        self.assertEqual(light.await_args.kwargs["context"]["surface"], "mybot_local")
        self.assertTrue(light.await_args.kwargs["context"]["_mybot_full_catalog"])
        self.assertFalse(light.await_args.kwargs["context"]["user_turn"])
        for banned in (
            "交给专家",
            "不会自动进专家",
            "不会自动打开专家",
            "不会自动派给专家",
            "本拍不会自动打开专家",
            "dispatch_to_expert",
        ):
            self.assertNotIn(banned, extra, banned)
        self.assertIn("create_bot_price_alert", extra)
        self.assertIn("agim_now", extra)
        self.assertIn("不要写成研报", extra)
        self.assertIn("完整工具目录", extra)
        self.assertEqual(allow, bot_chat_tool_allowlist(allow_task_writes=False))
        for name in (
            "dispatch_to_expert",
            "quote_a_realtime",
            "quote_precious_metals",
            "kline_a_daily",
            "myfunds_quotes",
            "fin_data_query",
            "suggest_price_alert_migration",
        ):
            self.assertIn(name, allow, name)
        for name in (
            "create_bot_price_alert",
            "create_bot_schedule",
            "migrate_prompt_price_watch",
        ):
            self.assertNotIn(name, allow, name)

    async def test_expert_answer_becomes_the_turn_answer(self):
        decision = classify_mybot_intent("帮我写一份茅台深度研报")

        async def _agent(*_args, **kwargs):
            kwargs["context"]["_mybot_expert_answer"] = "专家研报正文"
            return AgentResult(answer="已交给专家，这句不该成为答案。")

        with patch("app.agent_runtime.run_agent", new=_agent):
            answer = await execute_local_turn(
                decision,
                user_id=4,
                bot_id=2,
                text="帮我写一份茅台深度研报",
            )
        self.assertEqual(answer, "专家研报正文")


class DispatchCallTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        init_db()

    async def test_handler_rejects_other_surfaces_without_expert_call(self):
        expert = AsyncMock(side_effect=AssertionError("surface gate must not call"))
        with patch("app.expert.create_expert_call", new=expert):
            raw = await TOOL_REGISTRY["dispatch_to_expert"].handler(
                {
                    "_surface": "expert",
                    "_user_id": 1,
                    "_bot_id": 2,
                    "_run_id": 3,
                    "task": "写研报",
                    "call_id": "forged",
                }
            )
        expert.assert_not_called()
        payload = json.loads(raw)
        self.assertFalse(payload["ok"])
        self.assertFalse(payload["dispatched"])
        self.assertNotIn("已派发给", raw)

    async def test_success_reaches_create_expert_call_and_delivery(self):
        text = "帮我写一份茅台深度研报"
        run_id, bot_id, user_id = _seed_run(text)
        set_points_balance(user_id, 10_000)
        context: dict = {"surface": "mybot_local"}
        expert_agent = AsyncMock(return_value=AgentResult(answer="专家研报正文"))
        progress = AsyncMock(return_value=None)
        with (
            patch(
                "app.mybot_dispatch.compose_dispatch_brief",
                new=AsyncMock(return_value=_brief(text)),
            ),
            patch("app.expert.run_agent", new=expert_agent),
            patch("app.mybot_progress.emit_progress_ack", new=progress),
        ):
            raw = await TOOL_REGISTRY["dispatch_to_expert"].handler(
                {
                    "_surface": "mybot_local",
                    "_user_id": user_id,
                    "_bot_id": bot_id,
                    "_run_id": run_id,
                    "task": "写一份茅台深度研报，覆盖估值和风险",
                    "symbols": "600519,00700",
                    "call_id": "forged",
                    "_image_paths": ["/tmp/chart.png"],
                    "_dispatch_context": context,
                }
            )
        payload = json.loads(raw)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["dispatched"])
        self.assertEqual(payload["status"], "succeeded")
        self.assertTrue(payload["call_id"])
        self.assertIn("已派发给麦复AI专家", payload["message"])
        self.assertIn("专家研报正文", context["_mybot_expert_answer"])
        expert_agent.assert_awaited()
        self.assertEqual(
            expert_agent.await_args.kwargs["image_paths"], ["/tmp/chart.png"]
        )
        self.assertEqual(expert_agent.await_args.kwargs["symbols"], ["600519", "00700"])
        phases = [call.kwargs["phase"] for call in progress.await_args_list]
        self.assertEqual(phases, ["dispatch", "complete"])
        self.assertIn("专家研报正文", progress.await_args_list[1].kwargs["agent_answer"])
        with get_conn() as conn:
            call = conn.execute(
                "SELECT id, status FROM expert_call WHERE user_id = ? AND idempotency_key = ?",
                (user_id, f"mybot:{bot_id}:{run_id}"),
            ).fetchone()
            deliveries = conn.execute(
                "SELECT direction, status FROM mybot_message_delivery "
                "WHERE message_id = ? ORDER BY id",
                (run_id,),
            ).fetchall()
        self.assertIsNotNone(call)
        self.assertEqual(call["status"], "succeeded")
        self.assertEqual(payload["call_id"], call["id"])
        self.assertEqual(
            [(row["direction"], row["status"]) for row in deliveries],
            [("to", "in_progress"), ("from", "received")],
        )

    async def test_insufficient_points_is_not_success(self):
        run_id, bot_id, user_id = _seed_run("帮我做尽调")
        set_points_balance(user_id, 0)
        expert_agent = AsyncMock(side_effect=AssertionError("points gate must not run"))
        progress = AsyncMock(return_value=None)
        with (
            patch(
                "app.mybot_dispatch.compose_dispatch_brief",
                new=AsyncMock(return_value=_brief("帮我做尽调")),
            ),
            patch("app.expert.run_agent", new=expert_agent),
            patch("app.mybot_progress.emit_progress_ack", new=progress),
        ):
            raw = await TOOL_REGISTRY["dispatch_to_expert"].handler(
                {
                    "_surface": "mybot_local",
                    "_user_id": user_id,
                    "_bot_id": bot_id,
                    "_run_id": run_id,
                    "task": "做一次尽调",
                }
            )
        expert_agent.assert_not_called()
        payload = json.loads(raw)
        self.assertFalse(payload["ok"])
        self.assertFalse(payload["dispatched"])
        self.assertEqual(payload["code"], "insufficient_points")
        self.assertNotIn("已派发给", raw)
        self.assertEqual(
            [call.kwargs["phase"] for call in progress.await_args_list],
            ["dispatch"],
        )
        with get_conn() as conn:
            deliveries = conn.execute(
                "SELECT direction, status FROM mybot_message_delivery WHERE message_id = ?",
                (run_id,),
            ).fetchall()
        self.assertEqual(
            [(row["direction"], row["status"]) for row in deliveries],
            [("to", "failed")],
        )

    async def test_unmounted_expert_is_not_success(self):
        run_id, bot_id, user_id = _seed_run("点名麦复", expert_mounted=0)
        set_points_balance(user_id, 10_000)
        expert_agent = AsyncMock(side_effect=AssertionError("unmounted must not run"))
        with (
            patch(
                "app.mybot_dispatch.compose_dispatch_brief",
                new=AsyncMock(return_value=_brief("点名麦复")),
            ),
            patch("app.expert.run_agent", new=expert_agent),
            patch("app.mybot_progress.emit_progress_ack", new=AsyncMock(return_value=None)),
        ):
            raw = await TOOL_REGISTRY["dispatch_to_expert"].handler(
                {
                    "_surface": "mybot_local",
                    "_user_id": user_id,
                    "_bot_id": bot_id,
                    "_run_id": run_id,
                    "task": "请麦复做尽调",
                }
            )
        expert_agent.assert_not_called()
        payload = json.loads(raw)
        self.assertFalse(payload["ok"])
        self.assertFalse(payload["dispatched"])
        self.assertEqual(payload["code"], "expert_not_mounted")
        from app.db import table_columns

        with get_conn() as conn:
            if not table_columns(conn, "mybot_message_delivery"):
                deliveries = []
            else:
                deliveries = conn.execute(
                    "SELECT direction FROM mybot_message_delivery WHERE message_id = ?",
                    (run_id,),
                ).fetchall()
        self.assertEqual(deliveries, [])

    async def test_mocked_facade_gets_run_identity_not_model_call_id(self):
        text = "帮我写研报"
        run_id, bot_id, user_id = _seed_run(text)
        expert = AsyncMock(
            return_value=SimpleNamespace(
                envelope={
                    "call_id": "exp_from_facade",
                    "status": "succeeded",
                    "session_id": "",
                    "answer": {"text": "门面回包"},
                }
            )
        )
        with (
            patch(
                "app.mybot_dispatch.compose_dispatch_brief",
                new=AsyncMock(return_value=_brief(text)),
            ),
            patch("app.expert.create_expert_call", new=expert),
            patch("app.mybot_progress.emit_progress_ack", new=AsyncMock(return_value=None)),
        ):
            raw = await TOOL_REGISTRY["dispatch_to_expert"].handler(
                {
                    "_surface": "mybot_local",
                    "_user_id": user_id,
                    "_bot_id": bot_id,
                    "_run_id": run_id,
                    "task": "写研报",
                    "call_id": "forged",
                }
            )
        expert.assert_awaited_once()
        kwargs = expert.await_args.kwargs
        self.assertEqual(kwargs["user_id"], user_id)
        self.assertEqual(kwargs["bot_id"], bot_id)
        self.assertEqual(kwargs["message_id"], run_id)
        self.assertEqual(kwargs["idempotency_key"], f"mybot:{bot_id}:{run_id}")
        self.assertEqual(kwargs["input_kind"], "text")
        self.assertIn("茅台", kwargs["input_text"])
        self.assertNotIn("call_id", kwargs)
        payload = json.loads(raw)
        self.assertEqual(payload["call_id"], "exp_from_facade")
        self.assertTrue(payload["dispatched"])


if __name__ == "__main__":
    unittest.main()
