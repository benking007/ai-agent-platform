# -*- coding: utf-8 -*-
"""停止会话：真运行 / 僵尸态 / 越权 / status 防卡轮询。"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
_jobs_dir = tempfile.mkdtemp(prefix="myfund-chat-stop-jobs-")
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_JOB_DATA_DIR"] = _jobs_dir
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_PROPOSAL_ENABLED"] = "0"
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from fastapi.testclient import TestClient  # noqa: E402

from app import config  # noqa: E402
from app.chat_job_recovery import CHAT_JOB_LOST_ERROR  # noqa: E402
from app.db import get_chat_job, get_conn, init_db, insert_chat_job  # noqa: E402
from app.jobs import _write_status  # noqa: E402
from myfund_legacy.main import app  # noqa: E402

config.MYFUND_JOB_DATA_DIR = Path(_jobs_dir)


def tearDownModule():
    shutil.rmtree(_jobs_dir, ignore_errors=True)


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


def _insert_job(
    session_uuid: str,
    job_id: str,
    user_id: int,
    heartbeat_at: str = "2999-01-01 00:00:00",
) -> None:
    with get_conn() as conn:
        insert_chat_job(
            conn,
            session_uuid,
            job_id,
            "prompt",
            "flash",
            "single",
            user_id=user_id,
        )
        conn.execute(
            "UPDATE chat_job SET heartbeat_at = ? WHERE job_id = ?",
            (heartbeat_at, job_id),
        )
    _write_status(job_id, "running", None, extra={"heartbeat_ts": heartbeat_at})


def _chat_job_status(job_id: str) -> str:
    with get_conn() as conn:
        row = get_chat_job(conn, job_id)
    return str((row or {}).get("status") or "")


def _status_path(job_id: str) -> Path:
    return config.MYFUND_JOB_DATA_DIR / job_id / "status.json"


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
        job_id = "myfund-dx-stop-live-ok"
        sid = _insert_session(
            self.owner_id,
            job_id=job_id,
            status="running",
        )
        _insert_job(sid, job_id, self.owner_id)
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
        self.assertEqual(_chat_job_status(job_id), "stopped")
        self.assertEqual(
            json.loads(_status_path(job_id).read_text())["status"], "stopped"
        )
        self.assertEqual(
            len(list(_status_path(job_id).parent.glob("status.json.orphan-*.bak"))),
            1,
        )
        mock_stop.assert_awaited()

    def test_stop_zombie_job_stop_false_still_stopped(self):
        job_id = "myfund-dx-stop-zombie"
        sid = _insert_session(
            self.owner_id,
            job_id=job_id,
            status="running",
        )
        _insert_job(sid, job_id, self.owner_id)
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
        self.assertEqual(_chat_job_status(job_id), "stopped")
        self.assertEqual(
            json.loads(_status_path(job_id).read_text())["status"], "stopped"
        )

    def test_stop_is_idempotent_after_first_stop(self):
        job_id = "myfund-dx-stop-again"
        sid = _insert_session(
            self.owner_id,
            job_id=job_id,
            status="running",
        )
        _insert_job(sid, job_id, self.owner_id)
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
        self.assertEqual(_chat_job_status(job_id), "stopped")
        self.assertEqual(
            json.loads(_status_path(job_id).read_text())["status"], "stopped"
        )
        self.assertEqual(
            len(list(_status_path(job_id).parent.glob("status.json.orphan-*.bak"))),
            1,
        )

    def test_stop_preserves_existing_terminal_disk_and_aligns_db(self):
        job_id = "myfund-dx-stop-completion-won"
        sid = _insert_session(
            self.owner_id,
            job_id=job_id,
            status="running",
        )
        _insert_job(sid, job_id, self.owner_id)
        _write_status(job_id, "done", 0, extra={"answer": "already complete"})

        with patch("app.jobs.job_stop", new_callable=AsyncMock) as mock_stop:
            mock_stop.return_value = False
            res = self.client.post(
                f"/api/chat/sessions/{sid}/stop",
                headers=self.owner_headers,
            )

        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["status"], "done")
        self.assertEqual(_session_status(sid), "done")
        self.assertEqual(_chat_job_status(job_id), "done")
        disk = json.loads(_status_path(job_id).read_text())
        self.assertEqual(disk["status"], "done")
        self.assertEqual(disk["answer"], "already complete")
        self.assertEqual(
            list(_status_path(job_id).parent.glob("status.json.orphan-*.bak")),
            [],
        )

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

    def test_status_missing_zombie_running_rewrites_failed(self):
        job_id = "myfund-dx-status-zombie"
        sid = _insert_session(self.owner_id, job_id=job_id, status="running")
        res = self.client.get(f"/api/chat/jobs/{job_id}", headers=self.owner_headers)
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertEqual(body["status"], "failed")
        self.assertEqual(body["error"], CHAT_JOB_LOST_ERROR)
        self.assertEqual(body["session_id"], sid)
        self.assertEqual(_session_status(sid), "failed")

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
        self.assertEqual(body["status"], "failed")
        self.assertEqual(body["error"], CHAT_JOB_LOST_ERROR)
        self.assertEqual(body["session_id"], sid)

    def test_status_disk_running_without_handle_and_stale_heartbeat_fails(self):
        job_id = "myfund-dx-status-stale-heartbeat"
        sid = _insert_session(self.owner_id, job_id=None, status="running")
        _insert_job(sid, job_id, self.owner_id, "2000-01-01 00:00:00")

        res = self.client.get(f"/api/chat/jobs/{job_id}", headers=self.owner_headers)

        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["status"], "failed")
        self.assertEqual(res.json()["error"], CHAT_JOB_LOST_ERROR)
        self.assertEqual(_session_status(sid), "failed")

    def test_status_disk_running_without_handle_but_fresh_heartbeat_stays_running(self):
        job_id = "myfund-dx-status-fresh-heartbeat"
        sid = _insert_session(self.owner_id, job_id=None, status="running")
        _insert_job(sid, job_id, self.owner_id, "2999-01-01 00:00:00")

        res = self.client.get(f"/api/chat/jobs/{job_id}", headers=self.owner_headers)

        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["status"], "running")
        self.assertEqual(_session_status(sid), "running")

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
