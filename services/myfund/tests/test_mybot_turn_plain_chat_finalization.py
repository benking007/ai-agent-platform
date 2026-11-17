"""CI-included regressions for WorkTurn plain-chat finalization (Fix1/Fix2).

Kept out of tests/ci_exclude.txt so MariaDB/MySQL jobs actually run these
acceptance cases. Heavier executor suite remains excluded for unrelated debt.
"""
from __future__ import annotations

import asyncio
import json
import unittest
from unittest.mock import patch

import test_mybot_turn_controller as controller_tests
from app.agent_runtime import run_agent
from app.mybot_turn_executor import PLAN_TOOL, TurnExecutor
from test_mybot_runtime_budget import _answer, _context, _runtime


class PlainChatFinalizationTests(unittest.TestCase):
    setUp = controller_tests.TurnControllerTests.setUp

    def context(self):
        return _context(user_id=1, bot_id=10, run_id=100, _mybot_work_turn=self.ctrl)

    def test_plain_chat_forced_finalization_accepts_unmarked_body_after_retry_exhausted(self):
        """Fix1: 无 report 任务时强制收尾不要求 <final_answer>，普通非空正文即可。"""
        context = self.context()
        calls = []
        answer = "当前没有持仓记录，可以先添加持仓后再查看。"

        async def model(key, messages, **kwargs):
            calls.append({"tools": kwargs.get("tools"), "tail": messages[-1]["content"] if messages else ""})
            if len(calls) == 1:
                return {
                    "content": "",
                    "finish_reason": "tool_calls",
                    "usage": {"prompt_tokens": 20, "completion_tokens": 20},
                    "tool_calls": [{
                        "id": "empty-respond",
                        "type": "function",
                        "function": {
                            "name": PLAN_TOOL,
                            "arguments": json.dumps({
                                "operation": "complete_task",
                                "expected_plan_version": 1,
                                "task_id": "respond",
                                "reason": "本应给用户的答复被写进了 reason",
                                "proposal": {},
                            }),
                        },
                    }],
                }
            self.assertIsNone(kwargs["tools"])
            if len(calls) == 2:
                # Body-only retry still empty → reject_response_retry → forced finalization.
                return {**_answer(""), "usage": {"prompt_tokens": 20, "completion_tokens": 20}}
            self.assertEqual(len(calls), 3)
            self.assertIn("不要求报告标签", messages[-1]["content"])
            self.assertNotIn("<final_answer>", messages[-1]["content"])
            return {**_answer(answer), "usage": {"prompt_tokens": 20, "completion_tokens": 20}}

        with _runtime(model), patch("app.points.get_balance", return_value=10000):
            result = asyncio.run(run_agent("mybot_flash", "看下我的持仓吧", context=context))
        self.assertIsNone(result.error)
        self.assertFalse(getattr(result, "deterministic_fallback", False))
        self.assertEqual(result.answer, answer)
        self.assertNotIn("<final_answer>", result.answer)
        self.assertEqual(len(calls), 3)
        self.assertFalse(any(task.get("kind") == "report" for task in self.ctrl.snapshot()["tasks"]))

    def test_requires_report_markers_and_final_instruction_follow_plan_kinds(self):
        plain = TurnExecutor(self.context())
        self.assertFalse(plain.requires_report_markers())
        plain_instruction = plain.final_instruction()
        self.assertIn("不要求报告标签", plain_instruction)
        self.assertNotIn("<final_answer>", plain_instruction)

        self.ctrl.revise_plan(controller_tests.research_plan(), expected_plan_version=1, reason="深研")
        reported = TurnExecutor(self.context())
        self.assertTrue(reported.requires_report_markers())
        report_instruction = reported.final_instruction()
        self.assertIn("<final_answer>", report_instruction)
        self.assertNotIn("不要求报告标签", report_instruction)


if __name__ == "__main__":
    unittest.main()
