# -*- coding: utf-8 -*-
"""自动化 runner / 调度纯函数 / runs CRUD / generate 降级。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import call, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
_artifacts = tempfile.mkdtemp(prefix="myfund-auto-art-")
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

from app.agent_runtime import AgentError  # noqa: E402
from app.automation import render_task_prompt  # noqa: E402
from app.automation_runner import (  # noqa: E402
    _distill_artifact,
    _running,
    invoke_agent,
    release_task,
    run_automation_task,
    try_acquire_task,
)
from app.db import _migrate_automation_runtime, get_conn, init_db  # noqa: E402
from app.main import app  # noqa: E402
from app.scheduler import next_run_for  # noqa: E402
from app.tests import activate_created, post_automation_ready  # noqa: E402


class _Proc:
    def __init__(self, stdout="", stderr="", returncode=0):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


def _ok_json(answer="# 报告\n正文"):
    return json.dumps({"ok": True, "answer": answer, "tookMs": 12}, ensure_ascii=False)


def _ok_result(answer="# 报告\n正文"):
    return {"ok": True, "answer": answer, "error": "", "model": "flash", "usage": None}


def _fail_result(error="x"):
    return {"ok": False, "answer": "", "error": error, "model": "flash", "usage": None}


class NextRunForTests(unittest.TestCase):
    def test_daily_due_and_next_day(self):
        task = {"schedule_type": "daily", "schedule_value": "08:30"}
        now = datetime(2026, 8, 27, 9, 0, 0)
        self.assertEqual(
            next_run_for(task, None, now=now), datetime(2026, 8, 27, 8, 30)
        )
        self.assertEqual(
            next_run_for(task, datetime(2026, 8, 27, 8, 30), now=now),
            datetime(2026, 8, 28, 8, 30),
        )
        before = datetime(2026, 8, 27, 7, 0, 0)
        self.assertEqual(
            next_run_for(task, None, now=before), datetime(2026, 8, 27, 8, 30)
        )

    def test_interval_immediate_then_plus_delta(self):
        task = {"schedule_type": "interval", "schedule_value": "30m"}
        now = datetime(2026, 8, 27, 9, 0, 0)
        self.assertEqual(
            next_run_for(task, None, now=now), now + timedelta(seconds=60)
        )
        self.assertEqual(
            next_run_for(task, datetime(2026, 8, 27, 8, 40), now=now),
            datetime(2026, 8, 27, 9, 10),
        )
        task_h = {"schedule_type": "interval", "schedule_value": "1h"}
        self.assertEqual(
            next_run_for(task_h, datetime(2026, 8, 27, 8, 0), now=now),
            datetime(2026, 8, 27, 9, 0),
        )

    def test_cron_everyday_and_weekday(self):
        everyday = {"schedule_type": "cron", "schedule_value": "30 8 * * *"}
        now = datetime(2026, 8, 27, 9, 0, 0)  # Thursday
        self.assertEqual(
            next_run_for(everyday, None, now=now), datetime(2026, 8, 27, 8, 30)
        )
        self.assertEqual(
            next_run_for(everyday, datetime(2026, 8, 27, 8, 30), now=now),
            datetime(2026, 8, 28, 8, 30),
        )
        monday = {"schedule_type": "cron", "schedule_value": "0 9 * * 1"}
        self.assertEqual(
            next_run_for(monday, None, now=now), datetime(2026, 8, 31, 9, 0)
        )
        self.assertEqual(
            next_run_for(monday, datetime(2026, 8, 24, 9, 0), now=now),
            datetime(2026, 8, 31, 9, 0),
        )


class MigrateTaskNameTests(unittest.TestCase):
    def test_migrate_adds_task_name_idempotent(self):
        import sqlite3

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute(
            "CREATE TABLE automation_task (id INTEGER PRIMARY KEY, name TEXT)"
        )
        conn.execute(
            "CREATE TABLE automation_run ("
            "id INTEGER PRIMARY KEY, task_id INTEGER, user_id INTEGER, "
            "status TEXT, trigger TEXT, started_at TEXT, finished_at TEXT, "
            "output_path TEXT, output_name TEXT, error TEXT, created_at TEXT)"
        )
        _migrate_automation_runtime(conn)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(automation_run)").fetchall()}
        self.assertIn("task_name", cols)
        _migrate_automation_runtime(conn)
        cols2 = {r[1] for r in conn.execute("PRAGMA table_info(automation_run)").fetchall()}
        self.assertIn("task_name", cols2)
        conn.close()


class RenderPromptTests(unittest.TestCase):
    def test_four_sections_and_placeholders(self):
        text = render_task_prompt(
            "W6_SCHEDULED_REPORT",
            name="盘前",
            description="复盘自选",
            symbols=["600519"],
        )
        self.assertIn("## 目标", text)
        self.assertIn("## 任务内容", text)
        self.assertIn("## 自检方式", text)
        self.assertIn("## 输出约束", text)
        self.assertIn("600519", text)
        self.assertIn("盘前", text)


class DistillArtifactTests(unittest.TestCase):
    @patch("app.automation_runner.invoke_agent")
    def test_non_report_raw_gets_regeneration_instruction(self, mock_invoke):
        mock_invoke.return_value = _ok_result("# 完整报告\n正文")

        answer = _distill_artifact("Let me get one more quote...", "## 原始任务", 1)

        self.assertEqual(answer, "# 完整报告\n正文")
        prompt = mock_invoke.call_args.args[0]
        self.assertIn("不是有效分析", prompt)
        self.assertIn("直接依据【原始任务提示词】生成完整报告", prompt)

    @patch("app.automation_runner.invoke_agent")
    def test_valid_report_keeps_existing_distill_prompt(self, mock_invoke):
        raw = "# 结论\n" + ("报告正文。" * 40)
        mock_invoke.return_value = _ok_result("# 提炼报告\n正文")

        _distill_artifact(raw, "## 原始任务", 1)

        prompt = mock_invoke.call_args.args[0]
        self.assertIn("供提炼参考，勿原样照搬", prompt)
        self.assertNotIn("不是有效分析", prompt)


class AutomationApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cols = {
            r[1]
            for r in get_conn().execute("PRAGMA table_info(automation_task)").fetchall()
        }
        assert "prompt" in cols, cols
        tables = {
            r[0]
            for r in get_conn()
            .execute("SELECT name FROM sqlite_master WHERE type='table'")
            .fetchall()
        }
        assert "automation_run" in tables
        run_cols = {
            r[1]
            for r in get_conn().execute("PRAGMA table_info(automation_run)").fetchall()
        }
        assert "task_name" in run_cols, run_cols
        cls._cm = TestClient(app)
        cls.client = cls._cm.__enter__()
        a = cls.client.post(
            "/api/auth/register",
            json={"username": "auto_owner", "password": "pass1234"},
        )
        if a.status_code >= 400:
            a = cls.client.post(
                "/api/auth/login",
                json={"username": "auto_owner", "password": "pass1234"},
            )
        cls.headers = {"Authorization": f"Bearer {a.json()['token']}"}
        b = cls.client.post(
            "/api/auth/register",
            json={"username": "auto_other", "password": "pass1234"},
        )
        if b.status_code >= 400:
            b = cls.client.post(
                "/api/auth/login",
                json={"username": "auto_other", "password": "pass1234"},
            )
        cls.other = {"Authorization": f"Bearer {b.json()['token']}"}

    @classmethod
    def tearDownClass(cls):
        cls._cm.__exit__(None, None, None)

    def _wait_task_runs(self, task_id, min_count=1, timeout=8.0):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            listed = self.client.get(
                "/api/automations/runs",
                headers=self.headers,
                params={"task_id": task_id},
            )
            last = listed
            if listed.status_code == 200:
                data = listed.json()
                if int(data.get("total") or 0) >= min_count and data.get("runs"):
                    # 执行开始时先插 running 行；等 finalize 后再返回
                    first_status = data["runs"][0].get("status")
                    if first_status and first_status != "running":
                        return data
            time.sleep(0.05)
        self.fail(
            f"timeout waiting for runs of task {task_id}: {getattr(last, 'text', '')}"
        )

    def _create(self, **extra):
        body = {
            "name": extra.pop("name", "盯盘日报"),
            "description": extra.pop("description", "每日解读"),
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

    def test_list_returns_full_prompt(self):
        prompt = (
            "## 目标\n自定义全文请勿截断\n"
            "## 任务内容\nx\n## 自检方式\ny\n## 输出约束\nz"
        )
        created = self._create(name="带prompt", prompt=prompt)
        self.assertEqual(created["prompt"], prompt)
        listed = self.client.get("/api/automations", headers=self.headers)
        self.assertEqual(listed.status_code, 200)
        found = next(r for r in listed.json() if r["id"] == created["id"])
        self.assertEqual(found["prompt"], prompt)

    def test_templates_include_prompt(self):
        res = self.client.get("/api/automations/templates", headers=self.headers)
        self.assertEqual(res.status_code, 200, res.text)
        items = res.json()["items"]
        self.assertGreaterEqual(len(items), 9)
        types = {x["task_type"] for x in items}
        self.assertIn("W1_WATCH_TIME", types)
        self.assertIn("W6_SCHEDULED_REPORT", types)
        self.assertIn("F1_FUND_PREVIEW", types)
        self.assertIn("F2_EST_ALERT", types)
        self.assertIn("F3_LOOKTHROUGH", types)
        self.assertIn("## 目标", items[0]["prompt"])
        self.assertIn("{symbols}", items[0]["prompt"])

    def test_patch_prompt_and_enabled(self):
        created = self._create(name="可暂停")
        res = self.client.patch(
            f"/api/automations/{created['id']}",
            headers=self.headers,
            json={"prompt": "## 目标\n改过了", "enabled": False},
        )
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertEqual(body["prompt"], "## 目标\n改过了")
        self.assertFalse(body["enabled"])
        self.assertEqual(body["status"], "paused")

    @patch("app.automation_runner.invoke_agent")
    def test_run_success_writes_artifact_and_run(self, mock_ask):
        mock_ask.return_value = _ok_result(
            "# 结论\n现价 40.69 元（2026-08-27 收盘 +1.40%），未达任何买点档位，建议等回踩。\n"
            "理想买点 38.0-38.6 元（缩量企稳），可接受买点 34.5-35.5 元；放量站稳 43 元上方为突破买点。\n"
            "统一止损：收盘跌破 31.6 元全仓离场。基本面 H1 预增 169%-198%，动态 PE 约 19 倍，银锡涨价加并购催化，"
            "但上方 42-43 元有套牢盘，追高风险大于收益。\n" * 3
        )
        created = self._create(name="立即跑", task_type="W2_WATCH_REASON")
        res = self.client.post(
            f"/api/automations/{created['id']}/run", headers=self.headers
        )
        self.assertEqual(res.status_code, 202, res.text)
        self.assertEqual(res.json()["status"], "running")
        data = self._wait_task_runs(created["id"])
        self.assertGreaterEqual(data["total"], 1)
        row = data["runs"][0]
        self.assertEqual(row["status"], "success")
        self.assertTrue(row["id"])
        self.assertTrue(row["output_name"])
        self.assertTrue(str(row["output_name"]).endswith(".md"))
        self.assertEqual(row["trigger"], "manual")
        self.assertEqual(row["task_type"], "W2_WATCH_REASON")
        self.assertEqual(row["task_name"], "立即跑")
        self.assertEqual(row["output_path"], row["output_name"])
        mock_ask.assert_called()
        # notify/summarize 在 INSERT 之后，等推送线程跑完再断言角色
        deadline = time.time() + 2.0
        roles = [c.kwargs.get("role") for c in mock_ask.call_args_list]
        while "summarize" not in roles and time.time() < deadline:
            time.sleep(0.05)
            roles = [c.kwargs.get("role") for c in mock_ask.call_args_list]
        self.assertIn("executor", roles)
        self.assertIn("summarize", roles)
        backends = [c.kwargs.get("backend") for c in mock_ask.call_args_list]
        self.assertTrue(all(b == "flash" for b in backends if b))
        exec_calls = [
            c for c in mock_ask.call_args_list if c.kwargs.get("role") == "executor"
        ]
        self.assertTrue(exec_calls)
        allow = exec_calls[0].kwargs.get("tools_allowlist") or []
        self.assertIn("quote_a_realtime", allow)
        self.assertIn("news", allow)
        self.assertIn("fund_nav", allow)
        self.assertIn("fin_data_query", allow)
        self.assertIn("list_skills", allow)
        self.assertIn("web_search", allow)
        self.assertNotIn("ask_user", allow)
        self.assertNotIn("propose_task", allow)

    @patch("app.automation_runner.invoke_agent")
    def test_run_failed_exit(self, mock_ask):
        mock_ask.return_value = _fail_result("no key")
        created = self._create(name="失败跑", task_type="W2_WATCH_REASON")
        res = self.client.post(
            f"/api/automations/{created['id']}/run", headers=self.headers
        )
        self.assertEqual(res.status_code, 202, res.text)
        data = self._wait_task_runs(created["id"])
        row = data["runs"][0]
        self.assertEqual(row["status"], "failed")
        self.assertIn("no key", row["error"] or "")

    @patch("app.automation_runner.invoke_agent")
    def test_run_timeout(self, mock_ask):
        mock_ask.return_value = _fail_result("进程超时（600s）")
        created = self._create(name="超时跑", task_type="W2_WATCH_REASON")
        res = self.client.post(
            f"/api/automations/{created['id']}/run", headers=self.headers
        )
        self.assertEqual(res.status_code, 202, res.text)
        data = self._wait_task_runs(created["id"])
        self.assertIn("超时", data["runs"][0]["error"] or "")

    @patch("app.automation_runner.invoke_agent")
    def test_run_empty_answer_is_failed(self, mock_ask):
        mock_ask.return_value = _fail_result("无 answer")
        created = self._create(name="空答案", task_type="W2_WATCH_REASON")
        res = self.client.post(
            f"/api/automations/{created['id']}/run", headers=self.headers
        )
        self.assertEqual(res.status_code, 202, res.text)
        data = self._wait_task_runs(created["id"])
        self.assertEqual(data["runs"][0]["status"], "failed")

    def test_run_409_when_already_running(self):
        created = self._create(name="并发锁")
        tid = created["id"]
        _running[tid] = time.time()
        try:
            res = self.client.post(
                f"/api/automations/{tid}/run", headers=self.headers
            )
            self.assertEqual(res.status_code, 409, res.text)
            self.assertEqual(res.json()["detail"], "任务正在运行中")
        finally:
            _running.pop(tid, None)

    @patch("app.automation_runner.invoke_agent")
    def test_runs_crud_and_isolation(self, mock_ask):
        mock_ask.return_value = _ok_result("隔离正文")
        created = self._create(name="隔离任务", task_type="W2_WATCH_REASON")
        run_res = self.client.post(
            f"/api/automations/{created['id']}/run", headers=self.headers
        )
        self.assertEqual(run_res.status_code, 202, run_res.text)
        run_id = self._wait_task_runs(created["id"])["runs"][0]["id"]
        other_list = self.client.get("/api/automations/runs", headers=self.other)
        self.assertEqual(other_list.status_code, 200)
        self.assertEqual(other_list.json()["total"], 0)
        gone = self.client.delete(
            f"/api/automations/runs/{run_id}", headers=self.other
        )
        self.assertEqual(gone.status_code, 404)
        deleted = self.client.delete(
            f"/api/automations/runs/{run_id}", headers=self.headers
        )
        self.assertEqual(deleted.status_code, 204, deleted.text)
        after = self.client.get(
            "/api/automations/runs",
            headers=self.headers,
            params={"task_id": created["id"]},
        )
        ids = [r["id"] for r in after.json()["runs"]]
        self.assertNotIn(run_id, ids)

    @patch("app.automation_runner.invoke_agent")
    def test_runs_keep_task_name_after_task_deleted(self, mock_ask):
        mock_ask.return_value = _ok_result("快照正文")
        created = self._create(name="将被删除的任务", task_type="W2_WATCH_REASON")
        run_res = self.client.post(
            f"/api/automations/{created['id']}/run", headers=self.headers
        )
        self.assertEqual(run_res.status_code, 202, run_res.text)
        run_id = self._wait_task_runs(created["id"])["runs"][0]["id"]
        deleted = self.client.delete(
            f"/api/automations/{created['id']}", headers=self.headers
        )
        self.assertEqual(deleted.status_code, 204, deleted.text)
        listed = self.client.get("/api/automations/runs", headers=self.headers)
        self.assertEqual(listed.status_code, 200, listed.text)
        row = next(r for r in listed.json()["runs"] if r["id"] == run_id)
        self.assertEqual(row["task_name"], "将被删除的任务")
        self.assertEqual(row["task_id"], created["id"])
        self.assertIsNone(row["task_type"])
        self.assertEqual(
            set(row.keys()),
            {
                "id",
                "task_id",
                "task_name",
                "task_type",
                "status",
                "trigger",
                "started_at",
                "finished_at",
                "output_path",
                "output_name",
                "error",
                "created_at",
                "pending",
                "confirm_answer",
                "confirmed_at",
                "proposal",
                "proposal_status",
            },
        )

    @patch("app.automation_runner.invoke_agent")
    def test_generate_fallback_four_sections(self, mock_ask):
        mock_ask.return_value = _fail_result("timeout")
        res = self.client.post(
            "/api/automations/generate",
            headers=self.headers,
            json={
                "name": "生成降级",
                "description": "测试降级",
                "task_type": "W1_WATCH_TIME",
                "symbols": ["AAPL"],
            },
        )
        self.assertEqual(res.status_code, 200, res.text)
        prompt = res.json()["prompt"]
        self.assertTrue(prompt)
        self.assertIn("目标", prompt)
        self.assertIn("任务内容", prompt)
        self.assertIn("自检方式", prompt)
        self.assertIn("输出约束", prompt)
        self.assertIn("AAPL", prompt)
        listed = self.client.get("/api/automations", headers=self.headers).json()
        self.assertFalse(any(r.get("name") == "生成降级" for r in listed))

    @patch("app.automation_runner.invoke_agent")
    def test_runner_skipped_lock(self, mock_ask):
        mock_ask.return_value = _ok_result("x")
        created = self._create(name="锁测试")
        tid = created["id"]
        _running[tid] = time.time()
        try:
            out = run_automation_task(tid, "manual")
            self.assertTrue(out.get("skipped"))
        finally:
            _running.pop(tid, None)

    def test_invoke_agent_role_and_backend(self):
        captured = []

        class _Fake:
            answer = "x"
            error = None
            usage = {"input_tokens": 1, "output_tokens": 1}

        def fake_sync(backend_key, prompt, **kwargs):
            captured.append(
                {
                    "backend": backend_key,
                    "role": kwargs.get("role"),
                    "prompt": prompt,
                    "tools_allowlist": kwargs.get("tools_allowlist"),
                }
            )
            return _Fake()

        with patch("app.automation_runner.run_agent_sync", side_effect=fake_sync):
            out = invoke_agent("hi")
            self.assertTrue(out["ok"])
            self.assertEqual(captured[-1]["role"], "invest")
            self.assertEqual(captured[-1]["backend"], "flash")
            self.assertIsNone(captured[-1]["tools_allowlist"])
            invoke_agent("hi", role="")
            self.assertEqual(captured[-1]["role"], "invest")
            invoke_agent("hi", role=None)
            self.assertEqual(captured[-1]["role"], "invest")
            invoke_agent("hi", role="executor")
            self.assertEqual(captured[-1]["role"], "executor")
            allow = captured[-1]["tools_allowlist"]
            self.assertIn("quote_a_realtime", allow)
            self.assertIn("read_snapshot_file", allow)
            self.assertIn("fin_data_query", allow)
            self.assertIn("list_skills", allow)
            self.assertIn("web_search", allow)
            self.assertNotIn("ask_user", allow)
            invoke_agent("need", backend="auto", role="creator")
            self.assertEqual(captured[-1]["role"], "creator")
            self.assertEqual(captured[-1]["backend"], "flash")

    def test_invoke_agent_timeout_fails_run_and_releases_lock(self):
        class _Result:
            answer = "不会返回给调用方"
            error = None
            usage = None

        def slow_sync(*_args, **_kwargs):
            time.sleep(0.4)
            return _Result()

        with (
            patch(
                "app.automation_runner.config.AUTOMATION_AGENT_TIMEOUT_SEC",
                0.05,
            ),
            patch(
                "app.automation_runner.run_agent_sync",
                side_effect=slow_sync,
            ) as mock_run,
        ):
            direct_started = time.monotonic()
            direct = invoke_agent("超时测试 prompt", role="executor")
            direct_elapsed = time.monotonic() - direct_started

            self.assertFalse(direct["ok"])
            self.assertEqual(direct["answer"], "")
            self.assertIn("超时", direct["error"])
            self.assertEqual(direct["model"], "flash")
            self.assertEqual(direct["usage"], {})
            self.assertEqual(mock_run.call_count, 1)
            self.assertLess(direct_elapsed, 0.3)

            created = self._create(name="整体超时", task_type="W2_WATCH_REASON")
            task_id = created["id"]
            run_started = time.monotonic()
            run_result = run_automation_task(task_id, "manual")
            run_elapsed = time.monotonic() - run_started

            self.assertFalse(run_result.get("skipped"))
            self.assertEqual(run_result["status"], "failed")
            self.assertIn("超时", run_result["error"] or "")
            self.assertEqual(mock_run.call_count, 2)
            self.assertLess(run_elapsed, 0.3)

        with get_conn() as conn:
            run_row = conn.execute(
                "SELECT status, error FROM automation_run WHERE id = ?",
                (run_result["run_id"],),
            ).fetchone()
        self.assertEqual(run_row["status"], "failed")
        self.assertIn("超时", run_row["error"] or "")
        self.assertNotIn(task_id, _running)
        acquired = try_acquire_task(task_id)
        try:
            self.assertTrue(acquired)
        finally:
            if acquired:
                release_task(task_id)

    def test_invoke_agent_error_helpers(self):
        with (
            patch(
                "app.automation_runner.run_agent_sync",
                side_effect=RuntimeError("boom"),
            ),
            patch("app.automation_runner.time.sleep"),
        ):
            out = invoke_agent("hi")
            self.assertFalse(out["ok"])
            self.assertIn("boom", out["error"])

        class _Empty:
            answer = "   "
            error = None
            usage = None

        with (
            patch("app.automation_runner.run_agent_sync", return_value=_Empty()),
            patch("app.automation_runner.time.sleep"),
        ):
            out = invoke_agent("hi")
            self.assertFalse(out["ok"])
            self.assertEqual(out["error"], "无 answer")

    @patch("app.automation_runner.time.sleep")
    @patch("app.automation_runner.run_agent_sync")
    def test_invoke_agent_retries_empty_answer_then_succeeds(
        self, mock_run, mock_sleep
    ):
        class _Result:
            def __init__(self, answer):
                self.answer = answer
                self.error = None
                self.usage = None

        mock_run.side_effect = [_Result(""), _Result("   "), _Result("成功")]

        out = invoke_agent("hi", backend="pro", role="executor")

        self.assertTrue(out["ok"])
        self.assertEqual(out["answer"], "成功")
        self.assertEqual(mock_run.call_count, 3)
        self.assertEqual(mock_sleep.call_args_list, [call(2), call(4)])

    @patch("app.automation_runner.time.sleep")
    @patch("app.automation_runner.run_agent_sync")
    def test_invoke_agent_retries_empty_answer_until_exhausted(
        self, mock_run, mock_sleep
    ):
        class _Empty:
            answer = ""
            error = None
            usage = None

        mock_run.return_value = _Empty()

        out = invoke_agent("hi")

        self.assertFalse(out["ok"])
        self.assertEqual(out["error"], "无 answer")
        self.assertEqual(mock_run.call_count, 3)
        self.assertEqual(mock_sleep.call_args_list, [call(2), call(4)])

    @patch("app.automation_runner.time.sleep")
    @patch("app.automation_runner.run_agent_sync")
    def test_invoke_agent_retries_agent_error_then_succeeds(self, mock_run, mock_sleep):
        class _Success:
            answer = "成功"
            error = None
            usage = None

        mock_run.side_effect = [AgentError("上游暂时不可用"), _Success()]

        out = invoke_agent("hi")

        self.assertTrue(out["ok"])
        self.assertEqual(out["answer"], "成功")
        self.assertEqual(mock_run.call_count, 2)
        self.assertEqual(mock_sleep.call_args_list, [call(2)])


if __name__ == "__main__":
    unittest.main()
