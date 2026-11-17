# -*- coding: utf-8 -*-
# pylint: disable=duplicate-code
"""session_uuid 生成 / 回填 / 旧数字 id 兼容。"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as _db_file:
    os.environ["DB_PATH"] = _db_file.name
os.environ["MYFUND_SESSIONS_DIR"] = tempfile.mkdtemp(prefix="myfund-sessions-uuid-")
os.environ["DB_ENGINE"] = "sqlite"
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_PROPOSAL_ENABLED"] = "0"
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from fastapi.testclient import TestClient  # noqa: E402  # pylint: disable=wrong-import-position

from app.chat import (  # noqa: E402  # pylint: disable=wrong-import-position
    _coerce_session_pk,
    _is_continue_message,
    _is_int_session_ref,
    _session_public_id,
)
from app.db import (  # noqa: E402  # pylint: disable=wrong-import-position
    ensure_chat_session_uuid_column,
    get_conn,
    init_db,
)
from myfund_legacy.main import app  # noqa: E402  # pylint: disable=wrong-import-position
from app.session_store import _coerce_session_id  # noqa: E402  # pylint: disable=wrong-import-position


def _uuid_ok(value: str) -> bool:
    uuid.UUID(str(value))
    return True


class SessionUuidUnitTests(unittest.TestCase):
    """纯函数：uuid 规范化与续投提示。"""

    def test_coerce_accepts_uuid_and_digits(self) -> None:
        """uuid 与旧数字均可作为文件名。"""
        sid = str(uuid.uuid4())
        self.assertEqual(_coerce_session_id(sid), sid)
        self.assertEqual(_coerce_session_id(12), "12")
        self.assertEqual(_coerce_session_id("12"), "12")

    def test_int_ref_detects_legacy_id(self) -> None:
        """旧数字 session_id 被识别；uuid 不是 int ref。"""
        self.assertTrue(_is_int_session_ref(7))
        self.assertTrue(_is_int_session_ref("42"))
        self.assertFalse(_is_int_session_ref(str(uuid.uuid4())))
        self.assertFalse(_is_int_session_ref("abc"))

    def test_continue_hints(self) -> None:
        """继续 / 未完成 / 请继续 命中续投。"""
        self.assertTrue(_is_continue_message("请继续"))
        self.assertTrue(_is_continue_message("诊断未分析完成，请继续"))
        self.assertTrue(_is_continue_message("继续"))
        self.assertFalse(_is_continue_message("帮我查一下茅台价格"))


class SessionUuidMigrateTests(unittest.TestCase):
    """ensure_chat_session_uuid_column 回填幂等。"""

    def test_backfill_existing_rows(self) -> None:
        """存量行补 uuid，重复执行不改已有值。"""
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute(
            "CREATE TABLE chat_session ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, "
            "job_id TEXT, message TEXT, status TEXT)"
        )
        conn.execute(
            "INSERT INTO chat_session (user_id, message, status) VALUES (1, 'a', 'done')"
        )
        conn.execute(
            "INSERT INTO chat_session (user_id, message, status) VALUES (1, 'b', 'done')"
        )
        ensure_chat_session_uuid_column(conn)
        ensure_chat_session_uuid_column(conn)
        rows = conn.execute(
            "SELECT id, session_uuid FROM chat_session ORDER BY id"
        ).fetchall()
        self.assertEqual(len(rows), 2)
        seen = set()
        for row in rows:
            self.assertTrue(row["session_uuid"])
            _uuid_ok(row["session_uuid"])
            seen.add(row["session_uuid"])
        self.assertEqual(len(seen), 2)
        first = rows[0]["session_uuid"]
        ensure_chat_session_uuid_column(conn)
        again = conn.execute(
            "SELECT session_uuid FROM chat_session WHERE id = 1"
        ).fetchone()
        self.assertEqual(again["session_uuid"], first)
        conn.close()


class SessionUuidApiTests(unittest.TestCase):
    """对外 session_id 是 uuid；旧数字 id 仍能续聊。"""

    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        res = cls.client.post(
            "/api/auth/register",
            json={"username": "uuid_owner", "password": "pass1234"},
        )
        if res.status_code >= 400:
            res = cls.client.post(
                "/api/auth/login",
                json={"username": "uuid_owner", "password": "pass1234"},
            )
        cls.headers = {"Authorization": f"Bearer {res.json()['token']}"}
        cls.user_id = res.json()["id"]

    def test_new_session_returns_uuid(self) -> None:
        """POST /api/chat 返回 uuid 字符串。"""
        with patch(
            "app.chat.start_chat_job",
            return_value={
                "job_id": "myfund-dx-uuid-new",
                "slug": "slug",
                "log_path": "/tmp/uuid.log",
                "model": "flash",
            },
        ):
            created = self.client.post(
                "/api/chat",
                headers=self.headers,
                json={"message": "查一下600519"},
            )
        self.assertEqual(created.status_code, 202, created.text)
        sid = created.json()["session_id"]
        self.assertIsInstance(sid, str)
        _uuid_ok(sid)
        with get_conn() as conn:
            row = conn.execute(
                "SELECT id, session_uuid FROM chat_session WHERE session_uuid = ?",
                (sid,),
            ).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(_session_public_id(row), sid)
            pk = _coerce_session_pk(conn, sid)
            self.assertEqual(pk, int(row["id"]))

    def test_legacy_numeric_session_id_still_works(self) -> None:
        """请求带旧数字 id 时按 pk 找到会话，响应仍是 uuid。"""
        with get_conn() as conn:
            suid = str(uuid.uuid4())
            cur = conn.execute(
                "INSERT INTO chat_session "
                "(user_id, session_uuid, job_id, message, symbols, status, "
                "name, is_pinned, is_archived, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, datetime('now'))",
                (self.user_id, suid, None, "旧会话", None, "done", "旧会话"),
            )
            pk = int(cur.lastrowid)
            conn.execute(
                "INSERT INTO chat_message (session_id, role, content) "
                "VALUES (?, 'user', ?)",
                (pk, "旧消息"),
            )
        with patch(
            "app.chat.start_chat_job",
            return_value={
                "job_id": "myfund-dx-uuid-legacy",
                "slug": "slug",
                "log_path": "/tmp/uuid-legacy.log",
                "model": "flash",
            },
        ):
            follow = self.client.post(
                "/api/chat",
                headers=self.headers,
                json={"message": "接着问", "session_id": pk},
            )
        self.assertEqual(follow.status_code, 202, follow.text)
        self.assertEqual(follow.json()["session_id"], suid)
        hist = self.client.get(f"/api/chat/sessions/{pk}", headers=self.headers)
        self.assertEqual(hist.status_code, 200, hist.text)
        self.assertEqual(hist.json()["session_id"], suid)


if __name__ == "__main__":
    unittest.main()
