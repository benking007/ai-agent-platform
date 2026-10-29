# -*- coding: utf-8 -*-
"""确定性工具去重注入 + 连续相同工具序列循环护栏。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ["DB_PATH"] = _db.name
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from app.agent_runtime import (  # noqa: E402
    DEDUP_PLACEHOLDER,
    DEDUP_TOOLS,
    EMPTY_RESULT_STREAK,
    LOOP_GUARD_ANSWER,
    LOOP_GUARD_FINISH_REASON,
    LOOP_GUARD_STREAK,
    WRAPUP_INSTRUCTION,
    _normalize_tool_params,
    run_agent,
)


def _usage(prompt: int = 10, completion: int = 4) -> dict:
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": prompt + completion,
        "input_tokens": prompt,
        "output_tokens": completion,
    }


def _tool_resp(name: str, args: str = "{}", content: str = "先查数据", call_id: str = "call_1"):
    return {
        "content": content,
        "usage": _usage(),
        "finish_reason": "tool_calls",
        "tool_calls": [
            {
                "id": call_id,
                "type": "function",
                "function": {"name": name, "arguments": args},
            }
        ],
        "model": "fake",
        "key": "pro",
    }


def _answer_resp(text: str = "终答"):
    return {
        "content": text,
        "usage": _usage(8, 3),
        "finish_reason": "stop",
        "tool_calls": None,
        "model": "fake",
        "key": "pro",
    }


GUIDE_FULL = "GUIDE-FULL-" + ("X" * 24000)
WATCH_FULL = "WATCH-FULL-" + ("Y" * 4000)


def _tool_contents(messages: list) -> list[str]:
    return [str(m.get("content") or "") for m in messages if m.get("role") == "tool"]


class TestDedupToolConstants(unittest.TestCase):
    def test_dedup_set_covers_deterministic_and_excludes_realtime(self):
        expected = {
            "watchlist_funds",
            "watchlist_list",
            "watchlist_groups",
            "myfunds_list",
            "myfunds_summary",
            "myfunds_quotes",
            "load_analysis_guide",
            "ifund_detail",
            "ifund_holdings",
            "ifund_list",
            "fund_basic",
            "fund_portfolio",
        }
        self.assertEqual(set(DEDUP_TOOLS), expected)
        for name in (
            "quote_a_realtime",
            "quote_hk_realtime",
            "quote_us_realtime",
            "quote_index_realtime",
            "quote_precious_metals",
            "kline_a_daily",
            "kline_hk_daily",
            "web_search",
            "web_fetch",
            "web_quote",
            "news",
            "moneyflow",
            "research",
            "announcements",
            "stock_dossier",
            "ifund_trade_dates_latest",
            "ifund_health",
            "fund_nav",
            "ifund_nav",
        ):
            self.assertNotIn(name, DEDUP_TOOLS, name)
        self.assertEqual(LOOP_GUARD_STREAK, 3)

    def test_normalize_params_sorts_and_falls_back(self):
        self.assertEqual(
            _normalize_tool_params({"b": 1, "a": 2}),
            _normalize_tool_params({"a": 2, "b": 1}),
        )
        self.assertEqual(_normalize_tool_params({"guide": "fund"}), '{"guide": "fund"}')

        class Boom:
            def __str__(self) -> str:
                return "boom-obj"

        self.assertEqual(_normalize_tool_params(Boom()), "boom-obj")


class TestDedupAndLoopGuard(unittest.IsolatedAsyncioTestCase):
    async def _run(self, queue, handler, **kwargs):
        captured = []

        async def fake_chat(_backend_key, messages, **_kwargs):
            captured.append([dict(m) for m in messages])
            if not queue:
                self.fail("chat_completion 调用次数超过预期")
            return queue.pop(0)

        defaults = {
            "role": "executor",
            "max_iter": 12,
        }
        defaults.update(kwargs)
        with (
            patch("app.agent_runtime.chat_completion", side_effect=fake_chat),
            patch("app.agent_runtime._run_handler", side_effect=handler),
        ):
            result = await run_agent("pro", "分析自选基金", **defaults)
        return result, captured

    async def test_load_analysis_guide_second_call_is_placeholder(self):
        queue = [
            _tool_resp("load_analysis_guide", '{"guide":"fund"}', "第一轮", "g1"),
            _tool_resp("load_analysis_guide", '{"guide":"fund"}', "第二轮", "g2"),
            _answer_resp("## 结论\n按框架写完。"),
        ]

        async def handler(name, arguments, allowlist, context=None):
            self.assertEqual(name, "load_analysis_guide")
            return GUIDE_FULL, "📚"

        result, captured = await self._run(
            queue, handler, tools_allowlist=["load_analysis_guide"]
        )
        self.assertIsNone(result.error)
        self.assertEqual(result.answer, "## 结论\n按框架写完。")
        self.assertEqual(len(captured), 3)
        first_tools = _tool_contents(captured[1])
        second_tools = _tool_contents(captured[2])
        self.assertEqual(first_tools, [GUIDE_FULL])
        self.assertEqual(len(second_tools), 2)
        self.assertEqual(second_tools[0], GUIDE_FULL)
        self.assertEqual(second_tools[1], DEDUP_PLACEHOLDER)
        self.assertNotEqual(second_tools[1], GUIDE_FULL)
        self.assertLess(len(second_tools[1]), 200)

    async def test_watchlist_funds_same_args_placeholder(self):
        args = '{"user_id":15}'
        queue = [
            _tool_resp("watchlist_funds", args, "取自选", "w1"),
            _tool_resp("watchlist_funds", args, "再取自选", "w2"),
            _answer_resp("## 结论\n自选已齐。"),
        ]

        async def handler(name, arguments, allowlist, context=None):
            return WATCH_FULL, "📋"

        result, captured = await self._run(
            queue, handler, tools_allowlist=["watchlist_funds"]
        )
        self.assertIsNone(result.error)
        tools = _tool_contents(captured[2])
        self.assertEqual(tools[0], WATCH_FULL)
        self.assertEqual(tools[1], DEDUP_PLACEHOLDER)

    async def test_quote_a_realtime_not_deduped(self):
        args = '{"symbol":"600519"}'
        n = {"i": 0}

        async def handler(name, arguments, allowlist, context=None):
            self.assertEqual(name, "quote_a_realtime")
            n["i"] += 1
            return f"QUOTE-LIVE-{n['i']}", "📈"

        queue = [
            _tool_resp("quote_a_realtime", args, "查盘", "q1"),
            _tool_resp("quote_a_realtime", args, "再查盘", "q2"),
            _answer_resp("## 结论\n行情已更新。"),
        ]
        result, captured = await self._run(
            queue, handler, tools_allowlist=["quote_a_realtime"]
        )
        self.assertIsNone(result.error)
        tools = _tool_contents(captured[2])
        self.assertEqual(tools, ["QUOTE-LIVE-1", "QUOTE-LIVE-2"])
        self.assertNotIn(DEDUP_PLACEHOLDER, tools)
        self.assertEqual(n["i"], 2)

    async def test_identical_rounds_trigger_loop_guard(self):
        calls = {"n": 0}

        async def always_same(_backend_key, _messages, **_kwargs):
            calls["n"] += 1
            if calls["n"] > 8:
                self.fail("循环护栏未触发")
            return _tool_resp(
                "load_analysis_guide",
                '{"guide":"fund"}',
                "还要再查",
                f"loop_{calls['n']}",
            )

        async def handler(name, arguments, allowlist, context=None):
            return GUIDE_FULL, "📚"

        with (
            patch("app.agent_runtime.chat_completion", side_effect=always_same),
            patch("app.agent_runtime._run_handler", side_effect=handler),
        ):
            result = await run_agent(
                "pro",
                "穿透分析自选",
                role="executor",
                max_iter=100,
                tools_allowlist=["load_analysis_guide"],
            )

        self.assertIsNone(result.error)
        self.assertEqual(result.finish_reason, LOOP_GUARD_FINISH_REASON)
        self.assertEqual(result.finish_reason, "loop_guard")
        self.assertEqual(result.answer, LOOP_GUARD_ANSWER)
        self.assertIn("提前结束", result.answer)
        # 软收尾：首次触发注入收尾指令，agent 仍不听话才第二轮硬停 → 共 4 次 chat 调用
        self.assertEqual(calls["n"], LOOP_GUARD_STREAK + 1)
        self.assertEqual(result.events[-1].kind, "answer")
        self.assertEqual(len([e for e in result.events if e.kind == "tool"]), 2)

    async def test_wrapup_instruction_lets_agent_finish(self):
        """首次 loop_guard 注入收尾指令后，agent 基于已有数据正常收尾（不硬停）。"""
        calls = {"n": 0}

        async def chat_side_effect(_backend_key, messages, **_kwargs):
            calls["n"] += 1
            if calls["n"] <= LOOP_GUARD_STREAK:
                return _tool_resp(
                    "load_analysis_guide",
                    '{"guide":"fund"}',
                    "还要再查",
                    f"soft_{calls['n']}",
                )
            # 第 4 轮：agent 听从收尾指令，直接产出结论
            return _answer_resp("已获取科创50与宏观数据。结论：科技板块震荡筑底，数据源行情接口不可用，建议明日盘后复核。")

        async def handler(name, arguments, allowlist, context=None):
            return GUIDE_FULL, "📚"

        with (
            patch("app.agent_runtime.chat_completion", side_effect=chat_side_effect),
            patch("app.agent_runtime._run_handler", side_effect=handler),
        ):
            result = await run_agent(
                "pro",
                "穿透分析自选",
                role="executor",
                max_iter=100,
                tools_allowlist=["load_analysis_guide"],
            )

        self.assertIsNone(result.error)
        self.assertNotEqual(result.finish_reason, LOOP_GUARD_FINISH_REASON)
        self.assertIn("筑底", result.answer)
        self.assertEqual(calls["n"], LOOP_GUARD_STREAK + 1)

    async def test_upstream_down_streak_triggers_wrapup(self):
        """fin-data 上游不可达连续 3 轮 → 软收尾注入 → agent 收尾而非硬停。"""
        calls = {"n": 0}

        async def chat_side_effect(_backend_key, messages, **_kwargs):
            calls["n"] += 1
            if calls["n"] <= LOOP_GUARD_STREAK:
                return _tool_resp(
                    "quote_a_realtime",
                    '{"symbol":"600519"}',
                    "查行情",
                    f"up_{calls['n']}",
                )
            return _answer_resp("行情源不可用，基于宏观数据给出定性判断：科技板块处于筑底区间。")

        async def handler(name, arguments, allowlist, context=None):
            return "fin-data 上游不可达: All connection attempts failed", "📈"

        with (
            patch("app.agent_runtime.chat_completion", side_effect=chat_side_effect),
            patch("app.agent_runtime._run_handler", side_effect=handler),
        ):
            result = await run_agent(
                "pro",
                "分析科技行业",
                role="executor",
                max_iter=20,
                tools_allowlist=["quote_a_realtime"],
            )

        self.assertIsNone(result.error)
        self.assertNotEqual(result.finish_reason, LOOP_GUARD_FINISH_REASON)
        self.assertIn("筑底", result.answer)
        self.assertEqual(calls["n"], LOOP_GUARD_STREAK + 1)

    async def test_empty_search_results_not_blocked_by_signature_guard(self):
        """换词搜索连续返回「未找到搜索结果」（正常业务）不被 3 轮签名护栏拦截；
        EMPTY_RESULT_STREAK 轮全空后才软收尾，且 agent 可正常收尾产出分析。"""
        calls = {"n": 0}

        async def chat_side_effect(_backend_key, messages, **_kwargs):
            calls["n"] += 1
            if calls["n"] <= EMPTY_RESULT_STREAK:
                return _tool_resp(
                    "web_search",
                    '{"query":"科技行业筑底信号"}',
                    "再换个词搜",
                    f"empty_{calls['n']}",
                )
            return _answer_resp("多次搜索未命中，基于已获取宏观数据判断：科技板块处于筑底区间，建议明日盘后复核。")

        async def handler(name, arguments, allowlist, context=None):
            return "未找到搜索结果", "🌐"

        with (
            patch("app.agent_runtime.chat_completion", side_effect=chat_side_effect),
            patch("app.agent_runtime._run_handler", side_effect=handler),
        ):
            result = await run_agent(
                "pro",
                "分析科技行业筑底",
                role="executor",
                max_iter=20,
                tools_allowlist=["web_search"],
            )

        self.assertIsNone(result.error)
        self.assertNotEqual(result.finish_reason, LOOP_GUARD_FINISH_REASON)
        self.assertIn("筑底", result.answer)
        # 8 轮空结果 + 1 轮收尾 = 9 次 chat 调用；未被 3 轮签名护栏提前拦截
        self.assertEqual(calls["n"], EMPTY_RESULT_STREAK + 1)

    async def test_empty_result_round_does_not_reset_normal_signature_streak(self):
        """空结果轮不污染正常签名：连续 2 轮相同非空结果 + 1 轮空结果 + 1 轮相同非空结果
        → identical_streak 在空结果轮被重置，不触发护栏（正常探索不受影响）。"""
        calls = {"n": 0}

        async def chat_side_effect(_backend_key, messages, **_kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                return _tool_resp("quote_a_realtime", '{"symbol":"600519"}', "第一轮", "s1")
            if calls["n"] == 2:
                return _tool_resp("quote_a_realtime", '{"symbol":"600519"}', "第二轮", "s2")
            if calls["n"] == 3:
                return _tool_resp("web_search", '{"query":"x"}', "搜索", "s3")
            if calls["n"] == 4:
                return _tool_resp("quote_a_realtime", '{"symbol":"600519"}', "第四轮", "s4")
            return _answer_resp("## 结论\n分析完成。")

        async def handler(name, arguments, allowlist, context=None):
            if name == "web_search":
                return "未找到搜索结果", "🌐"
            return "QUOTE-600519-42.5", "📈"

        with (
            patch("app.agent_runtime.chat_completion", side_effect=chat_side_effect),
            patch("app.agent_runtime._run_handler", side_effect=handler),
        ):
            result = await run_agent(
                "pro",
                "分析个股",
                role="executor",
                max_iter=10,
                tools_allowlist=["quote_a_realtime", "web_search"],
            )

        self.assertIsNone(result.error)
        self.assertEqual(result.answer, "## 结论\n分析完成。")

    async def test_normal_single_round_unaffected(self):
        queue = [
            _tool_resp("load_analysis_guide", '{"guide":"fund"}', "先读框架", "n1"),
            _answer_resp("## 结论\n按框架分析完毕。"),
        ]

        async def handler(name, arguments, allowlist, context=None):
            return GUIDE_FULL, "📚"

        result, captured = await self._run(
            queue, handler, tools_allowlist=["load_analysis_guide"]
        )
        self.assertIsNone(result.error)
        self.assertEqual(result.answer, "## 结论\n按框架分析完毕。")
        self.assertEqual(result.finish_reason, "stop")
        self.assertEqual(result.tool_calls, ["load_analysis_guide"])
        self.assertEqual(_tool_contents(captured[1]), [GUIDE_FULL])
        kinds = [e.kind for e in result.events]
        self.assertEqual(kinds, ["thinking", "tool", "thinking", "answer"])

    async def test_quote_same_args_different_results_not_loop_guard(self):
        args = '{"symbol":"600519"}'
        n = {"i": 0}

        async def always_quote(_backend_key, _messages, **_kwargs):
            n["i"] += 1
            if n["i"] > 4:
                return _answer_resp("## 结论\n行情三轮不同。")
            return _tool_resp("quote_a_realtime", args, "查盘", f"q{n['i']}")

        async def handler(name, arguments, allowlist, context=None):
            return f"QUOTE-LIVE-{n['i']}", "📈"

        with (
            patch("app.agent_runtime.chat_completion", side_effect=always_quote),
            patch("app.agent_runtime._run_handler", side_effect=handler),
        ):
            result = await run_agent(
                "pro",
                "茅台现价",
                role="executor",
                max_iter=12,
                tools_allowlist=["quote_a_realtime"],
            )
        self.assertIsNone(result.error)
        self.assertNotEqual(result.finish_reason, LOOP_GUARD_FINISH_REASON)
        self.assertEqual(result.answer, "## 结论\n行情三轮不同。")
        self.assertGreaterEqual(n["i"], 4)


if __name__ == "__main__":
    unittest.main()
