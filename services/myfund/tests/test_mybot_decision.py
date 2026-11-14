# -*- coding: utf-8 -*-
"""题库分流：bank schema、影子审计、on 跟 Jev、后端失败不挡跑。"""
from __future__ import annotations

import os


def setUpModule() -> None:
    """这些用例覆盖 Jev 回滚后的分流或专家接线。默认降级见 test_mybot_jev_demote.py。"""
    os.environ["MYBOT_JEV_DEMOTED"] = "0"


def tearDownModule() -> None:
    os.environ.pop("MYBOT_JEV_DEMOTED", None)


import json
import os
import unittest
import uuid
from unittest.mock import AsyncMock, patch

from app.db import get_conn, init_db
from app.mybot_decision import (
    DecisionAnswers,
    DecisionState,
    KeywordStubBackend,
    RoutedLive,
    decision_routing_mode,
    jev_to_live_destination,
    maybe_record_shadow_decision,
    resolve_on_mode_destination,
)
from app.mybot_llm_decision import LlmSuggestion
from app.mybot_route import RouteDecision, classify_mybot_intent
from app.route_question_bank import (
    BANK_ID,
    BANK_VERSION,
    ROUTE_OPTIONS,
    bank_as_json,
    load_route_question_bank,
    validate_route_question_bank,
)
from app.schema_mysql import MYSQL_SCHEMA, MYSQL_TABLES
from app.schema_sqlite import SCHEMA


def _unique(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _seed_run(text: str) -> tuple[int, int, int]:
    username = _unique("decision_user")
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO user (username, password_hash) VALUES (?, ?)",
            (username, "unused"),
        )
        user_id = int(cur.lastrowid)
        cur = conn.execute(
            "INSERT INTO mybot (user_id, name, persona, enabled, expert_mounted) "
            "VALUES (?, ?, ?, 1, 1)",
            (user_id, "决策测", "只测分流"),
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
            "SELECT run_id, bank_version, answers_json, confidence, "
            "shadow_destination, live_destination, fallback "
            "FROM mybot_route_decision WHERE run_id = ? ORDER BY id",
            (int(run_id),),
        ).fetchall()


async def execute_mybot_run(run_id):
    """Drive the MYBOT_JEV_DEMOTED=0 routing branch directly; WorkTurn always runs local."""
    from app import mybot
    from app.mybot_stream import RunEventSink
    await mybot._execute_mybot_run(int(run_id), RunEventSink(int(run_id)))


class RouteQuestionBankTests(unittest.TestCase):
    def test_v1_schema_loads(self):
        bank = load_route_question_bank()
        self.assertEqual(bank["id"], BANK_ID)
        self.assertEqual(bank["version"], BANK_VERSION)
        by_id = {item["id"]: item for item in bank["questions"]}
        self.assertEqual(set(by_id), {"route", "needs_expert", "complexity"})
        self.assertEqual(by_id["route"]["type"], "choice")
        self.assertEqual(
            [opt["id"] for opt in by_id["route"]["options"]], list(ROUTE_OPTIONS)
        )
        self.assertEqual(by_id["needs_expert"]["type"], "noul")
        self.assertEqual(by_id["complexity"]["type"], "score")
        self.assertEqual(
            [level["value"] for level in by_id["complexity"]["levels"]], [0, 1, 2, 3]
        )
        parsed = json.loads(bank_as_json())
        validate_route_question_bank(parsed)

    def test_unknown_version_rejected(self):
        with self.assertRaises(ValueError):
            load_route_question_bank("v9")

    def test_schema_registered_for_mysql_and_sqlite(self):
        self.assertIn("mybot_route_decision", MYSQL_TABLES)
        self.assertIn("route_example", MYSQL_TABLES)
        self.assertIn("route_question_bank", MYSQL_TABLES)
        self.assertIn("route_model_release", MYSQL_TABLES)
        self.assertIn("route_keyword", MYSQL_TABLES)
        self.assertIn("route_trigger", MYSQL_TABLES)
        self.assertIn("CREATE TABLE IF NOT EXISTS mybot_route_decision", MYSQL_SCHEMA)
        self.assertIn("CREATE TABLE IF NOT EXISTS mybot_route_decision", SCHEMA)
        self.assertIn("CREATE TABLE IF NOT EXISTS route_example", MYSQL_SCHEMA)
        self.assertIn("CREATE TABLE IF NOT EXISTS route_example", SCHEMA)
        self.assertIn("CREATE TABLE IF NOT EXISTS route_question_bank", MYSQL_SCHEMA)
        self.assertIn("CREATE TABLE IF NOT EXISTS route_question_bank", SCHEMA)
        self.assertIn("CREATE TABLE IF NOT EXISTS route_model_release", MYSQL_SCHEMA)
        self.assertIn("CREATE TABLE IF NOT EXISTS route_model_release", SCHEMA)
        self.assertIn("CREATE TABLE IF NOT EXISTS route_keyword", MYSQL_SCHEMA)
        self.assertIn("CREATE TABLE IF NOT EXISTS route_trigger", SCHEMA)
        self.assertLess(
            MYSQL_TABLES.index("route_example"),
            MYSQL_TABLES.index("mybot_route_decision"),
        )
        self.assertLess(
            MYSQL_TABLES.index("mybot_route_decision"),
            MYSQL_TABLES.index("mybot_run"),
        )


class KeywordStubBackendTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        self.bank = load_route_question_bank()
        self.backend = KeywordStubBackend()

    def _decide(self, text: str) -> DecisionAnswers:
        live = classify_mybot_intent(text)
        return self.backend.decide(
            DecisionState(text=text, live_decision=live),
            self.bank["questions"],
        )

    def test_maps_keyword_intents_to_jev_answers(self):
        cases = (
            ("600519 现在多少钱", "local_lookup", "no", 0, False),
            ("600570", "local_lookup", "no", 0, False),
            ("看仓位", "local_lookup", "no", 0, False),
            ("你好", "clarify", "no", 1, True),
            ("帮我写一份茅台研报", "expert_research", "yes", 3, False),
            ("帮我做一个自动化策略", "expert_strategy", "yes", 3, False),
            ("帮我选股", "expert_factor", "yes", 2, False),
            ("盯着茅台跌破 1300 提醒我", "expert_watch", "yes", 3, False),
            ("再看一眼", "clarify", "no", 1, True),
            ("600570 的趋势怎样", "local_chat", "no", 1, False),
            ("600570 怎么看", "local_chat", "no", 1, False),
            ("上证怎么看", "local_chat", "no", 1, False),
            ("创业板指趋势", "local_chat", "no", 1, False),
        )
        for text, route, needs, score, fallback in cases:
            with self.subTest(text=text):
                result = self._decide(text)
                self.assertEqual(result.destination, route, text)
                self.assertEqual(result.answers["route"]["value"], route, text)
                self.assertEqual(result.answers["needs_expert"]["value"], needs, text)
                self.assertEqual(result.answers["complexity"]["value"], score, text)
                self.assertEqual(result.fallback, fallback, text)
                self.assertAlmostEqual(
                    sum(result.answers["route"]["probabilities"].values()),
                    1.0,
                    places=3,
                )

    def test_semi_analysis_shadow_is_not_local_lookup(self):
        """截图类：代码 + 半分析不得记成查数成功，即使 live 仍误标 quote。"""
        text = "600570 的趋势怎样"
        live = classify_mybot_intent(text)
        self.assertEqual(live.destination, "local")
        self.assertEqual(live.intent, "chat")
        result = self._decide(text)
        self.assertEqual(result.destination, "local_chat")
        self.assertNotEqual(result.destination, "local_lookup")
        self.assertEqual(result.answers["needs_expert"]["value"], "no")

        stale_quote = RouteDecision("local", "quote", "bare_symbol", ("600570",), "a")
        forced = self.backend.decide(
            DecisionState(text=text, live_decision=stale_quote),
            self.bank["questions"],
        )
        self.assertEqual(forced.destination, "local_chat")
        self.assertNotEqual(forced.destination, "local_lookup")

    def test_jev_to_live_destination(self):
        self.assertEqual(jev_to_live_destination("local_lookup"), "local")
        self.assertEqual(jev_to_live_destination("local_chat"), "local")
        self.assertEqual(jev_to_live_destination("clarify"), "local")
        self.assertEqual(jev_to_live_destination("expert_research"), "expert")
        self.assertEqual(jev_to_live_destination("expert_strategy"), "expert")
        self.assertEqual(jev_to_live_destination("expert_factor"), "expert")
        self.assertEqual(jev_to_live_destination("expert_watch"), "expert")


class OnModeGateTests(unittest.TestCase):
    def _answers(self, route: str, needs: str, confidence: float, fallback: bool = False):
        return DecisionAnswers(
            answers={
                "route": {"type": "choice", "value": route, "confidence": confidence},
                "needs_expert": {
                    "type": "noul",
                    "value": needs,
                    "p_yes": 0.9 if needs == "yes" else 0.1,
                },
            },
            confidence=confidence,
            destination=route,
            fallback=fallback,
        )

    def test_high_confidence_expert_follows_jev(self):
        chosen = resolve_on_mode_destination(
            self._answers("expert_research", "yes", 0.9), "local"
        )
        self.assertEqual(chosen.destination, "expert")
        self.assertEqual(chosen.reason, "high_confidence")
        self.assertFalse(chosen.fallback)

    def test_high_confidence_expert_without_needs_expert_stays_local(self):
        chosen = resolve_on_mode_destination(
            self._answers("expert_research", "no", 0.92), "local"
        )
        self.assertEqual(chosen.destination, "local")
        self.assertEqual(chosen.reason, "expert_gate")
        self.assertTrue(chosen.tip)

    def test_mid_confidence_prefers_bot_even_if_keyword_expert(self):
        chosen = resolve_on_mode_destination(
            self._answers("expert_research", "yes", 0.66), "expert"
        )
        self.assertEqual(chosen.destination, "local")
        self.assertEqual(chosen.reason, "mid_prefer_bot")
        self.assertIn("请专家", chosen.tip)

    def test_low_confidence_falls_back_to_keyword(self):
        chosen = resolve_on_mode_destination(
            self._answers("local_chat", "no", 0.4), "expert"
        )
        self.assertEqual(chosen.destination, "expert")
        self.assertEqual(chosen.reason, "low_confidence")
        self.assertTrue(chosen.fallback)

    def test_clarify_falls_back_to_keyword(self):
        chosen = resolve_on_mode_destination(
            self._answers("clarify", "no", 0.8), "expert"
        )
        self.assertEqual(chosen.destination, "expert")
        self.assertEqual(chosen.reason, "clarify")

    def test_unavailable_falls_back_to_keyword(self):
        chosen = resolve_on_mode_destination(
            self._answers("expert_research", "yes", 0.9, fallback=True), "local"
        )
        self.assertEqual(chosen.destination, "local")
        self.assertEqual(chosen.reason, "unavailable")


class DecisionRoutingModeTests(unittest.TestCase):
    def test_default_off(self):
        with patch.dict("os.environ", {}, clear=False):
            os.environ.pop("MYBOT_DECISION_ROUTING", None)
            self.assertEqual(decision_routing_mode(), "off")

    def test_unknown_treated_as_off(self):
        with patch.dict("os.environ", {"MYBOT_DECISION_ROUTING": "maybe"}):
            self.assertEqual(decision_routing_mode(), "off")


class ShadowAuditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        self._llm_off = patch.dict("os.environ", {"MYBOT_LLM_SHADOW": "off"})
        self._llm_off.start()
        self.addCleanup(self._llm_off.stop)

    def test_off_writes_nothing(self):
        run_id, bot_id, user_id = _seed_run("600519 现在多少钱")
        live = classify_mybot_intent("600519 现在多少钱")
        with patch.dict("os.environ", {"MYBOT_DECISION_ROUTING": "off"}):
            maybe_record_shadow_decision(
                run_id=run_id,
                text="600519 现在多少钱",
                bot_id=bot_id,
                user_id=user_id,
                live_destination=live.destination,
                live_decision=live,
            )
        self.assertEqual(_audit_rows(run_id), [])

    def test_on_writes_audit_and_returns_jev_live_dest(self):
        run_id, bot_id, user_id = _seed_run("600519 现在多少钱")
        live = classify_mybot_intent("600519 现在多少钱")
        with patch.dict("os.environ", {"MYBOT_DECISION_ROUTING": "on"}):
            chosen = maybe_record_shadow_decision(
                run_id=run_id,
                text="600519 现在多少钱",
                bot_id=bot_id,
                user_id=user_id,
                live_destination=live.destination,
                live_decision=live,
            )
        self.assertEqual(chosen.destination, "local")
        self.assertIsInstance(chosen, RoutedLive)
        rows = _audit_rows(run_id)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["shadow_destination"], "local_lookup")
        self.assertEqual(rows[0]["live_destination"], "local")

    def test_shadow_writes_audit_row(self):
        run_id, bot_id, user_id = _seed_run("600519 现在多少钱")
        live = classify_mybot_intent("600519 现在多少钱")
        with patch.dict("os.environ", {"MYBOT_DECISION_ROUTING": "shadow"}):
            maybe_record_shadow_decision(
                run_id=run_id,
                text="600519 现在多少钱",
                bot_id=bot_id,
                user_id=user_id,
                live_destination=live.destination,
                live_decision=live,
            )
        rows = _audit_rows(run_id)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(int(row["run_id"]), run_id)
        self.assertEqual(row["bank_version"], BANK_VERSION)
        self.assertEqual(row["shadow_destination"], "local_lookup")
        self.assertEqual(row["live_destination"], "local")
        self.assertEqual(int(row["fallback"]), 0)
        answers = json.loads(row["answers_json"])
        self.assertEqual(answers["route"]["value"], "local_lookup")
        self.assertEqual(answers["needs_expert"]["value"], "no")
        self.assertEqual(answers["complexity"]["value"], 0)


class ExecuteMybotRunShadowTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        self._llm_off = patch.dict("os.environ", {"MYBOT_LLM_SHADOW": "off"})
        self._llm_off.start()
        self.addCleanup(self._llm_off.stop)

    async def test_shadow_keeps_quote_on_local_and_writes_audit(self):
        run_id, _bot_id, _user_id = _seed_run("600519 现在多少钱")
        local = AsyncMock(return_value="行情 1680")
        expert = AsyncMock(side_effect=AssertionError("shadow must not change live dest"))
        with (
            patch.dict("os.environ", {"MYBOT_DECISION_ROUTING": "shadow"}),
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
        self.assertIn("行情", run["answer"])
        rows = _audit_rows(run_id)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["live_destination"], "local")
        self.assertEqual(rows[0]["shadow_destination"], "local_lookup")

    async def test_shadow_keeps_research_on_expert(self):
        run_id, _bot_id, _user_id = _seed_run("帮我写一份茅台研报")

        class _Result:
            envelope = {
                "status": "succeeded",
                "answer": {"text": "研报摘要"},
                "error": {},
            }

        expert = AsyncMock(return_value=_Result())
        local = AsyncMock(side_effect=AssertionError("research must stay expert"))
        with (
            patch.dict("os.environ", {"MYBOT_DECISION_ROUTING": "shadow"}),
            patch("app.mybot.execute_local_turn", new=local),
            patch("app.mybot.create_expert_call", new=expert),
        ):
            await execute_mybot_run(run_id)
        expert.assert_awaited_once()
        local.assert_not_called()
        rows = _audit_rows(run_id)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["live_destination"], "expert")
        self.assertEqual(rows[0]["shadow_destination"], "expert_research")

    async def test_off_execute_writes_nothing(self):
        run_id, _bot_id, _user_id = _seed_run("看仓位")
        local = AsyncMock(return_value="持仓空")
        with (
            patch.dict("os.environ", {"MYBOT_DECISION_ROUTING": "off"}),
            patch("app.mybot.execute_local_turn", new=local),
            patch("app.mybot.create_expert_call", new=AsyncMock()),
        ):
            await execute_mybot_run(run_id)
        local.assert_awaited_once()
        self.assertEqual(_audit_rows(run_id), [])

    async def test_on_live_follows_jev_expert_over_keyword_local(self):
        run_id, _bot_id, _user_id = _seed_run("600519 现在多少钱")

        class ForceExpert:
            name = "force_expert"

            def decide(self, state, questions):
                return DecisionAnswers(
                    answers={
                        "route": {"type": "choice", "value": "expert_research"},
                        "needs_expert": {"type": "noul", "value": "yes", "p_yes": 0.9},
                    },
                    confidence=0.9,
                    destination="expert_research",
                )

        class _Result:
            envelope = {
                "status": "succeeded",
                "answer": {"text": "专家接管"},
                "error": {},
            }

        local = AsyncMock(side_effect=AssertionError("on must follow Jev expert"))
        expert = AsyncMock(return_value=_Result())
        with (
            patch.dict("os.environ", {"MYBOT_DECISION_ROUTING": "on"}),
            patch("app.mybot_decision.get_decision_backend", return_value=ForceExpert()),
            patch(
                "app.mybot_llm_decision.classify_llm_route",
                return_value=LlmSuggestion(
                    route="expert_research",
                    needs_expert=True,
                    destination="expert",
                    confidence=0.9,
                    rationale="报价也要专家接手",
                ),
            ),
            patch("app.mybot.execute_local_turn", new=local),
            patch("app.mybot.create_expert_call", new=expert),
        ):
            await execute_mybot_run(run_id)
        expert.assert_awaited_once()
        local.assert_not_called()
        rows = _audit_rows(run_id)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["live_destination"], "expert")
        self.assertEqual(rows[0]["shadow_destination"], "expert_research")

    async def test_on_live_follows_jev_local_over_keyword_expert(self):
        run_id, _bot_id, _user_id = _seed_run("帮我写一份茅台研报")

        class ForceLocal:
            name = "force_local"

            def decide(self, state, questions):
                return DecisionAnswers(
                    answers={"route": {"type": "choice", "value": "local_chat"}},
                    confidence=0.7,
                    destination="local_chat",
                )

        local = AsyncMock(return_value="Jev 判本地短答")
        expert = AsyncMock(side_effect=AssertionError("on must follow Jev local"))
        with (
            patch.dict("os.environ", {"MYBOT_DECISION_ROUTING": "on"}),
            patch("app.mybot_decision.get_decision_backend", return_value=ForceLocal()),
            patch("app.mybot.execute_local_turn", new=local),
            patch("app.mybot.create_expert_call", new=expert),
        ):
            await execute_mybot_run(run_id)
        local.assert_awaited_once()
        expert.assert_not_called()
        rows = _audit_rows(run_id)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["live_destination"], "local")
        self.assertEqual(rows[0]["shadow_destination"], "local_chat")

    async def test_backend_failure_does_not_fail_run(self):
        run_id, _bot_id, _user_id = _seed_run("600519 现在多少钱")

        class Boom:
            name = "boom"

            def decide(self, state, questions):
                raise RuntimeError("decision backend down")

        local = AsyncMock(return_value="行情仍返回")
        expert = AsyncMock(side_effect=AssertionError("must stay local"))
        with (
            patch.dict("os.environ", {"MYBOT_DECISION_ROUTING": "shadow"}),
            patch("app.mybot_decision.get_decision_backend", return_value=Boom()),
            patch("app.mybot.execute_local_turn", new=local),
            patch("app.mybot.create_expert_call", new=expert),
        ):
            await execute_mybot_run(run_id)
        local.assert_awaited_once()
        expert.assert_not_called()
        with get_conn() as conn:
            run = conn.execute(
                "SELECT status, answer, error FROM mybot_run WHERE id = ?",
                (run_id,),
            ).fetchone()
        self.assertEqual(run["status"], "succeeded")
        self.assertIn("行情", run["answer"])
        self.assertFalse(run["error"])
        self.assertEqual(_audit_rows(run_id), [])


if __name__ == "__main__":
    unittest.main()
