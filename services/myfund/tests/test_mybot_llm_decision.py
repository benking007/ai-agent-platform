# -*- coding: utf-8 -*-
"""P2b 灰区 LLM shadow：live dest 不变、灰区才调、高置信跳过、超时/关开关。"""
from __future__ import annotations

import os


def setUpModule() -> None:
    """这些用例覆盖 Jev 回滚后的分流或专家接线。默认降级见 test_mybot_jev_demote.py。"""
    os.environ["MYBOT_JEV_DEMOTED"] = "0"


def tearDownModule() -> None:
    os.environ.pop("MYBOT_JEV_DEMOTED", None)


import asyncio
import json
import os
import unittest
import uuid
from concurrent.futures import TimeoutError as FuturesTimeoutError
from unittest.mock import AsyncMock, patch

from app.db import get_conn, init_db
from app.mybot_decision import (
    DecisionState,
    KeywordStubBackend,
    get_decision_backend,
    maybe_record_shadow_decision,
)
from app.mybot_embed import ENCODER_NAME, EmbedSuggestion
from app.mybot_llm_decision import (
    DEFAULT_SKIP_MIN_INDEX,
    DEFAULT_SKIP_MIN_SCORE,
    LlmDecisionBackend,
    attach_llm_shadow,
    gray_zone_trigger,
    llm_shadow_mode,
    parse_llm_decision_json,
    _invoke_llm_classify,
)
from app.mybot_route import classify_mybot_intent
from app.route_question_bank import load_route_question_bank


def _unique(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _seed_run(text: str) -> tuple[int, int, int]:
    username = _unique("llm_user")
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO user (username, password_hash) VALUES (?, ?)",
            (username, "unused"),
        )
        user_id = int(cur.lastrowid)
        cur = conn.execute(
            "INSERT INTO mybot (user_id, name, persona, enabled, expert_mounted) "
            "VALUES (?, ?, ?, 1, 1)",
            (user_id, "llm测", "只测 llm shadow"),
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


def _high_agree_embed(*, dest: str = "local", route: str = "local_lookup") -> EmbedSuggestion:
    return EmbedSuggestion(
        route=route,
        needs_expert=dest == "expert",
        destination=dest,
        score=0.91,
        top_k=(
            {
                "route": route,
                "score": 0.91,
                "source": "route_example",
                "text": "看仓位",
            },
        ),
        encoder=ENCODER_NAME,
        index_size=40,
    )


async def execute_mybot_run(run_id):
    """Drive the MYBOT_JEV_DEMOTED=0 routing branch directly; WorkTurn always runs local."""
    from app import mybot
    from app.mybot_stream import RunEventSink
    await mybot._execute_mybot_run(int(run_id), RunEventSink(int(run_id)))


class LlmShadowModeTests(unittest.TestCase):
    def test_default_shadow(self):
        with patch.dict("os.environ", {}, clear=False):
            os.environ.pop("MYBOT_LLM_SHADOW", None)
            self.assertEqual(llm_shadow_mode(), "shadow")

    def test_on_coerced_to_shadow(self):
        with patch.dict("os.environ", {"MYBOT_LLM_SHADOW": "on"}):
            self.assertEqual(llm_shadow_mode(), "shadow")

    def test_off(self):
        with patch.dict("os.environ", {"MYBOT_LLM_SHADOW": "off"}):
            self.assertEqual(llm_shadow_mode(), "off")
            self.assertEqual(
                attach_llm_shadow({"route": 1}, "你好", live_destination="local"),
                {"route": 1},
            )


class GrayZoneTests(unittest.TestCase):
    def test_missing_embed_is_gray(self):
        self.assertEqual(gray_zone_trigger(None, keyword_destination="local"), "embed_missing")

    def test_empty_index_is_gray(self):
        self.assertEqual(
            gray_zone_trigger(
                {"error": "empty_index", "index_size": 0},
                keyword_destination="local",
            ),
            "empty_index",
        )

    def test_tokyo_thin_index_is_weak(self):
        """#126 现网 ~18 条 < 默认 32，必须灰区，不能假高置信跳过。"""
        self.assertLess(18, DEFAULT_SKIP_MIN_INDEX)
        self.assertEqual(
            gray_zone_trigger(
                {
                    "destination": "local",
                    "score": 0.95,
                    "index_size": 18,
                    "error": None,
                },
                keyword_destination="local",
            ),
            "weak_index",
        )

    def test_low_score_is_gray_even_on_thick_index(self):
        self.assertLess(0.4, DEFAULT_SKIP_MIN_SCORE)
        self.assertEqual(
            gray_zone_trigger(
                {
                    "destination": "local",
                    "score": 0.4,
                    "index_size": 40,
                    "error": None,
                },
                keyword_destination="local",
            ),
            "low_score",
        )

    def test_dest_disagree_is_gray(self):
        self.assertEqual(
            gray_zone_trigger(
                {
                    "destination": "expert",
                    "score": 0.91,
                    "index_size": 40,
                    "error": None,
                },
                keyword_destination="local",
            ),
            "dest_disagree",
        )

    def test_high_confidence_agree_skips(self):
        self.assertIsNone(
            gray_zone_trigger(
                {
                    "destination": "local",
                    "score": 0.91,
                    "index_size": 40,
                    "error": None,
                },
                keyword_destination="local",
            )
        )


class ParseLlmJsonTests(unittest.TestCase):
    def test_plain_and_fenced(self):
        raw = _llm_json()
        parsed = parse_llm_decision_json(raw)
        self.assertEqual(parsed["route"], "expert_research")
        self.assertTrue(parsed["needs_expert"])
        fenced = parse_llm_decision_json(f"```json\n{raw}\n```")
        self.assertEqual(fenced["route"], "expert_research")

    def test_yes_string_and_invalid_route(self):
        parsed = parse_llm_decision_json(
            '{"route":"local_chat","needs_expert":"no","confidence":0.6,"rationale":"短问"}'
        )
        self.assertEqual(parsed["route"], "local_chat")
        self.assertFalse(parsed["needs_expert"])
        with self.assertRaises(ValueError):
            parse_llm_decision_json('{"route":"finance","needs_expert":true,"confidence":0.9}')


class LlmBackendIsolationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def test_get_decision_backend_stays_keyword(self):
        with patch.dict("os.environ", {"MYBOT_LLM_SHADOW": "on"}):
            backend = get_decision_backend()
        self.assertIsInstance(backend, KeywordStubBackend)
        self.assertEqual(backend.name, "keyword_stub")

    def test_llm_backend_maps_json(self):
        bank = load_route_question_bank()
        with patch(
            "app.mybot_llm_decision._invoke_llm_classify",
            return_value=_llm_json("expert_strategy", True, 0.83, "要做策略"),
        ):
            result = LlmDecisionBackend().decide(
                DecisionState(text="帮我做一个自动化策略"),
                bank["questions"],
            )
        self.assertEqual(result.backend, "llm_shadow")
        self.assertEqual(result.destination, "expert_strategy")
        self.assertEqual(result.answers["route"]["value"], "expert_strategy")
        self.assertEqual(result.answers["needs_expert"]["value"], "yes")
        self.assertEqual(result.answers["rationale"], "要做策略")

    def test_invoke_wrapper_times_out(self):
        async def _slow(*_args, **_kwargs):
            await asyncio.sleep(0.3)
            return _llm_json()

        with (
            patch.dict("os.environ", {"MYBOT_LLM_SHADOW_TIMEOUT_SEC": "0.05"}),
            patch("app.mybot_llm_decision._llm_classify", new=_slow),
        ):
            with self.assertRaises((TimeoutError, FuturesTimeoutError)):
                _invoke_llm_classify(
                    text="看仓位",
                    live_destination="local",
                    keyword_destination="local",
                    keyword_route="local_lookup",
                    embed=None,
                    recent_context=(),
                    persona="",
                    bot_name="",
                    bot_id=None,
                    user_id=None,
                    timeout=0.05,
                )


class LlmShadowAuditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def test_live_dest_unchanged_when_llm_disagrees(self):
        text = "600519 现在多少钱"
        live = classify_mybot_intent(text)
        self.assertEqual(live.destination, "local")
        run_id, bot_id, user_id = _seed_run(text)
        with (
            patch.dict(
                "os.environ",
                {
                    "MYBOT_DECISION_ROUTING": "shadow",
                    "MYBOT_EMBED_SHADOW": "off",
                    "MYBOT_LLM_SHADOW": "shadow",
                },
            ),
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
        rows = _audit_rows(run_id)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["live_destination"], "local")
        self.assertEqual(rows[0]["shadow_destination"], "local_lookup")
        answers = json.loads(rows[0]["answers_json"])
        llm = answers["llm_shadow"]
        self.assertEqual(llm["route"], "expert_research")
        self.assertTrue(llm["needs_expert"])
        self.assertEqual(llm["destination"], "expert")
        self.assertFalse(llm["agree_live"])
        self.assertFalse(llm["agree_keyword"])
        self.assertEqual(llm["trigger"], "embed_missing")
        self.assertFalse(llm["skipped"])
        self.assertEqual(llm["rationale"], "口语要深度分析")
        self.assertIsNone(llm["error"])

    def test_gray_zone_triggers_llm_and_fills_audit(self):
        text = "600519 现在多少钱"
        live = classify_mybot_intent(text)
        run_id, bot_id, user_id = _seed_run(text)
        disagree = EmbedSuggestion(
            route="expert_research",
            needs_expert=True,
            destination="expert",
            score=0.88,
            top_k=(
                {
                    "route": "expert_research",
                    "score": 0.88,
                    "source": "question_bank",
                    "text": "写一份深度研报",
                },
            ),
            encoder=ENCODER_NAME,
            index_size=40,
        )
        with (
            patch.dict(
                "os.environ",
                {
                    "MYBOT_DECISION_ROUTING": "shadow",
                    "MYBOT_EMBED_SHADOW": "shadow",
                    "MYBOT_LLM_SHADOW": "shadow",
                },
            ),
            patch("app.mybot_embed.suggest_embed_route", return_value=disagree),
            patch(
                "app.mybot_llm_decision._invoke_llm_classify",
                return_value=_llm_json("local_chat", False, 0.7, "只要报价"),
            ) as invoke,
        ):
            chosen = maybe_record_shadow_decision(
                run_id=run_id,
                text=text,
                bot_id=bot_id,
                user_id=user_id,
                live_destination=live.destination,
                live_decision=live,
            )
        invoke.assert_called_once()
        self.assertEqual(chosen.destination, "local")
        answers = json.loads(_audit_rows(run_id)[0]["answers_json"])
        embed = answers["embed_shadow"]
        llm = answers["llm_shadow"]
        self.assertEqual(embed["destination"], "expert")
        self.assertFalse(embed["agree_live"])
        self.assertEqual(llm["trigger"], "dest_disagree")
        self.assertEqual(llm["route"], "local_chat")
        self.assertEqual(llm["destination"], "local")
        self.assertTrue(llm["agree_live"])
        self.assertTrue(llm["agree_keyword"])
        self.assertFalse(llm["agree_embed"])
        self.assertFalse(llm["skipped"])

    def test_high_confidence_embed_agree_skips_llm(self):
        text = "看仓位"
        live = classify_mybot_intent(text)
        run_id, bot_id, user_id = _seed_run(text)
        with (
            patch.dict(
                "os.environ",
                {
                    "MYBOT_DECISION_ROUTING": "shadow",
                    "MYBOT_EMBED_SHADOW": "shadow",
                    "MYBOT_LLM_SHADOW": "shadow",
                },
            ),
            patch(
                "app.mybot_embed.suggest_embed_route",
                return_value=_high_agree_embed(),
            ),
            patch(
                "app.mybot_llm_decision._invoke_llm_classify",
                side_effect=AssertionError("high-conf agree must skip LLM"),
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
        llm = json.loads(_audit_rows(run_id)[0]["answers_json"])["llm_shadow"]
        self.assertTrue(llm["skipped"])
        self.assertEqual(llm["skip_reason"], "high_confidence_embed_agree")
        self.assertIsNone(llm["route"])
        self.assertIsNone(llm["error"])

    def test_timeout_keeps_keyword_live(self):
        text = "600519 现在多少钱"
        live = classify_mybot_intent(text)
        run_id, bot_id, user_id = _seed_run(text)
        with (
            patch.dict(
                "os.environ",
                {
                    "MYBOT_DECISION_ROUTING": "shadow",
                    "MYBOT_EMBED_SHADOW": "off",
                    "MYBOT_LLM_SHADOW": "shadow",
                    "MYBOT_LLM_SHADOW_TIMEOUT_SEC": "0.05",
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
        llm = json.loads(_audit_rows(run_id)[0]["answers_json"])["llm_shadow"]
        self.assertEqual(llm["error"], "timeout")
        self.assertIsNone(llm["route"])
        self.assertFalse(llm["skipped"])

    def test_flag_off_skips_llm_fields(self):
        text = "看仓位"
        live = classify_mybot_intent(text)
        run_id, bot_id, user_id = _seed_run(text)
        with (
            patch.dict(
                "os.environ",
                {
                    "MYBOT_DECISION_ROUTING": "shadow",
                    "MYBOT_LLM_SHADOW": "off",
                },
            ),
            patch(
                "app.mybot_llm_decision._invoke_llm_classify",
                side_effect=AssertionError("flag off must not call LLM"),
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
        answers = json.loads(_audit_rows(run_id)[0]["answers_json"])
        self.assertNotIn("llm_shadow", answers)


class ExecuteMybotRunLlmShadowTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    async def test_execute_keeps_quote_local_when_llm_wants_expert(self):
        text = "600519 现在多少钱"
        run_id, _bot_id, _user_id = _seed_run(text)
        local = AsyncMock(return_value="行情 1680")
        expert = AsyncMock(side_effect=AssertionError("llm must not flip live dest"))
        with (
            patch.dict(
                "os.environ",
                {
                    "MYBOT_DECISION_ROUTING": "shadow",
                    "MYBOT_EMBED_SHADOW": "off",
                    "MYBOT_LLM_SHADOW": "on",
                },
            ),
            patch(
                "app.mybot_llm_decision._invoke_llm_classify",
                return_value=_llm_json(),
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
        self.assertIn("行情", run["answer"])
        rows = _audit_rows(run_id)
        self.assertEqual(rows[0]["live_destination"], "local")
        llm = json.loads(rows[0]["answers_json"])["llm_shadow"]
        self.assertEqual(llm["destination"], "expert")
        self.assertFalse(llm["agree_live"])

    async def test_execute_survives_llm_error(self):
        run_id, _bot_id, _user_id = _seed_run("看仓位")
        local = AsyncMock(return_value="持仓空")
        expert = AsyncMock(side_effect=AssertionError("must stay local"))
        with (
            patch.dict(
                "os.environ",
                {
                    "MYBOT_DECISION_ROUTING": "shadow",
                    "MYBOT_EMBED_SHADOW": "off",
                    "MYBOT_LLM_SHADOW": "shadow",
                },
            ),
            patch(
                "app.mybot_llm_decision._invoke_llm_classify",
                side_effect=RuntimeError("llm down"),
            ),
            patch("app.mybot.execute_local_turn", new=local),
            patch("app.mybot.create_expert_call", new=expert),
        ):
            await execute_mybot_run(run_id)
        local.assert_awaited_once()
        expert.assert_not_called()
        with get_conn() as conn:
            run = conn.execute(
                "SELECT status, error FROM mybot_run WHERE id = ?", (run_id,)
            ).fetchone()
        self.assertEqual(run["status"], "succeeded")
        self.assertFalse(run["error"])
        llm = json.loads(_audit_rows(run_id)[0]["answers_json"])["llm_shadow"]
        self.assertEqual(llm["error"], "unavailable")


if __name__ == "__main__":
    unittest.main()
