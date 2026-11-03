"""Offline L2 persistence: full source, atomic CAS, ownership and cancellation."""
from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
import hashlib
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from app import config
from app.db import get_conn, transaction_scope
from app.mybot_run_lifecycle import (bind_legacy_execution, detached_legacy_execution,
                                     reset_legacy_execution)
from app.mybot_session import (apply_session_compact, ensure_mybot_session_schema,
                               maybe_enqueue_compact)
from app.mybot_transcript_store import (
    MYSQL_DDL, append_run_compaction, append_session_compaction, load_run_compaction,
    ensure_mybot_transcript_compaction_schema, prepare_session_compaction,
)
from app.mybot_turn_context import bind_turn_controller, reset_turn_controller
from app.mybot_turn_controller import TurnController
from app.mybot_turn_schema import turn_schema
from app.mybot_turn_store import claim_turn, ensure_turn
from app.time_semantics import format_utc_storage, utc_now


class TranscriptStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        settings = patch.multiple(config, DB_ENGINE="sqlite", DB_PATH=str(Path(self.temp.name) / "transcript.db"))
        settings.start(); self.addCleanup(settings.stop)
        flag = patch.object(config, "MYBOT_CTX_COMPACT", True, create=True)
        flag.start(); self.addCleanup(flag.stop)
        hydration = patch("app.mybot_transcript_store._hydrate_session_entries", side_effect=lambda _session, entries: list(entries))
        hydration.start(); self.addCleanup(hydration.stop)
        with get_conn() as conn:
            conn.executescript("""
CREATE TABLE mybot(id INTEGER PRIMARY KEY,user_id INTEGER,enabled INTEGER DEFAULT 1);
CREATE TABLE mybot_run(id INTEGER PRIMARY KEY,user_id INTEGER,bot_id INTEGER,status TEXT,user_message TEXT,answer TEXT,error TEXT,execution_owner TEXT,execution_lease_until TEXT,created_at TEXT,finished_at TEXT);
INSERT INTO mybot(id,user_id) VALUES(10,1),(20,2);
INSERT INTO mybot_run(id,user_id,bot_id,status,user_message,answer,created_at) VALUES
 (100,1,10,'running','继续分析','已发布的 UI 内容','2026-11-01 00:00:00'),
 (200,2,20,'running','另一用户','私有回复','2026-11-01 00:00:01');
""")
            conn.execute("UPDATE mybot_run SET execution_owner=?,execution_lease_until=? WHERE id=100",
                         ("legacy-worker", format_utc_storage(utc_now() + timedelta(minutes=5))))
        ensure_mybot_session_schema()
        self.assertTrue(ensure_mybot_transcript_compaction_schema())
        with get_conn() as conn:
            conn.execute("INSERT INTO mybot_session(id,user_id,bot_id,compact_summary) VALUES(1,1,10,'旧摘要完整内容')")
            for entry_id, run_id, role, text in (
                (1, 1, "user", "第一轮问题"), (2, 1, "assistant", "第一轮原始答案"),
                (4, 2, "user", "第二轮问题"), (5, 2, "assistant", "第二轮原始答案"),
                (9, 3, "user", "最新问题"), (10, 3, "assistant", "最新原始答案"),
            ):
                conn.execute("INSERT INTO mybot_session_entry(id,session_id,run_id,role,content) VALUES(?,1,?,?,?)",
                             (entry_id, run_id, role, text))
        self.context = {"user_id": 1, "bot_id": 10, "run_id": 100, "surface": "mybot_local"}
        token = bind_legacy_execution(100, "legacy-worker")
        self.addCleanup(reset_legacy_execution, token)

    def prepare(self, keep=0):
        prepared = prepare_session_compaction(1, 10, 100, keep)
        self.assertIsNotNone(prepared)
        return prepared

    def session(self):
        with get_conn() as conn:
            return dict(conn.execute("SELECT * FROM mybot_session WHERE id=1").fetchone())

    def checkpoints(self):
        with get_conn() as conn:
            return [dict(row) for row in conn.execute("SELECT * FROM mybot_transcript_compaction ORDER BY id").fetchall()]

    def snapshot(self):
        with get_conn() as conn:
            return ([dict(row) for row in conn.execute("SELECT * FROM mybot_session_entry ORDER BY id")],
                    dict(conn.execute("SELECT * FROM mybot_run WHERE id=100").fetchone()))

    def append(self, prepared=None, summary="新的完整摘要"):
        return append_session_compaction(prepared or self.prepare(), summary, 123456, "pre_turn", self.context)

    def protocol_record(self):
        return {
            "summary": "目标：核对利润；下一步：读取报告。", "tokens_before": 250000, "reason": "mid_turn",
            "prefix_messages": [
                {"role": "user", "content": "完整问题"},
                {"role": "assistant", "content": "", "reasoning_content": "原始私有思考不截断",
                 "tool_calls": [{"id": "call-a", "type": "function", "function": {"name": "read", "arguments": "{\"path\":\"报告.md\"}"}}]},
                {"role": "tool", "tool_call_id": "call-a", "content": "原始工具正文\n" * 100},
            ],
            "retained_messages": [{"role": "assistant", "content": "继续核验"}],
        }

    def test_prepare_is_read_only_and_retains_complete_turn_with_exclusive_cursor(self):
        before = self.snapshot(), self.session()
        prepared = self.prepare()
        self.assertEqual([entry.id for entry in prepared.entries], [1, 2, 4, 5, 9, 10])
        self.assertEqual([entry.id for entry in prepared.folded_entries], [1, 2, 4, 5])
        self.assertEqual([entry.id for entry in prepared.retained_entries], [9, 10])
        self.assertEqual(prepared.new_cursor, 5)
        self.assertEqual(prepared.first_kept_entry_id, 9)
        self.assertEqual(prepared.expected_cursor, 0)
        self.assertEqual(prepared.previous_summary, "旧摘要完整内容")
        self.assertEqual(len(prepared.source_digest), 64)
        self.assertEqual((self.snapshot(), self.session()), before)
        self.assertEqual(self.checkpoints(), [])

    def test_prepare_uses_token_tail_and_never_splits_a_pair(self):
        all_history = prepare_session_compaction(1, 10, 100, 1_000_000)
        self.assertIsNone(all_history)
        prepared = self.prepare(1)
        self.assertEqual([entry.role for entry in prepared.retained_entries], ["user", "assistant"])
        self.assertEqual([entry.run_id for entry in prepared.retained_entries], [3, 3])

    def test_preturn_can_archive_one_oversized_latest_completed_turn_and_empty_raw_tail(self):
        with get_conn() as conn:
            conn.execute("DELETE FROM mybot_session_entry WHERE id NOT IN (9,10)")
            conn.execute("UPDATE mybot_session_entry SET content=? WHERE id=10", ("完整中文研究数值600570，2026-10-30。" * 3000,))
        before = self.snapshot()
        prepared = prepare_session_compaction(1, 10, 100, 2_000, allow_fold_latest=True)
        self.assertIsNotNone(prepared)
        self.assertEqual([entry.id for entry in prepared.folded_entries], [9, 10])
        self.assertEqual(prepared.retained_entries, ())
        self.assertEqual(prepared.new_cursor, 10)
        self.assertEqual(prepared.first_kept_entry_id, 0)
        self.assertTrue(self.append(prepared))
        self.assertEqual(self.session()["first_kept_entry_id"], 10)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(json.loads(self.checkpoints()[0]["source_json"])["retained_entry_ids"], [])
        self.assertIsNone(prepare_session_compaction(1, 10, 100, 2_000, allow_fold_latest=True))

    def test_preturn_never_folds_pending_user_or_current_running_turn(self):
        for current in (False, True):
            with self.subTest(current=current), get_conn() as conn:
                conn.execute("INSERT INTO mybot_session_entry(id,session_id,run_id,role,content) VALUES(11,1,?,'user','尚未回答的当前要求')",
                             (100 if current else 99,))
                if current:
                    conn.execute("INSERT INTO mybot_session_entry(id,session_id,run_id,role,content) VALUES(12,1,100,'assistant','旧进程可能已记录')")
            self.assertIsNone(prepare_session_compaction(1, 10, 100, 0, allow_fold_latest=True))
            with get_conn() as conn:
                conn.execute("DELETE FROM mybot_session_entry WHERE id>=11")
        self.assertEqual(self.checkpoints(), [])

    def test_owned_chain_returns_committed_records_in_order_and_checks_every_hash(self):
        from app.mybot_transcript_store import load_run_compactions
        first = self.protocol_record()
        first_ref = append_run_compaction(self.context, first)
        second = self.protocol_record()
        second["prefix_messages"][0]["content"] = "下一段完整协议"
        second_ref = append_run_compaction(self.context, second)
        records = load_run_compactions(self.context)
        self.assertEqual([row["reference"] for row in records], [first_ref, second_ref])
        self.assertEqual(load_run_compactions(self.context, limit=1)[0]["reference"], second_ref)
        with get_conn() as conn:
            conn.execute("UPDATE mybot_transcript_compaction SET source_json='{}' WHERE id=?", (int(first_ref.rsplit(':',1)[1]),))
        self.assertEqual(load_run_compactions(self.context), [])

    def test_recovery_chain_reads_bounded_latest_records_before_parsing_sources(self):
        from app import mybot_transcript_store as store
        first = self.protocol_record()
        first_ref = append_run_compaction(self.context, first)
        second = self.protocol_record()
        second["prefix_messages"][0]["content"] = "later source"
        second_ref = append_run_compaction(self.context, second)
        rows = self.checkpoints()
        maximum_char_size = max(len(row["source_json"]) for row in rows)
        with patch.object(store, "_MAX_RECORD_BYTES", maximum_char_size * 4):
            loaded = store.load_run_compactions(self.context)
        self.assertEqual([row["reference"] for row in loaded], [second_ref])
        self.assertNotEqual(first_ref, second_ref)

    def test_raw_and_hydrated_full_sources_are_both_persisted_without_caps(self):
        long_text = "未经截断的正文" * 30000
        with get_conn() as conn:
            conn.execute("UPDATE mybot_session_entry SET content=? WHERE id=2", (long_text,))
        with patch("app.mybot_transcript_store._hydrate_session_entries", side_effect=lambda _session, entries: [
            replace(entry, content=entry.content + "\nowned Page 补充") if entry.id == 2 else entry for entry in entries
        ]):
            prepared = self.prepare()
        self.assertTrue(self.append(prepared))
        source = json.loads(self.checkpoints()[0]["source_json"])
        self.assertEqual(source["raw_entries"][1]["content"], long_text)
        self.assertEqual(source["entries"][1]["content"], long_text + "\nowned Page 补充")

    def test_append_atomically_advances_cursor_and_preserves_ui_and_original_rows(self):
        before = self.snapshot()
        prepared = self.prepare()
        self.assertTrue(self.append(prepared))
        row = self.session()
        self.assertEqual(row["compact_summary"], "新的完整摘要")
        self.assertEqual(row["first_kept_entry_id"], 5)
        self.assertEqual(self.snapshot(), before)
        checkpoint = self.checkpoints()[0]
        self.assertEqual(checkpoint["scope"], "session")
        self.assertEqual(checkpoint["first_kept_entry_id"], 9)
        self.assertEqual(checkpoint["cursor_exclusive"], 5)
        self.assertEqual(checkpoint["tokens_before"], 123456)
        with get_conn() as conn:
            tail = conn.execute("SELECT id FROM mybot_session_entry WHERE session_id=1 AND id>? ORDER BY id", (row["first_kept_entry_id"],)).fetchall()
        self.assertEqual([entry["id"] for entry in tail], [9, 10])

    def test_same_committed_checkpoint_is_idempotent(self):
        prepared = self.prepare()
        self.assertTrue(self.append(prepared))
        self.assertTrue(self.append(prepared))
        self.assertFalse(self.append(prepared, summary="同源的另一份摘要不可覆盖"))
        self.assertEqual(len(self.checkpoints()), 1)

    def test_summary_and_cursor_cas_detects_same_cursor_edit(self):
        prepared = self.prepare()
        with get_conn() as conn:
            conn.execute("UPDATE mybot_session SET compact_summary='更新过的摘要' WHERE id=1")
        self.assertFalse(self.append(prepared))
        self.assertEqual(self.session()["compact_summary"], "更新过的摘要")
        self.assertEqual(self.checkpoints(), [])

    def test_stale_legacy_pending_flag_cannot_permanently_disable_new_l2(self):
        with get_conn() as conn:
            conn.execute('UPDATE mybot_session SET compact_pending=1 WHERE id=1')
        prepared = self.prepare()
        # Preparing remains read-only, including the abandoned old worker flag.
        self.assertEqual(self.session()['compact_pending'], 1)
        self.assertTrue(self.append(prepared))
        self.assertEqual(self.session()['compact_pending'], 0)
        self.assertEqual(self.session()['first_kept_entry_id'], prepared.new_cursor)

    def test_rolling_legacy_summary_still_wins_cas_without_overwrite(self):
        with get_conn() as conn:
            conn.execute('UPDATE mybot_session SET compact_pending=1 WHERE id=1')
        prepared = self.prepare()
        with get_conn() as conn:
            conn.execute("UPDATE mybot_session SET first_kept_entry_id=2,compact_summary='earlier worker result' WHERE id=1")
        self.assertFalse(self.append(prepared))
        self.assertEqual(self.session()['compact_summary'], 'earlier worker result')
        self.assertEqual(self.session()['compact_pending'], 1)
        self.assertEqual(self.checkpoints(), [])

    def test_new_tail_arriving_during_summary_is_retained(self):
        prepared = self.prepare()
        with get_conn() as conn:
            conn.execute("INSERT INTO mybot_session_entry(session_id,run_id,role,content) VALUES(1,4,'user','晚到消息')")
        self.assertTrue(self.append(prepared))
        with get_conn() as conn:
            tail = conn.execute("SELECT content FROM mybot_session_entry WHERE session_id=1 AND id>? ORDER BY id", (prepared.new_cursor,)).fetchall()
        self.assertEqual(tail[-1]["content"], "晚到消息")

    def test_record_failure_rolls_back_session_pointer(self):
        prepared = self.prepare()
        before = self.session()
        with patch("app.mybot_transcript_store._insert", side_effect=OSError("simulated durable write failure")):
            self.assertFalse(self.append(prepared))
        self.assertEqual(self.session(), before)
        self.assertEqual(self.checkpoints(), [])

    def test_missing_schema_inside_transaction_does_not_commit_or_move_pointer(self):
        prepared = self.prepare()
        with get_conn() as conn:
            conn.execute("DROP TABLE mybot_transcript_compaction")
        with transaction_scope():
            self.assertFalse(ensure_mybot_transcript_compaction_schema())
            self.assertFalse(self.append(prepared))
        self.assertEqual(self.session()["first_kept_entry_id"], 0)

    def test_schema_or_payload_io_failure_leaves_original_view_available(self):
        prepared = self.prepare()
        for target, kwargs in (
            ("app.mybot_transcript_store.ensure_mybot_transcript_compaction_schema", {"return_value": False}),
            ("app.mybot_transcript_store._MAX_RECORD_BYTES", {"new": 32}),
        ):
            with self.subTest(target=target), patch(target, **kwargs):
                self.assertFalse(self.append(prepared))
                self.assertIsNone(append_run_compaction(self.context, self.protocol_record()))
                self.assertIsNone(load_run_compaction(self.context))
        self.assertEqual(self.session()["first_kept_entry_id"], 0)
        self.assertEqual(self.checkpoints(), [])

    def test_append_does_not_borrow_an_outer_transaction(self):
        prepared = self.prepare()
        with transaction_scope(), patch("app.mybot_transcript_store._insert") as insert:
            self.assertFalse(self.append(prepared))
            self.assertIsNone(append_run_compaction(self.context, self.protocol_record()))
            insert.assert_not_called()
        self.assertEqual(self.session()["first_kept_entry_id"], 0)
        self.assertEqual(self.checkpoints(), [])

    def test_cancelled_disabled_expired_or_reclaimed_legacy_cannot_append(self):
        prepared = self.prepare()
        for sql in (
            "UPDATE mybot_run SET status='cancelled' WHERE id=100",
            "UPDATE mybot_run SET execution_owner='new-worker' WHERE id=100",
            "UPDATE mybot_run SET execution_lease_until='2000-01-01 00:00:00' WHERE id=100",
            "UPDATE mybot SET enabled=0 WHERE id=10",
        ):
            with self.subTest(sql=sql):
                with get_conn() as conn:
                    conn.execute(sql)
                self.assertFalse(self.append(prepared))
                self.assertIsNone(append_run_compaction(self.context, self.protocol_record()))
                with get_conn() as conn:
                    conn.execute("UPDATE mybot_run SET status='running',execution_owner='legacy-worker',execution_lease_until=? WHERE id=100",
                                 (format_utc_storage(utc_now() + timedelta(minutes=5)),))
                    conn.execute("UPDATE mybot SET enabled=1 WHERE id=10")
        self.assertEqual(self.checkpoints(), [])

    def test_untrusted_owner_or_cross_owner_context_is_rejected(self):
        prepared = self.prepare()
        with detached_legacy_execution():
            self.assertFalse(self.append(prepared))
            self.assertIsNone(append_run_compaction(self.context, self.protocol_record()))
            self.assertIsNone(load_run_compaction(self.context))
        for foreign in ({**self.context, "user_id": 2}, {**self.context, "bot_id": 20}, {**self.context, "run_id": 200},
                        {**self.context, "_mybot_work_turn": object()}):
            self.assertFalse(append_session_compaction(prepared, "摘要", 1, "pre_turn", foreign))
            self.assertIsNone(append_run_compaction(foreign, self.protocol_record()))
            self.assertIsNone(load_run_compaction(foreign))
        self.assertIsNone(prepare_session_compaction(2, 10, 100, 0))
        self.assertIsNone(prepare_session_compaction(1, 10, 200, 0))
        self.assertEqual(self.checkpoints(), [])

    def test_mid_turn_preserves_full_protocol_without_advancing_session_prose(self):
        before = self.session(), self.snapshot()
        record = self.protocol_record()
        ref = append_run_compaction(self.context, record)
        self.assertRegex(ref, r"^mybot-transcript-compaction:\d+$")
        self.assertEqual(append_run_compaction(self.context, record), ref)
        self.assertEqual((self.session(), self.snapshot()), before)
        checkpoint = self.checkpoints()[0]
        self.assertIsNone(checkpoint["session_id"])
        self.assertIsNone(checkpoint["cursor_exclusive"])
        source = json.loads(checkpoint["source_json"])
        self.assertEqual(source["prefix_messages"], record["prefix_messages"])
        self.assertEqual(source["retained_messages"], record["retained_messages"])

    def test_load_returns_latest_run_scope_with_full_protocol_and_source_digest(self):
        self.assertIsNone(load_run_compaction(self.context))
        first = self.protocol_record()
        append_run_compaction(self.context, first)
        second = self.protocol_record()
        second['prefix_messages'][0]['content'] = '第二个完整前缀'
        second['summary'] = '第二份交接摘要'
        reference = append_run_compaction(self.context, second)
        # A later pre-turn/session record must not replace the run record.
        self.assertTrue(self.append())
        loaded = load_run_compaction(self.context)
        self.assertEqual(loaded['reference'], reference)
        self.assertEqual(loaded['summary'], second['summary'])
        self.assertEqual(loaded['prefix_messages'], second['prefix_messages'])
        self.assertEqual(loaded['retained_messages'], second['retained_messages'])
        expected_digest = hashlib.sha256(json.dumps(second['prefix_messages'], ensure_ascii=False,
            sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        self.assertEqual(loaded['source_digest'], expected_digest)

    def test_load_requires_new_trusted_owner_after_lease_reclaim(self):
        record = self.protocol_record()
        append_run_compaction(self.context, record)
        with get_conn() as conn:
            conn.execute("UPDATE mybot_run SET execution_owner='recovery-worker' WHERE id=100")
        self.assertIsNone(load_run_compaction(self.context))
        token = bind_legacy_execution(100, 'recovery-worker')
        try:
            loaded = load_run_compaction(self.context)
            self.assertEqual(loaded['prefix_messages'], record['prefix_messages'])
        finally:
            reset_legacy_execution(token)

    def test_load_is_no_io_when_disabled_and_does_not_create_missing_schema(self):
        with patch.object(config, 'MYBOT_CTX_COMPACT', False), \
             patch('app.mybot_transcript_store.transaction_scope') as transaction:
            self.assertIsNone(load_run_compaction(self.context))
        transaction.assert_not_called()
        with get_conn() as conn:
            conn.execute('DROP TABLE mybot_transcript_compaction')
        self.assertIsNone(load_run_compaction(self.context))
        with get_conn() as conn:
            self.assertIsNone(conn.execute("SELECT name FROM sqlite_master WHERE name='mybot_transcript_compaction'").fetchone())

    def test_load_rejects_damaged_or_cross_owner_record_without_guessing(self):
        append_run_compaction(self.context, self.protocol_record())
        serialized = self.checkpoints()[0]['source_json']
        bad_source = json.loads(serialized)
        bad_source['prefix_messages'][0]['content'] = 'changed source after commit'
        for bad in ('not json', json.dumps(bad_source), serialized.replace('"user_id":1', '"user_id":2')):
            with self.subTest(source=bad[:40]):
                with get_conn() as conn:
                    conn.execute('UPDATE mybot_transcript_compaction SET source_json=?', (bad,))
                self.assertIsNone(load_run_compaction(self.context))

    def test_concurrent_session_cas_has_one_winner(self):
        prepared = self.prepare()
        results = []
        def append(summary):
            token = bind_legacy_execution(100, "legacy-worker")
            try:
                results.append(self.append(prepared, summary=summary))
            finally:
                reset_legacy_execution(token)
        threads = [threading.Thread(target=append, args=(f"摘要-{i}",)) for i in range(2)]
        for thread in threads: thread.start()
        for thread in threads: thread.join(timeout=10)
        self.assertEqual(sorted(results), [False, True])
        self.assertEqual(len(self.checkpoints()), 1)

    def _v2_controller(self):
        with get_conn() as conn:
            conn.executescript(turn_schema())
        ensure_turn(1, 10, 100, text="继续分析")
        lease = claim_turn(1, 10, 100, owner="legacy-worker")
        self.assertIsNotNone(lease)
        return TurnController.from_lease(1, 10, 100, lease)

    def test_v2_requires_trusted_fence_even_when_legacy_binding_exists(self):
        prepared = self.prepare()
        controller = self._v2_controller()
        self.assertFalse(self.append(prepared))
        token = bind_turn_controller(controller, user_id=1, bot_id=10, run_id=100)
        try:
            context = {**self.context, "_mybot_work_turn": controller}
            self.assertTrue(append_session_compaction(prepared, "V2 摘要", 1, "pre_turn", context))
            append_run_compaction(context, self.protocol_record())
            self.assertIsNotNone(load_run_compaction(context))
            with get_conn() as conn:
                conn.execute("UPDATE mybot_turn_state SET fencing_token=fencing_token+1 WHERE run_id=100")
            self.assertIsNone(append_run_compaction(context, self.protocol_record()))
            self.assertIsNone(load_run_compaction(context))
        finally:
            reset_turn_controller(token)
        self.assertEqual(len(self.checkpoints()), 2)

    def test_v2_cancel_state_blocks_late_checkpoint(self):
        controller = self._v2_controller()
        token = bind_turn_controller(controller, user_id=1, bot_id=10, run_id=100)
        try:
            with get_conn() as conn:
                conn.execute("UPDATE mybot_turn_state SET phase='cancelled' WHERE run_id=100")
            self.assertIsNone(append_run_compaction({**self.context, "_mybot_work_turn": controller}, self.protocol_record()))
        finally:
            reset_turn_controller(token)
        self.assertEqual(self.checkpoints(), [])

    def test_new_l2_excludes_background_extractive_compaction_and_flagoff_keeps_it(self):
        self.assertFalse(maybe_enqueue_compact(user_id=1, bot_id=10))
        self.assertFalse(apply_session_compact(user_id=1, bot_id=10))
        with patch.object(config, "MYBOT_CTX_COMPACT", False), \
             patch("app.mybot_session.SOFT_TRIGGER_TOKENS", 1), \
             patch("app.mybot_session.COMPACT_TARGET_HIGH", 12), \
             patch("app.mybot_session._hydrate_session_entries", side_effect=lambda _session, entries: list(entries)):
            self.assertIsNone(prepare_session_compaction(1, 10, 100, 0))
            self.assertIsNone(append_run_compaction(self.context, self.protocol_record()))
            self.assertTrue(apply_session_compact(user_id=1, bot_id=10))
        self.assertEqual(self.checkpoints(), [])

    def test_mysql_ddl_is_create_only_and_full_text(self):
        from app.schema_mysql import MYSQL_SCHEMA, MYSQL_TABLES
        from app.schema_sqlite import SCHEMA
        self.assertIn("CREATE TABLE IF NOT EXISTS mybot_transcript_compaction", MYSQL_DDL)
        self.assertIn("source_json LONGTEXT", MYSQL_DDL)
        self.assertNotIn("DROP ", MYSQL_DDL)
        self.assertIn(MYSQL_DDL, MYSQL_SCHEMA)
        self.assertIn("mybot_transcript_compaction", MYSQL_TABLES)
        self.assertIn("CREATE TABLE IF NOT EXISTS mybot_transcript_compaction", SCHEMA)
        migration = Path(__file__).resolve().parents[1] / 'migrations' / '20261103_mybot_transcript_compaction.sql'
        statements = '\n'.join(line for line in migration.read_text().splitlines() if not line.lstrip().startswith('--'))
        self.assertEqual(statements.strip(), MYSQL_DDL.strip() + ';')

    def test_mysql_schema_ensure_uses_native_create_only_ddl_without_network(self):
        class OfflineMysqlConnection:
            # DB dialect detection uses this native MySQL wrapper attribute.
            executescript_native = None
            def __init__(self):
                self.statements = []
            def execute(self, statement):
                self.statements.append(statement)
                return self
            def fetchall(self):
                return []
        connection = OfflineMysqlConnection()
        self.assertTrue(ensure_mybot_transcript_compaction_schema(connection))
        self.assertEqual(connection.statements[-1], MYSQL_DDL)
        self.assertEqual(len(connection.statements), 2)


if __name__ == "__main__":
    unittest.main()
