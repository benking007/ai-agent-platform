# -*- coding: utf-8 -*-
"""关键词 / JEV 只标专家候选。LLM 同意才打开 ExpertCall，否则留在本地。"""
from __future__ import annotations

import os


def setUpModule() -> None:
    """这些用例覆盖 Jev 回滚后的分流或专家接线。默认降级见 test_mybot_jev_demote.py。"""
    os.environ["MYBOT_JEV_DEMOTED"] = "0"


def tearDownModule() -> None:
    os.environ.pop("MYBOT_JEV_DEMOTED", None)


import json
import unittest
import uuid
from unittest.mock import AsyncMock, patch

from app.db import get_conn, init_db
from app.mybot_decision import EXPERT_GATE_TIP, RoutedLive
from app.mybot_dispatch import DispatchBrief
from app.mybot_llm_decision import LlmSuggestion, confirm_expert_candidate
from app.mybot_route import RouteDecision, classify_mybot_intent
from app.mybot_route_dicts import invalidate_route_dict_cache


def _unique(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _seed_run(text: str) -> tuple[int, int, int]:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO user (username, password_hash) VALUES (?, ?)",
            (_unique("gate_user"), "unused"),
        )
        user_id = int(cur.lastrowid)
        cur = conn.execute(
            "INSERT INTO mybot (user_id, name, persona, enabled, expert_mounted) "
            "VALUES (?, ?, ?, 1, 1)",
            (user_id, "牛马", "生活助理"),
        )
        bot_id = int(cur.lastrowid)
        cur = conn.execute(
            "INSERT INTO mybot_run (user_id, bot_id, status, user_message) "
            "VALUES (?, ?, 'running', ?)",
            (user_id, bot_id, text),
        )
        run_id = int(cur.lastrowid)
    return run_id, bot_id, user_id


def _audit(run_id: int):
    with get_conn() as conn:
        return conn.execute(
            "SELECT live_destination, fallback, answers_json "
            "FROM mybot_route_decision WHERE run_id = ? ORDER BY id DESC LIMIT 1",
            (int(run_id),),
        ).fetchone()


def _local_chat(rationale: str = "生活提醒") -> LlmSuggestion:
    return LlmSuggestion(
        route="local_chat",
        needs_expert=False,
        destination="local",
        confidence=0.9,
        rationale=rationale,
    )


def _expert_yes(route: str = "expert_watch", rationale: str = "条件盯盘") -> LlmSuggestion:
    return LlmSuggestion(
        route=route,
        needs_expert=True,
        destination="expert",
        confidence=0.91,
        rationale=rationale,
    )


async def execute_mybot_run(run_id):
    """Drive the MYBOT_JEV_DEMOTED=0 routing branch directly; WorkTurn always runs local."""
    from app import mybot
    from app.mybot_stream import RunEventSink
    await mybot._execute_mybot_run(int(run_id), RunEventSink(int(run_id)))


class _ExpertResult:
    envelope = {
        "status": "succeeded",
        "answer": {"text": "专家接管"},
        "error": {},
    }


class ConfirmExpertCandidateTests(unittest.TestCase):
    def test_local_is_not_promoted(self) -> None:
        live = RoutedLive(destination="local", reason="keyword")
        with patch(
            "app.mybot_llm_decision.classify_llm_route",
            side_effect=AssertionError("local must not call the gate model"),
        ):
            gated = confirm_expert_candidate(live, text="请专家")
        self.assertEqual(gated.destination, "local")

    def test_explicit_reason_bypasses_classifier(self) -> None:
        live = RoutedLive(destination="expert", reason="keyword")
        decision = RouteDecision("expert", "expert", "explicit_expert")
        with patch(
            "app.mybot_llm_decision.classify_llm_route",
            side_effect=AssertionError("explicit expert must not call the gate"),
        ):
            gated = confirm_expert_candidate(
                live, text="请专家写一份深度研报", decision=decision
            )
        self.assertEqual(gated.destination, "expert")
        self.assertEqual(gated.reason, "keyword")

    def test_embed_cutover_bypasses_classifier(self) -> None:
        live = RoutedLive(destination="expert", source="embed", fallback=False)
        with patch(
            "app.mybot_llm_decision.classify_llm_route",
            side_effect=AssertionError("accepted embed must not call the gate"),
        ):
            gated = confirm_expert_candidate(live, text="600519 现在多少钱")
        self.assertEqual(gated.destination, "expert")

    def test_judged_error_is_reused_and_fail_closed(self) -> None:
        live = RoutedLive(
            destination="expert",
            reason="high_confidence",
            llm_judged=True,
            llm_error="unavailable",
        )
        with patch(
            "app.mybot_llm_decision.classify_llm_route",
            side_effect=AssertionError("judged shadow must not be called again"),
        ):
            gated = confirm_expert_candidate(live, text="1分钟后提醒我起来站一会儿")
        self.assertEqual(gated.destination, "local")
        self.assertEqual(gated.reason, "expert_gate_unavailable")
        self.assertEqual(gated.tip, "")
        self.assertTrue(gated.fallback)

    def test_low_confidence_expert_stays_local(self) -> None:
        live = RoutedLive(
            destination="expert",
            llm_judged=True,
            llm_route="expert_watch",
            llm_needs_expert=True,
            llm_confidence=0.6,
        )
        with patch(
            "app.mybot_llm_decision.classify_llm_route",
            side_effect=AssertionError("already judged"),
        ):
            gated = confirm_expert_candidate(live, text="帮我盯着茅台")
        self.assertEqual(gated.destination, "local")
        self.assertEqual(gated.reason, "expert_gate_no")
        self.assertEqual(gated.tip, EXPERT_GATE_TIP)


class ExecuteExpertGateTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        init_db()

    def setUp(self) -> None:
        invalidate_route_dict_cache()

    async def test_life_reminder_candidate_stays_local(self) -> None:
        text = "1分钟后提醒我起来站一会儿"
        decision = classify_mybot_intent(text)
        self.assertEqual(decision.destination, "expert")
        self.assertEqual(decision.reason, "deep_work")
        run_id, _bot_id, _user_id = _seed_run(text)
        local = AsyncMock(return_value="好，一分钟后提醒你站一会儿。")
        expert = AsyncMock(side_effect=AssertionError("life reminder must not open ExpertCall"))
        brief = AsyncMock(side_effect=AssertionError("life reminder must not compose a brief"))
        with (
            patch.dict(
                "os.environ",
                {
                    "MYBOT_DECISION_ROUTING": "shadow",
                    "MYBOT_LLM_SHADOW": "off",
                    "MYBOT_EMBED_SHADOW": "off",
                    "MYBOT_DECISION_CUTOVER": "off",
                },
            ),
            patch(
                "app.mybot_llm_decision.classify_llm_route",
                return_value=_local_chat(),
            ) as classify,
            patch("app.mybot.execute_local_turn", new=local),
            patch("app.mybot.compose_dispatch_brief", new=brief),
            patch("app.mybot.create_expert_call", new=expert),
        ):
            await execute_mybot_run(run_id)
        classify.assert_called_once()
        local.assert_awaited_once()
        expert.assert_not_called()
        brief.assert_not_called()
        self.assertEqual(local.await_args.kwargs["image_paths"], [])
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, answer FROM mybot_run WHERE id = ?",
                (run_id,),
            ).fetchone()
        self.assertEqual(row["status"], "succeeded")
        self.assertIn("站一会儿", row["answer"])
        self.assertIn(EXPERT_GATE_TIP, row["answer"])
        audit = _audit(run_id)
        self.assertEqual(audit["live_destination"], "local")
        self.assertEqual(int(audit["fallback"]), 1)
        answers = json.loads(audit["answers_json"])
        self.assertEqual(answers["expert_gate"]["reason"], "expert_gate_no")

    async def test_explicit_expert_and_deep_report_skip_the_gate(self) -> None:
        for text in ("请专家看看茅台", "帮我写一份深度研报"):
            with self.subTest(text=text):
                decision = classify_mybot_intent(text)
                self.assertEqual(decision.destination, "expert")
                self.assertEqual(decision.reason, "explicit_expert")
                run_id, _bot_id, _user_id = _seed_run(text)
                expert = AsyncMock(return_value=_ExpertResult())
                local = AsyncMock(side_effect=AssertionError("explicit must stay expert"))
                brief = AsyncMock(
                    return_value=DispatchBrief(
                        text=f"## 需求内容\n{text}",
                        fallback=True,
                        user_text=text,
                        exec_text=text,
                    )
                )
                with (
                    patch.dict("os.environ", {"MYBOT_DECISION_ROUTING": "off"}),
                    patch(
                        "app.mybot_llm_decision.classify_llm_route",
                        side_effect=AssertionError("explicit expert must not classify"),
                    ),
                    patch("app.mybot.execute_local_turn", new=local),
                    patch("app.mybot.compose_dispatch_brief", new=brief),
                    patch("app.mybot.create_expert_call", new=expert),
                ):
                    await execute_mybot_run(run_id)
                expert.assert_awaited_once()
                local.assert_not_called()
                self.assertEqual(expert.await_args.kwargs["image_paths"], [])

    async def test_price_alert_compiles_before_expert_call(self) -> None:
        """关键词仍标 expert，但到价句在路由开关之前只出确认卡，不建任务。"""
        samples = (
            "盯伦敦金低于4000高于4200提醒我",
            "茅台跌破1300提醒我",
            "帮我盯着贵州茅台，跌破1300提醒我",
        )
        for text in samples:
            with self.subTest(text=text):
                decision = classify_mybot_intent(text)
                if "茅台" in text:
                    self.assertEqual(decision.destination, "expert")
                    self.assertEqual(decision.reason, "deep_work")
                run_id, bot_id, user_id = _seed_run(text)
                expert = AsyncMock(
                    side_effect=AssertionError("price alert must not ExpertCall")
                )
                local = AsyncMock(
                    side_effect=AssertionError("price alert must not use local LLM")
                )
                with (
                    patch.dict(
                        "os.environ",
                        {
                            "MYBOT_DECISION_ROUTING": "on",
                            "MYBOT_DECISION_CUTOVER": "on",
                            "MYBOT_LLM_SHADOW": "off",
                        },
                    ),
                    patch(
                        "app.mybot.maybe_record_shadow_decision",
                        side_effect=AssertionError("price alert must compile before routing"),
                    ),
                    patch("app.mybot.execute_local_turn", new=local),
                    patch("app.mybot.create_expert_call", new=expert),
                ):
                    await execute_mybot_run(run_id)
                expert.assert_not_awaited()
                local.assert_not_called()
                with get_conn() as conn:
                    run = conn.execute(
                        "SELECT status, answer FROM mybot_run WHERE id = ?",
                        (run_id,),
                    ).fetchone()
                    task = conn.execute(
                        "SELECT task_type, source, definition FROM automation_task "
                        "WHERE user_id = ? AND bot_id = ? ORDER BY id DESC LIMIT 1",
                        (user_id, bot_id),
                    ).fetchone()
                self.assertEqual(run["status"], "succeeded")
                self.assertIn("时提醒你", run["answer"])
                self.assertNotIn("到价工作流", run["answer"])
                self.assertNotIn("不调用模型", run["answer"])
                self.assertNotIn("研报", run["answer"])
                self.assertIsNone(task)
                with get_conn() as conn:
                    approval = conn.execute(
                        "SELECT kind, status, actor, payload_json "
                        "FROM mybot_task_approval "
                        "WHERE user_id = ? AND bot_id = ? ORDER BY id DESC LIMIT 1",
                        (user_id, bot_id),
                    ).fetchone()
                self.assertEqual(approval["kind"], "price_alert")
                self.assertEqual(approval["status"], "pending")
                self.assertEqual(approval["actor"], "proposal")
                payload = json.loads(approval["payload_json"])
                if "伦敦金" in text:
                    self.assertEqual(payload["symbol"], "XAUUSD")
                    self.assertEqual(payload["op"], "not_between")
                    self.assertEqual(payload["value"], 4000)
                    self.assertEqual(payload["value2"], 4200)
                else:
                    self.assertEqual(payload["symbol"], "600519.SH")
                    self.assertEqual(payload["field"], "last")
                    self.assertEqual(payload["op"], "lt")
                    self.assertEqual(payload["value"], 1300)

    async def test_classifier_error_fail_closed_to_local(self) -> None:
        text = "提醒我喝水"
        run_id, _bot_id, _user_id = _seed_run(text)
        local = AsyncMock(return_value="好，提醒你喝水。")
        expert = AsyncMock(side_effect=AssertionError("classifier error must stay local"))
        broken = LlmSuggestion(
            route=None,
            needs_expert=None,
            destination=None,
            confidence=None,
            rationale=None,
            error="unavailable",
        )
        with (
            patch.dict(
                "os.environ",
                {
                    "MYBOT_DECISION_ROUTING": "shadow",
                    "MYBOT_LLM_SHADOW": "off",
                    "MYBOT_EMBED_SHADOW": "off",
                    "MYBOT_DECISION_CUTOVER": "off",
                },
            ),
            patch("app.mybot_llm_decision.classify_llm_route", return_value=broken),
            patch("app.mybot.execute_local_turn", new=local),
            patch("app.mybot.create_expert_call", new=expert),
        ):
            await execute_mybot_run(run_id)
        local.assert_awaited_once()
        expert.assert_not_called()
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, answer FROM mybot_run WHERE id = ?",
                (run_id,),
            ).fetchone()
        self.assertEqual(row["status"], "succeeded")
        self.assertNotIn(EXPERT_GATE_TIP, row["answer"])
        answers = json.loads(_audit(run_id)["answers_json"])
        self.assertEqual(answers["expert_gate"]["reason"], "expert_gate_unavailable")
        self.assertEqual(_audit(run_id)["live_destination"], "local")


if __name__ == "__main__":
    unittest.main()
