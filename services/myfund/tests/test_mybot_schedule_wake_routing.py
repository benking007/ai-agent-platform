# -*- coding: utf-8 -*-
"""到点唤醒默认本地，不进 ExpertCall。

交互分流仍把「提醒」判成 expert_deep。那条规则不适用于 origin=schedule/wake。
投研定时也留在本地短答。对话入口不再因「请专家」自动升 ExpertCall。
"""
from __future__ import annotations

import unittest
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

from app.agent_types import AgentResult
from app.db import get_conn, init_db
from app.mybot import _run_dict, execute_mybot_run
from app.mybot_decision import EXPERT_GATE_TIP, RoutedLive
from app.mybot_route import classify_mybot_intent
from app.mybot_route_correction import load_prior_turn
from app.mybot_route_dicts import invalidate_route_dict_cache
from app.mybot_wake import visible_chat_user_text


def _unique(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _seed_bot(persona: str = "黄金分析师") -> tuple[int, int]:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO user (username, password_hash) VALUES (?, ?)",
            (_unique("wake_user"), "unused"),
        )
        user_id = int(cur.lastrowid)
        cur = conn.execute(
            "INSERT INTO mybot (user_id, name, persona, enabled, expert_mounted) "
            "VALUES (?, ?, ?, 1, 1)",
            (user_id, "牛马", persona),
        )
        bot_id = int(cur.lastrowid)
    return bot_id, user_id


def _seed_run(text: str, *, origin: str, persona: str = "黄金分析师") -> int:
    bot_id, user_id = _seed_bot(persona)
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO mybot_run (user_id, bot_id, status, user_message, origin) "
            "VALUES (?, ?, 'running', ?, ?)",
            (user_id, bot_id, text, origin),
        )
        return int(cur.lastrowid)


class ScheduleWakeStaysLocalTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        init_db()

    def setUp(self) -> None:
        invalidate_route_dict_cache()

    async def _run_local(self, text: str, origin: str) -> AsyncMock:
        run_id = _seed_run(text, origin=origin)
        expert = AsyncMock(side_effect=AssertionError("wake must not create ExpertCall"))
        brief = AsyncMock(side_effect=AssertionError("wake must not compose expert brief"))
        light = AsyncMock(return_value=AgentResult(answer="该喝水了。"))
        # 即使决策路由想升专家，唤醒也不跟随。
        routed = MagicMock(return_value=RoutedLive(destination="expert", reason="on"))
        with (
            patch.dict("os.environ", {"MYBOT_DECISION_ROUTING": "on"}, clear=False),
            patch("app.mybot.maybe_record_shadow_decision", new=routed),
            patch("app.mybot.create_expert_call", new=expert),
            patch("app.mybot.compose_dispatch_brief", new=brief),
            patch("app.agent_runtime.run_agent", new=light),
        ):
            await execute_mybot_run(run_id)
        expert.assert_not_called()
        brief.assert_not_called()
        routed.assert_not_called()
        light.assert_awaited()
        extra = light.await_args.kwargs["system_extra"]
        allow = light.await_args.kwargs["tools_allowlist"]
        self.assertIn("不要写成研报", extra)
        self.assertIn("不要调用 create_bot_price_alert", extra)
        self.assertNotIn("create_bot_price_alert", allow)
        self.assertNotIn("create_bot_schedule", allow)
        self.assertIn("quote_a_realtime", allow)
        self.assertNotIn("不会自动打开专家", extra)
        self.assertNotIn("交给专家", extra)
        self.assertNotIn("才走原来的分流", extra)
        # 任务说明仍交给模型，只是不进对话气泡。
        self.assertIn(text, str(light.await_args.args[1]))
        self.assertEqual(light.await_args.kwargs["context"]["surface"], "mybot_local")
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, answer FROM mybot_run WHERE id = ?",
                (run_id,),
            ).fetchone()
        self.assertEqual(row["status"], "succeeded")
        self.assertIn("喝水", row["answer"])
        return light

    async def test_schedule_water_reminder_stays_local(self) -> None:
        self.assertEqual(classify_mybot_intent("提醒你喝水").destination, "expert")
        self.assertEqual(classify_mybot_intent("提醒你喝水").reason, "deep_work")
        await self._run_local("提醒你喝水", "schedule")

    async def test_wake_origin_stays_local(self) -> None:
        await self._run_local("提醒你喝水", "wake")

    async def test_incident_prompt_stays_local_even_if_routing_disabled(self) -> None:
        """「5分钟后通知我喝水」本身不含专家关键词；关本地分流时交互默认专家。"""
        run_id = _seed_run("5分钟后通知我喝水", origin="schedule")
        expert = AsyncMock(side_effect=AssertionError("incident wake must stay local"))
        brief = AsyncMock(side_effect=AssertionError("incident wake must stay local"))
        light = AsyncMock(return_value=AgentResult(answer="记得喝水。"))
        with (
            patch("app.mybot.local_routing_enabled", return_value=False),
            patch("app.mybot.create_expert_call", new=expert),
            patch("app.mybot.compose_dispatch_brief", new=brief),
            patch("app.agent_runtime.run_agent", new=light),
        ):
            await execute_mybot_run(run_id)
        expert.assert_not_called()
        brief.assert_not_called()
        light.assert_awaited()

    async def test_investment_schedule_is_not_forced_into_expert(self) -> None:
        """关键词会把研报判成专家；唤醒不跟随，也不再预告下一句自动升专家。"""
        text = "帮我写一份黄金分析研报"
        self.assertEqual(classify_mybot_intent(text).destination, "expert")
        run_id = _seed_run(text, origin="schedule")
        expert = AsyncMock(side_effect=AssertionError("schedule must not force ExpertCall"))
        brief = AsyncMock(side_effect=AssertionError("schedule must not compose expert brief"))
        light = AsyncMock(return_value=AgentResult(answer="这轮先不写研报。要深度报告请再说「请专家」。"))
        with (
            patch("app.mybot.create_expert_call", new=expert),
            patch("app.mybot.compose_dispatch_brief", new=brief),
            patch("app.agent_runtime.run_agent", new=light),
        ):
            await execute_mybot_run(run_id)
        expert.assert_not_called()
        brief.assert_not_called()
        extra = light.await_args.kwargs["system_extra"]
        self.assertNotIn("不会自动打开专家", extra)
        self.assertNotIn("自动派给专家", extra)
        self.assertNotIn("交给专家", extra)

    async def test_chat_reminder_keyword_stays_local_when_llm_says_no(self) -> None:
        """关键词仍把「提醒」标成专家候选；降级后不调路由 LLM，直接留在本地。"""
        decision = classify_mybot_intent("提醒你喝水")
        self.assertEqual(decision.destination, "expert")
        self.assertEqual(decision.reason, "deep_work")
        bot_id, user_id = _seed_bot()
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO mybot_run (user_id, bot_id, status, user_message, origin) "
                "VALUES (?, ?, 'running', ?, 'message')",
                (user_id, bot_id, "提醒你喝水"),
            )
            run_id = int(cur.lastrowid)
        expert = AsyncMock(side_effect=AssertionError("llm no must not open ExpertCall"))
        brief = AsyncMock(side_effect=AssertionError("llm no must not compose expert brief"))
        light = AsyncMock(return_value="好，到点提醒你喝水。")
        with (
            patch.dict(
                "os.environ",
                {
                    "MYBOT_JEV_DEMOTED": "1",
                    "MYBOT_DECISION_ROUTING": "on",
                    "MYBOT_DECISION_CUTOVER": "on",
                },
                clear=False,
            ),
            patch(
                "app.mybot_llm_decision.classify_llm_route",
                side_effect=AssertionError("demoted chat must not classify"),
            ),
            patch("app.mybot.compose_dispatch_brief", new=brief),
            patch("app.mybot.create_expert_call", new=expert),
            patch("app.mybot.execute_local_turn", new=light),
        ):
            await execute_mybot_run(run_id)
        light.assert_awaited()
        expert.assert_not_called()
        brief.assert_not_called()
        self.assertEqual(light.await_args.kwargs["image_paths"], [])
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, answer FROM mybot_run WHERE id = ?",
                (run_id,),
            ).fetchone()
        self.assertEqual(row["status"], "succeeded")
        self.assertIn("喝水", row["answer"])
        self.assertNotIn(EXPERT_GATE_TIP, row["answer"])


class WakePromptVisibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        init_db()

    def test_visible_chat_text_drops_schedule_wake_and_peer_turns(self) -> None:
        prompt = "提醒用户喝水，一句话即可。"
        self.assertEqual(visible_chat_user_text("schedule", prompt), "")
        self.assertEqual(visible_chat_user_text("WAKE", prompt), "")
        self.assertEqual(visible_chat_user_text("peer", prompt), "")
        self.assertEqual(visible_chat_user_text("peer_reply", prompt), "")
        self.assertEqual(visible_chat_user_text("message", prompt), prompt)
        self.assertEqual(visible_chat_user_text("", "你好"), "你好")
        self.assertEqual(visible_chat_user_text(None, "你好"), "你好")

    def test_run_dict_hides_wake_prompt_but_keeps_typed_message(self) -> None:
        prompt = "提醒用户喝水，一句话即可。"
        wake_id = _seed_run(prompt, origin="schedule")
        with get_conn() as conn:
            row = conn.execute(
                "SELECT * FROM mybot_run WHERE id = ?",
                (wake_id,),
            ).fetchone()
        view = _run_dict(row)
        self.assertEqual(row["user_message"], prompt)
        self.assertEqual(view["user_message"], "")
        self.assertEqual(view["origin"], "schedule")

        typed_id = _seed_run("今天天气如何", origin="message")
        with get_conn() as conn:
            typed = conn.execute(
                "SELECT * FROM mybot_run WHERE id = ?",
                (typed_id,),
            ).fetchone()
        typed_view = _run_dict(typed)
        self.assertEqual(typed_view["user_message"], "今天天气如何")
        self.assertEqual(typed_view["origin"], "message")

    def test_stored_wake_prompt_remains_prior_for_please_expert(self) -> None:
        """下一句「请专家」仍能拿到任务原文，只是聊天里不显示那一句。"""
        prompt = "帮我写一份黄金分析研报"
        wake_id = _seed_run(prompt, origin="wake")
        with get_conn() as conn:
            row = conn.execute(
                "SELECT user_id, bot_id FROM mybot_run WHERE id = ?",
                (wake_id,),
            ).fetchone()
            cur = conn.execute(
                "INSERT INTO mybot_run (user_id, bot_id, status, user_message, origin) "
                "VALUES (?, ?, 'running', ?, 'message')",
                (int(row["user_id"]), int(row["bot_id"]), "请专家"),
            )
            follow_id = int(cur.lastrowid)
            user_id = int(row["user_id"])
            bot_id = int(row["bot_id"])
        prior = load_prior_turn(
            bot_id=bot_id, user_id=user_id, before_run_id=follow_id
        )
        self.assertIsNotNone(prior)
        self.assertEqual(prior.user_message, prompt)
