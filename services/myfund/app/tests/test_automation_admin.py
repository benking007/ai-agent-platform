# -*- coding: utf-8 -*-
"""Admin automation statistics, failed-run list, and log endpoints."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
_artifacts = tempfile.mkdtemp(prefix="myfund-auto-admin-art-")
_observability = tempfile.mkdtemp(prefix="myfund-auto-admin-obs-")
_previous = {
    key: os.environ.get(key)
    for key in (
        "DB_ENGINE",
        "DB_PATH",
        "MYFUND_ARTIFACTS_ROOT",
        "MYFUND_OBSERVABILITY_DIR",
        "MYFUND_SCHEDULER_ENABLED",
        "MYFUND_ALLOW_DEV_SECRET",
    )
}
os.environ["DB_ENGINE"] = "sqlite"
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_ARTIFACTS_ROOT"] = _artifacts
os.environ["MYFUND_OBSERVABILITY_DIR"] = _observability
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"
os.environ["MYFUND_ALLOW_DEV_SECRET"] = "1"

from fastapi.testclient import TestClient  # noqa: E402

from app.db import get_conn, init_db  # noqa: E402
from app.main import app  # noqa: E402


def tearDownModule():
    for key, value in _previous.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


class AutomationAdminApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        admin = cls.client.post(
            "/api/auth/register",
            json={"username": "automation_stats_admin", "password": "pass1234"},
        )
        user = cls.client.post(
            "/api/auth/register",
            json={"username": "automation_stats_user", "password": "pass1234"},
        )
        other = cls.client.post(
            "/api/auth/register",
            json={"username": "automation_stats_other", "password": "pass1234"},
        )
        cls.admin_headers = {"Authorization": f"Bearer {admin.json()['token']}"}
        cls.user_headers = {"Authorization": f"Bearer {user.json()['token']}"}
        cls.other_headers = {"Authorization": f"Bearer {other.json()['token']}"}
        cls.owner_id = int(user.json()["id"])
        cls.other_id = int(other.json()["id"])
        with get_conn() as conn:
            conn.execute(
                "UPDATE user SET role = 'admin' WHERE id = ?",
                (admin.json()["id"],),
            )
        cls._seed_runs()

    @classmethod
    def _task(cls, conn, name, task_type, user_id=None):
        cur = conn.execute(
            "INSERT INTO automation_task "
            "(user_id, name, task_type, schedule_type, schedule_value) "
            "VALUES (?, ?, ?, 'daily', '08:30')",
            (user_id or cls.owner_id, name, task_type),
        )
        return int(cur.lastrowid)

    @classmethod
    def _seed_runs(cls):
        now = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M:%S")
        with get_conn() as conn:
            first = cls._task(conn, "盘前成功", "W6_SCHEDULED_REPORT")
            second = cls._task(conn, "盘前失败", "W6_SCHEDULED_REPORT")
            third = cls._task(conn, "条件执行中", "W3_CONDITION")
            conn.execute(
                "INSERT INTO automation_run "
                "(task_id, user_id, task_name, status, trigger, started_at, finished_at) "
                "VALUES (?, ?, ?, 'success', 'schedule', ?, ?)",
                (first, cls.owner_id, "盘前成功", now, now),
            )
            failed = conn.execute(
                "INSERT INTO automation_run "
                "(task_id, user_id, task_name, status, trigger, started_at, finished_at, error) "
                "VALUES (?, ?, ?, 'failed', 'schedule', ?, ?, ?)",
                (second, cls.owner_id, "盘前失败", now, now, "行情接口超时"),
            )
            cls.failed_run_id = int(failed.lastrowid)
            conn.execute(
                "INSERT INTO automation_run "
                "(task_id, user_id, task_name, status, trigger, started_at) "
                "VALUES (?, ?, ?, 'running', 'schedule', ?)",
                (third, cls.owner_id, "条件执行中", now),
            )
            other_task = cls._task(
                conn,
                "他人的失败任务",
                "W1_WATCH_TIME",
                cls.other_id,
            )
            other_failed = conn.execute(
                "INSERT INTO automation_run "
                "(task_id, user_id, task_name, status, trigger, started_at, finished_at, error) "
                "VALUES (?, ?, ?, 'failed', 'schedule', ?, ?, ?)",
                (
                    other_task,
                    cls.other_id,
                    "他人的失败任务",
                    now,
                    now,
                    "他人任务错误",
                ),
            )
            cls.other_failed_run_id = int(other_failed.lastrowid)

    def test_admin_stats_remain_global_and_filter_by_type(self):
        response = self.client.get(
            "/api/admin/automation-stats?date=today",
            headers=self.admin_headers,
        )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["task_total"], 4)
        self.assertEqual(body["today_success"], 1)
        self.assertEqual(body["today_failed"], 2)
        self.assertEqual(body["today_running"], 1)
        grouped = {item["type"]: item for item in body["by_type"]}
        self.assertEqual(grouped["W6_SCHEDULED_REPORT"]["task_total"], 2)
        self.assertEqual(grouped["W1_WATCH_TIME"]["today_failed"], 1)

        filtered = self.client.get(
            "/api/admin/automation-stats?date=today&type=W6_SCHEDULED_REPORT",
            headers=self.admin_headers,
        ).json()
        self.assertEqual(filtered["task_total"], 2)
        self.assertEqual(filtered["today_success"], 1)
        self.assertEqual(filtered["today_failed"], 1)
        self.assertEqual(filtered["today_running"], 0)

    def test_member_stats_only_count_current_users_tasks_and_runs(self):
        response = self.client.get(
            "/api/automations/stats",
            headers=self.user_headers,
        )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["task_total"], 3)
        self.assertEqual(body["today_success"], 1)
        self.assertEqual(body["today_failed"], 1)
        self.assertEqual(body["today_running"], 1)
        self.assertNotIn("W1_WATCH_TIME", {item["type"] for item in body["by_type"]})

        filtered = self.client.get(
            "/api/automations/stats?type=W6_SCHEDULED_REPORT",
            headers=self.user_headers,
        )
        self.assertEqual(filtered.status_code, 200, filtered.text)
        self.assertEqual(filtered.json()["task_total"], 2)
        self.assertEqual(filtered.json()["today_failed"], 1)

    def test_member_failed_list_only_returns_current_users_runs(self):
        response = self.client.get(
            "/api/automations/runs/failed?limit=50",
            headers=self.user_headers,
        )
        self.assertEqual(response.status_code, 200, response.text)
        run_ids = {item["run_id"] for item in response.json()["runs"]}
        self.assertIn(self.failed_run_id, run_ids)
        self.assertNotIn(self.other_failed_run_id, run_ids)

    def test_member_cannot_read_another_users_run_log(self):
        response = self.client.get(
            f"/api/automations/runs/{self.other_failed_run_id}/log",
            headers=self.user_headers,
        )
        self.assertEqual(response.status_code, 404, response.text)

    def test_failed_list_and_log_fall_back_to_db_error(self):
        response = self.client.get(
            "/api/admin/automation-runs/failed?limit=50",
            headers=self.admin_headers,
        )
        self.assertEqual(response.status_code, 200, response.text)
        run = next(
            item
            for item in response.json()["runs"]
            if item["run_id"] == self.failed_run_id
        )
        self.assertEqual(run["task_name"], "盘前失败")
        self.assertEqual(run["type"], "W6_SCHEDULED_REPORT")
        self.assertIn("行情接口超时", run["error"])

        log = self.client.get(
            f"/api/admin/automation-runs/{self.failed_run_id}/log",
            headers=self.admin_headers,
        )
        self.assertEqual(log.status_code, 200, log.text)
        self.assertIn("automation_run.error", log.json()["log"])
        self.assertIn("行情接口超时", log.json()["log"])

    def test_admin_auth_is_reused(self):
        response = self.client.get(
            "/api/admin/automation-stats",
            headers=self.user_headers,
        )
        self.assertEqual(response.status_code, 403)

    def test_config_get_put_records_admin_and_invalidates_cache(self):
        current = self.client.get(
            "/api/admin/automation-config",
            headers=self.admin_headers,
        )
        self.assertEqual(current.status_code, 200, current.text)
        payload = current.json()["config"]
        payload["max_rounds"] = 88
        payload["child_max_rounds"] = 14
        saved = self.client.put(
            "/api/admin/automation-config",
            headers=self.admin_headers,
            json=payload,
        )
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["config"]["max_rounds"], 88)
        self.assertEqual(saved.json()["config"]["child_max_rounds"], 14)
        self.assertEqual(saved.json()["config"]["cache_discount_percent"], 50)
        self.assertEqual(saved.json()["config"]["compress_threshold_chars"], 80_000)
        self.assertEqual(
            saved.json()["config"]["tool_result_file_threshold_chars"], 2_000
        )
        self.assertIsNotNone(saved.json()["updated_by"])
        reread = self.client.get(
            "/api/admin/automation-config",
            headers=self.admin_headers,
        )
        self.assertEqual(reread.json()["config"]["max_rounds"], 88)

        denied = self.client.get(
            "/api/admin/automation-config",
            headers=self.user_headers,
        )
        self.assertEqual(denied.status_code, 403)

        payload["cache_discount_percent"] = 101
        invalid = self.client.put(
            "/api/admin/automation-config",
            headers=self.admin_headers,
            json=payload,
        )
        self.assertEqual(invalid.status_code, 422)


if __name__ == "__main__":
    unittest.main()
