# -*- coding: utf-8 -*-
"""主会话 transcript：打开、注入、跳过自动化 origin、软触发入队、硬上限截断。"""
from __future__ import annotations

import os
import re
import threading
import unittest
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, patch

from app.agent_types import AgentResult
from app.db import get_conn, init_db
from app.mybot import _finish_run
from app.mybot_local import execute_local_turn
from app.mybot_route import RouteDecision
from app.mybot_session import (
    COMPACT_TARGET_HIGH,
    COMPACT_TARGET_LOW,
    HARD_PROMPT_BAND_HIGH,
    HARD_PROMPT_TOKENS,
    SOFT_TRIGGER_BAND_HIGH,
    SOFT_TRIGGER_TOKENS,
    apply_session_compact,
    history_rail_tokens,
    list_transcript_entries,
    load_session_inject,
    maybe_enqueue_compact,
    open_primary_session,
    record_failed_user_turn,
    record_succeeded_user_turn,
    render_session_inject,
    transcript_origin_allowed,
)
from app.schema_mysql import MYSQL_SCHEMA, MYSQL_TABLES
from app.schema_sqlite import SCHEMA

_UI_BANNED = ("正在压缩", "压缩中")
_SKIPPED_ORIGINS = (
    "cron",
    "schedule",
    "wake",
    "peer",
    "peer_reply",
    "price_alert",
    "price-alert",
    "workflow_notify",
)


def _unique(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _body(marker: str, tokens: int) -> str:
    """刚好 ``tokens`` 个估算 token（2 字符 1 token，长度取偶数）。"""
    need = max(2, int(tokens) * 2)
    raw = str(marker or "")
    if len(raw) > need:
        raw = raw[:need]
    return raw + ("x" * (need - len(raw)))


def _seed_bot() -> tuple[int, int]:
    username = _unique("sess_user")
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO user (username, password_hash) VALUES (?, ?)",
            (username, "unused"),
        )
        user_id = int(cur.lastrowid)
        cur = conn.execute(
            "INSERT INTO mybot (user_id, name, persona, enabled) VALUES (?, ?, ?, 1)",
            (user_id, "理财师", "稳健"),
        )
        bot_id = int(cur.lastrowid)
    return user_id, bot_id


def _seed_run(
    text: str,
    *,
    user_id: int,
    bot_id: int,
    status: str = "succeeded",
    answer: str = "",
    origin: str = "message",
) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO mybot_run (user_id, bot_id, status, user_message, answer, origin) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (int(user_id), int(bot_id), status, text, answer, origin),
        )
        return int(cur.lastrowid)


def _session_count(user_id: int, bot_id: int) -> int:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM mybot_session WHERE user_id = ? AND bot_id = ?",
            (int(user_id), int(bot_id)),
        ).fetchone()
    return int(row["n"] or 0)


def _set_cursor(session_id: int, *, summary: str, first_kept: int) -> None:
    with get_conn() as conn:
        conn.execute(
            "UPDATE mybot_session SET compact_summary = ?, first_kept_entry_id = ? "
            "WHERE id = ?",
            (summary, int(first_kept), int(session_id)),
        )


class SessionSchemaTests(unittest.TestCase):
    def test_tables_are_in_schema_and_migration_is_create_only(self) -> None:
        self.assertIn("CREATE TABLE IF NOT EXISTS mybot_session", SCHEMA)
        self.assertIn("CREATE TABLE IF NOT EXISTS mybot_session_entry", SCHEMA)
        self.assertIn("CREATE TABLE IF NOT EXISTS mybot_session", MYSQL_SCHEMA)
        self.assertIn("mybot_session", MYSQL_TABLES)
        self.assertIn("mybot_session_entry", MYSQL_TABLES)
        self.assertLess(
            MYSQL_TABLES.index("mybot_session_entry"),
            MYSQL_TABLES.index("mybot_session"),
        )
        text = (
            Path(__file__).resolve().parents[1]
            / "migrations"
            / "20261029_mybot_session.sql"
        ).read_text(encoding="utf-8")
        self.assertIn("CREATE TABLE IF NOT EXISTS mybot_session", text)
        code = "\n".join(
            line for line in text.splitlines() if not line.strip().startswith("--")
        )
        scrubbed = code.upper().replace("ON UPDATE CURRENT_TIMESTAMP", "")
        self.assertIsNone(re.search(r"\bUPDATE\b", scrubbed))
        self.assertIsNone(re.search(r"\bINSERT\b", scrubbed))
        self.assertIsNone(re.search(r"\bDELETE\b", scrubbed))
        self.assertNotIn("MYBOT_DECISION_ROUTING", scrubbed)
        self.assertNotIn("MYBOT_DECISION_CUTOVER", scrubbed)

    def test_budgets_stay_inside_the_locked_bands(self) -> None:
        self.assertGreaterEqual(SOFT_TRIGGER_TOKENS, 80_000)
        self.assertLessEqual(SOFT_TRIGGER_TOKENS, 120_000)
        self.assertEqual(SOFT_TRIGGER_BAND_HIGH, 120_000)
        self.assertLess(SOFT_TRIGGER_TOKENS, SOFT_TRIGGER_BAND_HIGH)
        self.assertGreaterEqual(COMPACT_TARGET_LOW, 32_000)
        self.assertLessEqual(COMPACT_TARGET_HIGH, 64_000)
        self.assertLessEqual(COMPACT_TARGET_LOW, COMPACT_TARGET_HIGH)
        self.assertEqual(HARD_PROMPT_TOKENS, 131_072)
        self.assertEqual(HARD_PROMPT_BAND_HIGH, 262_144)
        self.assertLess(HARD_PROMPT_TOKENS, 1_000_000)

    def test_sources_have_no_compact_ui_copy(self) -> None:
        root = Path(__file__).resolve().parents[1] / "app"
        for name in ("mybot_session.py", "mybot_local.py", "mybot.py"):
            text = (root / name).read_text(encoding="utf-8")
            for banned in _UI_BANNED:
                self.assertNotIn(banned, text, name)


class SessionOpenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        init_db()

    def test_one_primary_session_per_user_and_bot(self) -> None:
        user_id, bot_id = _seed_bot()
        first = open_primary_session(user_id=user_id, bot_id=bot_id)
        second = open_primary_session(user_id=user_id, bot_id=bot_id)
        self.assertEqual(first.session_id, second.session_id)
        self.assertEqual(first.user_id, user_id)
        self.assertEqual(first.bot_id, bot_id)
        self.assertEqual(first.compact_summary, "")
        self.assertEqual(first.first_kept_entry_id, 0)
        self.assertFalse(first.compact_pending)
        self.assertEqual(_session_count(user_id, bot_id), 1)
        _other_user, other_bot = _seed_bot()
        other = open_primary_session(user_id=_other_user, bot_id=other_bot)
        self.assertNotEqual(other.session_id, first.session_id)


class TranscriptAppendTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        init_db()

    def test_succeeded_user_turn_appends_pair_once(self) -> None:
        user_id, bot_id = _seed_bot()
        run_id = _seed_run(
            "今天看恒生电子",
            user_id=user_id,
            bot_id=bot_id,
            status="running",
        )
        _finish_run(run_id, status="succeeded", answer="先看 600570 的位置。")
        entries = list_transcript_entries(user_id=user_id, bot_id=bot_id)
        self.assertEqual([item.role for item in entries], ["user", "assistant"])
        self.assertEqual(entries[0].content, "今天看恒生电子")
        self.assertIn("600570", entries[1].content)
        self.assertEqual(entries[0].run_id, run_id)
        again = record_succeeded_user_turn(
            user_id=user_id,
            bot_id=bot_id,
            run_id=run_id,
            user_text="今天看恒生电子",
            answer="先看 600570 的位置。",
            origin="message",
        )
        self.assertFalse(again)
        self.assertEqual(
            len(list_transcript_entries(user_id=user_id, bot_id=bot_id)), 2
        )

    def test_failed_turn_keeps_user_request_without_untrusted_assistant(self) -> None:
        user_id, bot_id = _seed_bot()
        run_id = _seed_run(
            "分析股票600570",
            user_id=user_id,
            bot_id=bot_id,
            status="running",
        )
        _finish_run(run_id, status="failed", error="boom", answer="不该留下")
        entries = list_transcript_entries(user_id=user_id, bot_id=bot_id)
        self.assertEqual([item.role for item in entries], ["user"])
        self.assertIn("分析股票600570", entries[0].content)
        self.assertIn("未完成", entries[0].content)
        self.assertNotIn("不该留下", entries[0].content)
        _finish_run(run_id, status="failed", error="duplicate", answer="不该留下")
        self.assertFalse(record_failed_user_turn(user_id=user_id, bot_id=bot_id,
            run_id=run_id, user_text="分析股票600570"))
        self.assertEqual(list_transcript_entries(user_id=user_id, bot_id=bot_id), entries)
        injected = load_session_inject(user_id=user_id, bot_id=bot_id)
        self.assertIn("600570", render_session_inject(injected))

    def test_failed_automation_does_not_become_user_chat(self) -> None:
        user_id, bot_id = _seed_bot()
        for origin in _SKIPPED_ORIGINS:
            run_id = _seed_run("自动提醒", user_id=user_id, bot_id=bot_id,
                               status="running", origin=origin)
            _finish_run(run_id, status="failed", error="private failure")
        self.assertEqual(list_transcript_entries(user_id=user_id, bot_id=bot_id), ())

    def test_skip_cron_peer_and_price_alert_origins(self) -> None:
        user_id, bot_id = _seed_bot()
        for origin in _SKIPPED_ORIGINS:
            self.assertFalse(transcript_origin_allowed(origin), origin)
            wrote = record_succeeded_user_turn(
                user_id=user_id,
                bot_id=bot_id,
                run_id=800000 + _SKIPPED_ORIGINS.index(origin),
                user_text=f"不要写入 {origin}",
                answer=f"自动化答复 {origin}",
                origin=origin,
            )
            self.assertFalse(wrote, origin)
        self.assertEqual(_session_count(user_id, bot_id), 0)
        self.assertEqual(list_transcript_entries(user_id=user_id, bot_id=bot_id), ())
        run_id = _seed_run(
            "到点喝水",
            user_id=user_id,
            bot_id=bot_id,
            status="running",
            origin="schedule",
        )
        _finish_run(run_id, status="succeeded", answer="该喝水了")
        self.assertEqual(list_transcript_entries(user_id=user_id, bot_id=bot_id), ())
        self.assertTrue(transcript_origin_allowed("message"))
        self.assertTrue(transcript_origin_allowed(""))


class InjectShapeTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        init_db()

    async def test_inject_is_summary_plus_tail_in_separate_evidence_messages(self) -> None:
        user_id, bot_id = _seed_bot()
        _seed_run(
            "RUN_ONLY_Q",
            user_id=user_id,
            bot_id=bot_id,
            answer="RUN_ONLY_A",
        )
        record_succeeded_user_turn(
            user_id=user_id,
            bot_id=bot_id,
            run_id=910001,
            user_text="FOLD_ME",
            answer="FOLD_ANSWER",
            origin="message",
        )
        record_succeeded_user_turn(
            user_id=user_id,
            bot_id=bot_id,
            run_id=910002,
            user_text="TAIL_USER",
            answer="TAIL_ANSWER",
            origin="chat",
        )
        entries = list_transcript_entries(user_id=user_id, bot_id=bot_id)
        self.assertEqual(len(entries), 4)
        session = open_primary_session(user_id=user_id, bot_id=bot_id)
        _set_cursor(
            session.session_id,
            summary="摘要里有恒生电子买点",
            first_kept=entries[1].id,
        )
        view = load_session_inject(user_id=user_id, bot_id=bot_id, overhead_tokens=0)
        self.assertIsNotNone(view)
        assert view is not None
        self.assertEqual(view.source, "transcript")
        self.assertEqual(view.compact_summary, "摘要里有恒生电子买点")
        self.assertEqual(view.first_kept_entry_id, entries[1].id)
        self.assertEqual([item.content for item in view.entries], ["TAIL_USER", "TAIL_ANSWER"])
        rendered = render_session_inject(view)
        self.assertIn("会话摘要（仅供指代", rendered)
        self.assertIn("恒生电子买点", rendered)
        self.assertIn("只供指代", rendered)
        self.assertIn("用户：TAIL_USER", rendered)
        self.assertIn("助手：TAIL_ANSWER", rendered)
        self.assertNotIn("FOLD_ME", rendered)
        self.assertNotIn("RUN_ONLY_Q", rendered)
        for banned in _UI_BANNED:
            self.assertNotIn(banned, rendered)
        light = AsyncMock(return_value=AgentResult(answer="仍看尾部。"))
        decision = RouteDecision("local", "chat", "test", (), None)
        with patch("app.agent_runtime.run_agent", new=light):
            await execute_local_turn(
                decision,
                user_id=user_id,
                bot_id=bot_id,
                text="现在适合买吗",
                bot_name="理财师",
            )
        kwargs = light.await_args.kwargs
        self.assertTrue(kwargs["history"])
        self.assertEqual(light.await_args.args[1], "现在适合买吗")
        extra = "\n".join(item["content"] for item in kwargs["history"])
        self.assertNotIn("TAIL_USER", kwargs["system_extra"])
        self.assertIn("TAIL_USER", extra)
        self.assertIn("会话摘要", extra)
        self.assertNotIn("FOLD_ME", extra)
        self.assertNotIn("RUN_ONLY_Q", extra)
        self.assertNotIn("RUN_ONLY_A", extra)
        for banned in _UI_BANNED:
            self.assertNotIn(banned, extra)

    async def test_without_transcript_falls_back_to_history_pack(self) -> None:
        user_id, bot_id = _seed_bot()
        _seed_run(
            "近窗原话 600570",
            user_id=user_id,
            bot_id=bot_id,
            answer="恒生电子 20.52",
        )
        self.assertIsNone(load_session_inject(user_id=user_id, bot_id=bot_id))
        light = AsyncMock(return_value=AgentResult(answer="沿用近窗。"))
        decision = RouteDecision("local", "chat", "test", (), None)
        with patch("app.agent_runtime.run_agent", new=light):
            await execute_local_turn(
                decision,
                user_id=user_id,
                bot_id=bot_id,
                text="现在适合买吗",
                bot_name="理财师",
            )
        extra = "\n".join(item["content"] for item in light.await_args.kwargs["history"])
        self.assertIn("600570", extra)
        self.assertIn("只供指代", extra)
        self.assertNotIn("会话摘要", extra)
        self.assertTrue(light.await_args.kwargs["history"])


class SoftTriggerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        # These cases cover the legacy extractive worker's rollback mode.
        # New L2 is enabled by default and owns compaction on its own path.
        legacy = patch("app.config.MYBOT_CTX_COMPACT", False)
        legacy.start()
        self.addCleanup(legacy.stop)

    @classmethod
    def setUpClass(cls) -> None:
        init_db()

    def test_under_band_does_not_enqueue(self) -> None:
        user_id, bot_id = _seed_bot()
        record_succeeded_user_turn(
            user_id=user_id,
            bot_id=bot_id,
            run_id=920001,
            user_text="短句",
            answer="短答",
            origin="message",
        )
        with patch("app.background_tasks.spawn_background_task") as spawn:
            self.assertFalse(maybe_enqueue_compact(user_id=user_id, bot_id=bot_id))
        self.assertFalse(spawn.called)
        self.assertFalse(
            open_primary_session(user_id=user_id, bot_id=bot_id).compact_pending
        )

    async def test_real_async_finish_appends_then_spawns_compaction_on_loop(self):
        """Exercise the actual finalizer and transcript writer, not a mock."""
        from app import mybot
        user_id, bot_id = _seed_bot()
        loop_thread = threading.get_ident()
        captured, spawn_threads = [], []
        def capture(coro, *, name):
            self.assertTrue(name.startswith("mybot-session-compact-"))
            captured.append(coro)
            spawn_threads.append(threading.get_ident())
        first = _seed_run(_body("USERONE", 8), user_id=user_id, bot_id=bot_id, status="running")
        second = _seed_run(_body("USERTWO", 8), user_id=user_id, bot_id=bot_id, status="running")
        try:
            with patch.dict(os.environ, {"MYBOT_SESSION_TRANSCRIPT": "1"}), \
                 patch.object(mybot, "persist_turn_library_page", side_effect=lambda **kw: kw["answer"]), \
                 patch.object(mybot, "publish_run_finished_for"), \
                 patch.object(mybot, "_persist_run_proposal"), \
                 patch.object(mybot, "persist_history_focus"), \
                 patch.object(mybot, "schedule_history_summary_refresh"), \
                 patch("app.mybot_history.history_summary_refresh_needed", return_value=False), \
                 patch("app.mybot_wake.finalize_schedule_wake"), \
                 patch("app.background_tasks.spawn_background_task", side_effect=capture):
                await mybot._finish_run_async(first, status="succeeded", answer=_body("ANSWERONE", 8))
                self.assertEqual(len(captured), 0)
                with patch("app.mybot_session.SOFT_TRIGGER_TOKENS", 40), \
                     patch("app.mybot_session.COMPACT_TARGET_HIGH", 24), \
                     patch("app.mybot_session.COMPACT_TARGET_LOW", 8):
                    await mybot._finish_run_async(second, status="succeeded", answer=_body("TAILKEEP", 8))
                    pending = open_primary_session(user_id=user_id, bot_id=bot_id)
                    self.assertTrue(pending.compact_pending)
                    self.assertEqual(len(list_transcript_entries(user_id=user_id, bot_id=bot_id)), 4)
                    self.assertEqual(len(captured), 1)
                    self.assertEqual(spawn_threads, [loop_thread])
                    await captured.pop(0)
                    done = open_primary_session(user_id=user_id, bot_id=bot_id)
                    self.assertFalse(done.compact_pending)
                    self.assertGreater(done.first_kept_entry_id, 0)
                    tail = [item for item in list_transcript_entries(user_id=user_id, bot_id=bot_id)
                            if item.id > done.first_kept_entry_id]
                    self.assertLessEqual(history_rail_tokens(done.compact_summary, tail), 24)
                    self.assertEqual(captured, [])
        finally:
            for coro in captured:
                coro.close()
            with get_conn() as conn:
                conn.execute("UPDATE mybot SET enabled=0 WHERE id=? AND user_id=?", (bot_id, user_id))

    async def test_soft_trigger_enqueues_and_compacts_later(self) -> None:
        user_id, bot_id = _seed_bot()
        record_succeeded_user_turn(
            user_id=user_id,
            bot_id=bot_id,
            run_id=930001,
            user_text=_body("DROPONE", 8),
            answer=_body("DROPTWO", 8),
            origin="message",
        )
        record_succeeded_user_turn(
            user_id=user_id,
            bot_id=bot_id,
            run_id=930002,
            user_text=_body("DROPTHREE", 8),
            answer=_body("TAILKEEP", 8),
            origin="message",
        )
        coros: list = []

        def _capture(coro, *, name):
            self.assertTrue(str(name).startswith("mybot-session-compact-"))
            coros.append(coro)
            return None

        with (
            patch("app.mybot_session.SOFT_TRIGGER_TOKENS", 40),
            patch("app.mybot_session.COMPACT_TARGET_HIGH", 24),
            patch("app.mybot_session.COMPACT_TARGET_LOW", 8),
            patch("app.background_tasks.spawn_background_task", side_effect=_capture),
        ):
            self.assertTrue(maybe_enqueue_compact(user_id=user_id, bot_id=bot_id))
            self.assertFalse(maybe_enqueue_compact(user_id=user_id, bot_id=bot_id))
            pending = open_primary_session(user_id=user_id, bot_id=bot_id)
            self.assertEqual(pending.first_kept_entry_id, 0)
            self.assertTrue(pending.compact_pending)
            self.assertEqual(len(coros), 1)
            await coros[0]
            done = open_primary_session(user_id=user_id, bot_id=bot_id)
            self.assertGreater(done.first_kept_entry_id, 0)
            self.assertFalse(done.compact_pending)
            tail = [
                item
                for item in list_transcript_entries(user_id=user_id, bot_id=bot_id)
                if item.id > done.first_kept_entry_id
            ]
            self.assertEqual(len(tail), 1)
            self.assertIn("TAILKEEP", tail[0].content)
            self.assertLessEqual(
                history_rail_tokens(done.compact_summary, tail), 24
            )
            self.assertEqual(len(coros), 1)
            self.assertTrue(apply_session_compact(user_id=user_id, bot_id=bot_id) is False)


class HardCeilingTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        init_db()

    async def test_legacy_ceiling_fits_but_runtime_receives_full_source_for_archival(self) -> None:
        user_id, bot_id = _seed_bot()
        old = _body("OLD_MARKER", 30)
        new = _body("NEW_MARKER", 6)
        record_succeeded_user_turn(
            user_id=user_id,
            bot_id=bot_id,
            run_id=940001,
            user_text=old,
            answer=new,
            origin="message",
        )
        view = load_session_inject(
            user_id=user_id,
            bot_id=bot_id,
            overhead_tokens=0,
            ceiling_tokens=20,
        )
        self.assertIsNotNone(view)
        assert view is not None
        self.assertTrue(view.truncated)
        rendered = render_session_inject(view)
        self.assertIn("NEW_MARKER", rendered)
        self.assertNotIn("OLD_MARKER", rendered)
        self.assertLessEqual(view.history_tokens, 20)
        for banned in _UI_BANNED:
            self.assertNotIn(banned, rendered)
        light = AsyncMock(return_value=AgentResult(answer="只剩尾部。"))
        decision = RouteDecision("local", "chat", "test", (), None)
        with (
            patch("app.mybot_session.prompt_overhead_tokens", return_value=0),
            patch("app.mybot_model_policy.input_tokens_for_effort", return_value=20),
            patch("app.agent_runtime.run_agent", new=light),
        ):
            await execute_local_turn(
                decision,
                user_id=user_id,
                bot_id=bot_id,
                text="继续",
                bot_name="理财师",
            )
        extra = "\n".join(item["content"] for item in light.await_args.kwargs["history"])
        self.assertIn("NEW_MARKER", extra)
        # Runtime working memory now owns a separate history allowance. Do not
        # lose the old source before it can create an exact recovery reference.
        self.assertIn("OLD_MARKER", extra)
        from app.agent_runtime_context import is_mybot_history_evidence
        self.assertTrue(all(is_mybot_history_evidence(row) for row in light.await_args.kwargs["history"]))
        self.assertTrue(light.await_args.kwargs["history"])
        for banned in _UI_BANNED:
            self.assertNotIn(banned, extra)


if __name__ == "__main__":
    unittest.main()
