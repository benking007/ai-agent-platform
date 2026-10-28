# -*- coding: utf-8 -*-
"""mybot L1 分流：日常留本地，深度工作升专家。"""
from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

from app.agent_types import AgentResult
from app.mybot_local import execute_local_turn, resolve_named_symbols
from app.db import init_db
from app.mybot_route import (
    classify_mybot_intent,
    extract_symbols,
    is_quote_remainder_question,
    local_routing_enabled,
    lookup_text_remainder,
)
from app.mybot_route_dicts import invalidate_route_dict_cache


class ClassifyMybotIntentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        invalidate_route_dict_cache()
    def test_escalation_matrix_local(self):
        cases = (
            ("你好", "chat", "unclassified"),
            ("你是谁", "chat", "unclassified"),
            ("看仓位", "holdings", "holdings"),
            ("我的持仓怎么样", "holdings", "holdings"),
            ("持仓分析一下风险", "holdings", "holdings"),
            ("自选股", "watchlist", "watchlist"),
            ("我的自选", "watchlist", "watchlist"),
            ("600519 现在多少钱", "quote", "quote"),
            ("600570 现在多少钱", "quote", "quote"),
            ("600570 行情", "quote", "quote"),
            ("茅台现在多少钱", "quote", "quote"),
            ("查一下行情", "quote", "quote"),
            ("00700 行情", "quote", "quote"),
            ("usAAPL 现价", "quote", "quote"),
            ("大盘行情", "quote", "quote"),
            ("600519", "quote", "bare_symbol"),
            ("600570", "quote", "bare_symbol"),
            ("上证", "quote", "quote"),
            ("创业板指", "quote", "quote"),
            ("看一下 600519 日线", "kline", "kline"),
            ("600519 估值", "daily_basic", "daily_basic"),
            ("再看一眼", "chat", "unclassified"),
            ("谢谢", "chat", "unclassified"),
            ("今天有公告吗", "chat", "unclassified"),
            ("茅台今天怎么走", "chat", "unclassified"),
            ("茅台值不值得买", "chat", "unclassified"),
            ("对比茅台和五粮液的基本面", "chat", "unclassified"),
            ("600570 的趋势怎样", "chat", "unclassified"),
            ("600570 怎么看", "chat", "unclassified"),
            ("600519 今天怎么走", "chat", "unclassified"),
            ("上证怎么看", "chat", "unclassified"),
            ("创业板指趋势", "chat", "unclassified"),
        )
        for text, intent, reason in cases:
            with self.subTest(text=text):
                decision = classify_mybot_intent(text)
                self.assertEqual(decision.destination, "local", text)
                self.assertEqual(decision.intent, intent, text)
                self.assertEqual(decision.reason, reason, text)

    def test_escalation_matrix_expert(self):
        cases = (
            ("深度分析一下茅台基本面", "explicit_expert"),
            ("深度分析 600570", "explicit_expert"),
            ("帮我写一份茅台研报", "explicit_expert"),
            ("帮我写一份深度研报", "explicit_expert"),
            ("请专家看看", "explicit_expert"),
            ("复盘本周操作", "deep_work"),
            ("帮我选股", "deep_work"),
            ("帮我做一个自动化策略", "deep_work"),
            ("帮我做一个策略", "deep_work"),
            ("帮我做一个因子", "deep_work"),
            ("帮我盯着贵州茅台，跌破1300提醒我", "deep_work"),
            ("AAPL 日线", "kline_us_unsupported"),
        )
        for text, reason in cases:
            with self.subTest(text=text):
                decision = classify_mybot_intent(text)
                self.assertEqual(decision.destination, "expert", text)
                self.assertEqual(decision.reason, reason, text)

    def test_long_text_escalates(self):
        text = "请从估值、行业、财务和资金面把茅台讲清楚。" + ("补充。" * 80)
        decision = classify_mybot_intent(text)
        self.assertEqual(decision.destination, "expert")
        self.assertEqual(decision.reason, "long_text")

    def test_extract_symbols(self):
        self.assertEqual(extract_symbols("看看 600519.SH"), (("600519",), "a"))
        self.assertEqual(extract_symbols("港股 00700.HK"), (("00700",), "hk"))
        self.assertEqual(extract_symbols("09880"), (("09880",), "hk"))
        self.assertEqual(extract_symbols("看看 09880"), (("09880",), "hk"))
        self.assertEqual(extract_symbols("usAAPL 现价"), (("AAPL",), "us"))
        self.assertEqual(extract_symbols("没有代码"), ((), None))

    def test_remainder_after_codes_is_structural(self):
        self.assertEqual(lookup_text_remainder("600570"), "")
        self.assertEqual(lookup_text_remainder("600570。"), "")
        self.assertEqual(lookup_text_remainder("600570 的趋势怎样"), "的趋势怎样")
        self.assertEqual(lookup_text_remainder("上证怎么看", extra_tokens=("上证",)), "怎么看")
        self.assertTrue(is_quote_remainder_question("600570 的趋势怎样"))
        self.assertTrue(is_quote_remainder_question("上证怎么看"))
        self.assertFalse(is_quote_remainder_question("600570"))
        self.assertFalse(is_quote_remainder_question("600570 现在多少钱"))
        self.assertFalse(is_quote_remainder_question("大盘行情"))
        self.assertFalse(is_quote_remainder_question("再看一眼"))


class LocalRoutingFlagTests(unittest.TestCase):
    def test_default_on(self):
        with patch.dict("os.environ", {}, clear=False):
            import os

            os.environ.pop("MYFUND_MYBOT_LOCAL_ROUTING", None)
            self.assertTrue(local_routing_enabled())

    def test_opt_out(self):
        with patch.dict("os.environ", {"MYFUND_MYBOT_LOCAL_ROUTING": "0"}):
            self.assertFalse(local_routing_enabled())


class ExecuteLocalTurnTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        invalidate_route_dict_cache()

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
            [
                "quote_a_realtime",
                "quote_hk_realtime",
                "quote_us_realtime",
                "quote_index_realtime",
                "kline_a_daily",
                "kline_hk_daily",
                "stock_daily_basic",
                "myfunds_quotes",
                "watchlist_list",
                "agim_now",
                "create_bot_schedule",
                "create_bot_price_alert",
                "suggest_price_alert_migration",
                "migrate_prompt_price_watch",
                "dispatch_to_expert",
                "send_to_bot",
            ],
        )
        if symbols is not None:
            self.assertEqual(kwargs["symbols"], symbols)

    async def test_identity_uses_light_chat(self):
        decision = classify_mybot_intent("你是谁")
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
        decision = classify_mybot_intent("600519 现在多少钱")
        light = AsyncMock(return_value=AgentResult(answer="600519 现价 1400。"))
        with patch("app.agent_runtime.run_agent", new=light):
            answer = await execute_local_turn(
                decision, user_id=15, bot_id=2, text="600519 现在多少钱"
            )
        self._assert_light_runtime(light, user_id=15, symbols=["600519"])
        self.assertIn("1400", answer)
        self.assertNotIn("行情\n", answer)

    async def test_bare_symbol_uses_light_chat(self):
        decision = classify_mybot_intent("600519")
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
        decision = classify_mybot_intent("看仓位")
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
        decision = classify_mybot_intent("我的自选")
        light = AsyncMock(return_value=AgentResult(answer="自选里有 600519。"))
        with patch("app.agent_runtime.run_agent", new=light):
            answer = await execute_local_turn(
                decision, user_id=4, bot_id=1, text="我的自选"
            )
        self._assert_light_runtime(light, user_id=4)
        self.assertIn("600519", answer)

    async def test_named_quote_uses_alias_without_expert(self):
        decision = classify_mybot_intent("茅台现在多少钱")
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
        decision = classify_mybot_intent("查一下行情")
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
                decision = classify_mybot_intent(text)
                self.assertEqual(decision.destination, "local", text)
                self.assertEqual(decision.intent, "chat", text)
                self.assertEqual(decision.reason, "unclassified", text)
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
        decision = classify_mybot_intent("再看一眼")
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
        decision = classify_mybot_intent("今天天气怎么样")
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
        decision = classify_mybot_intent("你好")
        light = AsyncMock(return_value=AgentResult(answer="", error="gate denied"))
        with (
            patch("app.agent_runtime.run_agent", new=light),
            self.assertRaises(RuntimeError) as ctx,
        ):
            await execute_local_turn(decision, user_id=1, bot_id=1, text="你好")
        self.assertIn("gate denied", str(ctx.exception))

    async def test_light_allowlist_exposes_agim_now(self):
        """本地短答能读当前时钟；相对延迟由模型换算成绝对钟点或一次性 cron。"""
        decision = classify_mybot_intent("现在几点")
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
