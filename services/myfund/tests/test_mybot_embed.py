# -*- coding: utf-8 -*-
"""P2a embedding shadow：live dest 不变、审计双写、空索引/编码器失败不崩。"""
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
from app.mybot_decision import maybe_record_shadow_decision
from app.mybot_embed import (
    ENCODER_NAME,
    EmbedIndex,
    EmbedIndexItem,
    attach_embed_shadow,
    build_embed_index,
    cosine_similarity,
    embed_shadow_mode,
    encode_text,
    get_embed_index,
    reset_embed_index,
    suggest_embed_route,
)
from app.mybot_route import classify_mybot_intent
from app.mybot_route_correction import persist_route_example


def _unique(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _seed_run(text: str) -> tuple[int, int, int]:
    username = _unique("embed_user")
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO user (username, password_hash) VALUES (?, ?)",
            (username, "unused"),
        )
        user_id = int(cur.lastrowid)
        cur = conn.execute(
            "INSERT INTO mybot (user_id, name, persona, enabled, expert_mounted) "
            "VALUES (?, ?, ?, 1, 1)",
            (user_id, "embed测", "只测 embedding shadow"),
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


def _accept_example(text: str, gold_route: str) -> int | None:
    return persist_route_example(
        text=text,
        gold_route=gold_route,
        source="admin_label",
        status="accepted",
    )


async def execute_mybot_run(run_id):
    """Drive the MYBOT_JEV_DEMOTED=0 routing branch directly; WorkTurn always runs local."""
    from app import mybot
    from app.mybot_stream import RunEventSink
    await mybot._execute_mybot_run(int(run_id), RunEventSink(int(run_id)))


class EmbedEncoderTests(unittest.TestCase):
    def test_identical_text_cosine_near_one(self):
        left = encode_text("帮我深度分析宁德时代能不能买")
        right = encode_text("帮我深度分析宁德时代能不能买")
        self.assertAlmostEqual(cosine_similarity(left, right), 1.0, places=5)

    def test_related_chinese_outranks_unrelated(self):
        query = encode_text("写一份茅台深度研报")
        close = encode_text("写一份深度研报")
        far = encode_text("看仓位")
        self.assertGreater(cosine_similarity(query, close), cosine_similarity(query, far))

    def test_empty_text_is_zero_vector(self):
        vec = encode_text("   ")
        self.assertTrue(all(value == 0.0 for value in vec))


class EmbedShadowModeTests(unittest.TestCase):
    def test_default_shadow(self):
        with patch.dict("os.environ", {}, clear=False):
            os.environ.pop("MYBOT_EMBED_SHADOW", None)
            self.assertEqual(embed_shadow_mode(), "shadow")

    def test_on_coerced_to_shadow(self):
        with patch.dict("os.environ", {"MYBOT_EMBED_SHADOW": "on"}):
            self.assertEqual(embed_shadow_mode(), "shadow")

    def test_off(self):
        with patch.dict("os.environ", {"MYBOT_EMBED_SHADOW": "off"}):
            self.assertEqual(embed_shadow_mode(), "off")
            self.assertEqual(attach_embed_shadow({"route": 1}, "你好"), {"route": 1})


class EmbedSuggestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        reset_embed_index()

    def tearDown(self):
        reset_embed_index()

    def test_empty_index_returns_error_no_raise(self):
        empty = EmbedIndex(items=(), encoder=ENCODER_NAME, fingerprint=("empty",))
        result = suggest_embed_route("帮我写一份茅台研报", index=empty)
        self.assertEqual(result.error, "empty_index")
        self.assertIsNone(result.route)
        self.assertEqual(result.top_k, ())

    def test_encoder_fail_returns_error_no_raise(self):
        index = build_embed_index(
            [
                EmbedIndexItem(
                    text="写一份深度研报",
                    route="expert_research",
                    source="route_example",
                )
            ]
        )
        with patch("app.mybot_embed.encode_text", side_effect=RuntimeError("encoder down")):
            result = suggest_embed_route("写一份深度研报", index=index)
        self.assertEqual(result.error, "encoder_fail")
        self.assertIsNone(result.route)
        self.assertGreaterEqual(result.index_size, 1)

    def test_top1_follows_accepted_example(self):
        index = build_embed_index(
            [
                EmbedIndexItem(
                    text="600519 现在多少钱",
                    route="expert_research",
                    source="route_example",
                ),
                EmbedIndexItem(
                    text="看仓位",
                    route="local_lookup",
                    source="question_bank",
                ),
            ]
        )
        result = suggest_embed_route("600519 现在多少钱", index=index)
        self.assertIsNone(result.error)
        self.assertEqual(result.route, "expert_research")
        self.assertTrue(result.needs_expert)
        self.assertEqual(result.destination, "expert")
        self.assertGreater(float(result.score or 0), 0.9)
        self.assertGreaterEqual(len(result.top_k), 1)
        self.assertEqual(result.top_k[0]["route"], "expert_research")


class EmbedShadowAuditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        reset_embed_index()
        self._llm_off = patch.dict("os.environ", {"MYBOT_LLM_SHADOW": "off"})
        self._llm_off.start()
        self.addCleanup(self._llm_off.stop)

    def tearDown(self):
        reset_embed_index()

    def test_shadow_keeps_keyword_dest_when_embed_disagrees(self):
        text = "600519 现在多少钱"
        _accept_example(text, "expert_research")
        reset_embed_index()
        live = classify_mybot_intent(text)
        self.assertEqual(live.destination, "local")
        run_id, bot_id, user_id = _seed_run(text)
        with patch.dict(
            "os.environ",
            {
                "MYBOT_DECISION_ROUTING": "shadow",
                "MYBOT_EMBED_SHADOW": "shadow",
            },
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
        embed = answers["embed_shadow"]
        self.assertEqual(embed["route"], "expert_research")
        self.assertTrue(embed["needs_expert"])
        self.assertEqual(embed["destination"], "expert")
        self.assertFalse(embed["agree_live"])
        self.assertEqual(embed["encoder"], ENCODER_NAME)
        self.assertGreaterEqual(len(embed["top_k"]), 1)
        self.assertIsNone(embed["error"])

    def test_flag_off_skips_embed_fields(self):
        text = "看仓位"
        live = classify_mybot_intent(text)
        run_id, bot_id, user_id = _seed_run(text)
        with patch.dict(
            "os.environ",
            {
                "MYBOT_DECISION_ROUTING": "shadow",
                "MYBOT_EMBED_SHADOW": "off",
            },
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
        self.assertNotIn("embed_shadow", answers)

    def test_audit_fields_populated_when_embed_agrees(self):
        text = "帮我写一份茅台研报"
        live = classify_mybot_intent(text)
        self.assertEqual(live.destination, "expert")
        run_id, bot_id, user_id = _seed_run(text)
        with patch.dict(
            "os.environ",
            {
                "MYBOT_DECISION_ROUTING": "shadow",
                "MYBOT_EMBED_SHADOW": "shadow",
            },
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
        answers = json.loads(_audit_rows(run_id)[0]["answers_json"])
        embed = answers["embed_shadow"]
        self.assertIn(embed["route"], {"expert_research", "expert_strategy", "expert_factor", "expert_watch"})
        self.assertIn("needs_expert", embed)
        self.assertIn("score", embed)
        self.assertGreaterEqual(len(embed["top_k"]), 1)
        self.assertEqual(embed["encoder"], ENCODER_NAME)
        self.assertGreaterEqual(int(embed["index_size"]), 1)

    def test_empty_index_does_not_crash_live(self):
        text = "600519 现在多少钱"
        live = classify_mybot_intent(text)
        run_id, bot_id, user_id = _seed_run(text)
        empty = EmbedIndex(items=(), encoder=ENCODER_NAME, fingerprint=("empty",))
        with (
            patch.dict(
                "os.environ",
                {
                    "MYBOT_DECISION_ROUTING": "shadow",
                    "MYBOT_EMBED_SHADOW": "shadow",
                },
            ),
            patch("app.mybot_embed.get_embed_index", return_value=empty),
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
        embed = json.loads(_audit_rows(run_id)[0]["answers_json"])["embed_shadow"]
        self.assertEqual(embed["error"], "empty_index")
        self.assertIsNone(embed["route"])

    def test_encoder_fail_does_not_crash_live(self):
        text = "看仓位"
        live = classify_mybot_intent(text)
        run_id, bot_id, user_id = _seed_run(text)
        get_embed_index()
        with (
            patch.dict(
                "os.environ",
                {
                    "MYBOT_DECISION_ROUTING": "shadow",
                    "MYBOT_EMBED_SHADOW": "shadow",
                },
            ),
            patch("app.mybot_embed.encode_text", side_effect=RuntimeError("boom")),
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
        embed = json.loads(_audit_rows(run_id)[0]["answers_json"])["embed_shadow"]
        self.assertEqual(embed["error"], "encoder_fail")
        self.assertIsNone(embed["route"])


class ExecuteMybotRunEmbedShadowTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        reset_embed_index()
        self._llm_off = patch.dict("os.environ", {"MYBOT_LLM_SHADOW": "off"})
        self._llm_off.start()
        self.addCleanup(self._llm_off.stop)

    def tearDown(self):
        reset_embed_index()

    async def test_execute_keeps_quote_local_when_embed_wants_expert(self):
        text = "600519 现在多少钱"
        _accept_example(text, "expert_research")
        reset_embed_index()
        run_id, _bot_id, _user_id = _seed_run(text)
        local = AsyncMock(return_value="行情 1680")
        expert = AsyncMock(side_effect=AssertionError("embed must not flip live dest"))
        with (
            patch.dict(
                "os.environ",
                {
                    "MYBOT_DECISION_ROUTING": "shadow",
                    "MYBOT_EMBED_SHADOW": "shadow",
                },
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
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["live_destination"], "local")
        embed = json.loads(rows[0]["answers_json"])["embed_shadow"]
        self.assertEqual(embed["route"], "expert_research")
        self.assertEqual(embed["destination"], "expert")
        self.assertFalse(embed["agree_live"])

    async def test_execute_survives_encoder_fail(self):
        run_id, _bot_id, _user_id = _seed_run("看仓位")
        local = AsyncMock(return_value="持仓空")
        expert = AsyncMock(side_effect=AssertionError("must stay local"))
        get_embed_index()
        with (
            patch.dict(
                "os.environ",
                {
                    "MYBOT_DECISION_ROUTING": "shadow",
                    "MYBOT_EMBED_SHADOW": "shadow",
                },
            ),
            patch("app.mybot_embed.encode_text", side_effect=RuntimeError("encoder down")),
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
        embed = json.loads(_audit_rows(run_id)[0]["answers_json"])["embed_shadow"]
        self.assertEqual(embed["error"], "encoder_fail")


if __name__ == "__main__":
    unittest.main()
