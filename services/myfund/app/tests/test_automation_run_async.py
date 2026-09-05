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

from app.db import init_db  # noqa: E402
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
        with patch("app.automation_runner.is_task_running", return_value=True), patch(
            "app.automation_runner.run_automation_task"
        ) as mock_run:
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

        with patch(
            "app.automation_runner.run_automation_task", side_effect=cancelled_run
        ), patch(
            "app.automation_runner._finalize_running_task_run_safely",
            side_effect=finalize_running,
        ) as finalize:
            res = self.client.post(
                f"/api/automations/{created['id']}/run", headers=self.headers
            )
            self.assertEqual(res.status_code, 202, res.text)
            self.assertTrue(finalized.wait(3.0))

        self.assertEqual(finalize.call_args.args, (created["id"],))
        self.assertEqual(finalize.call_args.kwargs["trigger"], "manual")
        self.assertEqual(
            finalize.call_args.kwargs["stage_failed"], "manual_background"
        )
        self.assertIn("执行取消", finalize.call_args.kwargs["error"])

    def test_run_404_unknown_task(self):
        res = self.client.post("/api/automations/999999/run", headers=self.headers)
        self.assertEqual(res.status_code, 404, res.text)


if __name__ == "__main__":
    unittest.main()
