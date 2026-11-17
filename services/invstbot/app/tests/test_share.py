"""Conversation sharing API: ownership, public reads, listing and closing."""

from __future__ import annotations

import json
import re
import sqlite3
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.auth import get_current_user
from app.chat import router as chat_router
from app.schema_sqlite import SCHEMA
from app.session_store import SessionStore
from app.share_routes import router


class ShareApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.execute(
            "INSERT INTO user (id, username, password_hash, display_name, email) "
            "VALUES (1, 'share_owner', 'x', '分享者', 'owner@example.com')"
        )
        self.conn.execute(
            "INSERT INTO user (id, username, password_hash, display_name, email) "
            "VALUES (2, 'share_other', 'x', '其他用户', 'other@example.com')"
        )
        self.conn.commit()

        self.temp_dir = tempfile.TemporaryDirectory(prefix="myfund-share-")
        self.store = SessionStore(root=Path(self.temp_dir.name))
        self.session_id, self.user_message, self.assistant_message = self._session(1)
        self.other_session_id, self.other_user_message, _ = self._session(1)

        self.connection_patch = patch(
            "app.share_routes.get_conn", return_value=self.conn
        )
        self.store_patch = patch(
            "app.share_routes.default_store", return_value=self.store
        )
        self.chat_connection_patch = patch("app.chat.get_conn", return_value=self.conn)
        self.chat_store_patch = patch("app.chat.default_store", return_value=self.store)
        self.connection_patch.start()
        self.store_patch.start()
        self.chat_connection_patch.start()
        self.chat_store_patch.start()

        self.current_user = {"id": 1, "role": "user"}
        self.app = FastAPI()
        self.app.include_router(chat_router)
        self.app.include_router(router)
        self.app.dependency_overrides[get_current_user] = lambda: self.current_user
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        self.client.close()
        self.app.dependency_overrides.clear()
        self.chat_store_patch.stop()
        self.chat_connection_patch.stop()
        self.store_patch.stop()
        self.connection_patch.stop()
        self.conn.close()
        self.temp_dir.cleanup()

    def _session(self, owner_id: int):
        session_id = str(uuid.uuid4())
        user_message = self.store.append_message(
            session_id,
            "user",
            "请分析这只基金未来三年的成长性与主要风险",
            user_id=owner_id,
        )
        assistant_message = self.store.append_message(
            session_id,
            "assistant",
            "## 结论\n成长性尚可，但需留意估值与行业周期。",
            events=[
                {"kind": "thinking", "text": "先核对财务趋势。" + "深" * 240},
                {"kind": "todo", "text": "内部任务不应公开"},
            ],
            user_id=owner_id,
        )
        self.conn.execute(
            "INSERT INTO chat_session (session_uuid, user_id, message, status) "
            "VALUES (?, ?, ?, 'completed')",
            (session_id, owner_id, user_message["content"]),
        )
        self.conn.commit()
        return session_id, user_message, assistant_message

    def _create(self, message_ids: list[str] | None = None):
        ids = (
            message_ids
            if message_ids is not None
            else [self.user_message["id"], self.assistant_message["id"]]
        )
        return self.client.post(
            "/api/shares",
            json={"session_id": self.session_id, "message_ids": ids},
        )

    def test_create_and_public_read_preserve_safe_selected_content(self) -> None:
        response = self._create([self.assistant_message["id"], self.user_message["id"]])
        self.assertEqual(response.status_code, 200, response.text)
        token = response.json()["token"]
        self.assertRegex(token, re.compile(r"^[A-Za-z0-9_-]{16}$"))
        self.assertEqual(response.json()["url_path"], f"/share/{token}")

        stored = self.conn.execute(
            "SELECT title, message_ids FROM chat_share WHERE token = ?", (token,)
        ).fetchone()
        self.assertEqual(
            json.loads(stored["message_ids"]),
            [self.user_message["id"], self.assistant_message["id"]],
        )
        self.assertEqual(stored["title"], "请分析这只基金未来三年的成长性与主要风险")

        public = self.client.get(f"/api/public/share/{token}")
        self.assertEqual(public.status_code, 200, public.text)
        payload = public.json()
        self.assertEqual(payload["session_id"], self.session_id)
        self.assertEqual(payload["user"], {"display_name": "分享者"})
        self.assertEqual(
            [message["role"] for message in payload["messages"]],
            ["user", "assistant"],
        )
        self.assertEqual(
            payload["messages"][1]["content"], self.assistant_message["content"]
        )
        self.assertEqual(len(payload["messages"][1]["think"]), 200)
        self.assertNotIn("events", payload["messages"][1])
        self.assertNotIn("内部任务不应公开", json.dumps(payload, ensure_ascii=False))
        self.assertNotIn("owner@example.com", json.dumps(payload, ensure_ascii=False))

    def test_chat_session_history_returns_jsonl_message_ids(self) -> None:
        response = self.client.get(f"/api/chat/sessions/{self.session_id}")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            [message["id"] for message in response.json()["messages"]],
            [self.user_message["id"], self.assistant_message["id"]],
        )

    def test_chat_session_history_returns_database_message_ids(self) -> None:
        session_id = str(uuid.uuid4())
        cursor = self.conn.execute(
            "INSERT INTO chat_session (session_uuid, user_id, message, status) "
            "VALUES (?, 1, '数据库旧会话', 'completed')",
            (session_id,),
        )
        session_pk = cursor.lastrowid
        message_ids = []
        for role, content in (("user", "旧问题"), ("assistant", "旧回答")):
            cursor = self.conn.execute(
                "INSERT INTO chat_message (session_id, role, content) VALUES (?, ?, ?)",
                (session_pk, role, content),
            )
            message_ids.append(str(cursor.lastrowid))
        self.conn.commit()

        response = self.client.get(f"/api/chat/sessions/{session_id}")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            [message["id"] for message in response.json()["messages"]], message_ids
        )

    def test_create_requires_auth_and_session_owner(self) -> None:
        self.current_user = {"id": 2, "role": "user"}
        forbidden = self._create()
        self.assertEqual(forbidden.status_code, 403, forbidden.text)

        self.app.dependency_overrides.pop(get_current_user)
        unauthenticated = self._create()
        self.assertEqual(unauthenticated.status_code, 401, unauthenticated.text)

    def test_create_rejects_message_from_another_session(self) -> None:
        response = self._create(
            [self.user_message["id"], self.other_user_message["id"]]
        )
        self.assertEqual(response.status_code, 400, response.text)
        self.assertEqual(response.json()["detail"], "message_ids_not_in_session")

        empty = self._create([])
        self.assertEqual(empty.status_code, 400, empty.text)
        self.assertEqual(empty.json()["detail"], "message_ids_required")

    def test_token_collision_is_retried(self) -> None:
        existing = self._create().json()["token"]
        replacement = "replacementToken"
        with patch(
            "app.share_routes.secrets.token_urlsafe",
            side_effect=[existing, replacement],
        ):
            response = self._create([self.user_message["id"]])
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["token"], replacement)

    def test_list_close_and_public_not_found_behavior(self) -> None:
        first = self._create().json()["token"]
        second = self._create([self.user_message["id"]]).json()["token"]

        active = self.client.get("/api/shares", params={"status": "active"})
        self.assertEqual(active.status_code, 200, active.text)
        self.assertEqual({item["token"] for item in active.json()}, {first, second})
        counts = {item["token"]: item["message_count"] for item in active.json()}
        self.assertEqual(counts, {first: 2, second: 1})

        closed = self.client.post(f"/api/shares/{first}/close")
        self.assertEqual(closed.status_code, 200, closed.text)
        self.assertEqual(closed.json(), {"ok": True, "status": "closed"})
        repeated = self.client.post(f"/api/shares/{first}/close")
        self.assertEqual(repeated.status_code, 200, repeated.text)

        closed_list = self.client.get("/api/shares", params={"status": "closed"})
        self.assertEqual([item["token"] for item in closed_list.json()], [first])

        self.current_user = {"id": 2, "role": "user"}
        self.assertEqual(self.client.get("/api/shares").json(), [])
        foreign_close = self.client.post(f"/api/shares/{second}/close")
        self.assertEqual(foreign_close.status_code, 404, foreign_close.text)
        self.app.dependency_overrides.pop(get_current_user)
        self.assertEqual(self.client.get("/api/shares").status_code, 401)

        unavailable = self.client.get(f"/api/public/share/{first}")
        self.assertEqual(unavailable.status_code, 404, unavailable.text)
        self.assertEqual(unavailable.json()["detail"], "share_not_found_or_closed")
        missing = self.client.get("/api/public/share/does-not-exist")
        self.assertEqual(missing.status_code, 404, missing.text)
        self.assertEqual(missing.json()["detail"], "share_not_found_or_closed")


if __name__ == "__main__":
    unittest.main()
