# -*- coding: utf-8 -*-
"""P2c 校准切流：默认 live keyword；on 时 embed/LLM 门控切流；超时/薄索引 fail-closed。"""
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
from app.mybot_cutover import (
    DEFAULT_LLM_MIN_CONF,
    attach_decision_cutover,
    cutover_llm_min_conf,
    decision_cutover_mode,
    embed_ready_for_cutover,
    llm_ready_for_cutover,
    resolve_cutover,
)
from app.mybot_decision import HIGH_CONFIDENCE, maybe_record_shadow_decision
from app.mybot_dispatch import BRIEF_VERSION, DispatchBrief
from app.mybot_embed import ENCODER_NAME, EmbedSuggestion
from app.mybot_llm_decision import DEFAULT_SKIP_MIN_INDEX, DEFAULT_SKIP_MIN_SCORE
from app.mybot_route import classify_mybot_intent


def _unique(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _seed_run(text: str) -> tuple[int, int, int]:
    username = _unique("cutover_user")
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO user (username, password_hash) VALUES (?, ?)",
            (username, "unused"),
        )
        user_id = int(cur.lastrowid)
        cur = conn.execute(
            "INSERT INTO mybot (user_id, name, persona, enabled, expert_mounted) "
            "VALUES (?, ?, ?, 1, 1)",
            (user_id, "切流测", "只测 P2c cutover"),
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
            "SELECT run_id, answers_json, shadow_destination, live_destination "
            "FROM mybot_route_decision WHERE run_id = ? ORDER BY id",
            (int(run_id),),
        ).fetchall()


def _llm_json(
    route: str = "expert_research",
    needs_expert: bool = True,
    confidence: float = 0.81,
    rationale: str = "口语要深度分析",
) -> str:
    return json.dumps(
        {
            "route": route,
            "needs_expert": needs_expert,
            "confidence": confidence,
            "rationale": rationale,
        },
        ensure_ascii=False,
    )


def _embed(
    *,
    dest: str = "expert",
    route: str = "expert_research",
    score: float = 0.91,
    index_size: int = 40,
    error: str | None = None,
) -> EmbedSuggestion:
    return EmbedSuggestion(
        route=None if error else route,
        needs_expert=None if error else dest == "expert",
        destination=None if error else dest,
        score=None if error else score,
        top_k=()
        if error
        else (
            {
                "route": route,
                "score": score,
                "source": "route_example",
                "text": "写一份深度研报",
            },
        ),
        encoder=ENCODER_NAME,
        index_size=index_size,
        error=error,
    )


async def execute_mybot_run(run_id):
    """Drive the MYBOT_JEV_DEMOTED=0 routing branch directly; WorkTurn always runs local."""
    from app import mybot
    from app.mybot_stream import RunEventSink
    await mybot._execute_mybot_run(int(run_id), RunEventSink(int(run_id)))


class CutoverModeTests(unittest.TestCase):
    def test_default_off(self):
        with patch.dict("os.environ", {}, clear=False):
            os.environ.pop("MYBOT_DECISION_CUTOVER", None)
            self.assertEqual(decision_cutover_mode(), "off")

    def test_unknown_treated_as_off(self):
        with patch.dict("os.environ", {"MYBOT_DECISION_CUTOVER": "maybe"}):
            self.assertEqual(decision_cutover_mode(), "off")

    def test_llm_min_conf_default_matches_high(self):
        with patch.dict("os.environ", {}, clear=False):
            os.environ.pop("MYBOT_CUTOVER_LLM_MIN_CONF", None)
            self.assertEqual(cutover_llm_min_conf(), HIGH_CONFIDENCE)
            self.assertEqual(DEFAULT_LLM_MIN_CONF, HIGH_CONFIDENCE)


class CutoverGateUnitTests(unittest.TestCase):
    def test_embed_ready_requires_thick_index(self):
        ready, reason = embed_ready_for_cutover(
            {
                "destination": "expert",
                "score": 0.95,
                "index_size": 18,
                "error": None,
            }
        )
        self.assertFalse(ready)
        self.assertEqual(reason, "embed_thin_index")
        self.assertLess(18, DEFAULT_SKIP_MIN_INDEX)

    def test_embed_ready_high_score_thick_index(self):
        ready, reason = embed_ready_for_cutover(
            {
                "destination": "expert",
                "score": DEFAULT_SKIP_MIN_SCORE,
                "index_size": DEFAULT_SKIP_MIN_INDEX,
                "error": None,
            }
        )
        self.assertTrue(ready)
        self.assertEqual(reason, "high_confidence_embed")

    def test_llm_timeout_not_ready(self):
        ready, reason = llm_ready_for_cutover(
            {"destination": "expert", "confidence": 0.99, "error": "timeout"}
        )
        self.assertFalse(ready)
        self.assertEqual(reason, "llm_timeout")

    def test_on_prefers_embed_then_llm_then_keyword(self):
        embed_hit = resolve_cutover(
            keyword_destination="local",
            embed={"destination": "expert", "score": 0.91, "index_size": 40},
            llm={"destination": "local", "confidence": 0.99, "error": None},
            mode="on",
        )
        self.assertEqual(embed_hit.destination, "expert")
        self.assertEqual(embed_hit.source, "embed")

        llm_hit = resolve_cutover(
            keyword_destination="local",
            embed={"destination": "expert", "score": 0.91, "index_size": 18},
            llm={
                "destination": "expert",
                "confidence": 0.81,
                "needs_expert": True,
                "error": None,
            },
            mode="on",
        )
        self.assertEqual(llm_hit.destination, "expert")
        self.assertEqual(llm_hit.source, "llm")

        closed = resolve_cutover(
            keyword_destination="local",
            embed={"destination": "expert", "score": 0.91, "index_size": 18},
            llm={"destination": "expert", "confidence": 0.81, "error": "timeout"},
            mode="on",
        )
        self.assertEqual(closed.destination, "local")
        self.assertEqual(closed.source, "keyword")
        self.assertTrue(closed.fallback)

    def test_shadow_and_off_keep_current_dest(self):
        off = resolve_cutover(
            keyword_destination="local",
            current_destination="local",
            embed={"destination": "expert", "score": 0.91, "index_size": 40},
            mode="off",
        )
        self.assertEqual(off.destination, "local")
        self.assertEqual(off.source, "keyword")
        with patch.dict("os.environ", {"MYBOT_DECISION_CUTOVER": "off"}):
            payload, decision = attach_decision_cutover(
                {"embed_shadow": {"destination": "expert"}},
                keyword_destination="local",
                current_destination="local",
            )
        self.assertNotIn("live_source", payload)
        self.assertNotIn("cutover", payload)
        self.assertEqual(decision.mode, "off")


class CutoverAuditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def test_default_unset_keeps_keyword_live(self):
        text = "600519 现在多少钱"
        live = classify_mybot_intent(text)
        self.assertEqual(live.destination, "local")
        run_id, bot_id, user_id = _seed_run(text)
        with (
            patch.dict(
                "os.environ",
                {"MYBOT_DECISION_ROUTING": "off"},
                clear=False,
            ),
            patch(
                "app.mybot_embed.suggest_embed_route",
                return_value=_embed(),
            ),
        ):
            os.environ.pop("MYBOT_DECISION_CUTOVER", None)
            chosen = maybe_record_shadow_decision(
                run_id=run_id,
                text=text,
                bot_id=bot_id,
                user_id=user_id,
                live_destination=live.destination,
                live_decision=live,
            )
        self.assertEqual(chosen.destination, "local")
        self.assertEqual(_audit_rows(run_id), [])

    def test_cutover_on_high_confidence_embed_flips_live(self):
        text = "600519 现在多少钱"
        live = classify_mybot_intent(text)
        self.assertEqual(live.destination, "local")
        run_id, bot_id, user_id = _seed_run(text)
        with (
            patch.dict(
                "os.environ",
                {
                    "MYBOT_DECISION_ROUTING": "shadow",
                    "MYBOT_DECISION_CUTOVER": "on",
                    "MYBOT_EMBED_SHADOW": "shadow",
                    "MYBOT_LLM_SHADOW": "shadow",
                },
            ),
            patch("app.mybot_embed.suggest_embed_route", return_value=_embed()),
            patch(
                "app.mybot_llm_decision._invoke_llm_classify",
                return_value=_llm_json("local_chat", False, 0.4, "只要报价"),
            ),
        ):
            chosen = maybe_record_shadow_decision(
                run_id=run_id,
                text=text,
                bot_id=bot_id,
                user_id=user_id,
                live_destination=live.destination,
                live_decision=live,
            )
        self.assertEqual(chosen.destination, "expert")
        self.assertEqual(chosen.source, "embed")
        rows = _audit_rows(run_id)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["live_destination"], "expert")
        answers = json.loads(rows[0]["answers_json"])
        self.assertEqual(answers["live_source"], "embed")
        self.assertEqual(answers["embed_shadow"]["destination"], "expert")
        self.assertIn("llm_shadow", answers)
        self.assertEqual(answers["cutover"]["reason"], "high_confidence_embed")
        self.assertGreaterEqual(
            answers["cutover"]["thresholds"]["embed_min_score"], DEFAULT_SKIP_MIN_SCORE
        )
        self.assertGreaterEqual(
            answers["cutover"]["thresholds"]["embed_min_index"], DEFAULT_SKIP_MIN_INDEX
        )

    def test_cutover_on_llm_gray_zone_flips_when_confident(self):
        text = "600519 现在多少钱"
        live = classify_mybot_intent(text)
        run_id, bot_id, user_id = _seed_run(text)
        thin = _embed(score=0.95, index_size=18)
        with (
            patch.dict(
                "os.environ",
                {
                    "MYBOT_DECISION_ROUTING": "shadow",
                    "MYBOT_DECISION_CUTOVER": "on",
                    "MYBOT_EMBED_SHADOW": "shadow",
                    "MYBOT_LLM_SHADOW": "shadow",
                },
            ),
            patch("app.mybot_embed.suggest_embed_route", return_value=thin),
            patch(
                "app.mybot_llm_decision._invoke_llm_classify",
                return_value=_llm_json(),
            ),
        ):
            chosen = maybe_record_shadow_decision(
                run_id=run_id,
                text=text,
                bot_id=bot_id,
                user_id=user_id,
                live_destination=live.destination,
                live_decision=live,
            )
        self.assertEqual(chosen.destination, "expert")
        self.assertEqual(chosen.source, "llm")
        answers = json.loads(_audit_rows(run_id)[0]["answers_json"])
        self.assertEqual(answers["live_source"], "llm")
        self.assertEqual(answers["llm_shadow"]["destination"], "expert")
        self.assertEqual(answers["llm_shadow"]["trigger"], "weak_index")
        self.assertFalse(answers["llm_shadow"]["skipped"])
        self.assertIsNone(answers["llm_shadow"]["error"])
        self.assertEqual(answers["cutover"]["reason"], "llm_confident")

    def test_timeout_or_error_fail_closed_to_keyword(self):
        text = "600519 现在多少钱"
        live = classify_mybot_intent(text)
        run_id, bot_id, user_id = _seed_run(text)
        with (
            patch.dict(
                "os.environ",
                {
                    "MYBOT_DECISION_ROUTING": "shadow",
                    "MYBOT_DECISION_CUTOVER": "on",
                    "MYBOT_EMBED_SHADOW": "off",
                    "MYBOT_LLM_SHADOW": "shadow",
                },
            ),
            patch(
                "app.mybot_llm_decision._invoke_llm_classify",
                side_effect=TimeoutError,
            ),
        ):
            chosen = maybe_record_shadow_decision(
                run_id=run_id,
                text=text,
                bot_id=bot_id,
                user_id=user_id,
                live_destination=live.destination,
                live_decision=live,
            )
        self.assertEqual(chosen.destination, "local")
        self.assertEqual(chosen.source, "keyword")
        self.assertTrue(chosen.fallback)
        answers = json.loads(_audit_rows(run_id)[0]["answers_json"])
        self.assertEqual(answers["live_source"], "keyword")
        self.assertEqual(answers["llm_shadow"]["error"], "timeout")
        self.assertEqual(answers["cutover"]["reason"], "llm_timeout")

    def test_thin_index_does_not_high_confidence_cutover(self):
        text = "600519 现在多少钱"
        live = classify_mybot_intent(text)
        run_id, bot_id, user_id = _seed_run(text)
        thin = _embed(score=0.99, index_size=18)
        with (
            patch.dict(
                "os.environ",
                {
                    "MYBOT_DECISION_ROUTING": "shadow",
                    "MYBOT_DECISION_CUTOVER": "on",
                    "MYBOT_EMBED_SHADOW": "shadow",
                    "MYBOT_LLM_SHADOW": "shadow",
                    "MYBOT_CUTOVER_LLM_MIN_CONF": "0.95",
                },
            ),
            patch("app.mybot_embed.suggest_embed_route", return_value=thin),
            patch(
                "app.mybot_llm_decision._invoke_llm_classify",
                return_value=_llm_json("expert_research", True, 0.81, "灰区"),
            ),
        ):
            chosen = maybe_record_shadow_decision(
                run_id=run_id,
                text=text,
                bot_id=bot_id,
                user_id=user_id,
                live_destination=live.destination,
                live_decision=live,
            )
        self.assertEqual(chosen.destination, "local")
        self.assertEqual(chosen.source, "keyword")
        answers = json.loads(_audit_rows(run_id)[0]["answers_json"])
        self.assertEqual(answers["embed_shadow"]["index_size"], 18)
        self.assertEqual(answers["embed_shadow"]["destination"], "expert")
        self.assertNotEqual(answers["live_source"], "embed")
        self.assertEqual(answers["cutover"]["reason"], "llm_low_confidence")

    def test_shadow_mode_keeps_keyword_and_fills_audits(self):
        text = "600519 现在多少钱"
        live = classify_mybot_intent(text)
        run_id, bot_id, user_id = _seed_run(text)
        with (
            patch.dict(
                "os.environ",
                {
                    "MYBOT_DECISION_ROUTING": "shadow",
                    "MYBOT_DECISION_CUTOVER": "shadow",
                    "MYBOT_EMBED_SHADOW": "shadow",
                    "MYBOT_LLM_SHADOW": "shadow",
                },
            ),
            patch("app.mybot_embed.suggest_embed_route", return_value=_embed()),
            patch(
                "app.mybot_llm_decision._invoke_llm_classify",
                return_value=_llm_json(),
            ),
        ):
            chosen = maybe_record_shadow_decision(
                run_id=run_id,
                text=text,
                bot_id=bot_id,
                user_id=user_id,
                live_destination=live.destination,
                live_decision=live,
            )
        self.assertEqual(chosen.destination, "local")
        self.assertEqual(chosen.source, "keyword")
        answers = json.loads(_audit_rows(run_id)[0]["answers_json"])
        self.assertEqual(answers["live_source"], "keyword")
        self.assertEqual(answers["embed_shadow"]["destination"], "expert")
        self.assertFalse(answers["embed_shadow"]["agree_live"])
        self.assertEqual(answers["llm_shadow"]["destination"], "expert")
        self.assertFalse(answers["llm_shadow"]["skipped"])
        self.assertEqual(answers["cutover"]["mode"], "shadow")
        self.assertEqual(answers["cutover"]["chosen_destination"], "local")


class ExecuteMybotRunCutoverTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    async def test_cutover_embed_expert_still_composes_brief(self):
        text = "600519 现在多少钱"
        drafted = (
            "## 需求背景\n无更多上下文\n\n"
            "## 目标\n切流后交给专家。\n\n"
            f"## 需求内容\n> {text}\n\n"
            "## 实现指引\n禁止编造。\n\n"
            "## 交付要求\n中文。"
        )
        compose = AsyncMock(
            return_value=DispatchBrief(
                text=drafted,
                fallback=False,
                user_text=text,
                exec_text=text,
            )
        )

        class _Result:
            envelope = {
                "status": "succeeded",
                "answer": {"text": "专家接管"},
                "error": {},
            }

        local = AsyncMock(side_effect=AssertionError("cutover expert must not local"))
        expert = AsyncMock(return_value=_Result())
        run_id, _bot_id, _user_id = _seed_run(text)
        with (
            patch.dict(
                "os.environ",
                {
                    "MYBOT_DECISION_ROUTING": "shadow",
                    "MYBOT_DECISION_CUTOVER": "on",
                    "MYBOT_EMBED_SHADOW": "shadow",
                    "MYBOT_LLM_SHADOW": "off",
                },
            ),
            patch("app.mybot_embed.suggest_embed_route", return_value=_embed()),
            patch("app.mybot.compose_dispatch_brief", new=compose),
            patch("app.mybot.execute_local_turn", new=local),
            patch("app.mybot.create_expert_call", new=expert),
        ):
            await execute_mybot_run(run_id)
        compose.assert_awaited_once()
        expert.assert_awaited_once()
        local.assert_not_called()
        self.assertEqual(expert.await_args.kwargs["input_text"], drafted)
        self.assertEqual(
            expert.await_args.kwargs["request_meta"]["brief_version"], BRIEF_VERSION
        )
        answers = json.loads(_audit_rows(run_id)[0]["answers_json"])
        self.assertEqual(answers["live_source"], "embed")

    async def test_cutover_off_execute_stays_keyword_local(self):
        run_id, _bot_id, _user_id = _seed_run("600519 现在多少钱")
        local = AsyncMock(return_value="行情 1680")
        expert = AsyncMock(side_effect=AssertionError("default must stay keyword"))
        with (
            patch.dict(
                "os.environ",
                {
                    "MYBOT_DECISION_ROUTING": "shadow",
                    "MYBOT_DECISION_CUTOVER": "off",
                    "MYBOT_EMBED_SHADOW": "shadow",
                    "MYBOT_LLM_SHADOW": "off",
                },
            ),
            patch("app.mybot_embed.suggest_embed_route", return_value=_embed()),
            patch("app.mybot.execute_local_turn", new=local),
            patch("app.mybot.create_expert_call", new=expert),
        ):
            await execute_mybot_run(run_id)
        local.assert_awaited_once()
        expert.assert_not_called()
        rows = _audit_rows(run_id)
        self.assertEqual(rows[0]["live_destination"], "local")
        answers = json.loads(rows[0]["answers_json"])
        self.assertNotIn("live_source", answers)
        self.assertEqual(answers["embed_shadow"]["destination"], "expert")


if __name__ == "__main__":
    unittest.main()
