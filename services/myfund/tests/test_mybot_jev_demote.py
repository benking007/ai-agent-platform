# -*- coding: utf-8 -*-
"""Jev 降级：对话入口一律 mybot agent。回滚才恢复分流和到价短路。"""
from __future__ import annotations

import json
import os
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.agent_types import AgentResult
from app.db import get_conn, init_db
from app.mybot import execute_mybot_run
from app.mybot_decision import jev_demoted
from app.mybot_dispatch import DispatchBrief


def _unique(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _seed_run(
    text: str,
    *,
    origin: str = "message",
    status: str = "running",
    answer: str = "",
    bot_id: int | None = None,
    user_id: int | None = None,
) -> tuple[int, int, int]:
    with get_conn() as conn:
        if bot_id is None or user_id is None:
            cur = conn.execute(
                "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                (_unique("jev_user"), "unused"),
            )
            user_id = int(cur.lastrowid)
            cur = conn.execute(
                "INSERT INTO mybot (user_id, name, persona, enabled, expert_mounted) "
                "VALUES (?, ?, ?, 1, 1)",
                (user_id, "牛马", "研究助手"),
            )
            bot_id = int(cur.lastrowid)
        cur = conn.execute(
            "INSERT INTO mybot_run (user_id, bot_id, status, user_message, answer, origin) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (user_id, bot_id, status, text, answer, origin),
        )
        return int(cur.lastrowid), int(bot_id), int(user_id)


def _audit(run_id: int) -> dict:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT live_destination, answers_json FROM mybot_route_decision "
            "WHERE run_id = ? ORDER BY id DESC LIMIT 1",
            (int(run_id),),
        ).fetchone()
    assert row is not None
    answers = json.loads(row["answers_json"])
    return {"live_destination": row["live_destination"], "answers": answers}


class JevDemotedFlagTests(unittest.TestCase):
    def test_default_unknown_and_rollback_values(self):
        with patch.dict("os.environ", {}, clear=False):
            os.environ.pop("MYBOT_JEV_DEMOTED", None)
            self.assertTrue(jev_demoted())
        with patch.dict("os.environ", {"MYBOT_JEV_DEMOTED": "maybe"}):
            self.assertTrue(jev_demoted())
        for raw in ("0", "off", "false", "no"):
            with self.subTest(raw=raw):
                with patch.dict("os.environ", {"MYBOT_JEV_DEMOTED": raw}):
                    self.assertFalse(jev_demoted())


class JevDemotedEntryTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        init_db()

    def _routing_on(self) -> dict[str, str]:
        return {
            "MYBOT_JEV_DEMOTED": "1",
            "MYBOT_DECISION_ROUTING": "on",
            "MYBOT_DECISION_CUTOVER": "on",
            "MYBOT_LLM_SHADOW": "on",
            "MYBOT_EMBED_SHADOW": "on",
        }

    async def _run_demoted(self, text: str, *, local_answer: str = "本地回答。"):
        run_id, bot_id, user_id = _seed_run(text)
        local = AsyncMock(return_value=local_answer)
        expert = AsyncMock(side_effect=AssertionError("demoted chat must not ExpertCall"))
        brief = AsyncMock(side_effect=AssertionError("demoted chat must not compose a brief"))
        fulfill = patch(
            "app.price_alert_compile.fulfill_price_alert_turn",
            side_effect=AssertionError("demoted chat must not precompile"),
        )
        with (
            patch.dict("os.environ", self._routing_on(), clear=False),
            patch(
                "app.mybot_llm_decision.classify_llm_route",
                side_effect=AssertionError("demoted chat must not classify"),
            ),
            patch(
                "app.mybot.maybe_record_shadow_decision",
                side_effect=AssertionError("demoted chat must not route"),
            ),
            patch("app.mybot.execute_local_turn", new=local),
            patch("app.mybot.compose_dispatch_brief", new=brief),
            patch("app.mybot.create_expert_call", new=expert),
            fulfill,
        ):
            await execute_mybot_run(run_id)
        return run_id, bot_id, user_id, local, expert, brief

    async def test_deep_analysis_stays_local_when_routing_and_cutover_on(self):
        text = "帮我写一份茅台深度研报"
        run_id, _bot_id, _user_id, local, expert, brief = await self._run_demoted(text)
        local.assert_awaited_once()
        expert.assert_not_called()
        brief.assert_not_called()
        self.assertIn(text, local.await_args.kwargs["text"])
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, answer FROM mybot_run WHERE id = ?",
                (run_id,),
            ).fetchone()
        self.assertEqual(row["status"], "succeeded")
        self.assertEqual(row["answer"], "本地回答。")
        audit = _audit(run_id)
        self.assertEqual(audit["live_destination"], "local")
        self.assertEqual(audit["answers"]["jev_demoted"], 1)
        self.assertEqual(audit["answers"]["live_source"], "local_forced")

    async def test_price_alert_is_not_precompiled(self):
        text = "盯伦敦金低于4000高于4200提醒我"
        run_id, bot_id, user_id, local, expert, _brief = await self._run_demoted(
            text, local_answer="我来按你的条件设提醒。"
        )
        local.assert_awaited_once()
        expert.assert_not_called()
        self.assertIn(text, local.await_args.kwargs["text"])
        with get_conn() as conn:
            task = conn.execute(
                "SELECT id FROM automation_task WHERE user_id = ? AND bot_id = ?",
                (user_id, bot_id),
            ).fetchone()
            row = conn.execute(
                "SELECT status, answer FROM mybot_run WHERE id = ?",
                (run_id,),
            ).fetchone()
        self.assertIsNone(task)
        self.assertEqual(row["status"], "succeeded")
        self.assertIn("设提醒", row["answer"])
        audit = _audit(run_id)
        self.assertEqual(audit["answers"]["live_source"], "local_forced")

    async def test_history_still_reaches_the_local_agent(self):
        prior_id, bot_id, user_id = _seed_run(
            "600570 价格多少钱",
            status="succeeded",
            answer="恒生电子现价 20.52",
        )
        with get_conn() as conn:
            conn.execute(
                "UPDATE mybot_run SET finished_at = CURRENT_TIMESTAMP WHERE id = ?",
                (prior_id,),
            )
        run_id, _, _ = _seed_run(
            "现在适合买吗", bot_id=bot_id, user_id=user_id
        )
        light = AsyncMock(return_value=AgentResult(answer="仍看恒生电子。"))
        with (
            patch.dict("os.environ", self._routing_on(), clear=False),
            patch("app.agent_runtime.run_agent", new=light),
            patch(
                "app.price_alert_compile.fulfill_price_alert_turn",
                side_effect=AssertionError("must not precompile"),
            ),
            patch("app.mybot.create_expert_call", new=AsyncMock()),
        ):
            await execute_mybot_run(run_id)
        light.assert_awaited()
        extra = light.await_args.kwargs["system_extra"]
        evidence = "\n".join(
            str(item.get("content") or "")
            for item in light.await_args.kwargs["history"]
        )
        self.assertIn("600570", evidence)
        self.assertIn("价格多少钱", evidence)
        self.assertNotIn("600570", extra)
        self.assertEqual(light.await_args.kwargs["context"]["surface"], "mybot_local")
        audit = _audit(run_id)
        self.assertEqual(audit["answers"]["jev_demoted"], 1)
        self.assertIn("history_pack", audit["answers"])

    async def test_rollback_restores_expert_dispatch(self):
        text = "帮我写一份茅台深度研报"
        run_id, _bot_id, _user_id = _seed_run(text)
        local = AsyncMock(side_effect=AssertionError("rollback expert must not stay local"))
        expert = AsyncMock(
            return_value=SimpleNamespace(
                envelope={"status": "succeeded", "answer": {"text": "专家稿"}}
            )
        )
        brief = AsyncMock(
            return_value=DispatchBrief(
                text=f"## 需求内容\n{text}",
                fallback=True,
                user_text=text,
                exec_text=text,
            )
        )
        with (
            patch.dict(
                "os.environ",
                {
                    "MYBOT_JEV_DEMOTED": "0",
                    "MYBOT_DECISION_ROUTING": "off",
                    "MYBOT_DECISION_CUTOVER": "off",
                    "MYBOT_LLM_SHADOW": "off",
                    "MYBOT_EMBED_SHADOW": "off",
                },
                clear=False,
            ),
            patch("app.mybot.execute_local_turn", new=local),
            patch("app.mybot.compose_dispatch_brief", new=brief),
            patch("app.mybot.create_expert_call", new=expert),
            patch("app.mybot.emit_progress_ack", new=AsyncMock(return_value=None)),
        ):
            await execute_mybot_run(run_id)
        local.assert_not_called()
        expert.assert_awaited_once()
        self.assertIn(text, expert.await_args.kwargs["input_text"])

    async def test_rollback_restores_price_alert_preempt(self):
        text = "茅台跌破1300提醒我"
        run_id, _bot_id, _user_id = _seed_run(text)
        local = AsyncMock(side_effect=AssertionError("rollback preempt must not call the agent"))
        expert = AsyncMock(side_effect=AssertionError("rollback preempt must not ExpertCall"))
        with (
            patch.dict(
                "os.environ",
                {
                    "MYBOT_JEV_DEMOTED": "0",
                    "MYBOT_DECISION_ROUTING": "on",
                    "MYBOT_DECISION_CUTOVER": "on",
                },
                clear=False,
            ),
            patch(
                "app.price_alert_compile.fulfill_price_alert_turn",
                return_value={"answer": "已设好到价。"},
            ) as fulfill,
            patch(
                "app.mybot.maybe_record_shadow_decision",
                side_effect=AssertionError("preempt returns before routing"),
            ),
            patch("app.mybot.execute_local_turn", new=local),
            patch("app.mybot.create_expert_call", new=expert),
        ):
            await execute_mybot_run(run_id)
        fulfill.assert_called_once()
        local.assert_not_called()
        expert.assert_not_called()
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, answer FROM mybot_run WHERE id = ?",
                (run_id,),
            ).fetchone()
        self.assertEqual(row["status"], "succeeded")
        self.assertEqual(row["answer"], "已设好到价。")


if __name__ == "__main__":
    unittest.main()
