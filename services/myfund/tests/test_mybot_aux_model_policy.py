"""MyBot auxiliary calls use its selected model without expensive reasoning.

The resolver and runtime are mocked: no database, credentials, provider or
network is needed to verify the actual invocation contract of each helper.
"""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.agent_types import AgentResult
from app.mybot_dispatch import _llm_compose_brief
from app.mybot_history import _llm_summarize
from app.mybot_llm_decision import _llm_classify
from app.mybot_progress import PHASE_COMPLETE, PHASE_DISPATCH, _llm_compose_note, _llm_compose_readout


class MybotAuxModelPolicyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        selected = patch(
            "app.mybot_models.resolve_mybot_model",
            return_value=SimpleNamespace(key="mybot-selected-test"),
        )
        self.resolve = selected.start()
        self.addCleanup(selected.stop)
        db = patch("app.db.get_conn", side_effect=AssertionError("auxiliary contract test must not access a database"))
        db.start()
        self.addCleanup(db.stop)
        myfund = patch(
            "app.model_routing.resolve_default_backend",
            side_effect=AssertionError("MyFund default must remain independent"),
        )
        self.myfund_default = myfund.start()
        self.addCleanup(myfund.stop)

    def _assert_call(self, agent, *, tokens, role, surface):
        self.resolve.assert_called_with(None)
        self.assertEqual(agent.await_args.args[0], "mybot-selected-test")
        kwargs = agent.await_args.kwargs
        self.assertEqual(kwargs["role"], role)
        self.assertEqual(kwargs["max_iter"], 1)
        self.assertEqual(kwargs["max_tokens"], tokens)
        self.assertEqual(kwargs["thinking"], {"type": "disabled"})
        self.assertEqual(kwargs["tools_allowlist"], [])
        self.assertEqual(kwargs["image_paths"], [])
        self.assertTrue(kwargs["context"]["_skip_todo_plan"])
        self.assertEqual(kwargs["context"]["surface"], surface)
        self.myfund_default.assert_not_called()

    async def test_dispatch_brief_keeps_business_role_and_has_4096_output_tokens(self):
        agent = AsyncMock(return_value=AgentResult(answer="任务简报"))
        facts = SimpleNamespace(
            codes=("603233",), labels=("603233 合成候选",),
            question="继续核验合成候选", guides=(),
        )
        with patch("app.mybot_dispatch.run_agent", new=agent):
            result = await _llm_compose_brief(
                user_text="继续核验合成候选", exec_text="核验603233的原文条件",
                persona="简洁", bot_name="Bot", bot_id=3, user_id=7,
                recent_context=("历史资料证据",), system_extra="身份合规约束",
                facts=facts, partial_chunks=[],
            )
        self.assertEqual(result, "任务简报")
        self._assert_call(agent, tokens=4096, role="invest", surface="mybot_dispatch_brief")
        self.assertIn("历史资料证据", agent.await_args.args[1])
        self.assertEqual(agent.await_args.kwargs["symbols"], ["603233"])

    async def test_progress_note_has_512_output_tokens_in_both_phases(self):
        for phase in (PHASE_DISPATCH, PHASE_COMPLETE):
            with self.subTest(phase=phase):
                agent = AsyncMock(return_value=AgentResult(answer="已交付。"))
                with patch("app.mybot_progress.run_agent", new=agent):
                    await _llm_compose_note(
                        phase=phase, user_text="核验历史条件", exec_text="核验历史条件",
                        persona="简洁", bot_name="Bot", bot_id=3, user_id=7,
                        agent_name="专家", system_extra=None,
                    )
                self._assert_call(agent, tokens=512, role="invest", surface="mybot_progress_ack")

    async def test_readout_keeps_summarize_role_and_1024_output_tokens(self):
        agent = AsyncMock(return_value=AgentResult(answer="材料说明了条件和风险。"))
        with patch("app.mybot_progress.run_agent", new=agent):
            await _llm_compose_readout(
                user_text="核验历史条件", exec_text="核验历史条件", persona="简洁",
                bot_name="Bot", bot_id=3, user_id=7, agent_name="专家",
                agent_answer="# 合成报告\n\n## 结论\n明确原文条件。\n\n## 风险\n不可视为当前行情。",
                system_extra=None,
            )
        self._assert_call(agent, tokens=1024, role="summarize", surface="mybot_agent_readout")
        self.assertIn("材料摘录", agent.await_args.args[1])

    async def test_history_summary_has_2048_output_tokens_and_no_account_context(self):
        agent = AsyncMock(return_value=AgentResult(answer="用户正在核验历史候选。"))
        with patch("app.agent_runtime.run_agent", new=agent):
            await _llm_summarize("已有偏好", [{"role": "user", "content": "继续核验603233"}])
        self._assert_call(agent, tokens=2048, role="invest", surface="mybot_history_summary")
        self.assertNotIn("user_id", agent.await_args.kwargs["context"])
        self.assertIn("不要保留具体价格", agent.await_args.args[1])

    async def test_route_json_has_512_output_tokens_and_no_tools(self):
        agent = AsyncMock(return_value=AgentResult(answer='{"route":"local_chat","needs_expert":false,"confidence":0.9}'))
        with patch("app.agent_runtime.run_agent", new=agent):
            await _llm_classify(
                text="你好", live_destination="local", keyword_destination="local",
                keyword_route="local_chat", embed=None, recent_context=(), persona="",
                bot_name="Bot", bot_id=3, user_id=7,
            )
        self._assert_call(agent, tokens=512, role="invest", surface="mybot_llm_shadow")
        self.assertIn("JSON", agent.await_args.kwargs["system_extra"])

    async def test_each_call_resolves_current_mybot_selection_without_changing_myfund(self):
        self.resolve.side_effect = [SimpleNamespace(key="mybot-first"), SimpleNamespace(key="mybot-second")]
        agent = AsyncMock(return_value=AgentResult(answer="摘要"))
        with patch("app.agent_runtime.run_agent", new=agent):
            await _llm_summarize("", [])
            await _llm_summarize("", [])
        self.assertEqual([call.args[0] for call in agent.await_args_list], ["mybot-first", "mybot-second"])
        self.myfund_default.assert_not_called()

    async def test_missing_mybot_model_does_not_fall_back_to_myfund_auto(self):
        self.resolve.side_effect = RuntimeError("MyBot model unavailable")
        agent = AsyncMock(return_value=AgentResult(answer="must not run"))
        with patch("app.agent_runtime.run_agent", new=agent):
            with self.assertRaisesRegex(RuntimeError, "MyBot model unavailable"):
                await _llm_summarize("", [])
        agent.assert_not_awaited()
        self.myfund_default.assert_not_called()
