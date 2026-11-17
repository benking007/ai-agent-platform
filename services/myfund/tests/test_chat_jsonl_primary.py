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
from unittest.mock import AsyncMock, patch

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

from app.analysis_artifacts import generate_analysis_artifacts
from app.chat import (  # noqa: E402  # pylint: disable=wrong-import-position
    _insert_chat_message,
    _job_artifact_event,
    _persist_assistant_if_needed,
    mark_ask_user_answered,
)
from app.db import get_conn, init_db, insert_chat_job  # noqa: E402  # pylint: disable=wrong-import-position
from myfund_legacy.main import app  # noqa: E402  # pylint: disable=wrong-import-position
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

    def _artifact_job(self, session=None, *, append_user=True):
        job_id = f"artifact-{uuid.uuid4()}"
        with get_conn() as conn:
            if session is None:
                sid = str(uuid.uuid4())
                cur = conn.execute(
                    "INSERT INTO chat_session "
                    "(user_id, session_uuid, message, status) VALUES (?, ?, ?, ?)",
                    (self.user_id, sid, "分析本轮基金", "done"),
                )
                session = (int(cur.lastrowid), sid)
            pk, sid = session
            insert_chat_job(
                conn,
                sid,
                job_id,
                "分析本轮基金",
                "flash",
                "single",
                user_id=self.user_id,
            )
            if append_user:
                _insert_chat_message(
                    conn,
                    pk,
                    "user",
                    "分析本轮基金",
                    session_uuid=sid,
                    job_id=job_id,
                    user_id=self.user_id,
                )
        return session, job_id

    def _poll_artifact_job(self, job_id, answer, *, analysis=True, status="done"):
        events = (
            [{"kind": "op", "label": "load_analysis_guide", "status": "done"}]
            if analysis
            else []
        )
        with (
            patch(
                "app.jobs.job_status",
                new=AsyncMock(
                    return_value={
                        "status": status,
                        "answer": answer,
                        "events": events,
                    }
                ),
            ),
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

    def test_two_jobs_in_one_session_generate_their_own_artifacts(self):
        session, first_job = self._artifact_job()
        with (
            tempfile.TemporaryDirectory() as root,
            patch("app.config.ARTIFACTS_ROOT", Path(root)),
            patch(
                "app.chat.generate_analysis_artifacts",
                wraps=generate_analysis_artifacts,
            ) as generate,
        ):
            first = self._poll_artifact_job(first_job, "# 第一轮\n\n本轮结论为一。")
            _, second_job = self._artifact_job(session)
            second = self._poll_artifact_job(second_job, "# 第二轮\n\n本轮结论为二。")
            self.assertEqual(generate.call_count, 2)
            for key in ("md_rel", "html_rel"):
                self.assertNotEqual(first["artifact"][key], second["artifact"][key])
                for payload, text in (
                    (first, "本轮结论为一"),
                    (second, "本轮结论为二"),
                ):
                    path = Path(
                        root, str(self.user_id), "artifacts", payload["artifact"][key]
                    )
                    self.assertIn(text, path.read_text(encoding="utf-8"))
            before = default_store().session_path(session[1]).read_bytes()
            replay = self._poll_artifact_job(first_job, "# 第一轮\n\n本轮结论为一。")
            self.assertEqual(replay["artifact"], first["artifact"])
            self.assertEqual(generate.call_count, 2)
            self.assertEqual(
                default_store().session_path(session[1]).read_bytes(), before
            )
        stored = default_store().read_messages(session[1], include_events=True)
        assistants = [message for message in stored if message["role"] == "assistant"]
        self.assertEqual(len(assistants), 2)
        for message, payload in zip(assistants, (first, second)):
            self.assertEqual(message["job_id"], payload["job_id"])
            expected = [{"kind": "artifact", **payload["artifact"]}]
            self.assertEqual(
                [e for e in message["events"] if e["kind"] == "artifact"], expected
            )
            self.assertEqual(
                [e for e in payload["events"] if e["kind"] == "artifact"], expected
            )

    def test_same_job_polling_generates_once_without_duplicate_events(self):
        session, job_id = self._artifact_job()
        with (
            tempfile.TemporaryDirectory() as root,
            patch("app.config.ARTIFACTS_ROOT", Path(root)),
            patch(
                "app.chat.generate_analysis_artifacts",
                wraps=generate_analysis_artifacts,
            ) as generate,
        ):
            first = self._poll_artifact_job(job_id, "# 分析\n\n本轮结论。")
            before = default_store().session_path(session[1]).read_bytes()
            for _ in range(3):
                replay = self._poll_artifact_job(job_id, "# 分析\n\n本轮结论。")
                self.assertEqual(replay["artifact"], first["artifact"])
                self.assertEqual(
                    sum(e["kind"] == "artifact" for e in replay["events"]), 1
                )
            generate.assert_called_once()
            self.assertEqual(
                default_store().session_path(session[1]).read_bytes(), before
            )
            self.assertEqual(len(list(Path(root).rglob("*.md"))), 1)
            self.assertEqual(len(list(Path(root).rglob("*.html"))), 1)

    def test_smalltalk_after_analysis_has_no_artifact(self):
        session, first_job = self._artifact_job()
        artifact = {"title": "旧报告", "md_rel": "old.md", "html_rel": "old.html"}
        _persist_assistant_if_needed(
            session[0], "旧报告", [{"kind": "artifact", **artifact}], job_id=first_job
        )
        _, job_id = self._artifact_job(session)
        with patch("app.chat.generate_analysis_artifacts") as generate:
            payload = self._poll_artifact_job(job_id, "你好！", analysis=False)
        generate.assert_not_called()
        self.assertNotIn("artifact", payload)
        self.assertFalse(any(e["kind"] == "artifact" for e in payload["events"]))
        stored = default_store().read_messages(session[1], include_events=True)
        self.assertEqual(stored[-1]["job_id"], job_id)
        self.assertFalse(any(e["kind"] == "artifact" for e in stored[-1]["events"]))

    def test_artifact_generation_requires_done_and_nonempty_answer(self):
        for status, answer in (
            ("running", "分析中"),
            ("failed", "部分回答"),
            ("done", ""),
        ):
            with self.subTest(status=status, answer=answer):
                _, job_id = self._artifact_job()
                with patch("app.chat.generate_analysis_artifacts") as generate:
                    payload = self._poll_artifact_job(job_id, answer, status=status)
                generate.assert_not_called()
                self.assertNotIn("artifact", payload)

    def test_artifact_generation_failure_keeps_chat_done(self):
        _, job_id = self._artifact_job()
        with patch(
            "app.chat.generate_analysis_artifacts", side_effect=OSError("write failed")
        ):
            payload = self._poll_artifact_job(job_id, "# 分析\n\n本轮结论。")
        self.assertEqual(payload["status"], "done")
        self.assertEqual(payload["answer"], "# 分析\n\n本轮结论。")
        self.assertNotIn("artifact", payload)

    def test_duplicate_jsonl_backfills_artifact_for_matching_job_once(self):
        session, first_job = self._artifact_job()
        _persist_assistant_if_needed(session[0], "相同正文", [], job_id=first_job)
        # resume 等情况没有新 user 消息；相同正文也必须分别持久化两个 job。
        _, second_job = self._artifact_job(session, append_user=False)
        second = {"title": "第二轮", "md_rel": "second.md", "html_rel": "second.html"}
        _persist_assistant_if_needed(
            session[0], "相同正文", [{"kind": "artifact", **second}], job_id=second_job
        )
        # 超过默认历史读取上限，仍必须找到并补写第一轮，而不是最新助理消息。
        for _ in range(501):
            default_store().append_message(session[1], "user", "后续消息")
        first = {"title": "第一轮", "md_rel": "first.md", "html_rel": "first.html"}
        _persist_assistant_if_needed(
            session[0], "相同正文", [{"kind": "artifact", **first}], job_id=first_job
        )
        before = default_store().session_path(session[1]).read_bytes()
        _persist_assistant_if_needed(
            session[0], "相同正文", [{"kind": "artifact", **first}], job_id=first_job
        )
        self.assertEqual(default_store().session_path(session[1]).read_bytes(), before)
        self.assertEqual(_job_artifact_event(first_job, session[0]), first)
        self.assertEqual(_job_artifact_event(second_job, session[0]), second)
        stored = default_store().read_messages(session[1], limit=0, include_events=True)
        assistants = [message for message in stored if message["role"] == "assistant"]
        self.assertEqual(len(assistants), 2)
        self.assertEqual(assistants[0]["events"], [{"kind": "artifact", **first}])
        self.assertEqual(assistants[1]["events"], [{"kind": "artifact", **second}])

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
