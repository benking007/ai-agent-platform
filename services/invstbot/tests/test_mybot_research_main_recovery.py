"""A failed child packet must not silently cancel the parent's safe recovery.

Scripted planner/agent responses exercise the actual orchestration and its
budget/permission decisions. No model, market data or network is contacted.
"""
import json
import time
import unittest
from unittest.mock import AsyncMock, patch

from app.agent_orchestrator import run_orchestrated_chat
from app.agent_types import AgentResult


PROMPT = "深度分析下，历史上美国中期选举中，总统同时失去参众两院的情况下，之后两年美股、黄金的走势"
DIMENSIONS = ["历史样本筛选", "两年窗口的美股和黄金表现"]


def context(tools=("web_search",)):
    return {
        "surface": "mybot_local", "user_id": 71, "bot_id": 93,
        "_mybot_research": True, "_mybot_model": "mybot_flash",
        "_mybot_research_tools": tools, "_mybot_research_findings_state": {},
        "_hard_deadline_monotonic": time.monotonic() + 60,
        "_final_deadline_monotonic": time.monotonic() + 120,
        "_research_decision": {"asset_research": True, "depth": "comprehensive",
            "required_dimensions": DIMENSIONS, "initial_child_count": 1,
            "max_waves": 1, "max_followup_children": 0},
    }


def plan():
    return {"content": json.dumps({"tasks": [{"public_label": "历史事件核验",
        "objective": "按原问题核对样本与后续窗口", "named_dimensions": DIMENSIONS,
        "suggested_tools": ["web_search"]}]}, ensure_ascii=False),
        "usage": {"prompt_tokens": 10, "completion_tokens": 5}}


class MainResearchRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_parent_performs_selected_supplement_even_when_no_child_packet_is_usable(self):
        ctx = context()
        parent_calls = []

        async def agent(_model, _prompt, **kwargs):
            if kwargs["context"].get("_orchestrated_chat_child"):
                return AgentResult(answer="", error="synthetic child failure", finish_reason="error")
            parent_calls.append(kwargs)
            self.assertEqual(_prompt, PROMPT)
            self.assertEqual(kwargs["tools_allowlist"], ["web_search"])
            self.assertTrue(kwargs["context"]["_mybot_research_finalizer"])
            self.assertIn('"action": "self_supplement"', kwargs["system_extra"])
            return AgentResult(answer=("# 合成回归报告\n历史样本筛选须区分失去原有控制权与未能夺回。"
                "两年窗口的美股和黄金表现须使用相同起止日，风险是样本过少。"
                "本夹具只验证补研调度，因此不提供任何真实历史收益数字。"),
                tool_calls=["web_search"], finish_reason="stop",
                usage={"prompt_tokens": 100, "completion_tokens": 50})

        with patch("app.agent_orchestrator.chat_completion", new=AsyncMock(return_value=plan())), patch(
            "app.agent_orchestrator.run_agent", side_effect=agent
        ), patch("app.agent_orchestrator.evaluate_report_quality_safely", return_value={"advisory_only": True}):
            result = await run_orchestrated_chat("mybot_flash", PROMPT, context=ctx, max_iter=24)
        self.assertEqual(len(parent_calls), 1)
        self.assertIn("合成回归报告", result.answer)
        self.assertNotIn("初步研究结论", result.answer)
        self.assertFalse(getattr(result, "deterministic_fallback", False))
        self.assertFalse(ctx["_orchestration_summary"]["gate"]["usable"])
        self.assertEqual(ctx["_orchestration_summary"]["finalization_method"], "harness")
        self.assertEqual(result.usage["prompt_tokens"], 110)

    async def test_no_parent_data_tools_keeps_the_safe_terminal_fallback(self):
        ctx = context(tools=())
        calls = []

        async def agent(_model, _prompt, **kwargs):
            calls.append(kwargs)
            self.assertTrue(kwargs["context"].get("_orchestrated_chat_child"))
            return AgentResult(answer="", error="synthetic child failure", finish_reason="error")

        with patch("app.agent_orchestrator.chat_completion", new=AsyncMock(return_value=plan())), patch(
            "app.agent_orchestrator.run_agent", side_effect=agent
        ), patch("app.agent_orchestrator.evaluate_report_quality_safely", return_value={"advisory_only": True}):
            result = await run_orchestrated_chat("mybot_flash", PROMPT, context=ctx, max_iter=24)
        self.assertEqual(len(calls), 1)
        self.assertTrue(result.deterministic_fallback)
        self.assertTrue(ctx["_orchestration_summary"]["partial"])
        self.assertEqual(ctx["_orchestration_summary"]["gap_handling"]["terminal_action"], "disclose_gap")

    async def test_exhausted_parent_budget_does_not_start_another_research_phase(self):
        ctx = context()
        ctx["_chat_gate_config"] = {"orchestration_input_budget_tokens": 512_000}
        calls = []

        async def agent(_model, _prompt, **kwargs):
            calls.append(kwargs)
            self.assertTrue(kwargs["context"].get("_orchestrated_chat_child"))
            return AgentResult(answer="", error="synthetic child failure", finish_reason="error",
                usage={"prompt_tokens": 600_000, "completion_tokens": 5})

        with patch("app.agent_orchestrator.chat_completion", new=AsyncMock(return_value=plan())), patch(
            "app.agent_orchestrator.run_agent", side_effect=agent
        ), patch("app.agent_orchestrator.evaluate_report_quality_safely", return_value={"advisory_only": True}):
            result = await run_orchestrated_chat("mybot_flash", PROMPT, context=ctx, max_iter=24)
        self.assertEqual(len(calls), 1)
        self.assertTrue(result.deterministic_fallback)
        self.assertEqual(ctx["_orchestration_summary"]["gap_handling"]["decisions"][-1]["reason"], "token_budget_overrun")


if __name__ == "__main__":
    unittest.main()
