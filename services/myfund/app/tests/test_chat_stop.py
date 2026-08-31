# -*- coding: utf-8 -*-
"""停止会话：真运行 / 僵尸态 / 越权 / status 防卡轮询。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_PROPOSAL_ENABLED"] = "0"
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from fastapi.testclient import TestClient  # noqa: E402

from app.db import get_conn, init_db  # noqa: E402
from app.main import app  # noqa: E402


def _insert_session(user_id: int, *, job_id: str | None, status: str, message: str = "停我") -> str:
    suid = str(uuid.uuid4())
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO chat_session "
            "(user_id, session_uuid, job_id, message, symbols, status, "
            "name, is_pinned, is_archived, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, datetime('now'))",
            (user_id, suid, job_id, message, None, status, message[:24]),
        )
        sid = int(cur.lastrowid)
        conn.execute(
            "INSERT INTO chat_message (session_id, role, content) VALUES (?, 'user', ?)",
            (sid, message),
        )
        return suid


def _session_status(session_ref: str) -> str:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT status FROM chat_session WHERE session_uuid = ?",
            (session_ref,),
        ).fetchone()
    return row["status"] if row is not None else ""


class ChatStopApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        a = cls.client.post(
            "/api/auth/register",
            json={"username": "stop_owner", "password": "pass1234"},
        )
        if a.status_code >= 400:
            a = cls.client.post(
                "/api/auth/login",
                json={"username": "stop_owner", "password": "pass1234"},
            )
        cls.owner_id = a.json()["id"]
        cls.owner_headers = {"Authorization": f"Bearer {a.json()['token']}"}

        b = cls.client.post(
            "/api/auth/register",
            json={"username": "stop_other", "password": "pass1234"},
        )
        if b.status_code >= 400:
            b = cls.client.post(
                "/api/auth/login",
                json={"username": "stop_other", "password": "pass1234"},
            )
        cls.other_headers = {"Authorization": f"Bearer {b.json()['token']}"}

    def test_stop_live_job_marks_stopped_when_job_stop_true(self):
        sid = _insert_session(
            self.owner_id,
            job_id="myfund-dx-stop-live-ok",
            status="running",
        )
        with patch("app.jobs.job_stop", new_callable=AsyncMock) as mock_stop:
            mock_stop.return_value = True
            res = self.client.post(
                f"/api/chat/sessions/{sid}/stop",
                headers=self.owner_headers,
            )
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["session_id"], sid)
        self.assertEqual(body["status"], "stopped")
        self.assertTrue(body["job_stopped"])
        self.assertEqual(_session_status(sid), "stopped")
        mock_stop.assert_awaited()

    def test_stop_zombie_job_stop_false_still_stopped(self):
        sid = _insert_session(
            self.owner_id,
            job_id="myfund-dx-stop-zombie",
            status="running",
        )
        with patch("app.jobs.job_stop", new_callable=AsyncMock) as mock_stop:
            mock_stop.return_value = False
            res = self.client.post(
                f"/api/chat/sessions/{sid}/stop",
                headers=self.owner_headers,
            )
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["status"], "stopped")
        self.assertFalse(body["job_stopped"])
        self.assertEqual(_session_status(sid), "stopped")

    def test_stop_is_idempotent_on_already_stopped(self):
        sid = _insert_session(
            self.owner_id,
            job_id="myfund-dx-stop-again",
            status="stopped",
        )
        with patch("app.jobs.job_stop", new_callable=AsyncMock) as mock_stop:
            mock_stop.return_value = False
            first = self.client.post(
                f"/api/chat/sessions/{sid}/stop",
                headers=self.owner_headers,
            )
            second = self.client.post(
                f"/api/chat/sessions/{sid}/stop",
                headers=self.owner_headers,
            )
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(second.json()["status"], "stopped")
        self.assertTrue(second.json()["ok"])
        self.assertEqual(_session_status(sid), "stopped")

    def test_stop_foreign_session_is_hidden(self):
        sid = _insert_session(
            self.owner_id,
            job_id="myfund-dx-stop-foreign",
            status="running",
        )
        res = self.client.post(
            f"/api/chat/sessions/{sid}/stop",
            headers=self.other_headers,
        )
        self.assertIn(res.status_code, (403, 404), res.text)
        self.assertEqual(_session_status(sid), "running")

    def test_stop_missing_session_404(self):
        res = self.client.post(
            "/api/chat/sessions/999999/stop",
            headers=self.owner_headers,
        )
        self.assertEqual(res.status_code, 404, res.text)

    def test_status_zombie_running_rewrites_stopped(self):
        job_id = "myfund-dx-status-zombie"
        sid = _insert_session(self.owner_id, job_id=job_id, status="running")
        res = self.client.get(f"/api/chat/jobs/{job_id}", headers=self.owner_headers)
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertEqual(body["status"], "stopped")
        self.assertEqual(body["stopped_by"], "zombie")
        self.assertEqual(body["session_id"], sid)
        self.assertEqual(_session_status(sid), "stopped")

    def test_status_query_alias_same_zombie_contract(self):
        job_id = "myfund-dx-status-alias"
        sid = _insert_session(self.owner_id, job_id=job_id, status="running")
        res = self.client.get(
            "/api/chat/status",
            params={"job_id": job_id},
            headers=self.owner_headers,
        )
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertEqual(body["status"], "stopped")
        self.assertEqual(body["stopped_by"], "zombie")
        self.assertEqual(body["session_id"], sid)

    def test_status_already_stopped_missing_job_not_404(self):
        job_id = "myfund-dx-status-stopped"
        sid = _insert_session(self.owner_id, job_id=job_id, status="stopped")
        res = self.client.get(f"/api/chat/jobs/{job_id}", headers=self.owner_headers)
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["status"], "stopped")
        self.assertEqual(res.json()["session_id"], sid)

    def test_status_unknown_job_still_404(self):
        res = self.client.get(
            "/api/chat/jobs/myfund-dx-no-such-job",
            headers=self.owner_headers,
        )
        self.assertEqual(res.status_code, 404, res.text)


if __name__ == "__main__":
    unittest.main()
