# -*- coding: utf-8 -*-
"""异步创建：201 building + 后台 build + 409 防护 + 状态机。"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
_tasks = tempfile.mkdtemp(prefix="myfund-async-build-tasks-")
_prev_db = os.environ.get("DB_PATH")
_prev_sched = os.environ.get("MYFUND_SCHEDULER_ENABLED")
_prev_tasks = os.environ.get("MYFUND_TASKS_ROOT")
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_TASKS_ROOT"] = _tasks
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"


def setUpModule():
    os.environ["DB_PATH"] = _db.name
    os.environ["MYFUND_TASKS_ROOT"] = _tasks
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
    if _prev_tasks is None:
        os.environ.pop("MYFUND_TASKS_ROOT", None)
    else:
        os.environ["MYFUND_TASKS_ROOT"] = _prev_tasks
    shutil.rmtree(_tasks, ignore_errors=True)


from fastapi.testclient import TestClient  # noqa: E402

from app.build_service import run_build, submit_build  # noqa: E402
from app.db import _migrate_automation_runtime, init_db  # noqa: E402
from app.main import app  # noqa: E402


class AsyncBuildApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls._cm = TestClient(app)
        cls.client = cls._cm.__enter__()
        a = cls.client.post(
            "/api/auth/register",
            json={"username": "async_build_owner", "password": "pass1234"},
        )
        if a.status_code >= 400:
            a = cls.client.post(
                "/api/auth/login",
                json={"username": "async_build_owner", "password": "pass1234"},
            )
        cls.headers = {"Authorization": f"Bearer {a.json()['token']}"}

    @classmethod
    def tearDownClass(cls):
        cls._cm.__exit__(None, None, None)

    def setUp(self):
        import app.build_service as bs

        with bs._lock:
            bs._started.clear()

    def _create_payload(self, **extra):
        body = {
            "name": extra.pop("name", "异步创建"),
            "description": extra.pop("description", "后台构建"),
            "task_type": extra.pop("task_type", "W6_SCHEDULED_REPORT"),
            "schedule_type": extra.pop("schedule_type", "daily"),
            "schedule_value": extra.pop("schedule_value", "08:30"),
            "symbols": extra.pop("symbols", ["600519"]),
            "enabled": extra.pop("enabled", True),
        }
        body.update(extra)
        return body

    def _create_building(self, **extra):
        with patch("app.build_service.submit_build"):
            res = self.client.post(
                "/api/automations",
                headers=self.headers,
                json=self._create_payload(**extra),
            )
        self.assertEqual(res.status_code, 201, res.text)
        return res.json()

    def test_create_returns_201_building_without_generate(self):
        with patch("app.automation_creator.generate_task_prompt") as mock_gen, patch(
            "app.build_service.submit_build"
        ) as mock_submit:
            res = self.client.post(
                "/api/automations",
                headers=self.headers,
                json=self._create_payload(name="无prompt创建"),
            )
        self.assertEqual(res.status_code, 201, res.text)
        body = res.json()
        self.assertIn("id", body)
        self.assertEqual(body["status"], "building")
        mock_gen.assert_not_called()
        mock_submit.assert_called_once_with(body["id"])

    def test_building_conflicts_and_list_contains_task(self):
        created = self._create_building(name="构建中冲突")
        tid = created["id"]
        self.assertEqual(created["status"], "building")

        patched = self.client.patch(
            f"/api/automations/{tid}",
            headers=self.headers,
            json={"name": "改名"},
        )
        self.assertEqual(patched.status_code, 409, patched.text)
        self.assertIn("构建中", patched.json()["detail"])

        deleted = self.client.delete(f"/api/automations/{tid}", headers=self.headers)
        self.assertEqual(deleted.status_code, 409, deleted.text)
        self.assertIn("构建中", deleted.json()["detail"])

        ran = self.client.post(f"/api/automations/{tid}/run", headers=self.headers)
        self.assertEqual(ran.status_code, 409, ran.text)
        self.assertIn("构建中", ran.json()["detail"])

        detail = self.client.get(f"/api/automations/{tid}", headers=self.headers)
        self.assertEqual(detail.status_code, 409, detail.text)
        self.assertIn("构建中", detail.json()["detail"])

        listed = self.client.get("/api/automations", headers=self.headers)
        self.assertEqual(listed.status_code, 200)
        found = next(r for r in listed.json() if r["id"] == tid)
        self.assertEqual(found["status"], "building")
        self.assertEqual(found["name"], "构建中冲突")

    def test_run_build_success_writes_prompt_and_active(self):
        created = self._create_building(name="构建成功", prompt="")

        def fake_gen(task_row):
            self.assertEqual(int(task_row["id"]), created["id"])
            return "## 目标\n后台生成\n## 任务内容\nx\n## 自检方式\ny\n## 输出约束\nz"

        def fake_plan(task_row):
            return {"planned": True}

        with patch(
            "app.build_service._load_planner",
            return_value=(fake_gen, fake_plan),
        ):
            run_build(created["id"])

        listed = self.client.get("/api/automations", headers=self.headers)
        found = next(r for r in listed.json() if r["id"] == created["id"])
        self.assertEqual(found["status"], "active")
        self.assertIn("后台生成", found["prompt"])

        detail = self.client.get(
            f"/api/automations/{created['id']}", headers=self.headers
        )
        self.assertEqual(detail.status_code, 200, detail.text)
        self.assertEqual(detail.json()["status"], "active")

    def test_run_build_persists_creator_metadata_beside_markdown(self):
        from app.automation_creator import fallback_task_draft

        created = self._create_building(name="双层提示词与元数据", prompt="")
        draft = fallback_task_draft(
            {
                "name": "双层提示词与元数据",
                "description": "回答趋势是否转强",
                "task_type": "W6_SCHEDULED_REPORT",
                "required_dimensions": ["趋势是否转强"],
                "schedule_type": "daily",
                "schedule_value": "09:30",
            }
        )
        prompt = "## 执行指引\n\n判断趋势。\n\n## 汇报指引\n\n用趋势卡片。"
        seen = {}

        def fake_gen(_task, **_kwargs):
            return {"prompt": prompt, "task_draft": draft}

        def fake_plan(task_row):
            seen.update(task_row)
            return {"planned": True}

        with patch(
            "app.build_service._load_planner",
            return_value=(fake_gen, fake_plan),
        ):
            run_build(created["id"])

        found = self.client.get(
            f"/api/automations/{created['id']}", headers=self.headers
        ).json()
        self.assertEqual(found["prompt"], prompt)
        self.assertEqual(found["definition"]["creator_task_draft"]["contract"], "TaskDraft")
        self.assertTrue(found["definition"]["required_dimensions"])
        self.assertEqual(seen["prompt"], prompt)
        self.assertEqual(seen["creator_task_draft"]["contract"], "TaskDraft")

    def test_inferred_symbols_wait_for_confirmation_then_enable_quote_prefetch(self):
        from app.automation_creator import fallback_task_draft
        from app.build_planner import plan_task_package

        created = self._create_building(
            name="金银新闻推断标的",
            description="收集第一手关于金银的新闻",
            task_type="W6_SCHEDULED_REPORT",
            symbols=[],
            prompt="",
        )
        draft = fallback_task_draft(
            {
                "name": "金银新闻推断标的",
                "description": "收集第一手关于金银的新闻",
                "task_type": "W6_SCHEDULED_REPORT",
                "schedule_type": "daily",
                "schedule_value": "08:30",
            }
        )
        draft["universe"]["symbols"] = {
            "value": ["518880", "XAUSSA"],
            "source": "inferred",
            "confidence": 0.9,
        }
        draft["unresolved"] = [
            item
            for item in draft["unresolved"]
            if item.get("field") != "universe.symbols"
        ]

        def fake_gen(_task, **_kwargs):
            return {"prompt": "## 执行指引\n金银新闻", "task_draft": draft}

        with patch(
            "app.build_service._load_planner",
            return_value=(fake_gen, plan_task_package),
        ), patch(
            "app.build_planner._extract_params_and_data_plan",
            return_value=({}, None),
        ):
            run_build(created["id"])

        before = self.client.get(
            f"/api/automations/{created['id']}", headers=self.headers
        ).json()
        self.assertEqual(before["symbols"], [])
        self.assertEqual(
            before["creator_inferred_symbols"]["status"], "pending_confirmation"
        )
        self.assertEqual(
            before["creator_inferred_symbols"]["pending_symbols"],
            ["518880", "XAUSSA"],
        )
        self.assertFalse(
            any(
                item.get("field") == "universe.symbols"
                for item in before["creator_unresolved"]
            )
        )
        package_path = Path(_tasks) / str(created["id"]) / "task.json"
        package_before = json.loads(package_path.read_text(encoding="utf-8"))
        self.assertEqual(package_before["data_plan"]["quotes"]["symbols"], [])

        confirmed = self.client.post(
            f"/api/automations/{created['id']}/confirm-inferred-symbols",
            headers=self.headers,
            json={},
        )
        self.assertEqual(confirmed.status_code, 200, confirmed.text)
        body = confirmed.json()
        self.assertEqual(body["symbols"], ["518880", "XAUSSA"])
        self.assertEqual(body["creator_inferred_symbols"]["status"], "confirmed")
        self.assertEqual(
            body["data_plan"]["quotes"]["symbols"], ["518880", "XAUSSA"]
        )
        self.assertTrue(body["data_plan"]["news"])
        package_after = json.loads(package_path.read_text(encoding="utf-8"))
        self.assertEqual(
            package_after["data_plan"]["quotes"]["symbols"],
            ["518880", "XAUSSA"],
        )

    def test_run_build_regenerates_once_after_plan_lint_failure(self):
        from app.automation_creator import fallback_task_draft

        created = self._create_building(
            name="质量重生成",
            description="跟踪茅台盈利变化",
        )
        invalid = fallback_task_draft(
            {
                "description": "跟踪茅台盈利变化",
                "task_type": "W6_SCHEDULED_REPORT",
                "symbols": ["600519"],
                "schedule_type": "daily",
                "schedule_value": "08:30",
            }
        )
        invalid["dimensions"]["required"] = [
            {
                "question": "关于『跟踪茅台盈利变化』，当前证据支持的核心结论是什么？",
                "source": "inferred",
                "confidence": 0.7,
            }
        ]
        valid = json.loads(json.dumps(invalid, ensure_ascii=False))
        valid["dimensions"]["required"] = [
            {
                "question": "最新盈利预测及其变动依据是什么？",
                "source": "inferred",
                "confidence": 0.8,
            }
        ]
        generated = [
            {"prompt": "first invalid", "task_draft": invalid},
            {"prompt": "second valid", "task_draft": valid},
        ]

        def fake_gen(_task, **_kwargs):
            return generated.pop(0)

        with patch(
            "app.build_service._load_planner",
            return_value=(fake_gen, lambda _task: {"planned": True}),
        ):
            run_build(created["id"])

        found = self.client.get(
            f"/api/automations/{created['id']}", headers=self.headers
        ).json()
        self.assertEqual(found["status"], "active")
        self.assertEqual(found["prompt"], "second valid")
        self.assertEqual(generated, [])

    def test_run_build_regenerates_up_to_three_attempts(self):
        from app.automation_creator import fallback_task_draft
        from app.build_service import PLAN_LINT_GENERATE_ATTEMPTS

        created = self._create_building(
            name="第三次质量重生成",
            description="跟踪茅台盈利变化",
        )
        invalid = fallback_task_draft(
            {
                "description": "跟踪茅台盈利变化",
                "task_type": "W6_SCHEDULED_REPORT",
                "symbols": ["600519"],
                "schedule_type": "daily",
                "schedule_value": "08:30",
            }
        )
        invalid["dimensions"]["required"] = [
            {
                "question": "关于『跟踪茅台盈利变化』，当前证据支持的核心结论是什么？",
                "source": "inferred",
                "confidence": 0.7,
            }
        ]
        valid = json.loads(json.dumps(invalid, ensure_ascii=False))
        valid["dimensions"]["required"] = [
            {
                "question": "最新盈利预测及其变动依据是什么？",
                "source": "inferred",
                "confidence": 0.8,
            }
        ]
        generated = [
            {"prompt": "first invalid", "task_draft": invalid},
            {"prompt": "second invalid", "task_draft": invalid},
            {"prompt": "third valid", "task_draft": valid},
        ]

        def fake_gen(_task, **_kwargs):
            return generated.pop(0)

        with patch(
            "app.build_service._load_planner",
            return_value=(fake_gen, lambda _task: {"planned": True}),
        ):
            run_build(created["id"])

        found = self.client.get(
            f"/api/automations/{created['id']}", headers=self.headers
        ).json()
        self.assertEqual(found["status"], "active")
        self.assertEqual(found["prompt"], "third valid")
        self.assertEqual(generated, [])
        self.assertEqual(PLAN_LINT_GENERATE_ATTEMPTS, 3)

    def test_run_build_uses_local_fallback_after_last_lint_failure(self):
        from app.automation_creator import fallback_task_draft

        created = self._create_building(
            name="本地模板兜底",
            description="跟踪茅台盈利变化",
        )
        invalid = fallback_task_draft(
            {
                "description": "跟踪茅台盈利变化",
                "task_type": "W6_SCHEDULED_REPORT",
                "symbols": ["600519"],
                "schedule_type": "daily",
                "schedule_value": "08:30",
            }
        )
        invalid["dimensions"]["required"] = [
            {
                "question": "关于『跟踪茅台盈利变化』，当前证据支持的核心结论是什么？",
                "source": "inferred",
                "confidence": 0.7,
            }
        ]
        generate_calls = []

        def fake_gen(_task, **_kwargs):
            generate_calls.append(1)
            return {"prompt": "still invalid", "task_draft": invalid}

        with patch(
            "app.build_service._load_planner",
            return_value=(fake_gen, lambda _task: {"planned": True}),
        ):
            run_build(created["id"])

        found = self.client.get(
            f"/api/automations/{created['id']}", headers=self.headers
        ).json()
        self.assertEqual(found["status"], "active")
        self.assertEqual(len(generate_calls), 3)
        self.assertNotEqual(found["prompt"], "still invalid")

    def test_run_build_blocking_unresolved_fails_with_visible_reason(self):
        from app.automation_creator import fallback_task_draft

        created = self._create_building(
            name="阻断任务",
            description="跟踪茅台盈利变化",
        )
        draft = fallback_task_draft(
            {
                "description": "跟踪茅台盈利变化",
                "task_type": "W6_SCHEDULED_REPORT",
                "symbols": ["600519"],
                "schedule_type": "daily",
                "schedule_value": "08:30",
                "required_dimensions": ["最新盈利预测及其变动依据是什么？"],
            }
        )
        draft["unresolved"].insert(
            0,
            {"field": "$", "reason": "creator JSON 格式错误", "blocking": True},
        )
        generate_calls = []
        plan_calls = []

        def fake_gen(_task, **_kwargs):
            generate_calls.append(1)
            return {"prompt": "invalid", "task_draft": draft}

        def fake_plan(_task):
            plan_calls.append(1)
            return {"planned": True}

        def fake_fallback(task):
            return (
                "invalid",
                draft,
                {**task, "prompt": "invalid", "creator_task_draft": draft},
                None,
            )

        with patch(
            "app.build_service._load_planner",
            return_value=(fake_gen, fake_plan),
        ), patch(
            "app.build_service._local_fallback_bundle",
            side_effect=fake_fallback,
        ), patch(
            "app.notify.send_notification",
            return_value={"ok": True, "sent": []},
        ) as mock_send:
            run_build(created["id"])

        found = next(
            item
            for item in self.client.get("/api/automations", headers=self.headers).json()
            if item["id"] == created["id"]
        )
        self.assertEqual(found["status"], "failed")
        self.assertIn("任务契约质量检查失败", found["rejected_reason"])
        self.assertIn("blocking", found["rejected_reason"])
        self.assertEqual(len(generate_calls), 3)
        self.assertEqual(plan_calls, [])
        mock_send.assert_called()
        self.assertEqual(mock_send.call_args[0][1], "run_failed")
        self.assertIn("【失败】", mock_send.call_args[0][2]["title"])
        self.assertIn("任务创建失败", mock_send.call_args[0][2]["body"])

    def test_run_build_generate_error_marks_failed(self):
        created = self._create_building(name="构建失败")

        def boom(task_row):
            raise RuntimeError("planner boom")

        with patch(
            "app.build_service._load_planner",
            return_value=(boom, lambda row: None),
        ):
            run_build(created["id"])

        listed = self.client.get("/api/automations", headers=self.headers)
        found = next(r for r in listed.json() if r["id"] == created["id"])
        self.assertEqual(found["status"], "failed")
        self.assertIn("planner boom", found.get("rejected_reason") or "")

    def test_run_build_plan_failure_marks_failed(self):
        created = self._create_building(name="规划失败应失败")

        def fake_gen(task_row):
            return "## 目标\n不应激活"

        def fake_plan(task_row):
            raise RuntimeError("plan missing templates")

        with patch(
            "app.build_service._load_planner",
            return_value=(fake_gen, fake_plan),
        ):
            run_build(created["id"])

        listed = self.client.get("/api/automations", headers=self.headers)
        found = next(r for r in listed.json() if r["id"] == created["id"])
        self.assertEqual(found["status"], "failed")
        self.assertIn("任务包规划失败", found.get("rejected_reason") or "")

    def test_run_build_uses_existing_user_prompt(self):
        created = self._create_building(
            name="已有提示词",
            task_type="W2_WATCH_REASON",
            prompt="盯住 600519 的护城河",
        )
        seen = {}

        def fake_gen(task_row, template_prompt=None):
            seen["hint"] = template_prompt
            return template_prompt or "fallback"

        def fake_plan(task_row):
            return {"planned": True, "reason": None, "package_path": "/tmp/task"}

        with patch(
            "app.build_service._load_planner",
            return_value=(fake_gen, fake_plan),
        ):
            run_build(created["id"])

        self.assertEqual(seen.get("hint"), "盯住 600519 的护城河")
        listed = self.client.get("/api/automations", headers=self.headers)
        found = next(r for r in listed.json() if r["id"] == created["id"])
        self.assertEqual(found["status"], "active")

    def test_run_build_empty_pipeline_agent_plan_is_active(self):
        created = self._create_building(
            name="理由监控无包",
            task_type="W2_WATCH_REASON",
        )

        def fake_gen(task_row):
            return "## 目标\n无包亦可"

        def fake_plan(task_row):
            return {"planned": True, "reason": None, "package_path": "/tmp/task"}

        with patch(
            "app.build_service._load_planner",
            return_value=(fake_gen, fake_plan),
        ):
            run_build(created["id"])

        listed = self.client.get("/api/automations", headers=self.headers)
        found = next(r for r in listed.json() if r["id"] == created["id"])
        self.assertEqual(found["status"], "active")
        self.assertIn("无包亦可", found["prompt"])

    def test_create_and_build_arbitrary_task_type(self):
        created = self._create_building(
            name="任意类型任务",
            task_type="CUSTOM_GITHUB_DIGEST",
            symbols=[],
            prompt="每周汇总指定开源项目的变化",
        )
        self.assertEqual(created["task_type"], "CUSTOM_GITHUB_DIGEST")

        def fake_gen(task_row, template_prompt=None):
            return template_prompt or "自由任务"

        def fake_plan(task_row):
            self.assertEqual(task_row["task_type"], "CUSTOM_GITHUB_DIGEST")
            return {"planned": True, "reason": None, "package_path": "/tmp/task"}

        with patch(
            "app.build_service._load_planner",
            return_value=(fake_gen, fake_plan),
        ):
            run_build(created["id"])

        listed = self.client.get("/api/automations", headers=self.headers)
        found = next(r for r in listed.json() if r["id"] == created["id"])
        self.assertEqual(found["status"], "active")
        self.assertEqual(found["task_type"], "CUSTOM_GITHUB_DIGEST")

    @patch("app.build_planner._dry_run_fetch")
    @patch("app.automation_runner.invoke_agent")
    def test_dry_run_failure_is_warning_and_task_becomes_active(
        self, mock_ask, mock_dry
    ):
        created = self._create_building(
            name="预检失败仍激活",
            task_type="W3_CONDITION",
            symbols=["600519"],
            prompt="检查 600519 的价格条件",
            required_dimensions=["600519 当前价格是否低于 1000？"],
        )
        mock_ask.return_value = {
            "ok": True,
            "answer": (
                '{"symbol":"600519","market":"A","field":"last",'
                '"operator":"below","threshold":1000,"interval":"30m"}'
            ),
            "error": "",
        }
        mock_dry.return_value = {"ok": False, "error": "upstream timeout"}

        from app.build_planner import generate_prompt, plan_task_package

        with patch(
            "app.build_service._load_planner",
            return_value=(generate_prompt, plan_task_package),
        ):
            run_build(created["id"])

        found = self.client.get(
            f"/api/automations/{created['id']}", headers=self.headers
        )
        self.assertEqual(found.status_code, 200, found.text)
        self.assertEqual(found.json()["status"], "active")
        mock_dry.assert_called_once()

    def test_submit_build_is_idempotent(self):
        created = self._create_building(name="只构建一次")
        calls = []
        started = threading.Event()
        release = threading.Event()

        def fake_run(task_id):
            calls.append(task_id)
            started.set()
            release.wait(timeout=2.0)

        with patch("app.build_service.run_build", side_effect=fake_run):
            first = submit_build(created["id"])
            self.assertTrue(started.wait(timeout=2.0))
            second = submit_build(created["id"])
            self.assertTrue(first)
            self.assertFalse(second)
            release.set()
            deadline = time.time() + 2.0
            while time.time() < deadline:
                import app.build_service as bs

                with bs._lock:
                    if created["id"] not in bs._started:
                        break
                time.sleep(0.02)
            third = submit_build(created["id"])
        self.assertTrue(third)
        deadline = time.time() + 2.0
        while time.time() < deadline and len(calls) < 2:
            time.sleep(0.02)
        self.assertEqual(calls, [created["id"], created["id"]])

    def test_collect_due_skips_building(self):
        from app.automation_runner import collect_due_task_ids

        created = self._create_building(
            name="调度应跳过",
            schedule_type="daily",
            schedule_value="08:30",
            enabled=True,
        )
        now = datetime(2026, 8, 27, 9, 0, 0)
        due = collect_due_task_ids(now=now)
        self.assertNotIn(created["id"], due)


class MigrateTaskStatusTests(unittest.TestCase):
    def test_migrate_expands_status_check_for_building(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute(
            "CREATE TABLE automation_task ("
            "id INTEGER PRIMARY KEY, user_id INTEGER, name TEXT, "
            "description TEXT DEFAULT '', task_type TEXT, schedule_type TEXT, "
            "schedule_value TEXT, symbols TEXT DEFAULT '[]', enabled INTEGER, "
            "status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ("
            "'draft','pending_approval','active','paused','rejected','completed'"
            ")), proposal TEXT DEFAULT '{}', clarification TEXT DEFAULT '[]', "
            "timezone TEXT, approved_at TEXT, rejected_reason TEXT DEFAULT '', "
            "created_at TEXT)"
        )
        conn.execute(
            "CREATE TABLE automation_run ("
            "id INTEGER PRIMARY KEY, task_id INTEGER, user_id INTEGER, "
            "status TEXT, trigger TEXT, started_at TEXT, finished_at TEXT, "
            "output_path TEXT, output_name TEXT, error TEXT, created_at TEXT)"
        )
        conn.execute(
            "INSERT INTO automation_task "
            "(id, user_id, name, task_type, schedule_type, schedule_value, enabled, status) "
            "VALUES (1, 1, 'old', 'W6_SCHEDULED_REPORT', 'daily', '08:30', 1, 'active')"
        )
        _migrate_automation_runtime(conn)
        conn.execute(
            "UPDATE automation_task SET status='building' WHERE id=1"
        )
        row = conn.execute(
            "SELECT status FROM automation_task WHERE id=1"
        ).fetchone()
        self.assertEqual(row["status"], "building")
        conn.execute("UPDATE automation_task SET status='failed' WHERE id=1")
        row2 = conn.execute(
            "SELECT status FROM automation_task WHERE id=1"
        ).fetchone()
        self.assertEqual(row2["status"], "failed")
        conn.close()


if __name__ == "__main__":
    unittest.main()
