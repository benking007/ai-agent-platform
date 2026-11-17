# -*- coding: utf-8 -*-
"""POST /{task_id}/run 异步受理：202 立即返回 / 409 运行中 / 后台执行。"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
_prev_db = os.environ.get("DB_PATH")
_prev_sched = os.environ.get("MYFUND_SCHEDULER_ENABLED")
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"


def setUpModule():
    os.environ["DB_PATH"] = _db.name
    os.environ["MYFUND_AGIM_ENABLED"] = "0"
    os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"


def tearDownModule():
    if _prev_db is None:
        os.environ.pop("DB_PATH", None)
    else:
        os.environ["DB_PATH"] = _prev_db
    if _prev_sched is None:
        os.environ.pop("MYFUND_SCHEDULER_ENABLED", None)
    else:
        os.environ["MYFUND_SCHEDULER_ENABLED"] = _prev_sched


from fastapi.testclient import TestClient  # noqa: E402

from app import automation_runner as runner
from app import config
from app.db import get_conn, init_db  # noqa: E402
from app.main import app  # noqa: E402
from app.tests import activate_created, post_automation_ready  # noqa: E402


class ManualRunAcceptedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls._cm = TestClient(app)
        cls.client = cls._cm.__enter__()
        a = cls.client.post(
            "/api/auth/register",
            json={"username": "run_async_owner", "password": "pass1234"},
        )
        if a.status_code >= 400:
            a = cls.client.post(
                "/api/auth/login",
                json={"username": "run_async_owner", "password": "pass1234"},
            )
        cls.headers = {"Authorization": f"Bearer {a.json()['token']}"}

    @classmethod
    def tearDownClass(cls):
        cls._cm.__exit__(None, None, None)

    def _create(self, **extra):
        body = {
            "name": extra.pop("name", "异步立即跑"),
            "description": extra.pop("description", "测 202"),
            "task_type": extra.pop("task_type", "W6_SCHEDULED_REPORT"),
            "schedule_type": extra.pop("schedule_type", "daily"),
            "schedule_value": extra.pop("schedule_value", "08:30"),
            "symbols": extra.pop("symbols", ["600519"]),
            "enabled": extra.pop("enabled", True),
        }
        body.update(extra)
        res = post_automation_ready(self.client, self.headers, body)
        self.assertEqual(res.status_code, 201, res.text)
        return activate_created(res.json())

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="automation-cancel-")
        self.addCleanup(temp.cleanup)
        for key, value in (
            ("ARTIFACTS_ROOT", Path(temp.name)),
            ("OBSERVABILITY_DIR", Path(temp.name) / "obs"),
        ):
            p = patch.object(config, key, value)
            p.start()
            self.addCleanup(p.stop)

    def _cancel(self, task_id, **kwargs):
        return self.client.post(
            f"/api/v1/automations/{task_id}/cancel",
            headers=kwargs.get("headers", self.headers),
        )

    def _wait_released(self, task_id):
        deadline = time.monotonic() + 5
        while runner.is_task_running(task_id) and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertFalse(runner.is_task_running(task_id), "run did not release lease")
        with runner._running_lock:
            self.assertNotIn(task_id, runner._run_controls)
            self.assertNotIn(task_id, runner._running)
        with get_conn() as conn:
            task = conn.execute(
                "SELECT exec_lease_until FROM automation_task WHERE id = ?", (task_id,)
            ).fetchone()
            rows = conn.execute(
                "SELECT id, status, error, finished_at FROM automation_run "
                "WHERE task_id = ? ORDER BY id",
                (task_id,),
            ).fetchall()
        self.assertIsNone(task["exec_lease_until"])
        self.assertTrue(rows)
        self.assertTrue(all(row["status"] != "running" for row in rows))
        self.assertTrue(all(row["finished_at"] for row in rows))
        return rows

    def test_cancel_409_when_idle_and_404_for_missing_or_other_owner(self):
        task_id = self._create()["id"]
        res = self._cancel(task_id)
        self.assertEqual(res.status_code, 409, res.text)
        self.assertEqual(res.json()["detail"], "任务未在运行")
        self.assertEqual(self._cancel(999999).status_code, 404)
        other = self.client.post(
            "/api/auth/register",
            json={"username": "cancel_other_owner", "password": "pass1234"},
        )
        headers = {"Authorization": f"Bearer {other.json()['token']}"}
        self.assertTrue(runner.try_acquire_task(task_id))
        try:
            with runner._running_lock:
                event = runner._run_controls[task_id].cancel_event
            res = self._cancel(task_id, headers=headers)
            self.assertEqual(res.status_code, 404, res.text)
            self.assertFalse(event.is_set())
            self.assertEqual(self._cancel(task_id, headers={}).status_code, 401)
        finally:
            runner.release_task(task_id)

    def test_cancel_signals_current_run_repeated_calls_and_rerun(self):
        task_id = self._create(plan_type="once")["id"]
        entered, finish = threading.Event(), threading.Event()
        events = []

        def running(_task_id, _trigger, *, cancel_event, **_kwargs):
            events.append(cancel_event)
            entered.set()
            if not cancel_event.wait(5):
                raise AssertionError("cancel event was never set")
            if not finish.wait(5):
                raise AssertionError("test did not release worker")
            raise asyncio.CancelledError()

        with (
            patch("app.scripts_runner.run_task_with_scripts", side_effect=running),
            patch("app.automation_runner._notify_run_result"),
            patch(
                "app.automation_runner._finalize_running_task_run_safely",
                wraps=runner._finalize_running_task_run_safely,
            ) as finalize,
        ):
            try:
                for index in range(2):
                    entered.clear()
                    finish.clear()
                    res = self.client.post(
                        f"/api/automations/{task_id}/run", headers=self.headers
                    )
                    self.assertEqual(res.status_code, 202, res.text)
                    self.assertTrue(entered.wait(5))
                    self.assertFalse(events[index].is_set())
                    with ThreadPoolExecutor(max_workers=3) as pool:
                        responses = list(
                            pool.map(lambda _: self._cancel(task_id), range(3))
                        )
                    for res in responses:
                        self.assertEqual(res.status_code, 202, res.text)
                        self.assertEqual(res.json()["status"], "cancelling")
                    self.assertTrue(events[index].is_set())
                    alias = self.client.post(
                        f"/api/automations/{task_id}/cancel", headers=self.headers
                    )
                    self.assertEqual(alias.status_code, 202, alias.text)
                    finish.set()
                    rows = self._wait_released(task_id)
                    self.assertEqual(len(rows), index + 1)
                    self.assertEqual(rows[-1]["status"], "failed")
                    self.assertEqual(rows[-1]["error"], "用户终止")
                    self.assertEqual(self._cancel(task_id).status_code, 409)
            finally:
                finish.set()
            self.assertTrue(
                any(
                    call.kwargs.get("error") == "用户终止"
                    for call in finalize.call_args_list
                )
            )
        self.assertIsNot(events[0], events[1])

    def test_cancel_interrupts_awaiting_phase_and_revokes_fence(self):
        task_id = self._create()["id"]
        entered, stopped = threading.Event(), threading.Event()
        context = {}

        async def waiting(_ctx):
            entered.set()
            try:
                await asyncio.sleep(30)
            finally:
                stopped.set()

        def running(_task_id, _trigger, *, cancel_event, **_kwargs):
            context["_cancel_event"] = cancel_event
            return runner._run_async_sync_with_timeout(
                waiting, context=context, timeout_sec=60, role_key="cancel-test"
            )

        with (
            patch("app.scripts_runner.run_task_with_scripts", side_effect=running),
            patch("app.automation_runner._notify_run_result"),
        ):
            res = self.client.post(
                f"/api/automations/{task_id}/run", headers=self.headers
            )
            self.assertEqual(res.status_code, 202, res.text)
            self.assertTrue(entered.wait(5))
            self.assertEqual(self._cancel(task_id).status_code, 202)
            self.assertTrue(
                stopped.wait(2), "in-flight async phase was not interrupted"
            )
            rows = self._wait_released(task_id)
            self.assertEqual(rows[-1]["error"], "用户终止")
            self.assertFalse(context["_run_fence"].is_set())

    def test_cancel_before_run_insert_and_exception_cleanup(self):
        task_id = self._create()["id"]
        entered, proceed = threading.Event(), threading.Event()
        original = runner._load_task

        def blocked_load(tid):
            entered.set()
            if not proceed.wait(5):
                raise AssertionError("test did not release task load")
            return original(tid)

        with (
            patch("app.automation_runner._load_task", side_effect=blocked_load),
            patch("app.scripts_runner.run_task_with_scripts") as pipeline,
            patch("app.automation_runner._notify_run_result"),
        ):
            try:
                res = self.client.post(
                    f"/api/automations/{task_id}/run", headers=self.headers
                )
                self.assertEqual(res.status_code, 202, res.text)
                self.assertTrue(entered.wait(5))
                self.assertEqual(self._cancel(task_id).status_code, 202)
            finally:
                proceed.set()
            rows = self._wait_released(task_id)
            self.assertEqual(rows[-1]["error"], "用户终止")
            pipeline.assert_not_called()
        with (
            patch(
                "app.scripts_runner.run_task_with_scripts",
                side_effect=RuntimeError("boom"),
            ),
            patch("app.automation_runner._notify_run_result"),
        ):
            result = runner.run_automation_task(task_id, "manual")
        self.assertEqual(result["status"], "failed")
        self.assertIn("boom", self._wait_released(task_id)[-1]["error"])

    def test_cancel_during_finalization_is_409_and_preserves_terminal(self):
        task_id = self._create()["id"]
        entered, proceed = threading.Event(), threading.Event()
        original = runner._finalize_run

        def blocked_finalize(**kwargs):
            entered.set()
            if not proceed.wait(5):
                raise AssertionError("test did not release finalization")
            return original(**kwargs)

        with (
            patch(
                "app.scripts_runner.run_task_with_scripts",
                side_effect=RuntimeError("finished"),
            ),
            patch("app.automation_runner._finalize_run", side_effect=blocked_finalize),
            patch("app.automation_runner._notify_run_result"),
        ):
            try:
                res = self.client.post(
                    f"/api/automations/{task_id}/run", headers=self.headers
                )
                self.assertEqual(res.status_code, 202, res.text)
                self.assertTrue(entered.wait(5))
                self.assertEqual(self._cancel(task_id).status_code, 409)
            finally:
                proceed.set()
            self.assertIn("finished", self._wait_released(task_id)[-1]["error"])

    def test_cancel_remote_lease_does_not_claim_signal_delivered(self):
        task_id = self._create()["id"]
        self.assertTrue(runner._try_db_lease(task_id))
        try:
            res = self._cancel(task_id)
            self.assertEqual(res.status_code, 503, res.text)
            self.assertIn("其他进程", res.json()["detail"])
        finally:
            runner._release_db_lease(task_id)

    def test_cancel_finalization_survives_running_row_lookup_disconnect(self):
        task_id = self._create()["id"]
        task = runner._load_task(task_id)
        run_id = runner._insert_run(
            task_id=task_id,
            user_id=task["user_id"],
            status="running",
            trigger="manual",
            started_at=runner._now_text(),
            finished_at=None,
            output_path=None,
            output_name=None,
            error=None,
        )
        original = runner.get_conn
        failed = False

        def fail_once():
            nonlocal failed
            if not failed:
                failed = True
                raise OSError("lookup disconnected")
            return original()

        with patch("app.automation_runner.get_conn", side_effect=fail_once):
            result = runner._finalize_running_task_run_safely(
                task_id,
                run_id=run_id,
                error="用户终止",
                trigger="manual",
                fallback_user_id=task["user_id"],
                stage_failed="user_cancel",
            )
        self.assertEqual(result, run_id)
        rows = self._wait_released(task_id)
        self.assertEqual(rows[-1]["status"], "failed")
        self.assertEqual(rows[-1]["error"], "用户终止")

    def test_workflow_cancel_interrupts_real_runtime_llm_and_allows_rerun(self):
        created = self._create(
            task_type="workflow",
            source="workflow",
            params={
                "workflow": {
                    "version": 1,
                    "mode": "workflow",
                    "nodes": [
                        {"id": "p", "type": "prompt", "data": {"text": "分析市场"}},
                        {"id": "o", "type": "output", "data": {"format": "markdown"}},
                    ],
                    "edges": [{"id": "e", "source": "p", "target": "o"}],
                }
            },
        )
        task_id = created["id"]
        entered, stopped = threading.Event(), threading.Event()

        async def slow_llm(*_args, **_kwargs):
            entered.set()
            try:
                await asyncio.sleep(30)
            finally:
                stopped.set()

        with (
            patch("app.agent_runtime.chat_completion", side_effect=slow_llm),
            patch(
                "app.automation_runner.resolve_automation_backend", return_value="flash"
            ),
            patch("app.automation_runner._notify_run_result"),
        ):
            res = self.client.post(
                f"/api/automations/{task_id}/run", headers=self.headers
            )
            self.assertEqual(res.status_code, 202, res.text)
            self.assertTrue(entered.wait(5), "workflow did not reach LLM")
            self.assertEqual(self._cancel(task_id).status_code, 202)
            self.assertTrue(stopped.wait(2), "LLM coroutine was not cancelled")
            rows = self._wait_released(task_id)
            self.assertEqual(rows[-1]["status"], "failed")
            self.assertEqual(rows[-1]["error"], "用户终止")
        from app.agent_types import AgentResult

        with (
            patch(
                "app.workflow.harness.run_agent_sync",
                return_value=AgentResult(
                    answer="# 市场结论\n\n市场温和上涨，仍需关注波动。",
                    finish_reason="stop",
                ),
            ),
            patch("app.automation_runner._notify_run_result"),
            patch("app.automation_runner.charge_automation_run"),
            patch("app.points.get_balance", return_value=1000),
        ):
            result = runner.run_automation_task(task_id, "manual")
        self.assertEqual(result["status"], "completed", result)
        self.assertEqual(self._wait_released(task_id)[-1]["status"], "success")

    def test_run_returns_202_immediately_and_calls_runner(self):
        created = self._create(name="202受理")
        finished = threading.Event()

        def slow_run(task_id, trigger, *_args):
            time.sleep(0.25)
            finished.set()
            return {"run_id": 1, "status": "success", "output_name": "x.md"}

        with patch(
            "app.automation_runner.run_automation_task", side_effect=slow_run
        ) as mock_run:
            t0 = time.monotonic()
            res = self.client.post(
                f"/api/automations/{created['id']}/run", headers=self.headers
            )
            elapsed = time.monotonic() - t0
            self.assertEqual(res.status_code, 202, res.text)
            self.assertLess(elapsed, 5.0, f"endpoint blocked {elapsed:.3f}s")
            body = res.json()
            self.assertEqual(body["status"], "running")
            self.assertIn("开始执行", body["message"])
            self.assertTrue(finished.wait(3.0), "background runner did not finish")
            mock_run.assert_called()
            args, _kwargs = mock_run.call_args
            self.assertEqual(args[0], created["id"])
            self.assertEqual(args[1], "manual")

    def test_run_409_when_already_running_skips_runner(self):
        created = self._create(name="409运行中")
        with (
            patch("app.automation_runner.is_task_running", return_value=True),
            patch("app.automation_runner.run_automation_task") as mock_run,
        ):
            res = self.client.post(
                f"/api/automations/{created['id']}/run", headers=self.headers
            )
            self.assertEqual(res.status_code, 409, res.text)
            self.assertEqual(res.json()["detail"], "任务正在运行中")
            mock_run.assert_not_called()

    def test_cancelled_background_run_invokes_running_row_finalizer(self):
        created = self._create(name="取消收口")
        finalized = threading.Event()

        def cancelled_run(_task_id, _trigger, *_args):
            raise asyncio.CancelledError()

        def finalize_running(*_args, **_kwargs):
            finalized.set()

        with (
            patch(
                "app.automation_runner.run_automation_task", side_effect=cancelled_run
            ),
            patch(
                "app.automation_runner._finalize_running_task_run_safely",
                side_effect=finalize_running,
            ) as finalize,
        ):
            res = self.client.post(
                f"/api/automations/{created['id']}/run", headers=self.headers
            )
            self.assertEqual(res.status_code, 202, res.text)
            self.assertTrue(finalized.wait(3.0))

        self.assertEqual(finalize.call_args.args, (created["id"],))
        self.assertEqual(finalize.call_args.kwargs["trigger"], "manual")
        self.assertEqual(finalize.call_args.kwargs["stage_failed"], "manual_background")
        self.assertIn("执行取消", finalize.call_args.kwargs["error"])

    def test_run_404_unknown_task(self):
        res = self.client.post("/api/automations/999999/run", headers=self.headers)
        self.assertEqual(res.status_code, 404, res.text)


if __name__ == "__main__":
    unittest.main()
