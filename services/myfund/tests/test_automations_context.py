# -*- coding: utf-8 -*-
"""自动化摘要仅在意图命中时注入，且不含关联标的。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as _db_file:
    os.environ["DB_PATH"] = _db_file.name
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from app.chat import (  # noqa: E402  # pylint: disable=wrong-import-position
    _with_automations_context,
    is_automation_intent,
)

SAMPLE_ITEMS = [
    {
        "id": 7,
        "name": "盘前复盘",
        "status": "active",
        "task_type": "W6_SCHEDULED_REPORT",
        "schedule_type": "daily",
        "schedule_value": "09:00",
        "symbols": ["600519", "00700", "AAPL", "510300"],
    }
]


class AutomationIntentTests(unittest.TestCase):
    """is_automation_intent 关键词门控。"""

    def test_ordinary_analysis_is_not_automation_intent(self):
        """普通分析 / 续聊不视为自动化意图。"""
        self.assertFalse(is_automation_intent("对我的自选股进行一次全面分析"))
        self.assertFalse(is_automation_intent("诊断未分析完成，请继续"))

    def test_watch_and_manage_are_automation_intent(self):
        """盯住 / 盯盘 / 创建 / 暂停 / 提醒检查视为自动化意图。"""
        self.assertTrue(is_automation_intent("盯住 600519 的股价"))
        self.assertTrue(is_automation_intent("帮我盯盘茅台"))
        self.assertTrue(is_automation_intent("创建一个自动化任务"))
        self.assertTrue(is_automation_intent("暂停这个监控任务"))
        self.assertTrue(is_automation_intent("提醒检查一下条件是否触发"))


class AutomationsContextTests(unittest.TestCase):
    """_with_automations_context 按意图注入精简摘要。"""

    def test_ordinary_analysis_does_not_inject_summary(self):
        """全面分析不查库、不追加【现有自动化】。"""
        with patch("app.chat.list_automations_summary") as mocked:
            mocked.return_value = SAMPLE_ITEMS
            message = "对我的自选股进行一次全面分析"
            out = _with_automations_context(1, message)
        self.assertEqual(out, message)
        self.assertNotIn("【现有自动化】", out)
        mocked.assert_not_called()

    def test_continue_does_not_inject_summary(self):
        """续聊不注入摘要。"""
        with patch("app.chat.list_automations_summary") as mocked:
            mocked.return_value = SAMPLE_ITEMS
            message = "诊断未分析完成，请继续"
            out = _with_automations_context(1, message)
        self.assertEqual(out, message)
        mocked.assert_not_called()

    def test_watch_intent_injects_summary_without_symbols(self):
        """盯住类意图注入摘要，但不含关联标的 / symbols。"""
        with patch("app.chat.list_automations_summary", return_value=SAMPLE_ITEMS):
            out = _with_automations_context(1, "盯住 茅台 的股价")
        self.assertTrue(out.startswith("盯住 茅台 的股价"))
        self.assertIn("【现有自动化】", out)
        self.assertIn("盘前复盘", out)
        self.assertIn("status=active", out)
        self.assertIn("type=W6_SCHEDULED_REPORT", out)
        self.assertIn("daily=09:00", out)
        self.assertNotIn("关联标的", out)
        self.assertNotIn("symbols=", out)
        self.assertNotIn("600519", out)
        self.assertNotIn("00700", out)
        self.assertNotIn("AAPL", out)
        self.assertNotIn("510300", out)


if __name__ == "__main__":
    unittest.main()
