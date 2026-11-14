"""Opt-in run-stream persistence on a disposable socket-only MariaDB or MySQL 8 instance."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_mybot_research_mysql as mysql_fixture  # noqa: E402

from app import mybot_stream as stream
from app.db import _TRANSACTION_CONNECTION
from app.mybot_turn_schema import turn_schema


@unittest.skipUnless(os.environ.get("MYBOT_RESEARCH_MYSQL_SOCKET"), "opt-in disposable MariaDB/MySQL socket not configured")
class RunStreamMysqlTests(unittest.TestCase):
    connect = classmethod(mysql_fixture.ResearchMysqlTests.connect.__func__)
    tearDownClass = classmethod(mysql_fixture.ResearchMysqlTests.tearDownClass.__func__)

    @classmethod
    def setUpClass(cls):
        mysql_fixture.ResearchMysqlTests.setUpClass.__func__(cls)
        with cls.connect() as conn:
            conn.execute("ALTER TABLE mybot ADD enabled INTEGER NOT NULL DEFAULT 1")
            for column, definition in {"user_message": "TEXT", "answer": "MEDIUMTEXT", "error": "TEXT",
                    "origin": "VARCHAR(32)", "stream_json": "MEDIUMTEXT", "execution_owner": "VARCHAR(64)",
                    "execution_lease_until": "VARCHAR(40)", "created_at": "VARCHAR(40)", "finished_at": "VARCHAR(40)"}.items():
                conn.execute(f"ALTER TABLE mybot_run ADD {column} {definition}")
            conn.executescript_native(turn_schema(mysql=True))

    def factory(self):
        return _TRANSACTION_CONNECTION.get() or self.connect()

    def setUp(self):
        for rid in (100, 101, 200):
            stream.invalidate_run_stream(rid)
            self.addCleanup(stream.invalidate_run_stream, rid)
        with self.connect() as conn:
            for table in ("mybot_turn_checkpoint", "mybot_turn_action", "mybot_turn_item", "mybot_turn_task",
                          "mybot_turn_plan_revision", "mybot_turn_state", "mybot_run", "mybot"):
                conn.execute("DELETE FROM " + table)
            conn.execute("INSERT INTO mybot(id,user_id) VALUES(10,1),(20,2)")
            conn.execute("INSERT INTO mybot_run(id,user_id,bot_id,status,user_message,answer,created_at,execution_owner,execution_lease_until) VALUES(100,1,10,'running','合成请求','','2026-10-31 00:00:00','worker-one','2026-11-01 00:00:00'),(101,1,10,'queued','下一轮','','2026-10-31 00:00:01',NULL,NULL),(200,2,20,'running','其他用户','','2026-10-31 00:00:00',NULL,NULL)")
        for target in ("app.db.get_conn", "app.mybot_stream.get_conn"):
            mock = patch(target, side_effect=self.factory); mock.start(); self.addCleanup(mock.stop)

    def row(self, rid=100):
        with self.connect() as conn:
            return dict(conn.execute("SELECT * FROM mybot_run WHERE id=?", (rid,)).fetchone())

    def test_stream_highwater_supports_null_malformed_and_legacy_json(self):
        for previous in (None, "", "{malformed", '{"events":[]}'):
            with self.subTest(previous=previous):
                with self.connect() as conn:
                    conn.execute("UPDATE mybot_run SET stream_json=? WHERE id=100", (previous,))
                stream._persist(100, [{"kind": "answer_delta", "seq": 10, "text": "中文🙂"}], False)
                saved = json.loads(self.row()["stream_json"])
                self.assertEqual(saved["last_seq"], 10)
                self.assertEqual(saved["events"][0]["text"], "中文🙂")
        legacy = {"events": [{"kind": "answer_delta", "seq": 12, "text": "旧格式"}], "closed": False}
        with self.connect() as conn:
            conn.execute("UPDATE mybot_run SET stream_json=? WHERE id=100", (json.dumps(legacy),))
        stream._persist(100, [{"kind": "answer_delta", "seq": 11, "text": "不得倒退"}], False)
        self.assertEqual(json.loads(self.row()["stream_json"]), legacy)
        stream._persist(100, [{"kind": "answer_delta", "seq": 13, "text": "新格式"}], False)
        self.assertEqual(json.loads(self.row()["stream_json"])["last_seq"], 13)

    def test_concurrent_stream_highwater_never_regresses_under_repeatable_read(self):
        for _ in range(5):
            with self.connect() as conn:
                conn.execute("UPDATE mybot_run SET stream_json=NULL WHERE id=100")
            barrier = threading.Barrier(2)
            def persist(seq):
                barrier.wait(3)
                stream._persist(100, [{"kind": "answer_delta", "seq": seq, "text": str(seq)}], False)
            with ThreadPoolExecutor(max_workers=2) as workers:
                for future in (workers.submit(persist, 40), workers.submit(persist, 60)):
                    future.result(6)
            self.assertEqual(json.loads(self.row()["stream_json"])["last_seq"], 60)


if __name__ == "__main__":
    unittest.main()
