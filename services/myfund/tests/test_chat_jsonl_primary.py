# -*- coding: utf-8 -*-
# pylint: disable=duplicate-code,consider-using-with,wrong-import-position
"""jsonl 为唯一写入源：chat_message 停写、events 就地更新、搜索优先 jsonl。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_sessdir = tempfile.mkdtemp(prefix="myfund-sessions-primary-")
_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_SESSIONS_DIR"] = _sessdir
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_PROPOSAL_ENABLED"] = "0"
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from fastapi.testclient import TestClient  # noqa: E402  # pylint: disable=wrong-import-position

from app.chat import (  # noqa: E402  # pylint: disable=wrong-import-position
    _insert_chat_message,
    mark_ask_user_answered,
)
from app.db import get_conn, init_db  # noqa: E402  # pylint: disable=wrong-import-position
from app.main import app  # noqa: E402  # pylint: disable=wrong-import-position
from app.session_store import default_store  # noqa: E402  # pylint: disable=wrong-import-position


def _count_chat_message() -> int:
    with get_conn() as conn:
        row = conn.execute("SELECT COUNT(*) AS n FROM chat_message").fetchone()
    return int(row["n"])


class ChatJsonlPrimaryTests(unittest.TestCase):
    """新消息只落 jsonl；MySQL chat_message 仅存量回退。"""

    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        res = cls.client.post(
            "/api/auth/register",
            json={"username": "jsonl_owner", "password": "pass1234"},
        )
        if res.status_code >= 400:
            res = cls.client.post(
                "/api/auth/login",
                json={"username": "jsonl_owner", "password": "pass1234"},
            )
        cls.headers = {"Authorization": f"Bearer {res.json()['token']}"}
        cls.user_id = res.json()["id"]

    def test_insert_writes_jsonl_not_mysql(self) -> None:
        """_insert_chat_message 后 jsonl 可读，chat_message 行数不增。"""
        before = _count_chat_message()
        sid = str(uuid.uuid4())
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO chat_session "
                "(user_id, session_uuid, job_id, message, symbols, status, "
                "name, is_pinned, is_archived, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, datetime('now'))",
                (self.user_id, sid, None, "只写 jsonl", None, "done", "只写"),
            )
            pk = int(cur.lastrowid)
            _insert_chat_message(
                conn,
                pk,
                "user",
                "jsonl-only-user",
                session_uuid=sid,
                job_id="job-jsonl-1",
                user_id=self.user_id,
            )
        self.assertEqual(_count_chat_message(), before)
        stored = default_store().read_messages(sid, include_events=True)
        self.assertIsNotNone(stored)
        assert stored is not None
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]["content"], "jsonl-only-user")
        self.assertEqual(stored[0]["job_id"], "job-jsonl-1")

    def test_post_chat_does_not_grow_mysql_or_session_job_id(self) -> None:
        """POST /api/chat 不 INSERT chat_message，也不回写 chat_session.job_id。"""
        before = _count_chat_message()
        with patch(
            "app.chat.start_chat_job",
            return_value={
                "job_id": "myfund-dx-jsonl-nowrite",
                "slug": "slug",
                "log_path": "/tmp/jsonl-nowrite.log",
                "model": "flash",
            },
        ):
            created = self.client.post(
                "/api/chat",
                headers=self.headers,
                json={"message": "查一下600519只落文件"},
            )
        self.assertEqual(created.status_code, 202, created.text)
        sid = created.json()["session_id"]
        self.assertEqual(_count_chat_message(), before)
        with get_conn() as conn:
            row = conn.execute(
                "SELECT job_id FROM chat_session WHERE session_uuid = ?",
                (sid,),
            ).fetchone()
        self.assertIsNotNone(row)
        self.assertIn(row["job_id"], (None, ""))
        stored = default_store().read_messages(sid, include_events=False)
        self.assertIsNotNone(stored)
        assert stored is not None
        self.assertTrue(any("600519" in (r.get("content") or "") for r in stored))

    def test_events_update_lands_in_jsonl(self) -> None:
        """mark_ask_user_answered 先改 jsonl，不写 MySQL。"""
        before = _count_chat_message()
        sid = str(uuid.uuid4())
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO chat_session "
                "(user_id, session_uuid, job_id, message, symbols, status, "
                "name, is_pinned, is_archived, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, datetime('now'))",
                (self.user_id, sid, None, "澄清", None, "done", "澄清"),
            )
            pk = int(cur.lastrowid)
            _insert_chat_message(
                conn,
                pk,
                "assistant",
                "请选择",
                [{"kind": "ask_user", "question": "A还是B?", "choices": ["A", "B"]}],
                session_uuid=sid,
                user_id=self.user_id,
            )
        self.assertTrue(mark_ask_user_answered(pk, "A"))
        self.assertEqual(_count_chat_message(), before)
        stored = default_store().read_messages(sid, include_events=True)
        self.assertIsNotNone(stored)
        assert stored is not None
        evs = stored[-1]["events"]
        self.assertTrue(isinstance(evs, list) and evs)
        self.assertTrue(evs[0].get("answered"))
        self.assertEqual(evs[0].get("answer"), "A")

    def test_search_preview_filters_jsonl_by_user(self) -> None:
        """列表按会话读 jsonl 做预览；头 user_id 不匹配则不采用该正文。"""
        sid = str(uuid.uuid4())
        other = str(uuid.uuid4())
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO chat_session "
                "(user_id, session_uuid, job_id, message, symbols, status, "
                "name, is_pinned, is_archived, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, datetime('now'))",
                (self.user_id, sid, None, "mysql-seed", None, "done", "搜索"),
            )
            conn.execute(
                "INSERT INTO chat_session "
                "(user_id, session_uuid, job_id, message, symbols, status, "
                "name, is_pinned, is_archived, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, datetime('now'))",
                (self.user_id, other, None, "mysql-other", None, "done", "他人头"),
            )
        default_store().append_message(
            sid, "user", "jsonl-search-hit-茅台", user_id=self.user_id
        )
        default_store().append_message(
            other, "user", "should-not-preview-foreign", user_id=self.user_id + 99
        )
        listed = self.client.get("/api/chat/sessions", headers=self.headers)
        self.assertEqual(listed.status_code, 200, listed.text)
        by_id = {x["id"]: x for x in listed.json()}
        self.assertIn(sid, by_id)
        self.assertIn("茅台", by_id[sid]["last_message_preview"] or "")
        foreign_preview = by_id[other]["last_message_preview"] or ""
        self.assertNotIn("should-not-preview-foreign", foreign_preview)
        self.assertIn("mysql-other", foreign_preview)


if __name__ == "__main__":
    unittest.main()
