# -*- coding: utf-8 -*-
"""Admin automation statistics, failed-run list, and log endpoints."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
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
from app.creator_observability import record_creator_quality  # noqa: E402
from app.main import app  # noqa: E402
from app.run_workspace import create_run_workspace, write_run_report  # noqa: E402
from app.time_semantics import format_utc_storage  # noqa: E402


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
        cls._seed_creator_quality()

    @classmethod
    def _seed_creator_quality(cls):
        now = datetime.now(ZoneInfo("Asia/Shanghai"))
        record_creator_quality(
            result={
                "ok": True,
                "model": "flash",
                "_creator_quality": {
                    "llm_response_count": 2,
                    "format_failure_count": 2,
                    "final_format_failed": True,
                    "retry_attempted": True,
                },
            },
            draft={
                "dimensions": {
                    "required": [
                        {
                            "question": "任务涉及的关键事实、最新变化与证据边界分别是什么？"
                        }
                    ]
                }
            },
            fallback_hit=True,
            source="build",
            task_id=73,
            user_id=cls.owner_id,
            task_type="W6_SCHEDULED_REPORT",
            request_ref="build:73:fixture:prompt",
            outcome="fallback",
            now=now,
        )
        record_creator_quality(
            result={
                "ok": True,
                "model": "reasoning",
                "_creator_quality": {
                    "llm_response_count": 1,
                    "format_failure_count": 0,
                    "final_format_failed": False,
                    "retry_attempted": False,
                },
            },
            draft={
                "dimensions": {
                    "required": [
                        {"question": "收入增速是否持续改善？"},
                        {"question": "估值是否仍有安全边际？"},
                    ]
                }
            },
            fallback_hit=False,
            source="build",
            task_id=74,
            user_id=cls.other_id,
            task_type="W1_WATCH_TIME",
            request_ref="build:74:fixture:prompt",
            now=now,
        )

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
    def _write_workspace(cls, run_id, user_id, task_id):
        root = create_run_workspace(
            user_id,
            task_id,
            run_id,
            task_definition={
                "name": "盘前成功",
                "task_type": "W6_SCHEDULED_REPORT",
            },
        )
        orch = root / "derived" / "orchestration"
        orch.mkdir(parents=True, exist_ok=True)
        (orch / "plan.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "planning_notes": "盘前摘要计划",
                    "tasks": [
                        {
                            "subtask_id": "r01_t01",
                            "objective": "汇总隔夜行情",
                            "required_dimensions": ["行情"],
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (orch / "round_01_gate.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "round": 1,
                    "pass": True,
                    "usable": True,
                    "recommended_action": "accept",
                    "valid_child_ids": ["child_01"],
                    "terminal_counts": {"success": 1},
                    "unresolved_gaps": [],
                    "conflicts": [],
                    "violations": [],
                    "warnings": [],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (orch / "round_01_verdict.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "round": 1,
                    "action": "accept",
                    "reason": "子任务已覆盖行情摘要",
                    "accepted_child_ids": ["child_01"],
                    "unresolved_gaps": [],
                    "retry_tasks": [],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (orch / "finalization.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "action": "finalize_success",
                    "method": "synthesis",
                    "warning": "",
                    "errors": [],
                    "unresolved_gaps": [],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        child = root / "children" / "round_01" / "child_01"
        (child / "derived").mkdir(parents=True, exist_ok=True)
        (child / "manifest.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "round": 1,
                    "child_id": "child_01",
                    "subtask_id": "r01_t01",
                    "status": "success",
                    "assignment": {
                        "subtask_id": "r01_t01",
                        "objective": "汇总隔夜行情",
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (child / "derived" / "result.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "status": "success",
                    "summary": "隔夜行情平稳",
                    "coverage": {"score": 1.0},
                    "facts": [],
                    "gaps": [],
                    "errors": [],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (child / "derived" / "raw_output.txt").write_text(
            "child raw output ok\n",
            encoding="utf-8",
        )
        write_run_report(root, "# 盘前报告\n\n执行成功。\n")
        return root

    @classmethod
    def _seed_runs(cls):
        now_dt = datetime.now(ZoneInfo("Asia/Shanghai"))
        now = format_utc_storage(now_dt)
        yesterday_dt = now_dt - timedelta(days=1)
        yesterday = format_utc_storage(yesterday_dt)
        cls.today_date = now_dt.strftime("%Y-%m-%d")
        cls.yesterday_date = yesterday_dt.strftime("%Y-%m-%d")
        with get_conn() as conn:
            first = cls._task(conn, "盘前成功", "W6_SCHEDULED_REPORT")
            second = cls._task(conn, "盘前失败", "W6_SCHEDULED_REPORT")
            third = cls._task(conn, "条件执行中", "W3_CONDITION")
            cls.success_task_id = first
            success = conn.execute(
                "INSERT INTO automation_run "
                "(task_id, user_id, task_name, status, trigger, started_at, finished_at) "
                "VALUES (?, ?, ?, 'success', 'schedule', ?, ?)",
                (first, cls.owner_id, "盘前成功", now, now),
            )
            cls.success_run_id = int(success.lastrowid)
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
            hist_success = conn.execute(
                "INSERT INTO automation_run "
                "(task_id, user_id, task_name, status, trigger, started_at, finished_at) "
                "VALUES (?, ?, ?, 'success', 'schedule', ?, ?)",
                (first, cls.owner_id, "昨日盘前成功", yesterday, yesterday),
            )
            cls.yesterday_success_run_id = int(hist_success.lastrowid)
            hist_failed = conn.execute(
                "INSERT INTO automation_run "
                "(task_id, user_id, task_name, status, trigger, started_at, finished_at, error) "
                "VALUES (?, ?, ?, 'failed', 'schedule', ?, ?, ?)",
                (second, cls.owner_id, "昨日盘前失败", yesterday, yesterday, "昨日超时"),
            )
            cls.yesterday_failed_run_id = int(hist_failed.lastrowid)
        cls._write_workspace(cls.success_run_id, cls.owner_id, first)
        with get_conn() as conn:
            conn.execute(
                "UPDATE automation_task SET prompt = ? WHERE id = ?",
                ("生成盘前摘要", first),
            )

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
        quality = body["creator_quality_7d"]
        self.assertEqual(quality["event_count"], 2)
        self.assertEqual(quality["format_failure_rate"], 0.6667)
        self.assertEqual(quality["fallback_hit_rate"], 0.5)
        self.assertEqual(quality["generic_dimension_rate"], 0.5)
        self.assertEqual(quality["avg_required_question_count"], 1.5)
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
        self.assertEqual(filtered["creator_quality_7d"]["event_count"], 1)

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
        quality = body["creator_quality_7d"]
        self.assertEqual(quality["event_count"], 1)
        self.assertEqual(quality["format_failure_rate"], 1.0)
        self.assertEqual(quality["fallback_hit_rate"], 1.0)
        self.assertEqual(quality["generic_dimension_rate"], 1.0)
        self.assertEqual(quality["avg_required_question_count"], 1.0)
        self.assertEqual(len(quality["daily"]), 7)
        self.assertEqual(quality["latest_events"][0]["task_id"], 73)
        self.assertIn("非空 LLM 输出数", quality["definitions"]["format_failure_rate"])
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
        payload["stall_similarity"] = 0.82
        payload["quality_to_outcome"] = False
        payload["news_request_stale_days"] = 1
        payload["wave_profile"]["focused"]["max_waves"] = 4
        payload["validation_contract"]["child_result_limits"]["facts"] = 96
        payload["notify"] = {
            "max_attempts": 6,
            "backoff_seconds": 90,
            "cross_channel_fallback": True,
            "retry_poll_interval_sec": 25,
        }
        saved = self.client.put(
            "/api/admin/automation-config",
            headers=self.admin_headers,
            json=payload,
        )
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["config"]["max_rounds"], 88)
        self.assertEqual(saved.json()["config"]["child_max_rounds"], 14)
        self.assertEqual(saved.json()["config"]["stall_similarity"], 0.82)
        self.assertFalse(saved.json()["config"]["quality_to_outcome"])
        self.assertEqual(saved.json()["config"]["news_request_stale_days"], 1)
        self.assertEqual(
            saved.json()["config"]["wave_profile"]["focused"]["max_waves"], 4
        )
        self.assertEqual(
            saved.json()["config"]["validation_contract"]["child_result_limits"]["facts"],
            96,
        )
        self.assertEqual(saved.json()["config"]["notify"]["max_attempts"], 6)
        self.assertEqual(saved.json()["config"]["notify"]["backoff_seconds"], 90)
        self.assertTrue(saved.json()["config"]["notify"]["cross_channel_fallback"])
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

        payload["cache_discount_percent"] = 50
        payload["notify"]["retry_poll_interval_sec"] = 4
        invalid_notify = self.client.put(
            "/api/admin/automation-config",
            headers=self.admin_headers,
            json=payload,
        )
        self.assertEqual(invalid_notify.status_code, 422)

    def test_stats_slice_historical_date_and_reject_invalid(self):
        invalid = self.client.get(
            "/api/admin/automation-stats?date=yesterday",
            headers=self.admin_headers,
        )
        self.assertEqual(invalid.status_code, 422, invalid.text)

        admin = self.client.get(
            f"/api/admin/automation-stats?date={self.yesterday_date}",
            headers=self.admin_headers,
        )
        self.assertEqual(admin.status_code, 200, admin.text)
        body = admin.json()
        self.assertEqual(body["date"], self.yesterday_date)
        self.assertEqual(body["today_success"], 1)
        self.assertEqual(body["today_failed"], 1)
        self.assertEqual(body["today_running"], 0)
        self.assertEqual(body["task_total"], 4)

        member = self.client.get(
            f"/api/automations/stats?date={self.yesterday_date}",
            headers=self.user_headers,
        )
        self.assertEqual(member.status_code, 200, member.text)
        self.assertEqual(member.json()["today_success"], 1)
        self.assertEqual(member.json()["today_failed"], 1)
        self.assertEqual(member.json()["today_running"], 0)

        today = self.client.get(
            f"/api/automations/stats?date={self.today_date}",
            headers=self.user_headers,
        )
        self.assertEqual(today.status_code, 200, today.text)
        self.assertEqual(today.json()["today_success"], 1)
        self.assertEqual(today.json()["today_failed"], 1)
        self.assertEqual(today.json()["today_running"], 1)

    def test_success_list_is_symmetric_and_date_filtered(self):
        today = self.client.get(
            "/api/automations/runs/success?limit=50",
            headers=self.user_headers,
        )
        self.assertEqual(today.status_code, 200, today.text)
        today_ids = {item["run_id"] for item in today.json()["runs"]}
        self.assertIn(self.success_run_id, today_ids)
        self.assertNotIn(self.yesterday_success_run_id, today_ids)
        self.assertNotIn(self.failed_run_id, today_ids)

        hist = self.client.get(
            f"/api/admin/automation-runs/success?date={self.yesterday_date}&type=W6_SCHEDULED_REPORT",
            headers=self.admin_headers,
        )
        self.assertEqual(hist.status_code, 200, hist.text)
        hist_ids = {item["run_id"] for item in hist.json()["runs"]}
        self.assertEqual(hist_ids, {self.yesterday_success_run_id})
        self.assertEqual(hist.json()["date"], self.yesterday_date)
        self.assertEqual(hist.json()["status"], "success")

        failed_hist = self.client.get(
            f"/api/automations/runs/failed?date={self.yesterday_date}",
            headers=self.user_headers,
        )
        self.assertEqual(failed_hist.status_code, 200, failed_hist.text)
        failed_ids = {item["run_id"] for item in failed_hist.json()["runs"]}
        self.assertEqual(failed_ids, {self.yesterday_failed_run_id})

    def test_run_detail_reads_workspace_and_hides_other_users(self):
        denied = self.client.get(
            f"/api/automations/runs/{self.other_failed_run_id}/detail",
            headers=self.user_headers,
        )
        self.assertEqual(denied.status_code, 404, denied.text)

        admin_other = self.client.get(
            f"/api/admin/automation-runs/{self.other_failed_run_id}/detail",
            headers=self.admin_headers,
        )
        self.assertEqual(admin_other.status_code, 200, admin_other.text)
        self.assertEqual(
            admin_other.json()["run"]["run_id"],
            self.other_failed_run_id,
        )

        detail = self.client.get(
            f"/api/automations/runs/{self.success_run_id}/detail",
            headers=self.user_headers,
        )
        self.assertEqual(detail.status_code, 200, detail.text)
        body = detail.json()
        self.assertEqual(body["run"]["run_id"], self.success_run_id)
        self.assertEqual(body["run"]["status"], "success")
        self.assertTrue(body["workspace"]["exists"])
        self.assertIn("盘前", body["orchestrator"]["input"]["task_prompt"])
        self.assertEqual(
            body["orchestrator"]["input"]["plan"]["planning_notes"],
            "盘前摘要计划",
        )
        self.assertEqual(body["orchestrator"]["output"]["verdict"]["action"], "accept")
        self.assertEqual(
            body["orchestrator"]["output"]["finalization"]["action"],
            "finalize_success",
        )
        self.assertEqual(len(body["children"]), 1)
        child = body["children"][0]
        self.assertEqual(child["assignment"]["objective"], "汇总隔夜行情")
        self.assertEqual(child["result"]["summary"], "隔夜行情平稳")
        self.assertIn("child raw output ok", child["raw_output"])
        self.assertTrue(body["gates"][0]["pass"])
        self.assertTrue(body["report"]["exists"])
        self.assertIn("盘前报告", body["report"]["excerpt"])

    def test_run_file_whitelist_and_cross_user_404(self):
        ok = self.client.get(
            f"/api/automations/runs/{self.success_run_id}/file",
            headers=self.user_headers,
            params={"path": "final/report.md"},
        )
        self.assertEqual(ok.status_code, 200, ok.text)
        self.assertIn("盘前报告", ok.json()["content"])
        self.assertFalse(ok.json()["binary"])

        denied = self.client.get(
            f"/api/automations/runs/{self.success_run_id}/file",
            headers=self.other_headers,
            params={"path": "final/report.md"},
        )
        self.assertEqual(denied.status_code, 404, denied.text)

        other_file = self.client.get(
            f"/api/automations/runs/{self.other_failed_run_id}/file",
            headers=self.user_headers,
            params={"path": "final/report.md"},
        )
        self.assertEqual(other_file.status_code, 404, other_file.text)

        traversal = self.client.get(
            f"/api/admin/automation-runs/{self.success_run_id}/file",
            headers=self.admin_headers,
            params={"path": "../manifest.json"},
        )
        self.assertEqual(traversal.status_code, 400, traversal.text)

        bad_ext = self.client.get(
            f"/api/automations/runs/{self.success_run_id}/file",
            headers=self.user_headers,
            params={"path": "manifest.json"},
        )
        self.assertEqual(bad_ext.status_code, 200, bad_ext.text)


if __name__ == "__main__":
    unittest.main()
