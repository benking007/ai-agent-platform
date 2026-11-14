# -*- coding: utf-8 -*-
"""P1 纠偏闭环：升/降档 NL → 当轮重路由 + route_example；不改关键词表。"""
from __future__ import annotations

import os


def setUpModule() -> None:
    """这些用例覆盖 Jev 回滚后的分流或专家接线。默认降级见 test_mybot_jev_demote.py。"""
    os.environ["MYBOT_JEV_DEMOTED"] = "0"


def tearDownModule() -> None:
    os.environ.pop("MYBOT_JEV_DEMOTED", None)


import unittest
import uuid
from unittest.mock import AsyncMock, patch

from app.db import get_conn, init_db
from app.mybot_decision import DecisionAnswers
from app.mybot_route import classify_mybot_intent
from app.mybot_route_correction import (
    detect_route_correction,
    persist_route_example,
    resolve_route_correction,
)
from app.mybot_route_dicts import invalidate_route_dict_cache, patterns_snapshot
from app.route_question_bank import ROUTE_OPTIONS


def _unique(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _seed_bot() -> tuple[int, int]:
    username = _unique("corr_user")
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO user (username, password_hash) VALUES (?, ?)",
            (username, "unused"),
        )
        user_id = int(cur.lastrowid)
        cur = conn.execute(
            "INSERT INTO mybot (user_id, name, persona, enabled, expert_mounted) "
            "VALUES (?, ?, ?, 1, 1)",
            (user_id, "纠偏测", "只测纠偏"),
        )
        bot_id = int(cur.lastrowid)
    return bot_id, user_id


def _seed_run(text: str, *, bot_id: int | None = None, user_id: int | None = None) -> tuple[int, int, int]:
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


def _example_rows(*, text: str | None = None, bot_id: int | None = None) -> list:
    with get_conn() as conn:
        sql = (
            "SELECT text, gold_route, source, status, bot_id, user_id, decision_id "
            "FROM route_example WHERE 1=1"
        )
        params: list = []
        if text is not None:
            sql += " AND text = ?"
            params.append(text)
        if bot_id is not None:
            sql += " AND bot_id = ?"
            params.append(int(bot_id))
        sql += " ORDER BY id"
        return conn.execute(sql, params).fetchall()


def _keyword_snapshot() -> tuple[str, ...]:
    return patterns_snapshot("keyword")


async def execute_mybot_run(run_id):
    """Drive the MYBOT_JEV_DEMOTED=0 routing branch directly; WorkTurn always runs local."""
    from app import mybot
    from app.mybot_stream import RunEventSink
    await mybot._execute_mybot_run(int(run_id), RunEventSink(int(run_id)))


class DetectRouteCorrectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        invalidate_route_dict_cache()

    def test_upgrade_and_downgrade_triggers(self):
        cases = (
            ("找专家", "expert_research", "user_correct"),
            ("要深度分析", "expert_research", "user_correct"),
            ("这种该出研报", "expert_research", "user_correct"),
            ("这该专家处理", "expert_research", "user_correct"),
            ("这该专家", "expert_research", "user_correct"),
            ("这种该走自动化", "expert_strategy", "user_correct"),
            ("帮我做成策略", "expert_strategy", "user_correct"),
            ("这个要做因子", "expert_factor", "user_correct"),
            ("不用专家", "local_chat", "user_correct"),
            ("本地查一下就行", "local_chat", "user_correct"),
            ("本地就行", "local_chat", "user_correct"),
            ("请专家", "expert_research", "explicit_expert"),
            ("请专家看看茅台", "expert_research", "explicit_expert"),
        )
        for text, gold, source in cases:
            with self.subTest(text=text):
                hit = detect_route_correction(text)
                self.assertIsNotNone(hit, text)
                self.assertEqual(hit[0], gold, text)
                self.assertEqual(hit[1], source, text)

    def test_downgrade_wins_over_expert_substring(self):
        hit = detect_route_correction("不用专家，本地查一下就行")
        self.assertEqual(hit[0], "local_chat")
        self.assertEqual(hit[1], "user_correct")
        self.assertEqual(classify_mybot_intent("不用专家").destination, "expert")

    def test_plain_quote_is_not_correction(self):
        self.assertIsNone(detect_route_correction("600519 现在多少钱"))
        self.assertIsNone(detect_route_correction("再看一眼"))
        self.assertIsNone(detect_route_correction("帮我写一份茅台研报"))


class PersistRouteExampleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def test_dedupe_same_text_and_gold_route(self):
        text = f"茅台该深度分析 {_unique('dup')}"
        first = persist_route_example(
            text=text,
            gold_route="expert_research",
            source="user_correct",
            bot_id=1,
            user_id=1,
        )
        second = persist_route_example(
            text=f"  {text}  ",
            gold_route="expert_research",
            source="user_correct",
            bot_id=2,
            user_id=2,
        )
        self.assertIsNotNone(first)
        self.assertEqual(first, second)
        rows = _example_rows(text=text)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["gold_route"], "expert_research")
        self.assertEqual(rows[0]["status"], "pending_review")

    def test_same_text_different_gold_is_not_deduped(self):
        text = f"边界样例 {_unique('split')}"
        persist_route_example(text=text, gold_route="expert_research", source="user_correct")
        persist_route_example(text=text, gold_route="local_chat", source="user_correct")
        rows = _example_rows(text=text)
        self.assertEqual({row["gold_route"] for row in rows}, {"expert_research", "local_chat"})

    def test_correction_does_not_mutate_keyword_tables(self):
        before = _keyword_snapshot()
        quote = "600570 现价"
        self.assertEqual(classify_mybot_intent(quote).destination, "local")
        persist_route_example(
            text=quote,
            gold_route="expert_research",
            source="user_correct",
        )
        after = _keyword_snapshot()
        self.assertEqual(after, before)
        self.assertEqual(classify_mybot_intent(quote).destination, "local")
        self.assertFalse(any(item.endswith("|这该专家") for item in before))
        self.assertFalse(any(item.endswith("|不用专家") for item in before))
        self.assertFalse(any("麦放" in item for item in before))


class ExecuteCorrectionTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        self._llm_off = patch.dict("os.environ", {"MYBOT_LLM_SHADOW": "off"})
        self._llm_off.start()
        self.addCleanup(self._llm_off.stop)

    async def test_upgrade_nl_routes_expert_and_writes_sample(self):
        prior_text = "600519 现在多少钱"
        prior_id, bot_id, user_id = _seed_run(prior_text)
        _finish_run(prior_id, "行情 1680")
        run_id, _, _ = _seed_run("这该专家", bot_id=bot_id, user_id=user_id)

        class _Result:
            envelope = {
                "status": "succeeded",
                "answer": {"text": "专家接管"},
                "error": {},
            }

        local = AsyncMock(side_effect=AssertionError("upgrade must go ExpertCall"))
        expert = AsyncMock(return_value=_Result())
        with (
            patch.dict("os.environ", {"MYBOT_DECISION_ROUTING": "off"}),
            patch("app.mybot.execute_local_turn", new=local),
            patch("app.mybot.create_expert_call", new=expert),
        ):
            await execute_mybot_run(run_id)
        expert.assert_awaited_once()
        local.assert_not_called()
        self.assertIn(prior_text, expert.await_args.kwargs["input_text"])
        rows = _example_rows(text=prior_text, bot_id=bot_id)
        self.assertTrue(rows)
        self.assertEqual(rows[-1]["gold_route"], "expert_research")
        self.assertEqual(rows[-1]["source"], "user_correct")
        self.assertEqual(rows[-1]["status"], "pending_review")
        self.assertEqual(int(rows[-1]["bot_id"]), bot_id)
        self.assertEqual(int(rows[-1]["user_id"]), user_id)

    async def test_downgrade_nl_routes_local_and_writes_sample(self):
        prior_id, bot_id, user_id = _seed_run("帮我写一份茅台研报")
        _finish_run(prior_id, "研报摘要")
        run_id, _, _ = _seed_run("不用专家", bot_id=bot_id, user_id=user_id)
        self.assertEqual(classify_mybot_intent("不用专家").destination, "expert")

        local = AsyncMock(return_value="改走本地短答")
        expert = AsyncMock(side_effect=AssertionError("downgrade must stay local"))
        with (
            patch.dict("os.environ", {"MYBOT_DECISION_ROUTING": "shadow"}),
            patch("app.mybot.execute_local_turn", new=local),
            patch("app.mybot.create_expert_call", new=expert),
        ):
            await execute_mybot_run(run_id)
        local.assert_awaited_once()
        expert.assert_not_called()
        self.assertIn("帮我写一份茅台研报", local.await_args.kwargs["text"])
        rows = _example_rows(text="帮我写一份茅台研报", bot_id=bot_id)
        self.assertTrue(rows)
        self.assertIn(rows[-1]["gold_route"], {"local_lookup", "local_chat"})
        self.assertEqual(rows[-1]["source"], "user_correct")
        self.assertEqual(rows[-1]["status"], "pending_review")

    async def test_explicit_expert_writes_sample_and_stays_expert(self):
        run_id, bot_id, user_id = _seed_run("请专家看看茅台")

        class _Result:
            envelope = {
                "status": "succeeded",
                "answer": {"text": "专家看了"},
                "error": {},
            }

        local = AsyncMock(side_effect=AssertionError("请专家 must stay expert"))
        expert = AsyncMock(return_value=_Result())
        with (
            patch.dict("os.environ", {"MYBOT_DECISION_ROUTING": "off"}),
            patch("app.mybot.execute_local_turn", new=local),
            patch("app.mybot.create_expert_call", new=expert),
        ):
            await execute_mybot_run(run_id)
        expert.assert_awaited_once()
        rows = _example_rows(text="请专家看看茅台")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["gold_route"], "expert_research")
        self.assertEqual(rows[0]["source"], "explicit_expert")
        self.assertEqual(int(rows[0]["bot_id"]), bot_id)
        self.assertEqual(int(rows[0]["user_id"]), user_id)

    async def test_on_mode_jev_cannot_override_correction(self):
        prior_id, bot_id, user_id = _seed_run("600519 行情纠偏测")
        _finish_run(prior_id)
        run_id, _, _ = _seed_run("这该专家", bot_id=bot_id, user_id=user_id)

        class ForceLocal:
            name = "force_local"

            def decide(self, state, questions):
                return DecisionAnswers(
                    answers={"route": {"type": "choice", "value": "local_chat"}},
                    confidence=0.9,
                    destination="local_chat",
                )

        class _Result:
            envelope = {
                "status": "succeeded",
                "answer": {"text": "纠偏仍升专家"},
                "error": {},
            }

        local = AsyncMock(side_effect=AssertionError("correction beats Jev on"))
        expert = AsyncMock(return_value=_Result())
        with (
            patch.dict("os.environ", {"MYBOT_DECISION_ROUTING": "on"}),
            patch("app.mybot_decision.get_decision_backend", return_value=ForceLocal()),
            patch("app.mybot.execute_local_turn", new=local),
            patch("app.mybot.create_expert_call", new=expert),
        ):
            await execute_mybot_run(run_id)
        expert.assert_awaited_once()
        local.assert_not_called()

    async def test_normal_quote_does_not_write_sample(self):
        run_id, bot_id, _user_id = _seed_run("600519 现价无纠偏")
        local = AsyncMock(return_value="行情")
        with (
            patch.dict("os.environ", {"MYBOT_DECISION_ROUTING": "off"}),
            patch("app.mybot.execute_local_turn", new=local),
            patch("app.mybot.create_expert_call", new=AsyncMock()),
        ):
            await execute_mybot_run(run_id)
        local.assert_awaited_once()
        self.assertEqual(_example_rows(bot_id=bot_id), [])

    async def test_strategy_upgrade_followup(self):
        prior_id, bot_id, user_id = _seed_run("茅台今天怎么走")
        _finish_run(prior_id)
        run_id, _, _ = _seed_run("这种该走自动化", bot_id=bot_id, user_id=user_id)

        class _Result:
            envelope = {
                "status": "succeeded",
                "answer": {"text": "策略提案"},
                "error": {},
            }

        expert = AsyncMock(return_value=_Result())
        with (
            patch.dict("os.environ", {"MYBOT_DECISION_ROUTING": "off"}),
            patch("app.mybot.execute_local_turn", new=AsyncMock(side_effect=AssertionError("strategy"))),
            patch("app.mybot.create_expert_call", new=expert),
        ):
            await execute_mybot_run(run_id)
        expert.assert_awaited_once()
        rows = _example_rows(text="茅台今天怎么走", bot_id=bot_id)
        self.assertEqual(rows[-1]["gold_route"], "expert_strategy")

    def test_resolve_uses_prior_text_as_sample(self):
        prior_id, bot_id, user_id = _seed_run("600519 查价给纠偏")
        _finish_run(prior_id)
        run_id, _, _ = _seed_run("这该专家", bot_id=bot_id, user_id=user_id)
        correction = resolve_route_correction(
            "这该专家", bot_id=bot_id, user_id=user_id, run_id=run_id
        )
        self.assertIsNotNone(correction)
        self.assertEqual(correction.gold_route, "expert_research")
        self.assertEqual(correction.sample_text, "600519 查价给纠偏")
        self.assertEqual(correction.live_destination, "expert")
        self.assertIn(correction.gold_route, ROUTE_OPTIONS)


if __name__ == "__main__":
    unittest.main()
