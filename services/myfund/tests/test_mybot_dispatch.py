# -*- coding: utf-8 -*-
"""P1 派发简报：expert 用 brief 当 input_text；local 不写；失败模板降级。"""
from __future__ import annotations

import asyncio
import json
import unittest
import uuid
from unittest.mock import AsyncMock, patch

from app.agent_types import AgentResult
from app.db import get_conn, init_db
from app.mybot import execute_mybot_run
from app.tests import set_points_balance
from app.mybot_dispatch import (
    BRIEF_VERSION,
    DispatchBrief,
    compose_dispatch_brief,
    fallback_dispatch_brief,
    load_recent_turns,
)


def _unique(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _seed_bot() -> tuple[int, int]:
    username = _unique("brief_user")
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO user (username, password_hash) VALUES (?, ?)",
            (username, "unused"),
        )
        user_id = int(cur.lastrowid)
        cur = conn.execute(
            "INSERT INTO mybot (user_id, name, persona, enabled, expert_mounted) "
            "VALUES (?, ?, ?, 1, 1)",
            (user_id, "简报测", "只测简报"),
        )
        bot_id = int(cur.lastrowid)
    return bot_id, user_id


def _seed_run(
    text: str, *, bot_id: int | None = None, user_id: int | None = None
) -> tuple[int, int, int]:
    if bot_id is None or user_id is None:
        bot_id, user_id = _seed_bot()
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO mybot_run (user_id, bot_id, status, user_message) "
            "VALUES (?, ?, 'running', ?)",
            (user_id, bot_id, text),
        )
        run_id = int(cur.lastrowid)
    return run_id, bot_id, user_id


def _finish_run(run_id: int, answer: str = "ok") -> None:
    with get_conn() as conn:
        conn.execute(
            "UPDATE mybot_run SET status = 'succeeded', answer = ?, "
            "finished_at = CURRENT_TIMESTAMP WHERE id = ?",
            (answer, int(run_id)),
        )


class _ExpertResult:
    envelope = {
        "status": "succeeded",
        "answer": {"text": "专家接管"},
        "error": {},
    }


class FallbackBriefTests(unittest.TestCase):
    def test_template_wraps_user_quote_and_marks_fallback(self):
        brief = fallback_dispatch_brief(
            user_text="帮我深度分析宁德时代能不能买",
            persona="稳健",
            bot_name="研究助手",
        )
        self.assertTrue(brief.fallback)
        self.assertEqual(brief.version, BRIEF_VERSION)
        self.assertIn("需求背景", brief.text)
        self.assertIn("无更多上下文", brief.text)
        self.assertIn("帮我深度分析宁德时代能不能买", brief.text)
        self.assertIn("研究助手", brief.text)
        self.assertIn("人设：稳健", brief.text)
        self.assertIn("不替用户下单", brief.text)

    def test_template_keeps_exec_and_original_when_they_differ(self):
        brief = fallback_dispatch_brief(
            user_text="这该专家",
            exec_text="600519 现在多少钱\n\n（用户纠偏：本条应走专家/expert_research）",
        )
        self.assertIn("600519 现在多少钱", brief.text)
        self.assertIn("这该专家", brief.text)


class ComposeBriefTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    async def test_llm_success_uses_structured_brief(self):
        drafted = (
            "## 需求背景\n无更多上下文\n\n"
            "## 目标\n判断宁德时代是否具备配置价值。\n\n"
            "## 需求内容\n用户要深度分析能不能买。\n"
            "> 帮我深度分析宁德时代能不能买\n\n"
            "## 实现指引\n用已有财报与行情，禁止编造。\n\n"
            "## 交付要求\n中文，结论先行。"
        )
        llm = AsyncMock(return_value=AgentResult(answer=drafted))
        with patch("app.mybot_dispatch.run_agent", new=llm):
            brief = await compose_dispatch_brief(
                user_text="帮我深度分析宁德时代能不能买",
                persona="写研报",
                bot_name="研究",
                bot_id=1,
                user_id=1,
            )
        self.assertFalse(brief.fallback)
        self.assertEqual(brief.text, drafted)
        self.assertEqual(llm.await_args.kwargs["tools_allowlist"], [])
        self.assertEqual(llm.await_args.kwargs["max_iter"], 1)
        self.assertEqual(
            llm.await_args.kwargs["context"]["surface"], "mybot_dispatch_brief"
        )
        self.assertTrue(llm.await_args.kwargs["context"]["_accept_short_final"])
        self.assertIn("宁德时代", llm.await_args.args[1])

    async def test_llm_failure_falls_back_to_template(self):
        llm = AsyncMock(side_effect=RuntimeError("llm down"))
        with patch("app.mybot_dispatch.run_agent", new=llm):
            brief = await compose_dispatch_brief(
                user_text="帮我写一份茅台深度研报",
                bot_name="研究",
            )
        self.assertTrue(brief.fallback)
        self.assertIn("帮我写一份茅台深度研报", brief.text)
        self.assertIn("需求背景", brief.text)

    async def test_llm_timeout_falls_back_to_template(self):
        async def _slow(*_args, **_kwargs):
            await asyncio.sleep(1)
            return AgentResult(answer="不该用到")

        with (
            patch.dict("os.environ", {"MYBOT_BRIEF_TIMEOUT_SEC": "0.05"}),
            patch("app.mybot_dispatch.run_agent", new=_slow),
        ):
            brief = await compose_dispatch_brief(
                user_text="帮我写一份茅台深度研报",
                bot_name="研究",
            )
        self.assertTrue(brief.fallback)
        self.assertIn("帮我写一份茅台深度研报", brief.text)

    async def test_empty_or_echo_answer_falls_back(self):
        text = "帮我写一份茅台深度研报"
        llm = AsyncMock(return_value=AgentResult(answer=text))
        with patch("app.mybot_dispatch.run_agent", new=llm):
            brief = await compose_dispatch_brief(user_text=text)
        self.assertTrue(brief.fallback)
        self.assertIn(text, brief.text)


class RecentTurnsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def test_loads_prior_user_and_answer_window(self):
        prior_id, bot_id, user_id = _seed_run("600519 现在多少钱")
        _finish_run(prior_id, "行情 1680")
        run_id, _, _ = _seed_run(
            "帮我写一份茅台深度研报", bot_id=bot_id, user_id=user_id
        )
        recent = load_recent_turns(
            bot_id=bot_id, user_id=user_id, before_run_id=run_id
        )
        self.assertTrue(any("600519 现在多少钱" in item for item in recent))
        self.assertTrue(any("行情 1680" in item for item in recent))


class ExecuteDispatchTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    async def test_expert_path_uses_brief_as_input_text(self):
        user_text = "帮我深度分析宁德时代能不能买"
        drafted = (
            "## 需求背景\n无更多上下文\n\n"
            "## 目标\n深度分析宁德时代。\n\n"
            "## 需求内容\n转写用户意图。\n"
            f"> {user_text}\n\n"
            "## 实现指引\n禁止编造。\n\n"
            "## 交付要求\n中文。"
        )
        compose = AsyncMock(
            return_value=DispatchBrief(
                text=drafted,
                fallback=False,
                user_text=user_text,
                exec_text=user_text,
            )
        )
        expert = AsyncMock(return_value=_ExpertResult())
        local = AsyncMock(side_effect=AssertionError("expert must not local"))
        with (
            patch.dict("os.environ", {"MYBOT_DECISION_ROUTING": "off"}),
            patch("app.mybot.compose_dispatch_brief", new=compose),
            patch("app.mybot.execute_local_turn", new=local),
            patch("app.mybot.create_expert_call", new=expert),
        ):
            run_id, _bot_id, _user_id = _seed_run(user_text)
            await execute_mybot_run(run_id)
        compose.assert_awaited_once()
        expert.assert_awaited_once()
        local.assert_not_called()
        self.assertEqual(expert.await_args.kwargs["input_text"], drafted)
        self.assertNotEqual(expert.await_args.kwargs["input_text"], user_text)
        meta = expert.await_args.kwargs["request_meta"]
        self.assertEqual(meta["user_text"], user_text)
        self.assertEqual(meta["brief_fallback"], 0)
        self.assertEqual(meta["brief_version"], BRIEF_VERSION)

    async def test_local_path_does_not_compose_brief(self):
        compose = AsyncMock(side_effect=AssertionError("local must not compose"))
        expert = AsyncMock(side_effect=AssertionError("should stay local"))
        local = AsyncMock(return_value="行情 1680")
        with (
            patch.dict("os.environ", {"MYBOT_DECISION_ROUTING": "off"}),
            patch("app.mybot.compose_dispatch_brief", new=compose),
            patch("app.mybot.execute_local_turn", new=local),
            patch("app.mybot.create_expert_call", new=expert),
        ):
            run_id, _bot_id, _user_id = _seed_run("600519 现在多少钱")
            await execute_mybot_run(run_id)
        local.assert_awaited_once()
        compose.assert_not_called()
        expert.assert_not_called()

    async def test_composer_failure_still_dispatches_fallback(self):
        user_text = "帮我写一份茅台深度研报"
        compose = AsyncMock(side_effect=RuntimeError("composer crashed"))
        expert = AsyncMock(return_value=_ExpertResult())
        with (
            patch.dict("os.environ", {"MYBOT_DECISION_ROUTING": "off"}),
            patch("app.mybot.compose_dispatch_brief", new=compose),
            patch("app.mybot.create_expert_call", new=expert),
        ):
            run_id, _bot_id, _user_id = _seed_run(user_text)
            await execute_mybot_run(run_id)
        expert.assert_awaited_once()
        sent = expert.await_args.kwargs["input_text"]
        self.assertIn(user_text, sent)
        self.assertIn("需求背景", sent)
        self.assertEqual(expert.await_args.kwargs["request_meta"]["brief_fallback"], 1)
        self.assertEqual(
            expert.await_args.kwargs["request_meta"]["user_text"], user_text
        )

    async def test_correction_path_brief_keeps_prior_quote(self):
        prior_text = "600519 现在多少钱"
        prior_id, bot_id, user_id = _seed_run(prior_text)
        _finish_run(prior_id, "行情 1680")
        run_id, _, _ = _seed_run("这该专家", bot_id=bot_id, user_id=user_id)
        drafted = (
            "## 需求背景\n上一轮在查茅台现价。\n\n"
            "## 目标\n按用户纠偏改走专家。\n\n"
            f"## 需求内容\n> {prior_text}\n\n"
            "## 实现指引\n禁止编造。\n\n"
            "## 交付要求\n中文。"
        )
        compose = AsyncMock(
            return_value=DispatchBrief(
                text=drafted,
                fallback=False,
                user_text="这该专家",
                exec_text=prior_text,
            )
        )
        expert = AsyncMock(return_value=_ExpertResult())
        local = AsyncMock(side_effect=AssertionError("upgrade must go ExpertCall"))
        with (
            patch.dict("os.environ", {"MYBOT_DECISION_ROUTING": "off"}),
            patch("app.mybot.compose_dispatch_brief", new=compose),
            patch("app.mybot.execute_local_turn", new=local),
            patch("app.mybot.create_expert_call", new=expert),
        ):
            await execute_mybot_run(run_id)
        expert.assert_awaited_once()
        self.assertEqual(expert.await_args.kwargs["input_text"], drafted)
        self.assertIn(prior_text, expert.await_args.kwargs["input_text"])
        self.assertEqual(compose.await_args.kwargs["user_text"], "这该专家")
        self.assertIn(prior_text, compose.await_args.kwargs["exec_text"])

    async def test_real_expert_call_persists_request_json(self):
        user_text = "帮我写一份茅台深度研报"
        drafted = (
            "## 需求背景\n无更多上下文\n\n"
            "## 目标\n写研报。\n\n"
            f"## 需求内容\n> {user_text}\n\n"
            "## 实现指引\n禁止编造。\n\n"
            "## 交付要求\n中文。"
        )
        compose = AsyncMock(
            return_value=DispatchBrief(
                text=drafted,
                fallback=False,
                user_text=user_text,
                exec_text=user_text,
            )
        )

        async def fake_agent(*_args, **kwargs):
            self.assertEqual(kwargs.get("role"), "invest")
            self.assertIn("需求背景", _args[1] if _args else kwargs.get("user_prompt", ""))
            return AgentResult(answer="这是一份深度研报摘要。")

        run_id, bot_id, user_id = _seed_run(user_text)
        set_points_balance(user_id, 10_000)
        with (
            patch.dict("os.environ", {"MYBOT_DECISION_ROUTING": "off"}),
            patch("app.mybot.compose_dispatch_brief", new=compose),
            patch("app.expert.run_agent", new=AsyncMock(side_effect=fake_agent)),
        ):
            await execute_mybot_run(run_id)
        with get_conn() as conn:
            row = conn.execute(
                "SELECT request_hash, request_json, status FROM expert_call "
                "WHERE user_id = ? AND idempotency_key = ?",
                (user_id, f"mybot:{bot_id}:{run_id}"),
            ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row["status"], "succeeded")
        meta = json.loads(row["request_json"])
        self.assertEqual(meta["user_text"], user_text)
        self.assertEqual(meta["brief_fallback"], 0)
        self.assertEqual(meta["brief_version"], BRIEF_VERSION)
        self.assertEqual(meta["input_text"], drafted)
        self.assertEqual(meta["input"]["kind"], "text")
        self.assertEqual(meta["input"]["text"], drafted)
        self.assertNotEqual(row["request_hash"], "")


if __name__ == "__main__":
    unittest.main()
