# -*- coding: utf-8 -*-
"""mybot 本地回合：标的解析和 execute_local_turn。"""
from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

from app.agent_types import AgentResult
from app.mybot_local import (
    bot_chat_tool_allowlist,
    execute_local_turn,
    resolve_named_symbols,
)
from app.db import init_db
from app.mybot_route import extract_symbols, local_decision


class ExtractSymbolsTests(unittest.TestCase):
    def test_extract_symbols(self):
        self.assertEqual(extract_symbols("看看 600519.SH"), (("600519",), "a"))
        self.assertEqual(extract_symbols("港股 00700.HK"), (("00700",), "hk"))
        self.assertEqual(extract_symbols("09880"), (("09880",), "hk"))
        self.assertEqual(extract_symbols("看看 09880"), (("09880",), "hk"))
        self.assertEqual(extract_symbols("usAAPL 现价"), (("AAPL",), "us"))
        self.assertEqual(extract_symbols("没有代码"), ((), None))


class ExecuteLocalTurnTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def _assert_light_runtime(self, light, *, user_id: int, symbols=None):
        light.assert_awaited()
        kwargs = light.await_args.kwargs
        self.assertEqual(kwargs["role"], "invest")
        self.assertEqual(kwargs["max_iter"], 150)
        self.assertEqual(kwargs["context"]["surface"], "mybot_local")
        self.assertTrue(kwargs["context"]["_accept_short_final"])
        self.assertEqual(kwargs["context"]["user_id"], user_id)
        self.assertEqual(
            kwargs["tools_allowlist"],
            bot_chat_tool_allowlist(allow_task_writes=True),
        )
        if symbols is not None:
            self.assertEqual(kwargs["symbols"], symbols)

    async def test_identity_uses_light_chat(self):
        decision = local_decision("你是谁")
        self.assertEqual(decision.destination, "local")
        self.assertEqual(decision.intent, "chat")
        light = AsyncMock(return_value=AgentResult(answer="我是盯盘，只看自选。"))
        with patch("app.agent_runtime.run_agent", new=light):
            answer = await execute_local_turn(
                decision,
                user_id=7,
                bot_id=3,
                text="你是谁",
                persona="只看自选",
                bot_name="盯盘",
            )
        self._assert_light_runtime(light, user_id=7)
        self.assertIn("人设：只看自选", light.await_args.kwargs["system_extra"])
        self.assertIn("盯盘", answer)
        self.assertNotIn("日常查行情、日线、持仓和自选我直接办", answer)

    async def test_quote_uses_light_chat_not_formatter(self):
        decision = local_decision("600519 现在多少钱")
        light = AsyncMock(return_value=AgentResult(answer="600519 现价 1400。"))
        with patch("app.agent_runtime.run_agent", new=light):
            answer = await execute_local_turn(
                decision, user_id=15, bot_id=2, text="600519 现在多少钱"
            )
        self._assert_light_runtime(light, user_id=15, symbols=["600519"])
        self.assertIn("1400", answer)
        self.assertNotIn("行情\n", answer)

    async def test_bare_symbol_uses_light_chat(self):
        decision = local_decision("600519")
        light = AsyncMock(
            return_value=AgentResult(answer="贵州茅台 1680.5，+1.25%。")
        )
        with patch("app.agent_runtime.run_agent", new=light):
            answer = await execute_local_turn(
                decision, user_id=1, bot_id=1, text="600519"
            )
        self._assert_light_runtime(light, user_id=1, symbols=["600519"])
        self.assertIn("贵州茅台", answer)
        self.assertNotIn("行情\n", answer)

    async def test_holdings_uses_light_chat(self):
        decision = local_decision("看仓位")
        light = AsyncMock(
            return_value=AgentResult(answer="持仓 1 条：600519 贵州茅台 1400。")
        )
        with patch("app.agent_runtime.run_agent", new=light):
            answer = await execute_local_turn(
                decision, user_id=15, bot_id=2, text="看仓位"
            )
        self._assert_light_runtime(light, user_id=15)
        self.assertIn("600519", answer)

    async def test_watchlist_uses_light_chat(self):
        decision = local_decision("我的自选")
        light = AsyncMock(return_value=AgentResult(answer="自选里有 600519。"))
        with patch("app.agent_runtime.run_agent", new=light):
            answer = await execute_local_turn(
                decision, user_id=4, bot_id=1, text="我的自选"
            )
        self._assert_light_runtime(light, user_id=4)
        self.assertIn("600519", answer)

    async def test_named_quote_uses_alias_without_expert(self):
        decision = local_decision("茅台现在多少钱")
        self.assertEqual(decision.destination, "local")
        symbols, market = await resolve_named_symbols("茅台现在多少钱")
        self.assertEqual(symbols, ["600519"])
        self.assertEqual(market, "a")
        light = AsyncMock(return_value=AgentResult(answer="茅台现价已查到。"))
        with patch("app.agent_runtime.run_agent", new=light):
            await execute_local_turn(
                decision, user_id=2, bot_id=1, text="茅台现在多少钱"
            )
        self._assert_light_runtime(light, user_id=2, symbols=["600519"])

    async def test_quote_without_symbol_still_uses_light_chat(self):
        decision = local_decision("查一下行情")
        light = AsyncMock(return_value=AgentResult(answer="告诉我代码就能查。"))
        with patch("app.agent_runtime.run_agent", new=light):
            answer = await execute_local_turn(
                decision, user_id=1, bot_id=1, text="查一下行情"
            )
        self._assert_light_runtime(light, user_id=1)
        self.assertIn("代码", answer)

    async def test_symbol_plus_question_uses_light_chat_not_quote_card(self):
        cases = (
            "600570 的趋势怎样",
            "600570 怎么看",
            "上证怎么看",
            "创业板指趋势",
        )
        for text in cases:
            with self.subTest(text=text):
                decision = local_decision(text)
                self.assertEqual(decision.destination, "local", text)
                self.assertEqual(decision.intent, "chat", text)
                light = AsyncMock(
                    return_value=AgentResult(answer="短线偏震荡，要研报可以说请专家。")
                )
                with patch("app.agent_runtime.run_agent", new=light):
                    answer = await execute_local_turn(
                        decision, user_id=9, bot_id=4, text=text
                    )
                self._assert_light_runtime(light, user_id=9)
                self.assertIn("短线偏震荡", answer)

    async def test_unclassified_uses_light_chat_not_expert_tools(self):
        decision = local_decision("再看一眼")
        self.assertEqual(decision.destination, "local")
        self.assertEqual(decision.intent, "chat")
        light = AsyncMock(return_value=AgentResult(answer="还是那几只，没有新变化。"))
        with patch("app.agent_runtime.run_agent", new=light):
            answer = await execute_local_turn(
                decision,
                user_id=9,
                bot_id=4,
                text="再看一眼",
                persona="只看自选",
                bot_name="盯盘",
            )
        self._assert_light_runtime(light, user_id=9)
        self.assertIn("没有新变化", answer)

    async def test_light_chat_failure_surfaces_error(self):
        decision = local_decision("今天天气怎么样")
        light = AsyncMock(side_effect=RuntimeError("provider down"))
        with (
            patch("app.agent_runtime.run_agent", new=light),
            self.assertRaises(RuntimeError) as ctx,
        ):
            await execute_local_turn(
                decision, user_id=1, bot_id=1, text="今天天气怎么样"
            )
        self.assertIn("provider down", str(ctx.exception))

    async def test_light_chat_empty_answer_surfaces_result_error(self):
        decision = local_decision("你好")
        light = AsyncMock(return_value=AgentResult(answer="", error="gate denied"))
        with (
            patch("app.agent_runtime.run_agent", new=light),
            self.assertRaises(RuntimeError) as ctx,
        ):
            await execute_local_turn(decision, user_id=1, bot_id=1, text="你好")
        self.assertIn("gate denied", str(ctx.exception))

    async def test_light_allowlist_exposes_agim_now(self):
        """本地短答能读当前时钟；相对延迟由模型换算成绝对钟点或一次性 cron。"""
        decision = local_decision("现在几点")
        self.assertEqual(decision.destination, "local")
        light = AsyncMock(return_value=AgentResult(answer="现在是 10:51。"))
        with patch("app.agent_runtime.run_agent", new=light):
            await execute_local_turn(
                decision, user_id=9, bot_id=1, text="现在几点"
            )
        self._assert_light_runtime(light, user_id=9)
        allow = light.await_args.kwargs["tools_allowlist"]
        self.assertIn("agim_now", allow)
        self.assertIn("create_bot_schedule", allow)
        extra = light.await_args.kwargs["system_extra"]
        self.assertIn("agim_now", extra)
        self.assertIn("没有时钟", extra)
        self.assertIn("plan=once", extra)
        self.assertIn("五段 cron", extra)


if __name__ == "__main__":
    unittest.main()
