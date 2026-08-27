# -*- coding: utf-8 -*-
"""主动补充信息 API：写入 automation_confirm + 可选 trigger=supplement 重跑。"""
from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
_artifacts = tempfile.mkdtemp(prefix="myfund-supplement-art-")
_prev_db = os.environ.get("DB_PATH")
_prev_art = os.environ.get("MYFUND_ARTIFACTS_ROOT")
_prev_sched = os.environ.get("MYFUND_SCHEDULER_ENABLED")
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_ARTIFACTS_ROOT"] = _artifacts
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"


def setUpModule():
    os.environ["DB_PATH"] = _db.name
    os.environ["MYFUND_ARTIFACTS_ROOT"] = _artifacts
    os.environ["MYFUND_AGIM_ENABLED"] = "0"
    os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"


def tearDownModule():
    if _prev_db is None:
        os.environ.pop("DB_PATH", None)
    else:
        os.environ["DB_PATH"] = _prev_db
    if _prev_art is None:
        os.environ.pop("MYFUND_ARTIFACTS_ROOT", None)
    else:
        os.environ["MYFUND_ARTIFACTS_ROOT"] = _prev_art
    if _prev_sched is None:
        os.environ.pop("MYFUND_SCHEDULER_ENABLED", None)
    else:
        os.environ["MYFUND_SCHEDULER_ENABLED"] = _prev_sched


from fastapi.testclient import TestClient  # noqa: E402

from app.automation_runner import _running  # noqa: E402
from app.db import _migrate_automation_runtime, get_conn, init_db  # noqa: E402
from app.main import app  # noqa: E402
from app.tests import activate_created, post_automation_ready  # noqa: E402


class MigrateConfirmRunIdNullableTests(unittest.TestCase):
    def test_migrate_relaxes_run_id_not_null_idempotent(self):
        import sqlite3

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE automation_task (id INTEGER PRIMARY KEY, name TEXT)")
        conn.execute(
            "CREATE TABLE automation_run ("
            "id INTEGER PRIMARY KEY, task_id INTEGER, user_id INTEGER, "
            "status TEXT, trigger TEXT, started_at TEXT, finished_at TEXT, "
            "output_path TEXT, output_name TEXT, error TEXT, created_at TEXT)"
        )
        conn.execute(
            "CREATE TABLE automation_confirm ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "task_id INTEGER NOT NULL, run_id INTEGER NOT NULL, "
            "question TEXT, answer TEXT, created_at TEXT)"
        )
        conn.execute(
            "INSERT INTO automation_confirm (task_id, run_id, question, answer, created_at) "
            "VALUES (1, 9, '旧问', '旧答', datetime('now'))"
        )
        _migrate_automation_runtime(conn)
        info = {r[1]: r for r in conn.execute("PRAGMA table_info(automation_confirm)").fetchall()}
        self.assertEqual(int(info["run_id"][3]), 0)
        conn.execute(
            "INSERT INTO automation_confirm (task_id, run_id, question, answer, created_at) "
            "VALUES (1, NULL, '【补充】', '标的 600519', datetime('now'))"
        )
        _migrate_automation_runtime(conn)
        rows = conn.execute(
            "SELECT run_id, question, answer FROM automation_confirm ORDER BY id"
        ).fetchall()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["run_id"], 9)
        self.assertIsNone(rows[1]["run_id"])
        self.assertIn("【补充】", rows[1]["question"])
        conn.close()


class SupplementApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        a = cls.client.post(
            "/api/auth/register",
            json={"username": "supp_owner", "password": "pass1234"},
        )
        if a.status_code >= 400:
            a = cls.client.post(
                "/api/auth/login",
                json={"username": "supp_owner", "password": "pass1234"},
            )
        cls.headers = {"Authorization": f"Bearer {a.json()['token']}"}
        b = cls.client.post(
            "/api/auth/register",
            json={"username": "supp_other", "password": "pass1234"},
        )
        if b.status_code >= 400:
            b = cls.client.post(
                "/api/auth/login",
                json={"username": "supp_other", "password": "pass1234"},
            )
        cls.other = {"Authorization": f"Bearer {b.json()['token']}"}

    def _create_task(self, name="补充任务"):
        res = post_automation_ready(
            self.client,
            self.headers,
            {
                "name": name,
                "description": "补充回流",
                "task_type": "W6_SCHEDULED_REPORT",
                "schedule_type": "daily",
                "schedule_value": "08:30",
                "symbols": ["600519"],
                "enabled": True,
                "prompt": "## 目标\n补充回流\n## 任务内容\nx\n## 自检方式\ny\n## 输出约束\nz",
            },
        )
        self.assertEqual(res.status_code, 201, res.text)
        return activate_created(res.json())

    def _user_id(self):
        me = self.client.get("/api/user/me", headers=self.headers)
        if me.status_code == 200:
            return me.json()["id"]
        return get_conn().execute(
            "SELECT id FROM user WHERE username = ?", ("supp_owner",)
        ).fetchone()["id"]

    def test_supplement_401(self):
        res = self.client.post(
            "/api/automations/tasks/1/supplement",
            json={"content": "标的 600519"},
        )
        self.assertEqual(res.status_code, 401)

    def test_supplement_404(self):
        res = self.client.post(
            "/api/automations/tasks/999999/supplement",
            headers=self.headers,
            json={"content": "标的 600519"},
        )
        self.assertEqual(res.status_code, 404)

    def test_supplement_404_other_user(self):
        task = self._create_task(name="他人不可补充")
        res = self.client.post(
            f"/api/automations/tasks/{task['id']}/supplement",
            headers=self.other,
            json={"content": "不该写入"},
        )
        self.assertEqual(res.status_code, 404)

    def test_supplement_writes_confirm_run_id_null(self):
        task = self._create_task(name="写补充")
        with patch("app.automation_runner.schedule_execute_task"):
            res = self.client.post(
                f"/api/automations/tasks/{task['id']}/supplement",
                headers=self.headers,
                json={"content": " 监控频率改为每 30 分钟 ", "rerun": False},
            )
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertTrue(body["ok"])
        self.assertFalse(body["rerun_started"])
        self.assertNotIn("skip_reason", body)
        with get_conn() as conn:
            hist = conn.execute(
                "SELECT task_id, run_id, question, answer FROM automation_confirm "
                "WHERE task_id = ? ORDER BY id DESC LIMIT 1",
                (task["id"],),
            ).fetchone()
        self.assertIsNotNone(hist)
        self.assertEqual(hist["task_id"], task["id"])
        self.assertIsNone(hist["run_id"])
        self.assertIn("【补充】", hist["question"])
        self.assertEqual(hist["answer"], "监控频率改为每 30 分钟")
        with get_conn() as conn:
            prompt = conn.execute(
                "SELECT prompt FROM automation_task WHERE id = ?",
                (task["id"],),
            ).fetchone()["prompt"]
        self.assertIn("### 用户确认补充", prompt)
        self.assertIn("- 说明：监控频率改为每 30 分钟", prompt)
        self.assertTrue(prompt.endswith("- 说明：监控频率改为每 30 分钟"))
        self.assertIn("## 目标", prompt)

    def test_supplement_rerun_injects_context(self):
        task = self._create_task(name="补充注入")
        user_id = self._user_id()
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO automation_confirm (task_id, run_id, question, answer, created_at) "
                "VALUES (?, NULL, '上一问', '上一答', datetime('now'))",
                (task["id"],),
            )
        with patch("app.automation_runner.schedule_execute_task") as mock_sched:
            res = self.client.post(
                f"/api/automations/tasks/{task['id']}/supplement",
                headers=self.headers,
                json={"content": "标的改为 000001", "rerun": True},
            )
        self.assertEqual(res.status_code, 202, res.text)
        payload = res.json()
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["rerun_started"])
        mock_sched.assert_called_once()
        args, kwargs = mock_sched.call_args
        self.assertEqual(args[0], task["id"])
        self.assertEqual(args[1], "supplement")
        self.assertEqual(args[2], user_id)
        extra = args[3] if len(args) > 3 else kwargs.get("extra_prompt")
        self.assertIn("【用户确认】问题：上一问", extra)
        self.assertIn("答案：上一答", extra)
        self.assertIn("【用户确认】问题：【补充】", extra)
        self.assertIn("答案：标的改为 000001", extra)
        self.assertIn(
            "以上确认已生效并写入任务。请按已确认参数直接执行分析并输出最终结论，不要再澄清或提问。",
            extra,
        )

    def test_supplement_rerun_busy_skips(self):
        task = self._create_task(name="补充忙时")
        _running[task["id"]] = time.time()
        try:
            with patch("app.automation_runner.schedule_execute_task") as mock_sched:
                res = self.client.post(
                    f"/api/automations/tasks/{task['id']}/supplement",
                    headers=self.headers,
                    json={"content": "补一条", "rerun": True},
                )
            self.assertEqual(res.status_code, 202, res.text)
            body = res.json()
            self.assertTrue(body["ok"])
            self.assertFalse(body["rerun_started"])
            self.assertEqual(body["skip_reason"], "busy")
            mock_sched.assert_not_called()
        finally:
            _running.pop(task["id"], None)
        with get_conn() as conn:
            hist = conn.execute(
                "SELECT answer, run_id FROM automation_confirm WHERE task_id = ? "
                "ORDER BY id DESC LIMIT 1",
                (task["id"],),
            ).fetchone()
        self.assertEqual(hist["answer"], "补一条")
        self.assertIsNone(hist["run_id"])
        with get_conn() as conn:
            prompt = conn.execute(
                "SELECT prompt FROM automation_task WHERE id = ?",
                (task["id"],),
            ).fetchone()["prompt"]
        self.assertIn("### 用户确认补充", prompt)
        self.assertIn("- 说明：补一条", prompt)

    def test_supplement_appends_prompt_when_null(self):
        task = self._create_task(name="空prompt补充")
        with get_conn() as conn:
            conn.execute(
                "UPDATE automation_task SET prompt = NULL WHERE id = ?",
                (task["id"],),
            )
        with patch("app.automation_runner.schedule_execute_task"):
            res = self.client.post(
                f"/api/automations/tasks/{task['id']}/supplement",
                headers=self.headers,
                json={"content": "标的 600519", "rerun": False},
            )
        self.assertEqual(res.status_code, 200, res.text)
        with get_conn() as conn:
            prompt = conn.execute(
                "SELECT prompt FROM automation_task WHERE id = ?",
                (task["id"],),
            ).fetchone()["prompt"]
        self.assertIsNotNone(prompt)
        self.assertFalse(prompt.startswith("None"))
        self.assertIn("### 用户确认补充", prompt)
        self.assertIn("- 说明：标的 600519", prompt)
        self.assertTrue(prompt.endswith("- 说明：标的 600519"))


if __name__ == "__main__":
    unittest.main()
