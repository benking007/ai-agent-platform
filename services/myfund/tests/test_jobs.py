# -*- coding: utf-8 -*-
"""app.jobs 单元测试：spawn / status / tail / 落盘 / stop。"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_tmpdir = tempfile.mkdtemp(prefix="myfund-jobs-")
_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ["MYFUND_JOB_DATA_DIR"] = _tmpdir
os.environ["DB_PATH"] = _db.name
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from app import config
from app.jobs import (
    JobError,
    JobHandle,
    JobOutcome,
    job_status,
    job_stop,
    job_tail,
    spawn_coro_job,
    spawn_job,
)

config.MYFUND_JOB_DATA_DIR = Path(_tmpdir)


class TestJobs(unittest.IsolatedAsyncioTestCase):
    async def test_spawn_sleep_status_tail_and_persist(self):
        job_id = "unit-sleep-1"
        handle = spawn_job(job_id, ["sleep", "1"])
        self.assertIsInstance(handle, JobHandle)
        running = await job_status(job_id)
        self.assertEqual(running["status"], "running")
        self.assertTrue(running["log_path"])
        if handle.task is not None:
            await asyncio.wait_for(handle.task, timeout=5)
        done = await job_status(job_id)
        self.assertEqual(done["status"], "done")
        self.assertEqual(done["exit_code"], 0)
        disk = json.loads(Path(done["log_path"]).parent.joinpath("status.json").read_text())
        self.assertEqual(disk["status"], "done")
        self.assertEqual(disk["exit_code"], 0)
        tail = job_tail(job_id, n=20)
        self.assertIn("[jobs] start sleep 1", tail)
        self.assertIn("[jobs] exit 0", tail)

    async def test_nonzero_exit_marks_failed(self):
        job_id = "unit-fail-1"
        handle = spawn_job(job_id, ["bash", "-c", "exit 7"])
        if handle.task is not None:
            await asyncio.wait_for(handle.task, timeout=5)
        st = await job_status(job_id)
        self.assertEqual(st["status"], "failed")
        self.assertEqual(st["exit_code"], 7)

    async def test_stop_running_job(self):
        job_id = "unit-stop-1"
        handle = spawn_job(job_id, ["sleep", "30"])
        running = await job_status(job_id)
        self.assertEqual(running["status"], "running")
        stopped = await job_stop(job_id)
        self.assertTrue(stopped)
        if handle.task is not None:
            await asyncio.wait_for(handle.task, timeout=5)
        st = await job_status(job_id)
        self.assertEqual(st["status"], "stopped")
        self.assertIsNotNone(st["exit_code"])
        self.assertNotEqual(st["exit_code"], 0)

    async def test_not_found_and_invalid_id(self):
        st = await job_status("no-such-job")
        self.assertEqual(st["status"], "not_found")
        self.assertIsNone(st["exit_code"])
        self.assertEqual(job_tail("no-such-job"), "")
        self.assertFalse(await job_stop("no-such-job"))
        with self.assertRaises(JobError):
            spawn_job("../etc", ["true"])
        with self.assertRaises(JobError):
            spawn_job("ok", [])

    async def test_spawn_coro_job_writes_events_and_status(self):
        job_id = "unit-coro-1"

        async def factory(handle):
            from app.jobs import _append_log

            _append_log(handle.log_path, '[event] {"kind":"tool","text":"行情"}')
            _append_log(
                handle.log_path,
                json.dumps({"ok": True, "answer": "ok"}, ensure_ascii=False),
            )
            return 0

        handle = spawn_coro_job(job_id, factory)
        self.assertIsInstance(handle, JobHandle)
        running = await job_status(job_id)
        self.assertEqual(running["status"], "running")
        if handle.task is not None:
            await asyncio.wait_for(handle.task, timeout=5)
        done = await job_status(job_id)
        self.assertEqual(done["status"], "done")
        self.assertEqual(done["exit_code"], 0)
        tail = job_tail(job_id, n=20)
        self.assertIn("[jobs] start coro", tail)
        self.assertIn("[event]", tail)
        self.assertIn("[jobs] exit 0", tail)

    async def test_running_coro_status_exposes_structured_events(self):
        job_id = "unit-coro-live-events"
        ready = asyncio.Event()
        release = asyncio.Event()

        async def factory(handle):
            handle.events.append(
                {"seq": 1, "kind": "todo", "text": "计划", "items": ["A", "B"]}
            )
            ready.set()
            await release.wait()
            return 0

        handle = spawn_coro_job(job_id, factory)
        await asyncio.wait_for(ready.wait(), timeout=2)
        running = await job_status(job_id)
        self.assertEqual(running["status"], "running")
        self.assertEqual(running["events"][0]["kind"], "todo")
        self.assertEqual(running["events"][0]["items"], ["A", "B"])
        release.set()
        if handle.task is not None:
            await asyncio.wait_for(handle.task, timeout=5)

    async def test_spawn_coro_job_persists_complete_structured_terminal_payload(self):
        job_id = "unit-coro-structured"
        long_answer = "终态正文-" + ("答" * 20_000)

        async def factory(_handle):
            return JobOutcome(
                exit_code=1,
                payload={
                    "ok": False,
                    "answer": long_answer,
                    "error": "LLMError 400: reasoning_content missing",
                    "finish_reason": "error",
                    "usage": {"total_tokens": 23},
                    "tool_calls": ["etf_daily"],
                },
            )

        handle = spawn_coro_job(job_id, factory)
        if handle.task is not None:
            await asyncio.wait_for(handle.task, timeout=5)

        failed = await job_status(job_id)
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["answer"], long_answer)
        self.assertEqual(failed["error"], "LLMError 400: reasoning_content missing")
        self.assertEqual(failed["finish_reason"], "error")
        self.assertEqual(failed["usage"], {"total_tokens": 23})
        self.assertEqual(failed["tool_calls"], ["etf_daily"])
        disk = json.loads(handle.status_path.read_text(encoding="utf-8"))
        self.assertEqual(disk["answer"], long_answer)


if __name__ == "__main__":
    unittest.main()
