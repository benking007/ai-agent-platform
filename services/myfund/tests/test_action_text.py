# -*- coding: utf-8 -*-
"""自建 runtime 工具事件：真实内容、无「正在…」、标签来自 TOOL_REGISTRY。"""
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
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from app.agent_runtime import run_agent  # noqa: E402
from app.agent_tools import TOOL_REGISTRY  # noqa: E402


def _tool_resp(name: str, args: str = "{}", content: str = "先查数据"):
    return {
        "content": content,
        "usage": {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6},
        "finish_reason": "tool_calls",
        "tool_calls": [
            {
                "id": "call_1",
                "type": "function",
                "function": {"name": name, "arguments": args},
            }
        ],
        "model": "fake",
        "key": "flash",
    }


def _answer_resp(text: str = "终答"):
    return {
        "content": text,
        "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
        "finish_reason": "stop",
        "tool_calls": None,
        "model": "fake",
        "key": "flash",
    }


class ActionTextTest(unittest.IsolatedAsyncioTestCase):
    async def test_tool_event_uses_registry_label_without_正在(self):
        name = "agim_now"
        self.assertIn(name, TOOL_REGISTRY)
        queue = [_tool_resp(name), _answer_resp("## 结论\n现在是工作日")]

        async def fake_chat(_backend_key, _messages, **_kwargs):
            return queue.pop(0)

        with patch("app.agent_runtime.chat_completion", side_effect=fake_chat):
            result = await run_agent(
                "flash", "现在几点", role="executor", tools_allowlist=[name]
            )
        tool_events = [e for e in result.events if e.kind == "tool"]
        self.assertEqual(len(tool_events), 1)
        self.assertEqual(tool_events[0].label, name)
        self.assertEqual(tool_events[0].icon, TOOL_REGISTRY[name].icon)
        self.assertNotIn("正在", tool_events[0].text)
        self.assertNotIn("正在", result.answer)

    def test_registry_icons_exist_for_core_tools(self):
        for name in ("agim_now",):
            self.assertTrue(TOOL_REGISTRY[name].icon)


if __name__ == "__main__":
    unittest.main()
