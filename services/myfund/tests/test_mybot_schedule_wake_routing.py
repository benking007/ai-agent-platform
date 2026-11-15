# -*- coding: utf-8 -*-
"""到点唤醒由被唤醒的 bot 本地作答；任务说明只给模型，不画成用户气泡。"""
from __future__ import annotations

import unittest
import uuid
from unittest.mock import AsyncMock, patch

from app.agent_types import AgentResult
from app.db import get_conn, init_db
from app.mybot import _run_dict, execute_mybot_run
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
            "INSERT INTO mybot (user_id, name, persona, enabled) "
            "VALUES (?, ?, ?, 1)",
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

    async def _run_local(self, text: str, origin: str) -> AsyncMock:
        run_id = _seed_run(text, origin=origin)
        async def accepted_answer(*args,**kwargs):
            controller=kwargs["context"]["_mybot_work_turn"]
            task=controller.start_task("respond")
            controller.finish_task(task,{"status":"completed"},answer="该喝水了。")
            return AgentResult(answer="该喝水了。")
        light = AsyncMock(side_effect=accepted_answer)
        with (
            patch("app.mybot_billing.gate_local_turn"),
            patch("app.mybot_billing.charge_local_turn"),
            patch("app.agent_runtime.run_agent", new=light),
            patch("app.mybot_local._humanize_local_final",new=AsyncMock(side_effect=lambda draft,**_:draft)),
        ):
            await execute_mybot_run(run_id)
        light.assert_awaited()
        extra = light.await_args.kwargs["system_extra"]
        self.assertIn("不要写成研报", extra)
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
        await self._run_local("提醒你喝水", "schedule")

    async def test_wake_origin_stays_local(self) -> None:
        await self._run_local("提醒你喝水", "wake")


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
