# -*- coding: utf-8 -*-
"""mybot L1 分流：日常留本地，深度工作升专家。"""
from __future__ import annotations

import json
import unittest
from unittest.mock import AsyncMock, patch

from app.agent_types import AgentResult
from app.mybot_local import execute_local_turn, resolve_named_symbols
from app.mybot_route import (
    classify_mybot_intent,
    extract_symbols,
    is_quote_remainder_question,
    local_routing_enabled,
    lookup_text_remainder,
)


class ClassifyMybotIntentTests(unittest.TestCase):
    def test_escalation_matrix_local(self):
        cases = (
            ("你好", "identity", "identity"),
            ("你是谁", "identity", "identity"),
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
    async def test_identity_does_not_call_tools(self):
        decision = classify_mybot_intent("你是谁")
        with patch("app.mybot_local.invoke_tool", new=AsyncMock()) as tool:
            answer = await execute_local_turn(
                decision,
                user_id=7,
                bot_id=3,
                text="你是谁",
                persona="只看自选",
                bot_name="盯盘",
            )
        tool.assert_not_called()
        self.assertIn("盯盘", answer)
        self.assertIn("只看自选", answer)
        self.assertIn("专家", answer)

    async def test_quote_invokes_realtime_with_user_context(self):
        decision = classify_mybot_intent("600519 现在多少钱")
        tool = AsyncMock(return_value=json.dumps({"ok": True, "price": 1400}))
        with patch("app.mybot_local.invoke_tool", new=tool):
            answer = await execute_local_turn(
                decision, user_id=15, bot_id=2, text="600519 现在多少钱"
            )
        tool.assert_awaited_once()
        name, args = tool.await_args.args[:2]
        self.assertEqual(name, "quote_a_realtime")
        self.assertEqual(args["symbol"], "600519")
        self.assertEqual(tool.await_args.kwargs["context"]["user_id"], 15)
        self.assertEqual(tool.await_args.kwargs["context"]["surface"], "mybot_local")
        self.assertIn("行情", answer)
        self.assertNotIn("```json", answer)
        self.assertIn("1400", answer)

    async def test_quote_items_are_spoken_not_dumped(self):
        decision = classify_mybot_intent("600519")
        payload = {
            "source": "/api/v1/realtime/quotes",
            "items": [
                {
                    "symbol": "sh600519",
                    "name": "贵州茅台",
                    "last": 1680.5,
                    "change_percent": 1.25,
                }
            ],
        }
        tool = AsyncMock(return_value=json.dumps(payload, ensure_ascii=False))
        with patch("app.mybot_local.invoke_tool", new=tool):
            answer = await execute_local_turn(
                decision, user_id=1, bot_id=1, text="600519"
            )
        self.assertIn("贵州茅台", answer)
        self.assertIn("1680.5", answer)
        self.assertIn("+1.25%", answer)
        self.assertNotIn("```json", answer)

    async def test_holdings_uses_myfunds_quotes(self):
        decision = classify_mybot_intent("看仓位")
        payload = {
            "ok": True,
            "count": 1,
            "summary": {"market_value_cny": 1000, "pnl_cny": 12, "today_pnl_cny": 1},
            "items": [{"symbol": "600519", "name": "贵州茅台", "price": 1400}],
        }
        tool = AsyncMock(return_value=json.dumps(payload, ensure_ascii=False))
        with patch("app.mybot_local.invoke_tool", new=tool):
            answer = await execute_local_turn(
                decision, user_id=15, bot_id=2, text="看仓位"
            )
        self.assertEqual(tool.await_args.args[0], "myfunds_quotes")
        self.assertIn("600519", answer)
        self.assertIn("持仓", answer)

    async def test_named_quote_uses_alias_without_expert(self):
        decision = classify_mybot_intent("茅台现在多少钱")
        self.assertEqual(decision.destination, "local")
        symbols, market = await resolve_named_symbols("茅台现在多少钱")
        self.assertEqual(symbols, ["600519"])
        self.assertEqual(market, "a")

    async def test_quote_without_symbol_asks_locally(self):
        decision = classify_mybot_intent("查一下行情")
        tool = AsyncMock(return_value="不应调用")
        with patch("app.mybot_local.invoke_tool", new=tool):
            answer = await execute_local_turn(
                decision, user_id=1, bot_id=1, text="查一下行情"
            )
        tool.assert_not_called()
        self.assertIn("600519", answer)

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
                tool = AsyncMock(
                    side_effect=AssertionError("semi-analysis must not format quote")
                )
                light = AsyncMock(
                    return_value=AgentResult(answer="短线偏震荡，要研报可以说请专家。")
                )
                with (
                    patch("app.mybot_local.invoke_tool", new=tool),
                    patch("app.agent_runtime.run_agent", new=light),
                ):
                    answer = await execute_local_turn(
                        decision, user_id=9, bot_id=4, text=text
                    )
                tool.assert_not_called()
                light.assert_awaited_once()
                self.assertEqual(light.await_args.kwargs["max_iter"], 2)
                self.assertEqual(light.await_args.kwargs["context"]["surface"], "mybot_local")
                self.assertIn("短线偏震荡", answer)

    async def test_unclassified_uses_light_chat_not_expert_tools(self):
        decision = classify_mybot_intent("再看一眼")
        self.assertEqual(decision.destination, "local")
        self.assertEqual(decision.intent, "chat")
        tool = AsyncMock(side_effect=AssertionError("chat should use light loop"))
        light = AsyncMock(return_value=AgentResult(answer="还是那几只，没有新变化。"))
        with (
            patch("app.mybot_local.invoke_tool", new=tool),
            patch("app.agent_runtime.run_agent", new=light),
        ):
            answer = await execute_local_turn(
                decision,
                user_id=9,
                bot_id=4,
                text="再看一眼",
                persona="只看自选",
                bot_name="盯盘",
            )
        tool.assert_not_called()
        light.assert_awaited_once()
        kwargs = light.await_args.kwargs
        self.assertEqual(kwargs["max_iter"], 2)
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
            ],
        )
        self.assertEqual(kwargs["context"]["surface"], "mybot_local")
        self.assertEqual(kwargs["context"]["user_id"], 9)
        self.assertIn("没有新变化", answer)

    async def test_light_chat_failure_stays_local(self):
        decision = classify_mybot_intent("今天天气怎么样")
        light = AsyncMock(side_effect=RuntimeError("provider down"))
        with patch("app.agent_runtime.run_agent", new=light):
            answer = await execute_local_turn(
                decision, user_id=1, bot_id=1, text="今天天气怎么样"
            )
        self.assertIn("行情", answer)
        self.assertIn("专家", answer)


if __name__ == "__main__":
    unittest.main()
