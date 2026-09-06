# -*- coding: utf-8 -*-
"""SessionStore 本地 JSONL：读写 / limit / 并发写；chat_job 建表幂等。"""
from __future__ import annotations

import json
import shutil
import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path

from app.db import ensure_chat_job_table
from app.session_store import SessionStore, _coerce_session_id

SID = "11111111-2222-4333-8444-555555555555"
SID2 = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
SID42 = "42424242-4242-4242-8242-424242424242"


class SessionStoreTests(unittest.TestCase):
    """JSONL 会话文件的读写与并发。"""

    def setUp(self) -> None:
        """每个用例一个临时 sessions 目录。"""
        self.root = Path(tempfile.mkdtemp(prefix="myfund-sessions-"))
        self.store = SessionStore(root=self.root)

    def tearDown(self) -> None:
        """清理临时目录。"""
        shutil.rmtree(self.root, ignore_errors=True)

    def test_append_then_read_roundtrip(self) -> None:
        """首行 session 头 + 消息往返；文件名是 uuid。"""
        rec = self.store.append_message(
            SID,
            "user",
            "你好",
            events=[{"t": "tool"}],
            job_id="job-a",
            user_id=3,
        )
        self.assertEqual(rec["role"], "user")
        self.assertEqual(rec["content"], "你好")
        self.assertTrue(self.store.session_exists(SID))
        head = self.store.get_session_head(SID)
        self.assertIsNotNone(head)
        assert head is not None
        self.assertEqual(head["type"], "session")
        self.assertEqual(head["version"], 2)
        self.assertEqual(head["id"], SID)
        self.assertEqual(head["user_id"], 3)
        self.assertEqual(
            datetime.fromisoformat(head["created_at"]).utcoffset().total_seconds(),
            0,
        )
        rows = self.store.read_messages(SID, include_events=True)
        self.assertIsNotNone(rows)
        assert rows is not None
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["content"], "你好")
        self.assertEqual(rows[0]["events"], [{"t": "tool"}])
        self.assertEqual(rows[0]["job_id"], "job-a")
        self.assertEqual(
            datetime.fromisoformat(rows[0]["timestamp"]).utcoffset().total_seconds(),
            0,
        )
        path = self.store.session_path(SID)
        self.assertEqual(path.name, f"{SID}.jsonl")
        lines = path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 2)
        self.assertEqual(json.loads(lines[0])["type"], "session")

    def test_legacy_naive_session_time_keeps_original_shanghai_wall_time(self) -> None:
        path = self.store.session_path(SID)
        path.parent.mkdir(parents=True, exist_ok=True)
        records = [
            {
                "type": "session",
                "version": 1,
                "id": SID,
                "created_at": "2026-09-01 09:00:00",
            },
            {
                "type": "message",
                "id": "legacy-message",
                "role": "user",
                "content": "legacy",
                "timestamp": "2026-09-01 09:01:00",
            },
        ]
        path.write_text(
            "\n".join(json.dumps(item, ensure_ascii=False) for item in records) + "\n",
            encoding="utf-8",
        )

        head = self.store.get_session_head(SID)
        rows = self.store.read_messages(SID)

        assert head is not None and rows is not None
        self.assertEqual(head["created_at"], "2026-09-01 09:00:00+08:00")
        self.assertEqual(rows[0]["timestamp"], "2026-09-01 09:01:00+08:00")

    def test_appending_to_legacy_session_writes_explicit_utc(self) -> None:
        path = self.store.session_path(SID)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "type": "session",
                    "version": 1,
                    "id": SID,
                    "created_at": "2026-09-01 09:00:00",
                }
            )
            + "\n",
            encoding="utf-8",
        )

        written = self.store.append_message(SID, "user", "new")
        rows = self.store.read_messages(SID)

        assert rows is not None
        self.assertTrue(written["timestamp"].endswith("+00:00"))
        self.assertEqual(rows[0]["timestamp"], written["timestamp"])

    def test_research_decision_roundtrip_is_additive(self) -> None:
        decision = {
            "depth": "focused",
            "asset_research": True,
            "effective_mode": "orchestrated",
        }
        self.store.append_message(
            SID,
            "assistant",
            "研究完成",
            research_decision=decision,
        )

        rows = self.store.read_messages(SID, include_events=True)

        assert rows is not None
        self.assertEqual(rows[-1]["research_decision"], decision)

    def test_read_missing_file_returns_none(self) -> None:
        """jsonl 不存在时返回 None，供 MySQL 兜底。"""
        missing = "99999999-9999-4999-8999-999999999999"
        self.assertFalse(self.store.session_exists(missing))
        self.assertIsNone(self.store.get_session_head(missing))
        self.assertIsNone(self.store.read_messages(missing))

    def test_limit_returns_latest_in_order(self) -> None:
        """limit 取最近 N 条且保持正序。"""
        self.store.append_message(SID2, "user", "m0", user_id=1)
        self.store.append_message(SID2, "assistant", "m1")
        self.store.append_message(SID2, "user", "m2")
        self.store.append_message(SID2, "assistant", "m3")
        self.store.append_message(SID2, "user", "m4")
        rows = self.store.read_messages(SID2, limit=2)
        self.assertIsNotNone(rows)
        assert rows is not None
        self.assertEqual([r["content"] for r in rows], ["m3", "m4"])

    def test_include_events_false_strips_payload(self) -> None:
        """include_events=False 时 events 置空。"""
        self.store.append_message(
            SID2, "assistant", "答", events=[{"k": 1}], user_id=1
        )
        hidden = self.store.read_messages(SID2, include_events=False)
        shown = self.store.read_messages(SID2, include_events=True)
        self.assertIsNotNone(hidden)
        self.assertIsNotNone(shown)
        assert hidden is not None and shown is not None
        self.assertIsNone(hidden[0]["events"])
        self.assertEqual(shown[0]["events"], [{"k": 1}])

    def test_concurrent_two_threads(self) -> None:
        """两线程并发追加，行完整且条数正确。"""
        errors: list[BaseException] = []

        def writer(role: str, count: int) -> None:
            try:
                for idx in range(count):
                    self.store.append_message(
                        SID42, role, f"{role}-{idx}", user_id=8
                    )
            except BaseException as exc:  # pylint: disable=broad-exception-caught
                errors.append(exc)

        threads = [
            threading.Thread(target=writer, args=("user", 12)),
            threading.Thread(target=writer, args=("assistant", 12)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        rows = self.store.read_messages(SID42, limit=100, include_events=True)
        self.assertIsNotNone(rows)
        assert rows is not None
        self.assertEqual(len(rows), 24)
        path = self.store.session_path(SID42)
        parsed = [
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        self.assertEqual(parsed[0]["type"], "session")
        self.assertEqual(sum(1 for rec in parsed if rec.get("type") == "message"), 24)

    def test_invalid_session_id_rejected(self) -> None:
        """拒绝路径穿越式 session_id。"""
        with self.assertRaises(ValueError):
            _coerce_session_id("../etc")
        with self.assertRaises(ValueError):
            self.store.append_message("foo/bar", "user", "x")
        with self.assertRaises(ValueError):
            _coerce_session_id("")

    def test_update_message_events_rewrites_row(self) -> None:
        """就地改 events：命中行被替换，其它行不变；缺失返回 False。"""
        first = self.store.append_message(SID, "user", "问", user_id=1)
        second = self.store.append_message(
            SID,
            "assistant",
            "答",
            events=[{"kind": "ask_user", "question": "选?"}],
        )
        ok = self.store.update_message_events(
            SID,
            second["id"],
            [{"kind": "ask_user", "question": "选?", "answered": True}],
        )
        self.assertTrue(ok)
        rows = self.store.read_messages(SID, include_events=True)
        self.assertIsNotNone(rows)
        assert rows is not None
        self.assertEqual(rows[0]["id"], first["id"])
        self.assertEqual(rows[0]["content"], "问")
        self.assertEqual(rows[1]["events"][0]["answered"], True)
        path = self.store.session_path(SID)
        parsed = [
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        self.assertEqual(parsed[0]["type"], "session")
        self.assertEqual(sum(1 for rec in parsed if rec.get("type") == "message"), 2)
        self.assertFalse(self.store.update_message_events(SID, "missing-id", []))
        missing = "99999999-9999-4999-8999-999999999999"
        self.assertFalse(self.store.update_message_events(missing, second["id"], []))
        self.assertFalse(self.store.update_message_events(SID, "", [{"k": 1}]))


class ChatJobMigrateTests(unittest.TestCase):
    """ensure_chat_job_table 在 SQLite 上可重复执行。"""

    def test_ensure_chat_job_table_sqlite_idempotent(self) -> None:
        """连续两次建表成功，且默认 status=running。"""
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        try:
            ensure_chat_job_table(conn)
            ensure_chat_job_table(conn)
            cols = {
                row[1]
                for row in conn.execute("PRAGMA table_info(chat_job)").fetchall()
            }
            expected = {
                "id",
                "session_id",
                "job_id",
                "user_id",
                "prompt",
                "model",
                "mode",
                "research_depth",
                "research_context",
                "status",
                "result",
                "error",
                "created_at",
                "completed_at",
                "heartbeat_at",
            }
            self.assertEqual(expected, cols)
            conn.execute(
                "INSERT INTO chat_job (session_id, job_id, prompt) "
                "VALUES (?, 'j1', 'p')",
                (SID,),
            )
            row = conn.execute(
                "SELECT status FROM chat_job WHERE job_id = 'j1'"
            ).fetchone()
            self.assertEqual(row["status"], "running")
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
