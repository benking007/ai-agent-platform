# -*- coding: utf-8 -*-
"""会话管理：列表 / 置顶 / 重命名 / 归档 / 删除 / 越权。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_PROPOSAL_ENABLED"] = "1"

from fastapi.testclient import TestClient  # noqa: E402

from app.db import get_conn, init_db  # noqa: E402
from app.main import app  # noqa: E402


def _insert_session(user_id: int, message: str, name=None) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO chat_session "
            "(user_id, job_id, message, symbols, status, name, is_pinned, is_archived, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 0, 0, datetime('now'))",
            (user_id, None, message, None, "done", name or message[:24]),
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
        return sid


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

    def test_automation_heuristic_flag(self):
        sid = _insert_session(self.owner_id, "盯住茅台财报", name="盯住")
        res = self.client.get("/api/chat/sessions", headers=self.owner_headers)
        found = next(x for x in res.json() if x["id"] == sid)
        self.assertTrue(found["is_automation"])


if __name__ == "__main__":
    unittest.main()
