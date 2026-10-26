# -*- coding: utf-8 -*-
"""框架预注入与普通对话覆盖门禁。"""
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

from app.agent_prompts import INVEST_SYSTEM_PROMPT, resolve_system_prompt  # noqa: E402
from app.agent_runtime import run_agent  # noqa: E402
from app.analysis_framework_prompt import (  # noqa: E402
    _GENERIC_STRUCTURE_LINE,
    framework_answer_accepted,
    prepare_invest_framework,
    retain_framework_answer,
    select_framed_guide_type,
)
from app.guides_files import guide_output_bundle, guide_report_modules  # noqa: E402

_CHAT = {"_chat_gate_config": {"enabled": 1}}
_EXPERT = {"surface": "expert"}
_MYBOT = {"surface": "mybot_local", "_accept_short_final": True}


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


def _covered_answer(guide_type: str) -> str:
    chunks: list[str] = []
    for item in guide_report_modules(guide_type):
        if item.get("required") is False:
            continue
        title = str(item["title"])
        module_id = str(item["module_id"])
        chunks.append(
            f"## 模块 {module_id}：{title}\n"
            f"{title}已核对公开数据，当前判断保持中性，并说明口径。\n"
        )
    return "\n".join(chunks)


def _weak_answer() -> str:
    return (
        "## 结论\n可以关注，但空间有限。\n\n"
        "## 分项分析\n估值中性，基本面平稳。\n\n"
        "## 主要公开来源\n交易所公开披露。\n"
    )


def _dash_headed_answer(guide_type: str) -> str:
    """二级标题用「模块 X——副标题」，正文不重复模块标题。"""

    chunks: list[str] = []
    for item in guide_report_modules(guide_type):
        if item.get("required") is False:
            continue
        module_id = str(item["module_id"])
        chunks.append(
            f"## 模块 {module_id}——补充说明\n\n"
            "公开信息已核对，当前判断保持中性，并说明统计口径。\n"
        )
    return "\n".join(chunks)


class TestFrameworkSelection(unittest.TestCase):
    def test_stock_and_gold_requests_select_their_guides(self):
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

    def test_quotes_tasks_and_mybot_are_not_framed(self):
        self.assertIsNone(select_framed_guide_type("现在金价多少"))
        self.assertIsNone(select_framed_guide_type("茅台现价多少"))
        self.assertIsNone(select_framed_guide_type("@auto 每天分析股票600519"))
        prompt, meta = prepare_invest_framework(
            INVEST_SYSTEM_PROMPT,
            "请分析股票600519",
            None,
            role="invest",
            context=_MYBOT,
        )
        self.assertIsNone(meta)
        self.assertEqual(prompt, INVEST_SYSTEM_PROMPT)
        untouched, meta = prepare_invest_framework(
            INVEST_SYSTEM_PROMPT,
            "请分析股票600519",
            None,
            role="executor",
            context=_CHAT,
        )
        self.assertIsNone(meta)
        self.assertIn(_GENERIC_STRUCTURE_LINE, untouched)


class TestFrameworkInjection(unittest.TestCase):
    def test_stock_and_gold_contracts_replace_generic_structure(self):
        base = resolve_system_prompt("invest")
        self.assertIn(_GENERIC_STRUCTURE_LINE, base)

        stock_prompt, stock_meta = prepare_invest_framework(
            base,
            "请分析股票600519的投资价值",
            None,
            role="invest",
            context=_CHAT,
        )
        gold_prompt, gold_meta = prepare_invest_framework(
            base,
            "黄金近期走势怎么样",
            None,
            role="invest",
            context=_EXPERT,
        )

        self.assertEqual(stock_meta["guide_type"], "stock")
        self.assertEqual(gold_meta["guide_type"], "gold")
        for prompt, bundle_name, heading in (
            (stock_prompt, "stock", "### 模块 A：数据基准与分析边界"),
            (gold_prompt, "gold", "### A. 分析基准"),
        ):
            bundle = guide_output_bundle(bundle_name)
            self.assertNotIn(_GENERIC_STRUCTURE_LINE, prompt)
            self.assertNotIn("数据来源只在末尾单独一小节", prompt)
            self.assertNotIn("公开数据来源 URL 仅允许放在「主要公开来源」小节", prompt)
            self.assertIn("不得改用「结论 → 分项分析 → 主要公开来源」", prompt)
            self.assertIn(heading, prompt)
            self.assertIn(str(bundle["section_text"])[:80], prompt)
            self.assertIn("load_analysis_guide", prompt)
        self.assertIn("### 模块 L：数据覆盖与限制", stock_prompt)
        self.assertIn("### L. 产品与买入决策", gold_prompt)
        self.assertTrue(
            framework_answer_accepted(_covered_answer("stock"), stock_meta["modules"])
        )
        self.assertFalse(
            framework_answer_accepted(_weak_answer(), stock_meta["modules"])
        )
        self.assertTrue(
            framework_answer_accepted(
                _dash_headed_answer("stock"), stock_meta["modules"]
            )
        )

    def test_humanizer_cannot_drop_required_modules(self):
        _prompt, meta = prepare_invest_framework(
            INVEST_SYSTEM_PROMPT,
            "请分析股票600519",
            None,
            role="invest",
            context=_CHAT,
        )
        draft = _covered_answer("stock")
        self.assertEqual(
            retain_framework_answer(draft, _weak_answer(), meta),
            draft,
        )
        self.assertEqual(
            retain_framework_answer(draft, draft, meta),
            draft,
        )
        self.assertEqual(
            retain_framework_answer(draft, _weak_answer(), None),
            _weak_answer(),
        )


class TestChatFrameworkGate(unittest.IsolatedAsyncioTestCase):
    async def test_chat_path_injects_guide_and_retries_missing_modules(self):
        covered = _covered_answer("stock")
        captured: list[list[dict]] = []

        async def fake_chat(_backend_key, messages, **_kwargs):
            captured.append([dict(item) for item in messages])
            if len(captured) == 1:
                return _answer_resp(_weak_answer())
            return _answer_resp(covered)

        with (
            patch("app.agent_runtime.chat_completion", side_effect=fake_chat),
            patch("app.agent_runtime.plan_todo_items", return_value=[]),
        ):
            result = await run_agent(
                "pro",
                "请分析股票600519",
                role="invest",
                tools_allowlist=[],
                context=dict(_CHAT),
            )

        self.assertIsNone(result.error, result.error)
        self.assertEqual(result.answer.strip(), covered.strip())
        self.assertEqual(len(captured), 2)
        system = captured[0][0]["content"]
        self.assertEqual(captured[0][0]["role"], "system")
        self.assertNotIn(_GENERIC_STRUCTURE_LINE, system)
        self.assertIn("### 模块 A：数据基准与分析边界", system)
        self.assertIn("### 模块 L：数据覆盖与限制", system)
        self.assertIn("不得改用「结论 → 分项分析 → 主要公开来源」", system)
        self.assertIn("缺失模块", captured[1][-1]["content"])
        self.assertTrue(
            any(event.label == "分析框架" for event in result.events)
        )

    async def test_paths_deliver_draft_when_retry_still_misses_modules(self):
        contexts = (
            {"_chat_gate_config": {}, "surface": "chat"},
            dict(_EXPERT),
        )
        for context in contexts:
            sink: dict = {"events": []}
            captured: list[int] = []

            async def fake_chat(_backend_key, messages, **_kwargs):
                captured.append(1)
                return _answer_resp(_weak_answer())

            with (
                patch("app.agent_runtime.chat_completion", side_effect=fake_chat),
                patch("app.agent_runtime.plan_todo_items", return_value=[]),
            ):
                result = await run_agent(
                    "pro",
                    "请分析股票600519",
                    role="invest",
                    tools_allowlist=[],
                    context={**context, "_observation_sink": sink},
                )

            with self.subTest(surface=context.get("surface")):
                self.assertEqual(len(captured), 2)
                self.assertIsNone(result.error)
                self.assertEqual(result.finish_reason, "stop")
                self.assertIn("分项分析", result.answer)
                self.assertNotEqual(result.answer, "")
                self.assertTrue(
                    any(
                        item.get("event") == "framework_coverage_soft_fail"
                        and item.get("finish_reason") == "guide_coverage"
                        for item in sink["events"]
                    )
                )

    async def test_chat_path_keeps_original_draft_when_repair_is_empty(self):
        captured: list[int] = []

        async def fake_chat(_backend_key, messages, **_kwargs):
            captured.append(1)
            if len(captured) == 1:
                return _answer_resp(_weak_answer())
            return _answer_resp("   ")

        with (
            patch("app.agent_runtime.chat_completion", side_effect=fake_chat),
            patch("app.agent_runtime.plan_todo_items", return_value=[]),
        ):
            result = await run_agent(
                "pro",
                "请分析股票600519",
                role="invest",
                tools_allowlist=[],
                context={"_chat_gate_config": {}, "surface": "chat"},
            )

        self.assertEqual(len(captured), 2)
        self.assertIsNone(result.error)
        self.assertEqual(result.finish_reason, "stop")
        self.assertIn("分项分析", result.answer)

    async def test_ordinary_quote_does_not_inject_or_gate(self):
        captured: list[str] = []

        async def fake_chat(_backend_key, messages, **_kwargs):
            captured.append(messages[0]["content"])
            return _answer_resp("## 报价\n现价 12.3 元，以上为公开行情。")

        with (
            patch("app.agent_runtime.chat_completion", side_effect=fake_chat),
            patch("app.agent_runtime.plan_todo_items", return_value=[]),
        ):
            result = await run_agent(
                "pro",
                "现在金价多少",
                role="invest",
                tools_allowlist=[],
                context=dict(_CHAT),
            )

        self.assertIsNone(result.error)
        self.assertIn("12.3", result.answer)
        self.assertEqual(len(captured), 1)
        self.assertIn(_GENERIC_STRUCTURE_LINE, captured[0])
        self.assertNotIn("### A. 分析基准", captured[0])


if __name__ == "__main__":
    unittest.main()
