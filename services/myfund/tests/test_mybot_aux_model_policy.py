"""MyBot auxiliary calls use its selected model without expensive reasoning.

The resolver and runtime are mocked: no database, credentials, provider or
network is needed to verify the actual invocation contract of each helper.
"""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.agent_types import AgentResult
from app.mybot_history import _llm_summarize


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
        self.resolve.assert_called_with(None, user_id=None, bot_id=None)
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

    async def test_history_summary_has_2048_output_tokens_and_no_account_context(self):
        agent = AsyncMock(return_value=AgentResult(answer="用户正在核验历史候选。"))
        with patch("app.agent_runtime.run_agent", new=agent):
            await _llm_summarize("已有偏好", [{"role": "user", "content": "继续核验603233"}])
        self._assert_call(agent, tokens=2048, role="invest", surface="mybot_history_summary")
        self.assertNotIn("user_id", agent.await_args.kwargs["context"])
        self.assertIn("不要保留具体价格", agent.await_args.args[1])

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
