# -*- coding: utf-8 -*-
"""对话计费落在 job 终态：partial 按真实 usage 计费、孤儿收口同步计费、全程幂等。"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
_jobs_dir = tempfile.mkdtemp(prefix="myfund-billing-jobs-")
_sessdir = tempfile.mkdtemp(prefix="myfund-billing-sessions-")
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_JOB_DATA_DIR"] = _jobs_dir
os.environ["MYFUND_SESSIONS_DIR"] = _sessdir
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from app import config  # noqa: E402
from app.agent_harness import (  # noqa: E402
    AgentExecutionMode,
    AgentHarnessResult,
    AgentRunIdentity,
    AgentSurface,
)
from app.agent_runtime import AgentResult  # noqa: E402
from app.chat import _reported_billing_usage, _run_chat_agent_job  # noqa: E402
from app.points import InsufficientPointsError  # noqa: E402
from app.chat_job_recovery import (  # noqa: E402
    CHAT_JOB_LOST_ERROR,
    finalize_orphan_chat_jobs,
)
from app.db import get_conn, init_db, insert_chat_job  # noqa: E402
from app.jobs import JobHandle, _write_status  # noqa: E402
from app.points import grant_signup  # noqa: E402

config.MYFUND_JOB_DATA_DIR = Path(_jobs_dir)


def tearDownModule() -> None:
    shutil.rmtree(_jobs_dir, ignore_errors=True)
    shutil.rmtree(_sessdir, ignore_errors=True)
    try:
        os.unlink(_db.name)
    except OSError:
        pass


def _new_user() -> int:
    username = f"bill_{uuid.uuid4().hex[:12]}"
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO user (username, password_hash, email) VALUES (?, ?, ?)",
            (username, "unused", f"{username}@example.test"),
        )
        user_id = int(cur.lastrowid)
        grant_signup(user_id, conn=conn)
    return user_id


def _consume_rows(user_id: int, ref_id: str) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT tokens_input, tokens_output, points, ref_id "
            "FROM user_point_transaction "
            "WHERE user_id = ? AND type = 'consume' AND ref_id = ? ORDER BY id",
            (user_id, ref_id),
        ).fetchall()
    return [dict(row) for row in rows]


class ReportedBillingUsageTests(unittest.TestCase):
    def test_none_or_zero_usage_is_not_billable(self):
        self.assertIsNone(_reported_billing_usage(None))
        self.assertIsNone(_reported_billing_usage({}))
        self.assertIsNone(_reported_billing_usage({"input_tokens": 0}))
        self.assertIsNone(
            _reported_billing_usage({"prompt_tokens": 0, "completion_tokens": 0})
        )

    def test_reported_tokens_are_normalized(self):
        usage = _reported_billing_usage({"prompt_tokens": 120, "cached_tokens": 20})
        self.assertEqual(usage["input_tokens"], 120)
        self.assertEqual(usage["output_tokens"], 0)
        self.assertEqual(usage["cached_input_tokens"], 20)


class PartialResultBillingTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        init_db()

    def _handle(self) -> JobHandle:
        job_id = f"myfund-dx-partial-{uuid.uuid4().hex[:10]}"
        root = Path(_jobs_dir) / job_id
        root.mkdir(parents=True)
        return JobHandle(
            job_id=job_id,
            log_path=root / "log.txt",
            status_path=root / "status.json",
        )

    async def _run_degraded(self, handle: JobHandle, user_id: int, usage):
        async def fake_agent(*_args, **_kwargs):
            return AgentResult(
                answer="",
                error="LLMError 400: invalid protocol",
                usage=usage,
                finish_reason="error",
            )

        with (
            patch("app.agent_runtime.run_agent", side_effect=fake_agent),
            patch("app.chat.asyncio.sleep", return_value=None),
            patch("app.chat.config.CHAT_RETRY_MAX", 1),
        ):
            return await _run_chat_agent_job(
                handle,
                message="查行情",
                symbols=None,
                model="flash",
                persona=None,
                user_id=user_id,
                image_paths=None,
                history=None,
                mode="single",
            )

    async def test_partial_with_reported_usage_is_charged_once_by_real_tokens(self):
        user_id = _new_user()
        handle = self._handle()
        usage = {"input_tokens": 2000, "output_tokens": 1000}

        outcome = await self._run_degraded(handle, user_id, usage)

        self.assertTrue(outcome.payload["partial"])
        rows = _consume_rows(user_id, handle.job_id)
        self.assertEqual(len(rows), 1)
        # 只按上报的真实 token 计费，不按（很长的）降级摘要字数估算。
        self.assertEqual(rows[0]["tokens_input"], 2000)
        self.assertEqual(rows[0]["tokens_output"], 1000)
        self.assertGreater(rows[0]["points"], 0)

        # 轮询兜底用同一 ref_id 再扣一次：幂等，不产生第二笔流水。
        from app.automation_runner import charge_llm_result

        charge_llm_result(user_id, outcome.payload, "查行情", handle.job_id)
        self.assertEqual(len(_consume_rows(user_id, handle.job_id)), 1)

    async def test_charge_failure_keeps_real_answer_and_completed_status(self):
        user_id = _new_user()
        handle = self._handle()
        real_answer = "这是已经生成的真答案，不能被降级摘要覆盖。"

        async def fake_harness(*_args, **_kwargs):
            identity = AgentRunIdentity.create(
                surface=AgentSurface.CHAT,
                mode=AgentExecutionMode.SINGLE,
                role="invest",
                backend="flash",
                run_id=handle.job_id,
                trace_id="trace-keep-answer",
            )
            return AgentHarnessResult(
                identity=identity,
                result=AgentResult(
                    answer=real_answer,
                    usage={"input_tokens": 2000, "output_tokens": 1000},
                    finish_reason="stop",
                ),
                context={},
            )

        with (
            patch("app.chat.execute_async_agent_run", side_effect=fake_harness),
            patch(
                "app.automation_runner.charge_llm_result",
                side_effect=InsufficientPointsError("点数不足：需要 2713，余额 474"),
            ),
            patch("app.chat.asyncio.sleep", return_value=None),
        ):
            outcome = await _run_chat_agent_job(
                handle,
                message="查行情",
                symbols=None,
                model="flash",
                persona=None,
                user_id=user_id,
                image_paths=None,
                history=None,
                mode="single",
            )

        self.assertEqual(outcome.payload["answer"], real_answer)
        self.assertFalse(outcome.payload.get("partial"))
        self.assertEqual(
            (outcome.payload.get("agent_run") or {}).get("status"), "completed"
        )
        self.assertEqual(_consume_rows(user_id, handle.job_id), [])

    async def test_partial_without_reported_usage_is_not_charged(self):
        user_id = _new_user()
        handle = self._handle()

        outcome = await self._run_degraded(handle, user_id, None)

        self.assertTrue(outcome.payload["partial"])
        self.assertTrue(outcome.payload["answer"].strip())
        self.assertEqual(_consume_rows(user_id, handle.job_id), [])


class OrphanFinalizeBillingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        init_db()

    def _running_job(self, job_id: str, *, with_chat_job: bool = True) -> int:
        user_id = _new_user()
        session_uuid = str(uuid.uuid4())
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO chat_session "
                "(user_id, session_uuid, job_id, message, symbols, status, name, "
                "is_pinned, is_archived, updated_at) "
                "VALUES (?, ?, ?, ?, NULL, 'running', ?, 0, 0, CURRENT_TIMESTAMP)",
                (
                    user_id,
                    session_uuid,
                    None if with_chat_job else job_id,
                    "会话里的原始提问",
                    "test",
                ),
            )
            if with_chat_job:
                insert_chat_job(
                    conn,
                    session_uuid,
                    job_id,
                    "提问" * 400,
                    "flash",
                    "single",
                    user_id=user_id,
                )
        return user_id

    def test_orphan_complete_answer_is_charged_once_with_job_ref(self):
        job_id = f"myfund-dx-orphan-bill-{uuid.uuid4().hex[:8]}"
        user_id = self._running_job(job_id)
        _write_status(
            job_id,
            "running",
            None,
            extra={
                "answer": "崩溃前已经完整生成的回答。" * 50,
                "events": [],
                "usage": {"input_tokens": 3000, "output_tokens": 1500},
            },
        )

        finalize_orphan_chat_jobs(CHAT_JOB_LOST_ERROR, job_ids=[job_id])
        rows = _consume_rows(user_id, job_id)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["tokens_input"], 3000)
        self.assertEqual(rows[0]["tokens_output"], 1500)

        finalize_orphan_chat_jobs(CHAT_JOB_LOST_ERROR, job_ids=[job_id])
        self.assertEqual(len(_consume_rows(user_id, job_id)), 1)

    def test_orphan_without_usage_falls_back_to_estimate_like_polling_path(self):
        job_id = f"myfund-dx-orphan-est-{uuid.uuid4().hex[:8]}"
        user_id = self._running_job(job_id)
        _write_status(
            job_id,
            "running",
            None,
            extra={"answer": "回答" * 2000, "events": []},
        )

        finalize_orphan_chat_jobs(CHAT_JOB_LOST_ERROR, job_ids=[job_id])
        rows = _consume_rows(user_id, job_id)
        self.assertEqual(len(rows), 1)
        # prompt 800 字 / 4、answer 4000 字 / 4：与轮询端点缺 usage 时的估算一致。
        self.assertEqual(rows[0]["tokens_input"], 200)
        self.assertEqual(rows[0]["tokens_output"], 1000)

    def test_orphan_partial_without_usage_is_not_charged(self):
        job_id = f"myfund-dx-orphan-partial-{uuid.uuid4().hex[:8]}"
        user_id = self._running_job(job_id)
        _write_status(
            job_id,
            "running",
            None,
            extra={"answer": "降级摘要" * 100, "events": [], "partial": True},
        )

        finalize_orphan_chat_jobs(CHAT_JOB_LOST_ERROR, job_ids=[job_id])
        self.assertEqual(_consume_rows(user_id, job_id), [])

    def test_orphan_without_answer_is_not_charged(self):
        job_id = f"myfund-dx-orphan-noans-{uuid.uuid4().hex[:8]}"
        user_id = self._running_job(job_id)
        _write_status(job_id, "running", None, extra={"heartbeat_ts": "old"})

        finalize_orphan_chat_jobs(CHAT_JOB_LOST_ERROR, job_ids=[job_id])
        self.assertEqual(_consume_rows(user_id, job_id), [])

    def test_legacy_session_without_chat_job_row_bills_session_owner(self):
        job_id = f"myfund-dx-orphan-legacy-{uuid.uuid4().hex[:8]}"
        user_id = self._running_job(job_id, with_chat_job=False)
        with get_conn() as conn:
            session_pk = int(
                conn.execute(
                    "SELECT id FROM chat_session WHERE job_id = ?", (job_id,)
                ).fetchone()["id"]
            )
        _write_status(
            job_id,
            "running",
            None,
            extra={"answer": "旧会话的完整回答", "events": []},
        )

        finalize_orphan_chat_jobs(
            CHAT_JOB_LOST_ERROR,
            job_ids=[job_id],
            fallback_session_ids={job_id: session_pk},
        )
        self.assertEqual(len(_consume_rows(user_id, job_id)), 1)


if __name__ == "__main__":
    unittest.main()
