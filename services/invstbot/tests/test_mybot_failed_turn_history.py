"""Failed user intent survives the fix, old omissions and later compaction."""
from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path
import tempfile
import unittest
import uuid
from unittest.mock import patch

from app import config, mybot_session as session
from app.db import get_conn, init_db
from app.mybot_history import FAILED_TURN_CONTEXT_NOTICE, _extractive_fold, mark_failed_user_request


class FailedTurnHistoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="failed-turn-history-")
        cls.addClassCleanup(cls.tmp.cleanup)
        settings = patch.multiple(config, DB_ENGINE="sqlite", DB_PATH=str(Path(cls.tmp.name) / "history.db"))
        settings.start(); cls.addClassCleanup(settings.stop)
        env = patch.dict(os.environ, {"MYBOT_SESSION_TRANSCRIPT": "1"})
        env.start(); cls.addClassCleanup(env.stop)
        init_db()

    def setUp(self):
        with get_conn() as conn:
            self.uid = int(conn.execute("INSERT INTO user(username,password_hash) VALUES(?,'unused')",
                                       ("failure_" + uuid.uuid4().hex,)).lastrowid)
            self.bid = int(conn.execute("INSERT INTO mybot(user_id,name) VALUES(?,'history')", (self.uid,)).lastrowid)
        self.meta = session.open_primary_session(user_id=self.uid, bot_id=self.bid)
        with get_conn() as conn:
            conn.execute("UPDATE mybot_session SET created_at='2026-11-14 10:00:00' WHERE id=?", (self.meta.session_id,))
        self.first = self.run_row("你好", status="succeeded", at="10:00:01")
        session.record_succeeded_user_turn(user_id=self.uid, bot_id=self.bid, run_id=self.first,
                                          user_text="你好", answer="你好", _defer_compact=True)

    def run_row(self, text, *, status="failed", at="10:01:00", uid=None, bid=None, origin="message"):
        with get_conn() as conn:
            return int(conn.execute(
                "INSERT INTO mybot_run(user_id,bot_id,status,user_message,answer,origin,created_at) VALUES(?,?,?,?,?,?,?)",
                (uid or self.uid, bid or self.bid, status, text, "UNTRUSTED_FAILED_ASSISTANT_03330", origin,
                 "2026-11-14 " + at)).lastrowid)

    def messages(self):
        return session.render_transcript_messages_for_prompt(user_id=self.uid, bot_id=self.bid, system_text="")

    def test_legacy_failure_is_read_only_ordered_and_survives_a_new_success(self):
        failed = self.run_row("分析股票600570")
        later = self.run_row("继续分析", status="succeeded", at="10:02:00")
        session.record_succeeded_user_turn(user_id=self.uid, bot_id=self.bid, run_id=later,
                                          user_text="继续分析", answer="新回复", _defer_compact=True)
        stored = session.list_transcript_entries(user_id=self.uid, bot_id=self.bid)
        first = self.messages()
        text = "\n".join(message["content"] for message in first)
        self.assertIn("600570", text)
        self.assertIn(FAILED_TURN_CONTEXT_NOTICE, text)
        self.assertNotIn("UNTRUSTED_FAILED_ASSISTANT", text)
        self.assertLess(text.index(f"run_id={self.first}"), text.index(f"run_id={failed}"))
        self.assertLess(text.index(f"run_id={failed}"), text.index(f"run_id={later}"))
        self.assertEqual(self.messages(), first)
        self.assertEqual(session.list_transcript_entries(user_id=self.uid, bot_id=self.bid), stored)

        # Missing legacy input was not in L2's source; another entry's cursor
        # must not make it disappear after a successful compaction.
        with get_conn() as conn:
            conn.execute("UPDATE mybot_session SET compact_summary='较早会话摘要',first_kept_entry_id=? WHERE id=?",
                         (stored[-1].id, self.meta.session_id))
        self.assertIn("600570", "\n".join(item["content"] for item in self.messages()))

    def test_foreign_automation_and_pre_reset_requests_do_not_leak(self):
        self.run_row("PRE_RESET", at="09:59:00")
        self.run_row("FOREIGN_USER", uid=self.uid + 100000)
        self.run_row("FOREIGN_BOT", bid=self.bid + 100000)
        self.run_row("CRON_FAILURE", origin="cron")
        self.run_row("分析股票600570")
        text = "\n".join(item["content"] for item in self.messages())
        for marker in ("PRE_RESET", "FOREIGN_USER", "FOREIGN_BOT", "CRON_FAILURE"):
            self.assertNotIn(marker, text)
        self.assertIn("600570", text)
        with get_conn() as conn:
            conn.execute("DELETE FROM mybot_session_entry WHERE session_id=?", (self.meta.session_id,))
            conn.execute("DELETE FROM mybot_session WHERE id=?", (self.meta.session_id,))
        reset = session.open_primary_session(user_id=self.uid, bot_id=self.bid)
        with get_conn() as conn:
            conn.execute("UPDATE mybot_session SET created_at='2026-11-14 10:05:00' WHERE id=?", (reset.session_id,))
        self.assertEqual(self.messages(), [])

    def test_already_recorded_failed_user_is_not_replayed_even_after_compaction(self):
        failed = self.run_row("分析股票600570")
        session.record_failed_user_turn(user_id=self.uid, bot_id=self.bid, run_id=failed,
                                       user_text="分析股票600570", _defer_compact=True)
        view = self.messages()
        self.assertEqual(sum(f"run_id={failed}" in item["content"] for item in view), 1)
        entries = session.list_transcript_entries(user_id=self.uid, bot_id=self.bid)
        with get_conn() as conn:
            conn.execute("UPDATE mybot_session SET compact_summary='待完成600570分析',first_kept_entry_id=? WHERE id=?",
                         (entries[-1].id, self.meta.session_id))
        self.assertFalse(any(f"run_id={failed}" in item["content"] for item in self.messages()))

    def test_legacy_overlay_is_bounded(self):
        for index in range(12):
            self.run_row(f"LEGACY_{index:02d}_" + "资料" * 5000)
        old = [item for item in self.messages() if "LEGACY_" in item["content"]]
        self.assertEqual(len(old), session._LEGACY_FAILED_PROMPT_LIMIT)
        self.assertLess(sum(len(item["content"]) for item in old), 36_000)
        self.assertNotIn("LEGACY_00_", "\n".join(item["content"] for item in old))

    def test_long_failed_request_keeps_boundary_in_both_extractive_summaries(self):
        content = mark_failed_user_request("分析600570" + "补充条件。" * 100)
        extractive = _extractive_fold("", [{"role": "user", "content": content, "_failed": True}])
        compact = session.compose_compact_summary("", [session.TranscriptEntry(1, self.meta.session_id, 1, "user", content)])
        for text in (extractive, compact):
            self.assertIn(FAILED_TURN_CONTEXT_NOTICE, text)
            self.assertIn("600570", text)

    def test_optional_legacy_query_failure_preserves_summary_and_valid_tail(self):
        with get_conn() as conn:
            conn.execute("UPDATE mybot_session SET compact_summary='SUMMARY_MUST_SURVIVE' WHERE id=?",
                         (self.meta.session_id,))
        expected = self.messages()
        actual_get_conn = session.get_conn

        class QueryProxy:
            def __init__(self, conn):
                self.conn = conn

            def __getattr__(self, name):
                return getattr(self.conn, name)

            def execute(self, query, *args, **kwargs):
                if "SUBSTR(r.user_message" in query:
                    raise RuntimeError("legacy projection unavailable")
                return self.conn.execute(query, *args, **kwargs)

        @contextmanager
        def failed_optional_query():
            with actual_get_conn() as conn:
                yield QueryProxy(conn)

        with patch.object(session, "get_conn", failed_optional_query):
            self.assertEqual(self.messages(), expected)
            view = session.load_session_inject(user_id=self.uid, bot_id=self.bid)
        self.assertIn("SUMMARY_MUST_SURVIVE", session.render_session_inject(view))
        self.assertIn("你好", session.render_session_inject(view))


if __name__ == "__main__":
    unittest.main()
