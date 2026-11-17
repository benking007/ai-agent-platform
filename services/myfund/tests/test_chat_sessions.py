# -*- coding: utf-8 -*-
"""会话管理：列表 / 置顶 / 重命名 / 归档 / 删除 / 越权。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_SESSIONS_DIR"] = tempfile.mkdtemp(prefix="myfund-sessions-list-")
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_PROPOSAL_ENABLED"] = "1"

from fastapi.testclient import TestClient  # noqa: E402

from app.chat import _load_session_history  # noqa: E402
from app.db import get_conn, init_db  # noqa: E402
from myfund_legacy.main import app  # noqa: E402


def _insert_session(user_id: int, message: str, name=None) -> str:
    suid = str(uuid.uuid4())
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO chat_session "
            "(user_id, session_uuid, job_id, message, symbols, status, "
            "name, is_pinned, is_archived, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, datetime('now'))",
            (user_id, suid, None, message, None, "done", name or message[:24]),
        )
        sid = int(cur.lastrowid)
        conn.execute(
            "INSERT INTO chat_message (session_id, role, content) VALUES (?, 'user', ?)",
            (sid, message),
        )
        conn.execute(
            "INSERT INTO chat_message (session_id, role, content) VALUES (?, 'assistant', ?)",
            (sid, f"回复：{message}"),
        )
        return suid


def _session_pk(session_uuid: str) -> int:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id FROM chat_session WHERE session_uuid = ?",
            (session_uuid,),
        ).fetchone()
    assert row is not None
    return int(row["id"])


class ChatSessionApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        a = cls.client.post(
            "/api/auth/register",
            json={"username": "sess_owner", "password": "pass1234"},
        )
        if a.status_code >= 400:
            a = cls.client.post(
                "/api/auth/login",
                json={"username": "sess_owner", "password": "pass1234"},
            )
        cls.owner_id = a.json()["id"]
        cls.owner_headers = {"Authorization": f"Bearer {a.json()['token']}"}

        b = cls.client.post(
            "/api/auth/register",
            json={"username": "sess_other", "password": "pass1234"},
        )
        if b.status_code >= 400:
            b = cls.client.post(
                "/api/auth/login",
                json={"username": "sess_other", "password": "pass1234"},
            )
        cls.other_headers = {"Authorization": f"Bearer {b.json()['token']}"}

    def test_list_contains_pin_archive_preview(self):
        sid = _insert_session(self.owner_id, "苹果怎么样？估值如何")
        res = self.client.get("/api/chat/sessions", headers=self.owner_headers)
        self.assertEqual(res.status_code, 200, res.text)
        items = res.json()
        found = next((x for x in items if x["id"] == sid), None)
        self.assertIsNotNone(found)
        self.assertIn("is_pinned", found)
        self.assertIn("is_archived", found)
        self.assertFalse(found["is_pinned"])
        self.assertFalse(found["is_archived"])
        self.assertTrue(found["last_message_preview"])
        self.assertLessEqual(len(found["last_message_preview"]), 24)
        self.assertIn("苹果", found["last_message_preview"] or found["title"])

    def test_patch_pin_rename_archive_and_delete(self):
        sid = _insert_session(self.owner_id, "用波浪理论复盘", name="波浪复盘")
        pinned = self.client.patch(
            f"/api/chat/sessions/{sid}",
            headers=self.owner_headers,
            json={"is_pinned": True},
        )
        self.assertEqual(pinned.status_code, 200, pinned.text)
        self.assertTrue(pinned.json()["is_pinned"])

        renamed = self.client.patch(
            f"/api/chat/sessions/{sid}",
            headers=self.owner_headers,
            json={"name": "我的置顶会话"},
        )
        self.assertEqual(renamed.status_code, 200, renamed.text)
        self.assertEqual(renamed.json()["name"], "我的置顶会话")
        self.assertEqual(renamed.json()["title"], "我的置顶会话")

        listed = self.client.get("/api/chat/sessions", headers=self.owner_headers)
        self.assertEqual(listed.status_code, 200)
        ids = [x["id"] for x in listed.json()]
        self.assertIn(sid, ids)
        self.assertTrue(next(x for x in listed.json() if x["id"] == sid)["is_pinned"])

        archived = self.client.patch(
            f"/api/chat/sessions/{sid}",
            headers=self.owner_headers,
            json={"is_archived": True},
        )
        self.assertEqual(archived.status_code, 200, archived.text)
        self.assertTrue(archived.json()["is_archived"])
        listed2 = self.client.get("/api/chat/sessions", headers=self.owner_headers)
        self.assertNotIn(sid, [x["id"] for x in listed2.json()])

        sid2 = _insert_session(self.owner_id, "删除我")
        deleted = self.client.delete(
            f"/api/chat/sessions/{sid2}",
            headers=self.owner_headers,
        )
        self.assertEqual(deleted.status_code, 204, deleted.text)
        listed3 = self.client.get("/api/chat/sessions", headers=self.owner_headers)
        self.assertNotIn(sid2, [x["id"] for x in listed3.json()])
        gone = self.client.get(f"/api/chat/sessions/{sid2}", headers=self.owner_headers)
        self.assertEqual(gone.status_code, 404)

    def test_foreign_session_is_hidden(self):
        sid = _insert_session(self.owner_id, "他人不可见")
        listed = self.client.get("/api/chat/sessions", headers=self.other_headers)
        self.assertEqual(listed.status_code, 200)
        self.assertNotIn(sid, [x["id"] for x in listed.json()])

        patched = self.client.patch(
            f"/api/chat/sessions/{sid}",
            headers=self.other_headers,
            json={"is_pinned": True},
        )
        self.assertIn(patched.status_code, (403, 404))

        deleted = self.client.delete(
            f"/api/chat/sessions/{sid}",
            headers=self.other_headers,
        )
        self.assertIn(deleted.status_code, (403, 404))

        hist = self.client.get(f"/api/chat/sessions/{sid}", headers=self.other_headers)
        self.assertIn(hist.status_code, (403, 404))

    def test_list_includes_session_status(self):
        done_id = _insert_session(self.owner_id, "已完成会话")
        with get_conn() as conn:
            run_uuid = str(uuid.uuid4())
            fail_uuid = str(uuid.uuid4())
            conn.execute(
                "INSERT INTO chat_session "
                "(user_id, session_uuid, job_id, message, symbols, status, "
                "name, is_pinned, is_archived, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, datetime('now'))",
                (self.owner_id, run_uuid, None, "进行中", None, "running", "进行中"),
            )
            running_id = run_uuid
            conn.execute(
                "INSERT INTO chat_session "
                "(user_id, session_uuid, job_id, message, symbols, status, "
                "name, is_pinned, is_archived, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, datetime('now'))",
                (self.owner_id, fail_uuid, None, "失败会话", None, "failed", "失败会话"),
            )
            failed_id = fail_uuid
        res = self.client.get("/api/chat/sessions", headers=self.owner_headers)
        self.assertEqual(res.status_code, 200, res.text)
        by_id = {x["id"]: x for x in res.json()}
        self.assertIn("status", by_id[done_id])
        self.assertEqual(by_id[done_id]["status"], "done")
        self.assertEqual(by_id[running_id]["status"], "running")
        self.assertEqual(by_id[failed_id]["status"], "failed")

    def test_automation_heuristic_flag(self):
        sid = _insert_session(self.owner_id, "盯住茅台财报", name="盯住")
        res = self.client.get("/api/chat/sessions", headers=self.owner_headers)
        found = next(x for x in res.json() if x["id"] == sid)
        self.assertTrue(found["is_automation"])

    def test_load_session_history_recent_user_assistant_only(self):
        sid = _insert_session(self.owner_id, "恒生电子600570市盈率多少")
        pk = _session_pk(sid)
        with get_conn() as conn:
            for i in range(22):
                conn.execute(
                    "INSERT INTO chat_message (session_id, role, content) VALUES (?, ?, ?)",
                    (pk, "user" if i % 2 == 0 else "assistant", f"extra-{i}"),
                )
            hist = _load_session_history(conn, pk)
        self.assertLessEqual(len(hist), 20)
        self.assertTrue(all(item["role"] in ("user", "assistant") for item in hist))
        self.assertTrue(all(isinstance(item["content"], str) and item["content"] for item in hist))
        self.assertEqual(hist[-1]["content"], "extra-21")
        self.assertNotIn("恒生电子600570市盈率多少", [h["content"] for h in hist])

    def test_list_and_history_prefer_jsonl_preview(self):
        """jsonl 有数据时列表预览/详情走 jsonl，忽略 MySQL 存量正文。"""
        from app.session_store import default_store

        sid = _insert_session(self.owner_id, "mysql-preview-should-lose")
        store = default_store()
        store.append_message(sid, "user", "jsonl-preview-unique-apple", user_id=self.owner_id)
        store.append_message(sid, "assistant", "jsonl-assistant-ok")
        listed = self.client.get("/api/chat/sessions", headers=self.owner_headers)
        self.assertEqual(listed.status_code, 200, listed.text)
        found = next((x for x in listed.json() if x["id"] == sid), None)
        self.assertIsNotNone(found)
        preview = found["last_message_preview"] or ""
        self.assertIn("jsonl", preview)
        self.assertNotIn("mysql-preview", preview)

        hist = self.client.get(f"/api/chat/sessions/{sid}", headers=self.owner_headers)
        self.assertEqual(hist.status_code, 200, hist.text)
        contents = [m.get("content") for m in hist.json().get("messages") or []]
        self.assertIn("jsonl-preview-unique-apple", contents)
        self.assertNotIn("mysql-preview-should-lose", contents)


if __name__ == "__main__":
    unittest.main()
