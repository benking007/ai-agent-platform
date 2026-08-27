# -*- coding: utf-8 -*-
"""TaskRunner / 脚本协议 / run_automation_task 任务包分支。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
_artifacts = tempfile.mkdtemp(prefix="myfund-scripts-art-")
_tasks = tempfile.mkdtemp(prefix="myfund-tasks-")
_prev_db = os.environ.get("DB_PATH")
_prev_art = os.environ.get("MYFUND_ARTIFACTS_ROOT")
_prev_tasks = os.environ.get("MYFUND_TASKS_ROOT")
_prev_sched = os.environ.get("MYFUND_SCHEDULER_ENABLED")
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_ARTIFACTS_ROOT"] = _artifacts
os.environ["MYFUND_TASKS_ROOT"] = _tasks
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"


def setUpModule():
    os.environ["DB_PATH"] = _db.name
    os.environ["MYFUND_ARTIFACTS_ROOT"] = _artifacts
    os.environ["MYFUND_TASKS_ROOT"] = _tasks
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
    if _prev_tasks is None:
        os.environ.pop("MYFUND_TASKS_ROOT", None)
    else:
        os.environ["MYFUND_TASKS_ROOT"] = _prev_tasks
    if _prev_sched is None:
        os.environ.pop("MYFUND_SCHEDULER_ENABLED", None)
    else:
        os.environ["MYFUND_SCHEDULER_ENABLED"] = _prev_sched


from app.automation_runner import run_automation_task  # noqa: E402
from app.db import init_db  # noqa: E402
from app.scripts_runner import (  # noqa: E402
    load_task_package,
    run_script,
    run_task_with_scripts,
)


class _Proc:
    def __init__(self, stdout="", stderr="", returncode=0):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


def _task(tid=42, name="阈值监控", prompt="## 目标\n盯价格"):
    return {
        "id": tid,
        "user_id": 1,
        "name": name,
        "description": "demo",
        "prompt": prompt,
        "task_type": "W3_CONDITION",
        "symbols": '["000426.SZ"]',
        "notify_channel": None,
    }


def _pkg(tmpdir, **extra):
    body = {
        "pipeline": ["fetch_quote.py", "compute_threshold.py"],
        "judge": extra.pop("judge", None),
        "needs_harness": extra.pop("needs_harness", False),
        "harness_role": "executor",
        "timeout_sec": 60,
        "retry": 1,
        "on_no_trigger": "silent",
        "params": {
            "symbol": "000426.SZ",
            "market": "A",
            "field": "last",
            "operator": "below",
            "threshold": 38.6,
        },
    }
    body.update(extra)
    body["_dir"] = str(tmpdir)
    return body


class LoadTaskPackageTests(unittest.TestCase):
    def test_missing_returns_none(self):
        self.assertIsNone(load_task_package(404404))

    def test_parses_task_json(self):
        dest = Path(_tasks) / "7"
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "task.json").write_text(
            json.dumps(
                {
                    "pipeline": ["fetch_quote.py"],
                    "needs_harness": False,
                    "timeout_sec": 30,
                    "retry": 2,
                }
            ),
            encoding="utf-8",
        )
        pkg = load_task_package(7)
        self.assertIsNotNone(pkg)
        self.assertEqual(pkg["pipeline"], ["fetch_quote.py"])
        self.assertFalse(pkg["needs_harness"])
        self.assertEqual(pkg["timeout_sec"], 30)
        self.assertEqual(pkg["retry"], 2)

    def test_invalid_json_returns_none(self):
        dest = Path(_tasks) / "8"
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "task.json").write_text("{not-json", encoding="utf-8")
        self.assertIsNone(load_task_package(8))


class RunScriptTests(unittest.TestCase):
    @patch("app.scripts_runner.subprocess.run")
    def test_success_parses_single_line_json(self, mock_run):
        mock_run.return_value = _Proc('{"ok":true,"data":{"last":10}}\n')
        out = run_script("/tmp/fetch.py", {"task_id": 1, "date": "2026-08-27"})
        self.assertTrue(out["ok"])
        self.assertEqual(out["data"]["last"], 10)
        argv = mock_run.call_args[0][0]
        self.assertEqual(argv[1], "/tmp/fetch.py")
        self.assertIn("--task-id", argv)
        self.assertIn("1", argv)
        self.assertIn("--date", argv)
        self.assertIn("2026-08-27", argv)

    @patch("app.scripts_runner.subprocess.run")
    def test_nonzero_exit_fails(self, mock_run):
        mock_run.return_value = _Proc(stderr="boom", returncode=2)
        out = run_script("/tmp/x.py", {"task_id": 1, "date": "2026-08-27", "retry": 0})
        self.assertFalse(out["ok"])
        self.assertIn("boom", out["error"])

    @patch("app.scripts_runner.subprocess.run")
    def test_timeout_fails(self, mock_run):
        mock_run.side_effect = subprocess.TimeoutExpired(cmd="x", timeout=60)
        out = run_script(
            "/tmp/x.py", {"task_id": 1, "date": "2026-08-27", "retry": 0}
        )
        self.assertFalse(out["ok"])
        self.assertIn("超时", out["error"])

    @patch("app.scripts_runner.subprocess.run")
    def test_invalid_json_fails(self, mock_run):
        mock_run.return_value = _Proc("not-json\n")
        out = run_script("/tmp/x.py", {"task_id": 1, "date": "2026-08-27", "retry": 0})
        self.assertFalse(out["ok"])
        self.assertIn("JSON", out["error"])

    @patch("app.scripts_runner.subprocess.run")
    def test_retry_then_success(self, mock_run):
        mock_run.side_effect = [
            _Proc(stderr="flaky", returncode=1),
            _Proc('{"ok":true,"data":{"x":1}}\n'),
        ]
        out = run_script("/tmp/x.py", {"task_id": 1, "date": "2026-08-27", "retry": 1})
        self.assertTrue(out["ok"])
        self.assertEqual(out["data"]["x"], 1)
        self.assertEqual(mock_run.call_count, 2)


class RunTaskWithScriptsTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.mkdtemp(prefix="pkg-")

    @patch("app.scripts_runner.write_artifact")
    @patch("app.automation_runner._notify_run_result")
    @patch("app.automation_runner._insert_run", return_value=11)
    @patch("app.automation_runner._load_task")
    @patch("app.scripts_runner.load_task_package")
    @patch("app.scripts_runner.run_script")
    def test_miss_is_silent_no_artifact_no_notify(
        self, mock_script, mock_pkg, mock_task, mock_ins, mock_notify, mock_art
    ):
        mock_task.return_value = _task()
        mock_pkg.return_value = _pkg(self._tmpdir)
        mock_script.side_effect = [
            {"ok": True, "data": {"last": 40.0, "symbol": "000426.SZ"}},
            {"ok": True, "data": {"hit": False, "detail": "40.0 未低于 38.6"}},
        ]
        out = run_task_with_scripts(42, "schedule")
        self.assertEqual(out["status"], "success")
        self.assertIsNone(out["output_name"])
        mock_notify.assert_not_called()
        mock_art.assert_not_called()
        mock_ins.assert_called_once()
        kwargs = mock_ins.call_args.kwargs
        self.assertEqual(kwargs["status"], "success")
        self.assertIsNone(kwargs["output_name"])
        snap = Path(self._tmpdir) / ".last_output.json"
        self.assertTrue(snap.is_file())

    @patch("app.scripts_runner.write_artifact")
    @patch("app.automation_runner._notify_run_result")
    @patch("app.automation_runner._insert_run", return_value=12)
    @patch("app.automation_runner._load_task")
    @patch("app.scripts_runner.load_task_package")
    @patch("app.scripts_runner.run_script")
    def test_hit_without_harness_writes_and_notifies(
        self, mock_script, mock_pkg, mock_task, mock_ins, mock_notify, mock_art
    ):
        mock_task.return_value = _task()
        mock_pkg.return_value = _pkg(self._tmpdir, needs_harness=False)
        mock_script.side_effect = [
            {"ok": True, "data": {"last": 30.0, "symbol": "000426.SZ"}},
            {"ok": True, "data": {"hit": True, "detail": "30.0 低于 38.6"}},
        ]
        mock_art.return_value = {"name": "阈值监控.md", "path": "阈值监控.md"}
        out = run_task_with_scripts(42, "manual")
        self.assertEqual(out["status"], "success")
        self.assertEqual(out["output_name"], "阈值监控.md")
        mock_art.assert_called_once()
        mock_notify.assert_called_once()
        self.assertEqual(mock_notify.call_args[0][1], "success")

    @patch("app.scripts_runner.write_artifact")
    @patch("app.automation_runner._notify_run_result")
    @patch("app.automation_runner._insert_run", return_value=13)
    @patch("app.automation_runner.invoke_agim_ask")
    @patch("app.automation_runner._load_task")
    @patch("app.scripts_runner.load_task_package")
    @patch("app.scripts_runner.run_script")
    def test_hit_harness_injects_snapshot_role_executor(
        self,
        mock_script,
        mock_pkg,
        mock_task,
        mock_ask,
        mock_ins,
        mock_notify,
        mock_art,
    ):
        mock_task.return_value = _task()
        mock_pkg.return_value = _pkg(self._tmpdir, needs_harness=True)
        mock_script.side_effect = [
            {"ok": True, "data": {"last": 30.0, "symbol": "000426.SZ"}},
            {"ok": True, "data": {"hit": True, "detail": "命中"}},
        ]
        mock_ask.return_value = {
            "ok": True,
            "answer": "# 结论\n" + ("基于快照的分析正文。\n" * 20),
            "error": "",
        }
        mock_art.return_value = {"name": "h.md", "path": "h.md"}
        out = run_task_with_scripts(42, "schedule")
        self.assertEqual(out["status"], "success")
        mock_ask.assert_called()
        kwargs = mock_ask.call_args.kwargs
        prompt = mock_ask.call_args[0][0] if mock_ask.call_args[0] else kwargs.get("prompt")
        role = kwargs.get("role")
        if role is None and "role" in (mock_ask.call_args[1] or {}):
            role = mock_ask.call_args[1]["role"]
        self.assertEqual(role, "executor")
        self.assertIn("已提供数据快照(JSON)：", prompt)
        self.assertIn("请基于快照分析，禁止重复抓取", prompt)
        self.assertIn("000426.SZ", prompt)

    @patch("app.scripts_runner.write_artifact")
    @patch("app.automation_runner._notify_run_result")
    @patch("app.automation_runner._insert_run", return_value=14)
    @patch("app.automation_runner.invoke_agim_ask")
    @patch("app.automation_runner._load_task")
    @patch("app.scripts_runner.load_task_package")
    @patch("app.scripts_runner.run_script")
    def test_judge_miss_is_silent(
        self,
        mock_script,
        mock_pkg,
        mock_task,
        mock_ask,
        mock_ins,
        mock_notify,
        mock_art,
    ):
        mock_task.return_value = _task()
        mock_pkg.return_value = _pkg(self._tmpdir, judge="judge.py", needs_harness=True)
        mock_script.side_effect = [
            {"ok": True, "data": {"last": 30.0}},
            {"ok": True, "data": {"hit": True, "detail": "硬条件命中但交给 judge"}},
        ]
        mock_ask.return_value = {
            "ok": True,
            "answer": '{"hit": false, "reason": "语义未满足"}',
            "error": "",
        }
        out = run_task_with_scripts(42, "schedule")
        self.assertEqual(out["status"], "success")
        self.assertIsNone(out["output_name"])
        mock_notify.assert_not_called()
        mock_art.assert_not_called()
        self.assertEqual(mock_ask.call_args.kwargs.get("role"), "judge")


class RunAutomationTaskBranchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    @patch("app.scripts_runner.run_task_with_scripts")
    @patch("app.scripts_runner.load_task_package")
    def test_package_exists_uses_new_path(self, mock_pkg, mock_new):
        mock_pkg.return_value = {"pipeline": ["fetch_quote.py"]}
        mock_new.return_value = {
            "skipped": False,
            "run_id": 99,
            "status": "success",
            "output_name": None,
            "output_path": None,
            "error": None,
        }
        out = run_automation_task(9001, "manual")
        self.assertEqual(out["status"], "success")
        self.assertEqual(out["run_id"], 99)
        mock_new.assert_called_once()
        self.assertEqual(mock_new.call_args[0][0], 9001)
        self.assertEqual(mock_new.call_args[0][1], "manual")

    @patch("app.automation_runner.invoke_agim_ask")
    @patch("app.automation_runner._notify_run_result")
    @patch("app.automation_runner._insert_run", return_value=77)
    @patch("app.automation_runner._load_task")
    @patch("app.scripts_runner.load_task_package", return_value=None)
    def test_no_package_keeps_old_path(
        self, _pkg, mock_task, mock_ins, mock_notify, mock_ask
    ):
        mock_task.return_value = _task(tid=9002)
        long_answer = "# 结论\n" + ("旧路径分析正文足够长，用于通过产物有效性检查。\n" * 20)
        mock_ask.return_value = {
            "ok": True,
            "answer": long_answer,
            "error": "",
        }
        out = run_automation_task(9002, "manual")
        self.assertEqual(out["status"], "success")
        mock_ask.assert_called()
        self.assertEqual(mock_ask.call_args.kwargs.get("role"), "executor")
        prompt = mock_ask.call_args[0][0]
        self.assertNotIn("已提供数据快照(JSON)：", prompt)
        mock_ins.assert_called()


if __name__ == "__main__":
    unittest.main()
