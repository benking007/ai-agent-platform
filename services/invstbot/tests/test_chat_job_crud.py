# -*- coding: utf-8 -*-
# pylint: disable=duplicate-code
"""chat_job CRUD：insert / finish / get / 最近一条 mode。"""

from __future__ import annotations

import json
import sqlite3
import unittest
import uuid

from app.db import (
    ensure_chat_job_table,
    finish_chat_job,
    get_chat_job,
    get_latest_chat_job,
    insert_chat_job,
)


class ChatJobCrudTests(unittest.TestCase):
    """内存 SQLite 上的投递表读写。"""

    def setUp(self) -> None:
        """每个用例一张新表。"""
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        # 每例都是独立内存库，不能复用上一个连接的进程级 schema 缓存。
        ensure_chat_job_table(self.conn, _force=True)

    def tearDown(self) -> None:
        """关闭连接。"""
        self.conn.close()

    def test_insert_get_finish_roundtrip(self) -> None:
        """写入 running，终态回写 result / error。"""
        sid = str(uuid.uuid4())
        insert_chat_job(
            self.conn, sid, "job-1", "prompt-a", "flash", "single", user_id=7
        )
        row = get_chat_job(self.conn, "job-1")
        self.assertIsNotNone(row)
        assert row is not None
        self.assertEqual(row["session_id"], sid)
        self.assertEqual(row["mode"], "single")
        self.assertEqual(row["status"], "running")
        self.assertEqual(int(row["user_id"]), 7)
        self.assertIsNone(get_chat_job(self.conn, "job-1", user_id=8))
        self.assertIsNotNone(get_chat_job(self.conn, "job-1", user_id=7))
        finish_chat_job(self.conn, "job-1", "done", result="ok", error=None)
        done = get_chat_job(self.conn, "job-1")
        assert done is not None
        self.assertEqual(done["status"], "done")
        self.assertEqual(done["result"], "ok")
        self.assertTrue(done["completed_at"])

    def test_latest_job_is_newest(self) -> None:
        """get_latest_chat_job 取同 session 最近一条。"""
        sid = str(uuid.uuid4())
        insert_chat_job(self.conn, sid, "job-old", "p1", "flash", "single")
        insert_chat_job(self.conn, sid, "job-new", "p2", "flash", "deep_research")
        latest = get_latest_chat_job(self.conn, sid)
        self.assertIsNotNone(latest)
        assert latest is not None
        self.assertEqual(latest["job_id"], "job-new")
        self.assertEqual(latest["mode"], "deep_research")

    def test_research_decision_roundtrip_is_additive(self) -> None:
        """新列持久化完整决策，旧 mode 字段仍保持 adaptive。"""
        sid = str(uuid.uuid4())
        decision = {
            "depth": "comprehensive",
            "asset_research": True,
            "effective_mode": "orchestrated",
            "asset_types": ["stock"],
        }
        insert_chat_job(
            self.conn,
            sid,
            "job-research",
            "全面分析 600519",
            "flash",
            "adaptive",
            research_decision=decision,
        )

        row = get_chat_job(self.conn, "job-research")

        assert row is not None
        self.assertEqual(row["mode"], "adaptive")
        self.assertEqual(row["research_depth"], "comprehensive")
        self.assertEqual(json.loads(row["research_context"]), decision)

    def test_rebuild_int_session_id_to_varchar(self) -> None:
        """旧 INTEGER session_id 表被 DROP + CREATE。"""
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.executescript(
            "CREATE TABLE chat_job ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT,"
            "session_id INTEGER NOT NULL,"
            "job_id TEXT NOT NULL UNIQUE,"
            "status TEXT NOT NULL DEFAULT 'running')"
        )
        ensure_chat_job_table(conn, _force=True)
        typ = {
            row[1]: row[2]
            for row in conn.execute("PRAGMA table_info(chat_job)").fetchall()
        }
        self.assertIn("session_id", typ)
        self.assertEqual(typ["session_id"].upper(), "TEXT")
        insert_chat_job(conn, str(uuid.uuid4()), "j-v", "p", "flash", "single")
        self.assertIsNotNone(get_chat_job(conn, "j-v"))
        conn.close()


if __name__ == "__main__":
    unittest.main()
