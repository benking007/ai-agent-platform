# -*- coding: utf-8 -*-
"""app.agent_summary：兜底稿对外正文不得泄漏内部实现细节。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ["DB_PATH"] = _db.name
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from app.agent_summary import build_deterministic_chat_summary  # noqa: E402


_IMPORT_ERROR_REASON = (
    "cannot import name 'resolve_guide_path' from 'app.guides_files' "
    "(/root/workspace/ai-agent-platform/services/myfund/app/guides_files.py)"
)


class DeterministicChatSummaryLeakTests(unittest.TestCase):
    def _build(self, **kwargs):
        defaults = {
            "user_prompt": "查询贵州茅台最新行情",
            "reason": _IMPORT_ERROR_REASON,
            "elapsed_sec": 12.3,
            "attempt_count": 3,
            "tool_calls": ["quote_a_realtime"],
        }
        defaults.update(kwargs)
        return build_deterministic_chat_summary(**defaults)

    def test_exception_reason_is_not_exposed_in_user_text(self):
        with self.assertLogs("app.agent_summary", level="WARNING") as captured:
            text = self._build()
        self.assertIn("## 本次请求目标", text)
        self.assertIn("## 未能回答的原因", text)
        self.assertIn("未产出可核验结论", text)
        self.assertNotIn("resolve_guide_path", text)
        self.assertNotIn("cannot import", text)
        self.assertNotIn("guides_files", text)
        self.assertNotIn(".py", text)
        self.assertTrue(
            any("chat fallback summary detail:" in line for line in captured.output)
        )
        self.assertTrue(
            any("resolve_guide_path" in line for line in captured.output)
        )

    def test_fallback_omits_internal_tool_round_and_role_wording(self):
        text = self._build()
        self.assertNotIn("涉及工具", text)
        self.assertNotIn("专职子代理", text)
        self.assertNotIn("Agent 尝试", text)
        self.assertIn("总耗时：12.3 秒。", text)
        self.assertIn("## 已确认的有限结论", text)
        self.assertIn("## 建议下一步", text)

    def test_timeout_classification_stays_user_facing(self):
        text = self._build(reason="上游调用 timeout，deadline 已到")
        self.assertIn("工具或上游调用超时，执行窗口内未返回可核验结果。", text)
        self.assertNotIn("timeout", text)
        self.assertNotIn("deadline", text)
        self.assertNotIn("未产出可核验结论", text)

    def test_upstream_failure_classification_stays_user_facing(self):
        text = self._build(reason="LLMError 400: invalid protocol")
        self.assertIn("数据源或模型上游调用失败，未获得稳定响应。", text)
        self.assertNotIn("LLMError", text)
        self.assertNotIn("invalid protocol", text)

    def test_config_gap_classification_stays_user_facing(self):
        text = self._build(reason="模型未找到，且 API_KEY 未配置")
        self.assertIn(
            "运行所需的模型、数据源、权限或账户条件存在配置缺口。",
            text,
        )
        self.assertNotIn("API_KEY", text)
        self.assertNotIn("模型未找到", text)

    def test_empty_query_classification_stays_user_facing(self):
        text = self._build(reason="执行未完整完成")
        self.assertIn("查询无数据：本次未取得数据，无法据此形成事实性结论。", text)
        self.assertIn("数据获取：未取得数据", text)

    def test_specialist_materials_drop_role_wording_in_status_line(self):
        text = self._build(
            reason="执行未完整完成",
            events=[
                {
                    "kind": "subagent_terminal",
                    "status": "success",
                    "display_name": "行情员",
                    "summary": "已取得贵州茅台最新价 1400",
                    "claims": [],
                }
            ],
        )
        self.assertIn("- 已取得 1 项可用材料。", text)
        self.assertNotIn("专职子代理：已取得", text)
        self.assertNotIn("并予以保留", text)
        self.assertNotIn("涉及工具", text)
        self.assertNotIn("Agent 尝试", text)


if __name__ == "__main__":
    unittest.main()
