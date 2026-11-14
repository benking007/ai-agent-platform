# -*- coding: utf-8 -*-
"""P2 on 模式：置信度门控 + 超时回退；shadow 行为不变。"""
from __future__ import annotations

import os


def setUpModule() -> None:
    """这些用例覆盖 Jev 回滚后的分流或专家接线。默认降级见 test_mybot_jev_demote.py。"""
    os.environ["MYBOT_JEV_DEMOTED"] = "0"


def tearDownModule() -> None:
    os.environ.pop("MYBOT_JEV_DEMOTED", None)


import json
import time
import unittest
import uuid
from unittest.mock import AsyncMock, patch

from app.db import get_conn, init_db
from app.mybot_decision import DecisionAnswers, MID_PREFER_BOT_TIP
from app.mybot_llm_decision import LlmSuggestion
from app.mybot_route import classify_mybot_intent


def _unique(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _seed_run(text: str) -> tuple[int, int, int]:
    username = _unique("onmode_user")
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO user (username, password_hash) VALUES (?, ?)",
            (username, "unused"),
        )
        user_id = int(cur.lastrowid)
        cur = conn.execute(
            "INSERT INTO mybot (user_id, name, persona, enabled, expert_mounted) "
            "VALUES (?, ?, ?, 1, 1)",
            (user_id, "on测", "只测 on 门控"),
        )
        bot_id = int(cur.lastrowid)
        cur = conn.execute(
            "INSERT INTO mybot_run (user_id, bot_id, status, user_message) "
            "VALUES (?, ?, 'running', ?)",
            (user_id, bot_id, text),
        )
        run_id = int(cur.lastrowid)
    return run_id, bot_id, user_id


def _audit_rows(run_id: int) -> list:
    with get_conn() as conn:
        return conn.execute(
            "SELECT shadow_destination, live_destination, fallback, answers_json "
            "FROM mybot_route_decision WHERE run_id = ? ORDER BY id",
            (int(run_id),),
        ).fetchall()


async def execute_mybot_run(run_id):
    """Drive the MYBOT_JEV_DEMOTED=0 routing branch directly; WorkTurn always runs local."""
    from app import mybot
    from app.mybot_stream import RunEventSink
    await mybot._execute_mybot_run(int(run_id), RunEventSink(int(run_id)))


class _FixedBackend:
    name = "fixed"

    def __init__(
        self,
        destination: str,
        confidence: float,
        needs: str = "no",
        fallback: bool = False,
        delay: float = 0.0,
    ) -> None:
        self.destination = destination
        self.confidence = confidence
        self.needs = needs
        self.fallback = fallback
        self.delay = delay

    def decide(self, state, questions):
        if self.delay:
            time.sleep(self.delay)
        return DecisionAnswers(
            answers={
                "route": {"type": "choice", "value": self.destination},
                "needs_expert": {
                    "type": "noul",
                    "value": self.needs,
                    "p_yes": 0.88 if self.needs == "yes" else 0.1,
                },
            },
            confidence=self.confidence,
            destination=self.destination,
            fallback=self.fallback,
        )


class ExecuteOnModeGateTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        self._llm_off = patch.dict("os.environ", {"MYBOT_LLM_SHADOW": "off"})
        self._llm_off.start()
        self.addCleanup(self._llm_off.stop)

    async def test_on_high_confidence_expert_hits_expert_call(self):
        run_id, _bot_id, _user_id = _seed_run("600519 现在多少钱")

        class _Result:
            envelope = {
                "status": "succeeded",
                "answer": {"text": "专家接管"},
                "error": {},
            }

        local = AsyncMock(side_effect=AssertionError("high-conf expert must not stay local"))
        expert = AsyncMock(return_value=_Result())
        with (
            patch.dict("os.environ", {"MYBOT_DECISION_ROUTING": "on"}),
            patch(
                "app.mybot_decision.get_decision_backend",
                return_value=_FixedBackend("expert_research", 0.9, needs="yes"),
            ),
            patch(
                "app.mybot_llm_decision.classify_llm_route",
                return_value=LlmSuggestion(
                    route="expert_research",
                    needs_expert=True,
                    destination="expert",
                    confidence=0.9,
                    rationale="高置信专家",
                ),
            ),
            patch("app.mybot.execute_local_turn", new=local),
            patch("app.mybot.create_expert_call", new=expert),
        ):
            await execute_mybot_run(run_id)
        expert.assert_awaited_once()
        local.assert_not_called()
        rows = _audit_rows(run_id)
        self.assertEqual(rows[0]["live_destination"], "expert")
        self.assertEqual(int(rows[0]["fallback"]), 0)

    async def test_on_mid_confidence_stays_local_and_adds_tip(self):
        run_id, _bot_id, _user_id = _seed_run("帮我写一份茅台研报")
        local = AsyncMock(return_value="先留在 Bot 短答")
        expert = AsyncMock(side_effect=AssertionError("mid-conf must not bill ExpertCall"))
        with (
            patch.dict("os.environ", {"MYBOT_DECISION_ROUTING": "on"}),
            patch(
                "app.mybot_decision.get_decision_backend",
                return_value=_FixedBackend("expert_research", 0.62, needs="yes"),
            ),
            patch("app.mybot.execute_local_turn", new=local),
            patch("app.mybot.create_expert_call", new=expert),
        ):
            await execute_mybot_run(run_id)
        local.assert_awaited_once()
        expert.assert_not_called()
        with get_conn() as conn:
            run = conn.execute(
                "SELECT status, answer FROM mybot_run WHERE id = ?", (run_id,)
            ).fetchone()
        self.assertEqual(run["status"], "succeeded")
        self.assertIn("先留在 Bot", run["answer"])
        self.assertIn("请专家", run["answer"])
        self.assertIn(MID_PREFER_BOT_TIP, run["answer"])
        rows = _audit_rows(run_id)
        self.assertEqual(rows[0]["live_destination"], "local")
        answers = json.loads(rows[0]["answers_json"])
        self.assertEqual(answers["on_mode"]["reason"], "mid_prefer_bot")

    async def test_on_low_confidence_falls_back_to_keyword_expert(self):
        text = "帮我写一份茅台研报"
        self.assertEqual(classify_mybot_intent(text).destination, "expert")
        run_id, _bot_id, _user_id = _seed_run(text)

        class _Result:
            envelope = {
                "status": "succeeded",
                "answer": {"text": "关键词专家"},
                "error": {},
            }

        local = AsyncMock(side_effect=AssertionError("low-conf must use keyword dest"))
        expert = AsyncMock(return_value=_Result())
        with (
            patch.dict("os.environ", {"MYBOT_DECISION_ROUTING": "on"}),
            patch(
                "app.mybot_decision.get_decision_backend",
                return_value=_FixedBackend("local_chat", 0.4, needs="no"),
            ),
            patch("app.mybot.execute_local_turn", new=local),
            patch("app.mybot.create_expert_call", new=expert),
        ):
            await execute_mybot_run(run_id)
        expert.assert_awaited_once()
        local.assert_not_called()
        rows = _audit_rows(run_id)
        self.assertEqual(rows[0]["live_destination"], "expert")
        self.assertEqual(rows[0]["shadow_destination"], "local_chat")
        self.assertEqual(int(rows[0]["fallback"]), 1)

    async def test_on_timeout_falls_back_to_keyword_and_writes_audit(self):
        run_id, _bot_id, _user_id = _seed_run("600519 现在多少钱")
        local = AsyncMock(return_value="超时回退行情")
        expert = AsyncMock(side_effect=AssertionError("timeout must keep keyword local"))
        with (
            patch.dict(
                "os.environ",
                {"MYBOT_DECISION_ROUTING": "on", "MYBOT_DECISION_TIMEOUT_SEC": "0.05"},
            ),
            patch(
                "app.mybot_decision.get_decision_backend",
                return_value=_FixedBackend("expert_research", 0.95, needs="yes", delay=1.0),
            ),
            patch("app.mybot.execute_local_turn", new=local),
            patch("app.mybot.create_expert_call", new=expert),
        ):
            await execute_mybot_run(run_id)
        local.assert_awaited_once()
        expert.assert_not_called()
        rows = _audit_rows(run_id)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["live_destination"], "local")
        self.assertEqual(int(rows[0]["fallback"]), 1)
        answers = json.loads(rows[0]["answers_json"])
        self.assertEqual(answers.get("error"), "timeout")

    async def test_shadow_still_ignores_jev_destination(self):
        run_id, _bot_id, _user_id = _seed_run("600519 现在多少钱")
        local = AsyncMock(return_value="影子仍本地")
        expert = AsyncMock(side_effect=AssertionError("shadow must not change dest"))
        with (
            patch.dict("os.environ", {"MYBOT_DECISION_ROUTING": "shadow"}),
            patch(
                "app.mybot_decision.get_decision_backend",
                return_value=_FixedBackend("expert_research", 0.95, needs="yes"),
            ),
            patch("app.mybot.execute_local_turn", new=local),
            patch("app.mybot.create_expert_call", new=expert),
        ):
            await execute_mybot_run(run_id)
        local.assert_awaited_once()
        expert.assert_not_called()
        rows = _audit_rows(run_id)
        self.assertEqual(rows[0]["live_destination"], "local")
        self.assertEqual(rows[0]["shadow_destination"], "expert_research")


if __name__ == "__main__":
    unittest.main()
