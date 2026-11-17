# -*- coding: utf-8 -*-
"""分析框架以软指引常驻 invest 提示：写分析时按需节选，不预注入契约，也不按模块覆盖重写回答。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ["DB_PATH"] = _db.name
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from app.agent_prompts import (  # noqa: E402
    ANALYSIS_FRAMEWORK_SOFT_HINT,
    EXECUTOR_SYSTEM_PROMPT,
    INVEST_SYSTEM_PROMPT,
    resolve_system_prompt,
)
from app.agent_runtime import run_agent  # noqa: E402
from app.agent_tools import TOOL_REGISTRY  # noqa: E402
from app.analysis_framework_prompt import select_framed_guide_type  # noqa: E402

_CHAT = {"_chat_gate_config": {"enabled": 1}}
_EXPERT = {"surface": "expert"}
_GENERIC_STRUCTURE_LINE = (
    "输出结构：结论 → 分项分析 → 末尾单独一小节「主要公开来源」。"
)
_GUIDE_NAMES = (
    "STOCK_ANALYSIS_GUIDE",
    "FUND_ANALYSIS_GUIDE",
    "GOLD_ANALYSIS_GUIDE",
    "BOND_ANALYSIS_GUIDE",
    "MACRO_ANALYSIS_GUIDE",
)
_BOT_SYSTEM_EXTRA = "你是用户的 Bot「盯盘」。按当前问题需要的研究深度作答。"
_CONTRACT_MARKERS = (
    "analysis-framework:start",
    "分析框架契约",
    "禁止整节省略",
    "不得改用「结论 → 分项分析 → 主要公开来源」",
    "### 模块 A：数据基准与分析边界",
    "### 模块 L：数据覆盖与限制",
    "必答模块都要作为 Markdown 二级标题",
    "缺失模块",
)
_REMOVED_FORCE_SYMBOLS = (
    "prepare_invest_framework",
    "retain_framework_answer",
    "framework_repair_instruction",
    "framework_answer_accepted",
    "_analysis_framework",
    "guide_coverage",
    "guide_output_bundle",
)
_WATCH = "帮我盯着股票600570，看日涨幅1分钟查一次价格，一旦超过2%就通知我"
_STOCK = "请分析股票600519的投资价值"
_GOLD = "黄金近期走势怎么样"
_BRIEF = (
    "需求内容：帮我盯着股票600570，日涨幅超过2%就通知。\n"
    "实现指引：从分析角度确认行情后再答复。"
)


def _usage(prompt: int = 4, completion: int = 2) -> dict:
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": prompt + completion,
    }


def _answer_resp(text: str) -> dict:
    return {
        "content": text,
        "usage": _usage(),
        "finish_reason": "stop",
        "tool_calls": None,
    }


def _message_text(message: dict) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            str(item.get("text") or "")
            for item in content
            if isinstance(item, dict)
        )
    return str(content or "")


class TestFrameworkSelection(unittest.TestCase):
    def test_stock_and_gold_requests_still_select_optional_guides(self):
        self.assertEqual(select_framed_guide_type("请分析股票600519"), "stock")
        self.assertEqual(select_framed_guide_type("黄金近期走势怎么样"), "gold")
        self.assertEqual(
            select_framed_guide_type("分析美联储对黄金的影响"),
            "gold",
        )
        self.assertEqual(
            select_framed_guide_type("帮我分析一下", ["600519.SH"]),
            "stock",
        )
        self.assertEqual(select_framed_guide_type("分析这只ETF"), "fund")
        self.assertEqual(
            select_framed_guide_type("做一次金银综合分析"),
            "gold_silver_analysis",
        )

    def test_quotes_tasks_and_watch_do_not_select_a_guide(self):
        self.assertIsNone(select_framed_guide_type("现在金价多少"))
        self.assertIsNone(select_framed_guide_type("茅台现价多少"))
        self.assertIsNone(select_framed_guide_type("@auto 每天分析股票600519"))
        self.assertIsNone(select_framed_guide_type(_WATCH))
        self.assertIsNone(select_framed_guide_type("你好"))
        self.assertIn(_GENERIC_STRUCTURE_LINE, INVEST_SYSTEM_PROMPT)
        self.assertIn(ANALYSIS_FRAMEWORK_SOFT_HINT, INVEST_SYSTEM_PROMPT)
        self.assertIn(ANALYSIS_FRAMEWORK_SOFT_HINT, resolve_system_prompt("invest"))
        self.assertNotIn(ANALYSIS_FRAMEWORK_SOFT_HINT, EXECUTOR_SYSTEM_PROMPT)
        for name in _GUIDE_NAMES:
            self.assertIn(name, ANALYSIS_FRAMEWORK_SOFT_HINT)
            self.assertEqual(INVEST_SYSTEM_PROMPT.count(name), 1)
        self.assertIn("load_analysis_guide", ANALYSIS_FRAMEWORK_SOFT_HINT)
        self.assertIn("按问题深度自行节选", ANALYSIS_FRAMEWORK_SOFT_HINT)
        self.assertIn("不必套框架", ANALYSIS_FRAMEWORK_SOFT_HINT)


class TestOptionalGuideRemains(unittest.TestCase):
    def test_stock_guide_file_and_loader_stay_available(self):
        guide = (ROOT / "STOCK_ANALYSIS_GUIDE.md").read_text(encoding="utf-8")
        self.assertIn("### 模块 A：数据基准与分析边界", guide)
        self.assertIn("load_analysis_guide", TOOL_REGISTRY)
        description = TOOL_REGISTRY["load_analysis_guide"].description
        self.assertIn("写投资分析或研报式回答", description)
        self.assertIn("按本轮问题节选相关章节", description)
        self.assertIn("不要整篇倾倒框架", description)
        self.assertNotIn("可选", description)
        self.assertNotIn("必须先调用", description)
        self.assertNotIn("严格按框架执行", description)

    def test_force_symbols_are_gone_from_expert_and_chat_paths(self):
        runtime = (ROOT / "app" / "agent_runtime.py").read_text(encoding="utf-8")
        chat = (ROOT / "app" / "chat.py").read_text(encoding="utf-8")
        prompt = (ROOT / "app" / "analysis_framework_prompt.py").read_text(
            encoding="utf-8"
        )
        invest = (ROOT / "app" / "agent_prompts.py").read_text(encoding="utf-8")
        for name in _REMOVED_FORCE_SYMBOLS:
            self.assertNotIn(name, runtime, name)
            self.assertNotIn(name, chat, name)
            self.assertNotIn(name, prompt, name)
            self.assertNotIn(name, invest, name)
        local = (ROOT / "app" / "mybot_local.py").read_text(encoding="utf-8")
        research = (ROOT / "app" / "mybot_research.py").read_text(encoding="utf-8")
        self.assertIn('role="invest"', local)
        self.assertIn('role="invest"', research)


class TestChatFrameworkGate(unittest.IsolatedAsyncioTestCase):
    async def test_expert_and_invest_paths_do_not_inject_or_repair(self):
        cases = (
            ("expert-watch", _EXPERT, _WATCH, "## 盯盘\n已记下 600570，日涨幅超过 2% 时通知你。\n"),
            ("expert-stock", _EXPERT, _STOCK, "## 结论\n贵州茅台估值中性，这里只回答投资价值。\n"),
            ("chat-stock", _CHAT, _STOCK, "## 结论\n贵州茅台估值中性，这里只回答投资价值。\n"),
            ("expert-gold", _EXPERT, _GOLD, "## 结论\n黄金短期震荡，先看美元和实际利率。\n"),
            (
                "expert-brief",
                _EXPERT,
                _BRIEF,
                "## 盯盘\n600570 日涨幅超过 2% 时通知，不另写研报。\n",
            ),
            (
                "bot-stock",
                {"surface": "mybot_local", "_accept_short_final": True},
                _STOCK,
                "## 结论\n贵州茅台估值中性，这里只回答投资价值。\n",
            ),
            (
                "bot-hello",
                {"surface": "mybot_local", "_accept_short_final": True},
                "你好",
                "你好，直接说想看的标的就行。\n",
            ),
        )
        for name, context, prompt, answer in cases:
            captured: list[list[dict]] = []
            sink: dict = {"events": []}

            async def fake_chat(_backend_key, messages, **_kwargs):
                captured.append([dict(item) for item in messages])
                return _answer_resp(answer)

            with (
                patch("app.agent_runtime.chat_completion", side_effect=fake_chat),
                patch("app.agent_runtime.plan_todo_items", return_value=[]),
            ):
                run_context = {**context, "_observation_sink": sink}
                result = await run_agent(
                    "pro",
                    prompt,
                    role="invest",
                    tools_allowlist=[],
                    context=run_context,
                    system_extra=_BOT_SYSTEM_EXTRA if name.startswith("bot-") else None,
                )

            with self.subTest(name=name):
                self.assertIsNone(result.error, result.error)
                self.assertEqual(len(captured), 1)
                self.assertEqual(result.answer.strip(), answer.strip())
                self.assertNotIn("_analysis_framework", run_context)
                blob = "\n".join(_message_text(item) for item in captured[0])
                system = _message_text(captured[0][0])
                self.assertEqual(captured[0][0].get("role"), "system")
                self.assertIn(_GENERIC_STRUCTURE_LINE, blob)
                self.assertIn(ANALYSIS_FRAMEWORK_SOFT_HINT, system)
                self.assertNotRegex(system, r"### 模块 [A-L]")
                for marker in _CONTRACT_MARKERS:
                    self.assertNotIn(marker, blob, marker)
                for symbol in _REMOVED_FORCE_SYMBOLS:
                    self.assertNotIn(symbol, blob, symbol)
                if name.startswith("bot-"):
                    self.assertEqual(run_context["surface"], "mybot_local")
                    self.assertIn(_BOT_SYSTEM_EXTRA, system)
                    self.assertNotIn(ANALYSIS_FRAMEWORK_SOFT_HINT, _BOT_SYSTEM_EXTRA)
                self.assertFalse(
                    any(event.label == "分析框架" for event in result.events)
                )
                self.assertFalse(
                    any(
                        item.get("event") == "framework_coverage_soft_fail"
                        for item in sink["events"]
                    )
                )
                if name in {"expert-stock", "bot-stock"}:
                    self.assertEqual(select_framed_guide_type(prompt), "stock")
                if name in {"expert-watch", "bot-hello"}:
                    self.assertIsNone(select_framed_guide_type(prompt))


if __name__ == "__main__":
    unittest.main()
