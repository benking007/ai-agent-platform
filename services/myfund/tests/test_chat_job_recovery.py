# -*- coding: utf-8 -*-
"""Orphan chat-job recovery persists snapshot answers through finalize_chat_message."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
import uuid
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_jobs_dir = tempfile.mkdtemp(prefix="myfund-recovery-jobs-")
_sessdir = tempfile.mkdtemp(prefix="myfund-recovery-sessions-")
os.environ["MYFUND_JOB_DATA_DIR"] = _jobs_dir
os.environ["MYFUND_SESSIONS_DIR"] = _sessdir
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from app import config
from app.chat_job_recovery import (
    CHAT_JOB_RESTART_ERROR,
    CHAT_JOB_SNAPSHOT_ANSWER_MAX_CHARS,
    finalize_orphan_chat_jobs,
    write_chat_job_terminal_status,
)
from app.db import get_chat_job, get_conn, init_db, insert_chat_job
from app.jobs import _write_status
from app.session_store import default_store

config.MYFUND_JOB_DATA_DIR = Path(_jobs_dir)


def tearDownModule() -> None:
    shutil.rmtree(_jobs_dir, ignore_errors=True)
    shutil.rmtree(_sessdir, ignore_errors=True)


def _create_running_job(job_id: str) -> tuple[int, str]:
    session_uuid = str(uuid.uuid4())
    username = f"recover_{uuid.uuid4().hex[:12]}"
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO user (username, password_hash, email) VALUES (?, ?, ?)",
            (username, "unused", f"{username}@example.test"),
        )
        user_id = int(cur.lastrowid)
        cur = conn.execute(
            "INSERT INTO chat_session "
            "(user_id, session_uuid, job_id, message, symbols, status, name, "
            "is_pinned, is_archived, updated_at) "
            "VALUES (?, ?, NULL, ?, NULL, 'running', ?, 0, 0, CURRENT_TIMESTAMP)",
            (user_id, session_uuid, "test", "test"),
        )
        session_pk = int(cur.lastrowid)
        insert_chat_job(
            conn,
            session_uuid,
            job_id,
            "prompt",
            "flash",
            "single",
            user_id=user_id,
        )
    return session_pk, session_uuid


def _assistants(session_uuid: str) -> list[dict]:
    stored = default_store().read_messages(session_uuid, limit=0, include_events=True)
    return [message for message in (stored or []) if message.get("role") == "assistant"]


def _db_status(job_id: str) -> str:
    with get_conn() as conn:
        row = get_chat_job(conn, job_id)
    return str((row or {}).get("status") or "")


class ChatJobRecoveryPersistTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        init_db()

    def test_orphan_snapshot_with_answer_persists_assistant_message(self):
        job_id = f"myfund-dx-orphan-answer-{uuid.uuid4().hex[:8]}"
        _session_pk, session_uuid = _create_running_job(job_id)
        events = [{"kind": "status", "text": "崩溃前进度"}]
        _write_status(
            job_id,
            "running",
            None,
            extra={"answer": "崩溃前已生成的半篇回答", "events": events},
        )

        first = finalize_orphan_chat_jobs(CHAT_JOB_RESTART_ERROR, job_ids=[job_id])
        self.assertIn(job_id, first)
        self.assertEqual(_db_status(job_id), "failed")
        disk = json.loads(
            (config.MYFUND_JOB_DATA_DIR / job_id / "status.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(disk["answer"], "崩溃前已生成的半篇回答")
        assistants = _assistants(session_uuid)
        self.assertEqual(len(assistants), 1)
        self.assertEqual(assistants[0]["content"], "崩溃前已生成的半篇回答")
        self.assertEqual(assistants[0]["job_id"], job_id)
        self.assertEqual(assistants[0]["events"], events)

        second = finalize_orphan_chat_jobs(CHAT_JOB_RESTART_ERROR, job_ids=[job_id])
        self.assertEqual(second, [])
        self.assertEqual(len(_assistants(session_uuid)), 1)

    def test_orphan_snapshot_without_answer_does_not_fabricate(self):
        job_id = f"myfund-dx-orphan-empty-{uuid.uuid4().hex[:8]}"
        _session_pk, session_uuid = _create_running_job(job_id)
        _write_status(job_id, "running", None, extra={"heartbeat_ts": "old"})

        self.assertIn(
            job_id, finalize_orphan_chat_jobs(CHAT_JOB_RESTART_ERROR, job_ids=[job_id])
        )
        self.assertEqual(_db_status(job_id), "failed")
        self.assertEqual(_assistants(session_uuid), [])

    def test_repeat_finalize_same_job_does_not_duplicate_message(self):
        job_id = f"myfund-dx-orphan-idem-{uuid.uuid4().hex[:8]}"
        _session_pk, session_uuid = _create_running_job(job_id)
        _write_status(
            job_id,
            "running",
            None,
            extra={"answer": "只应出现一次"},
        )
        finalize_orphan_chat_jobs(CHAT_JOB_RESTART_ERROR, job_ids=[job_id])
        from app.chat_persistence import finalize_chat_message

        with get_conn() as conn:
            row = conn.execute(
                "SELECT id FROM chat_session WHERE session_uuid = ?",
                (session_uuid,),
            ).fetchone()
        finalize_chat_message(int(row["id"]), "只应出现一次", [], job_id=job_id)
        self.assertEqual(len(_assistants(session_uuid)), 1)

    def test_write_terminal_snapshot_clips_answer_and_keeps_marker(self):
        job_id = f"myfund-dx-orphan-clip-{uuid.uuid4().hex[:8]}"
        _create_running_job(job_id)
        huge = "甲" * (CHAT_JOB_SNAPSHOT_ANSWER_MAX_CHARS + 40)
        write_chat_job_terminal_status(
            job_id,
            "failed",
            error=CHAT_JOB_RESTART_ERROR,
            extra={"answer": huge},
        )
        disk = json.loads(
            (config.MYFUND_JOB_DATA_DIR / job_id / "status.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertTrue(disk["answer"].endswith("\n…[truncated]"))
        self.assertEqual(
            disk["answer"][:CHAT_JOB_SNAPSHOT_ANSWER_MAX_CHARS],
            huge[:CHAT_JOB_SNAPSHOT_ANSWER_MAX_CHARS],
        )
        self.assertGreater(len(disk["answer"]), CHAT_JOB_SNAPSHOT_ANSWER_MAX_CHARS)

    def test_truncated_snapshot_is_not_persisted_as_final_draft(self):
        job_id = f"myfund-dx-orphan-trunc-final-{uuid.uuid4().hex[:8]}"
        _session_pk, session_uuid = _create_running_job(job_id)
        huge = "甲" * (CHAT_JOB_SNAPSHOT_ANSWER_MAX_CHARS + 40)
        _write_status(
            job_id,
            "running",
            None,
            extra={"answer": huge, "events": [{"kind": "status", "text": "huge"}]},
        )
        with self.assertLogs("app.chat_job_recovery", level="ERROR") as captured:
            finalized = finalize_orphan_chat_jobs(
                CHAT_JOB_RESTART_ERROR, job_ids=[job_id]
            )
        self.assertIn(job_id, finalized)
        self.assertEqual(_db_status(job_id), "failed")
        disk = json.loads(
            (config.MYFUND_JOB_DATA_DIR / job_id / "status.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertTrue(disk["answer"].endswith("\n…[truncated]"))
        self.assertEqual(_assistants(session_uuid), [])
        self.assertTrue(any("skip final persist" in line for line in captured.output))

    def test_persist_failure_does_not_flip_finalized_job(self):
        job_id = f"myfund-dx-orphan-persist-fail-{uuid.uuid4().hex[:8]}"
        _create_running_job(job_id)
        _write_status(job_id, "running", None, extra={"answer": "不应丢状态"})

        def boom(*_args, **_kwargs):
            raise RuntimeError("persist exploded")

        from unittest.mock import patch

        with patch("app.chat_persistence.finalize_chat_message", side_effect=boom):
            finalized = finalize_orphan_chat_jobs(
                CHAT_JOB_RESTART_ERROR, job_ids=[job_id]
            )
        self.assertIn(job_id, finalized)
        self.assertEqual(_db_status(job_id), "failed")


if __name__ == "__main__":
    unittest.main()
