# -*- coding: utf-8 -*-
"""Assistant-message finalize sink: stopped, events-only, and job_id idempotency."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_sessdir = tempfile.mkdtemp(prefix="myfund-sessions-persist-")
_jobs_dir = tempfile.mkdtemp(prefix="myfund-jobs-persist-")
_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_SESSIONS_DIR"] = _sessdir
os.environ["MYFUND_JOB_DATA_DIR"] = _jobs_dir
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_PROPOSAL_ENABLED"] = "0"
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from fastapi.testclient import TestClient  # noqa: E402

from app.chat import finalize_chat_message  # noqa: E402
from app.chat_persistence import (  # noqa: E402
    _persist_assistant_if_needed,
    _should_upgrade_assistant_content,
    finalize_chat_message as persist_finalize,
)
from app.db import get_conn, init_db, insert_chat_job  # noqa: E402
from myfund_legacy.main import app  # noqa: E402
from app.session_store import default_store  # noqa: E402


def _assistant_messages(session_uuid: str) -> list[dict]:
    stored = default_store().read_messages(session_uuid, limit=0, include_events=True)
    return [message for message in (stored or []) if message.get("role") == "assistant"]


class ChatPersistenceFinalizeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        res = cls.client.post(
            "/api/auth/register",
            json={"username": "persist_owner", "password": "pass1234"},
        )
        if res.status_code >= 400:
            res = cls.client.post(
                "/api/auth/login",
                json={"username": "persist_owner", "password": "pass1234"},
            )
        cls.headers = {"Authorization": f"Bearer {res.json()['token']}"}
        cls.user_id = res.json()["id"]

    def _create_session_job(self, *, status: str = "running") -> tuple[int, str, str]:
        job_id = f"persist-{uuid.uuid4().hex[:12]}"
        session_uuid = str(uuid.uuid4())
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO chat_session "
                "(user_id, session_uuid, message, status) VALUES (?, ?, ?, ?)",
                (self.user_id, session_uuid, "停一下", status),
            )
            session_pk = int(cur.lastrowid)
            insert_chat_job(
                conn,
                session_uuid,
                job_id,
                "prompt",
                "flash",
                "single",
                user_id=self.user_id,
            )
        return session_pk, session_uuid, job_id

    def _poll(self, job_id: str, *, status: str, answer=None, events=None, error=None):
        payload = {"status": status}
        if answer is not None:
            payload["answer"] = answer
        if events is not None:
            payload["events"] = events
        if error is not None:
            payload["error"] = error
        with (
            patch("app.jobs.job_status", new=AsyncMock(return_value=payload)),
            patch("app.jobs.job_tail", return_value=""),
            patch("app.jobs.has_live_job", return_value=True),
            patch("app.chat._resolve_log_path", return_value=""),
            patch("app.automation_runner.charge_llm_result"),
        ):
            response = self.client.get(
                f"/api/chat/jobs/{job_id}",
                headers=self.headers,
            )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_stopped_terminal_persists_assistant_message(self):
        _session_pk, session_uuid, job_id = self._create_session_job()
        body = "已经写到一半的回答"
        payload = self._poll(
            job_id,
            status="stopped",
            answer=body,
            events=[{"kind": "status", "text": "用户停止"}],
            error="stopped",
        )
        self.assertEqual(payload["status"], "stopped")
        self.assertEqual(payload["answer"], body)
        assistants = _assistant_messages(session_uuid)
        self.assertEqual(len(assistants), 1)
        self.assertEqual(assistants[0]["content"], body)
        self.assertEqual(assistants[0]["job_id"], job_id)
        self.assertNotIn("完成", assistants[0]["content"])
        self.assertNotIn("成功", assistants[0]["content"])

    def test_stopped_without_body_writes_events_only(self):
        _session_pk, session_uuid, job_id = self._create_session_job()
        events = [{"kind": "op", "label": "load_analysis_guide", "status": "done"}]
        payload = self._poll(
            job_id,
            status="stopped",
            answer="",
            events=events,
            error="stopped",
        )
        self.assertEqual(payload["status"], "stopped")
        assistants = _assistant_messages(session_uuid)
        self.assertEqual(len(assistants), 1)
        self.assertEqual(assistants[0]["content"], "")
        self.assertEqual(assistants[0]["events"], events)
        self.assertNotIn("成功", assistants[0]["content"])

    def test_stopped_empty_does_not_fabricate_message(self):
        _session_pk, session_uuid, job_id = self._create_session_job()
        self._poll(job_id, status="stopped", answer="", events=[], error="stopped")
        self.assertEqual(_assistant_messages(session_uuid), [])

    def test_finalize_same_job_id_is_idempotent(self):
        session_pk, session_uuid, job_id = self._create_session_job()
        events = [{"kind": "status", "text": "第一稿"}]
        finalize_chat_message(session_pk, "同一条回答", events, job_id=job_id)
        finalize_chat_message(session_pk, "同一条回答", events, job_id=job_id)
        persist_finalize(session_pk, "被忽略的第二稿", events, job_id=job_id)
        _persist_assistant_if_needed(session_pk, "别名也不再写", events, job_id=job_id)
        assistants = _assistant_messages(session_uuid)
        self.assertEqual(len(assistants), 1)
        self.assertEqual(assistants[0]["content"], "同一条回答")
        self.assertEqual(assistants[0]["job_id"], job_id)

    def test_empty_draft_upgraded_by_later_complete(self):
        session_pk, session_uuid, job_id = self._create_session_job()
        events = [{"kind": "status", "text": "空稿"}]
        persist_finalize(session_pk, "", events, job_id=job_id)
        persist_finalize(session_pk, "完整终稿", events, job_id=job_id)
        assistants = _assistant_messages(session_uuid)
        self.assertEqual(len(assistants), 1)
        self.assertEqual(assistants[0]["content"], "完整终稿")
        self.assertEqual(assistants[0]["job_id"], job_id)

    def test_poll_empty_then_complete_overwrites_body(self):
        _session_pk, session_uuid, job_id = self._create_session_job()
        events = [{"kind": "status", "text": "先空"}]
        self._poll(job_id, status="stopped", answer="", events=events, error="stopped")
        self._poll(job_id, status="done", answer="后来的完整稿", events=events)
        assistants = _assistant_messages(session_uuid)
        self.assertEqual(len(assistants), 1)
        self.assertEqual(assistants[0]["content"], "后来的完整稿")

    def test_partial_draft_upgraded_by_complete(self):
        session_pk, session_uuid, job_id = self._create_session_job()
        persist_finalize(session_pk, "这是残", [], job_id=job_id)
        persist_finalize(session_pk, "这是残稿补全后的完整正文", [], job_id=job_id)
        assistants = _assistant_messages(session_uuid)
        self.assertEqual(len(assistants), 1)
        self.assertEqual(assistants[0]["content"], "这是残稿补全后的完整正文")

    def test_weaker_draft_does_not_override_stronger(self):
        session_pk, session_uuid, job_id = self._create_session_job()
        persist_finalize(session_pk, "完整的终稿正文", [], job_id=job_id)
        persist_finalize(
            session_pk, "", [{"kind": "status", "text": "空"}], job_id=job_id
        )
        persist_finalize(session_pk, "完整", [], job_id=job_id)
        persist_finalize(session_pk, "另一篇完整但不同的稿", [], job_id=job_id)
        assistants = _assistant_messages(session_uuid)
        self.assertEqual(len(assistants), 1)
        self.assertEqual(assistants[0]["content"], "完整的终稿正文")

    def test_same_content_repeat_does_not_rewrite(self):
        session_pk, session_uuid, job_id = self._create_session_job()
        events = [{"kind": "status", "text": "同文"}]
        persist_finalize(session_pk, "同一条回答", events, job_id=job_id)
        path = default_store().session_path(session_uuid)
        before = path.read_bytes()
        persist_finalize(session_pk, "同一条回答", events, job_id=job_id)
        persist_finalize(session_pk, "同一条回答", events, job_id=job_id)
        self.assertEqual(path.read_bytes(), before)
        assistants = _assistant_messages(session_uuid)
        self.assertEqual(len(assistants), 1)
        self.assertEqual(assistants[0]["content"], "同一条回答")

    def test_upgrade_still_backfills_artifact(self):
        session_pk, session_uuid, job_id = self._create_session_job()
        persist_finalize(
            session_pk, "", [{"kind": "status", "text": "x"}], job_id=job_id
        )
        artifact = {"title": "报告", "md_rel": "a.md", "html_rel": "a.html"}
        persist_finalize(
            session_pk,
            "完整终稿",
            [{"kind": "artifact", **artifact}],
            job_id=job_id,
        )
        assistants = _assistant_messages(session_uuid)
        self.assertEqual(len(assistants), 1)
        self.assertEqual(assistants[0]["content"], "完整终稿")
        self.assertEqual(
            [
                event
                for event in assistants[0]["events"]
                if event.get("kind") == "artifact"
            ],
            [{"kind": "artifact", **artifact}],
        )

    def test_monotonic_upgrade_criterion(self):
        self.assertTrue(_should_upgrade_assistant_content("", "完整稿"))
        self.assertTrue(_should_upgrade_assistant_content("残", "残稿补全"))
        self.assertTrue(
            _should_upgrade_assistant_content("半篇\n…[truncated]", "完整稿")
        )
        self.assertFalse(_should_upgrade_assistant_content("完整稿", "完整稿"))
        self.assertFalse(_should_upgrade_assistant_content("完整的终稿", "完整"))
        self.assertFalse(
            _should_upgrade_assistant_content("同一条回答", "被忽略的第二稿")
        )
        self.assertFalse(_should_upgrade_assistant_content("完整稿", ""))
        self.assertFalse(_should_upgrade_assistant_content("", "半篇\n…[truncated]"))

    def test_persist_failure_logs_error_without_raising(self):
        session_pk, _session_uuid, job_id = self._create_session_job()
        with (
            patch("app.chat.get_conn", side_effect=RuntimeError("db down")),
            self.assertLogs("app.chat_persistence", level="ERROR") as captured,
        ):
            persist_finalize(session_pk, "不应抛出", [], job_id=job_id)
        self.assertTrue(
            any("finalize_chat_message failed" in line for line in captured.output)
        )

    def test_legacy_alias_is_thin_wrapper(self):
        self.assertEqual(
            _persist_assistant_if_needed.__module__,
            persist_finalize.__module__,
        )
        session_pk, session_uuid, job_id = self._create_session_job()
        _persist_assistant_if_needed(session_pk, "别名写入", [], job_id=job_id)
        assistants = _assistant_messages(session_uuid)
        self.assertEqual(len(assistants), 1)
        self.assertEqual(assistants[0]["content"], "别名写入")


if __name__ == "__main__":
    unittest.main()
