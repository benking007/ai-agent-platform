# -*- coding: utf-8 -*-
"""build_planner：creator 生成 prompt + 任务包规划。"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_tasks = tempfile.mkdtemp(prefix="myfund-planner-tasks-")
_prev_tasks = os.environ.get("MYFUND_TASKS_ROOT")
os.environ["MYFUND_TASKS_ROOT"] = _tasks
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"


def setUpModule():
    os.environ["MYFUND_TASKS_ROOT"] = _tasks
    os.environ["MYFUND_AGIM_ENABLED"] = "0"
    os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"


def tearDownModule():
    if _prev_tasks is None:
        os.environ.pop("MYFUND_TASKS_ROOT", None)
    else:
        os.environ["MYFUND_TASKS_ROOT"] = _prev_tasks
    shutil.rmtree(_tasks, ignore_errors=True)


from app.build_planner import generate_prompt, plan_task_package  # noqa: E402

LLM_PARAMS = {
    "symbol": "000426.SZ",
    "market": "A",
    "field": "last",
    "operator": "below",
    "threshold": 38.6,
    "interval": "30m",
}

FOUR = (
    "## 目标\n盯住兴业银锡跌破 38.6\n"
    "## 任务内容\n拉取行情并比较阈值\n"
    "## 自检方式\n对照最新价与阈值\n"
    "## 输出约束\n中文 Markdown，禁止买卖建议\n"
)


def _task(tid=101, **extra):
    row = {
        "id": tid,
        "name": "兴业银锡跌破 38.6",
        "description": "股价低于 38.6 时提醒",
        "task_type": "W3_CONDITION",
        "symbols": ["000426.SZ"],
        "prompt": "",
        "notify_channel": "wechat",
        "schedule_type": "interval",
        "schedule_value": "30m",
    }
    row.update(extra)
    return row


def _llm_ok(answer):
    return {"ok": True, "answer": answer, "error": ""}


class GeneratePromptTests(unittest.TestCase):
    @patch("app.automation_runner.invoke_agent")
    def test_four_sections_role_creator_and_notify_hint(self, mock_ask):
        mock_ask.return_value = _llm_ok(FOUR)
        out = generate_prompt(_task())
        self.assertIn("## 目标", out)
        self.assertIn("## 任务内容", out)
        self.assertIn("## 自检方式", out)
        self.assertIn("## 输出约束", out)
        self.assertIn("通知渠道", out)
        self.assertIn("wechat", out)
        kwargs = mock_ask.call_args
        self.assertEqual(kwargs.kwargs.get("role") or kwargs[1].get("role"), "creator")

    @patch("app.automation_runner.invoke_agent")
    def test_llm_failure_raises(self, mock_ask):
        mock_ask.return_value = {"ok": False, "answer": "", "error": "boom"}
        with self.assertRaises(RuntimeError):
            generate_prompt(_task())

    @patch("app.automation_runner.invoke_agent")
    def test_missing_headings_falls_back_to_template(self, mock_ask):
        mock_ask.return_value = _llm_ok("随便写点没有四段标题的话")
        out = generate_prompt(_task())
        self.assertIn("目标", out)
        self.assertIn("任务内容", out)
        self.assertIn("自检方式", out)
        self.assertIn("输出约束", out)

    @patch("app.automation_runner.invoke_agent")
    def test_template_prompt_skips_llm(self, mock_ask):
        out = generate_prompt(_task(), template_prompt=FOUR)
        mock_ask.assert_not_called()
        self.assertIn("## 目标", out)
        self.assertIn("兴业银锡跌破 38.6", out)
        self.assertIn("通知渠道", out)


class PlanTaskPackageTests(unittest.TestCase):
    def tearDown(self):
        dest = Path(_tasks) / "101"
        if dest.exists():
            shutil.rmtree(dest, ignore_errors=True)
        dest2 = Path(_tasks) / "202"
        if dest2.exists():
            shutil.rmtree(dest2, ignore_errors=True)
        dest3 = Path(_tasks) / "303"
        if dest3.exists():
            shutil.rmtree(dest3, ignore_errors=True)

    @patch("app.build_planner._dry_run_fetch", return_value={"ok": True})
    @patch("app.automation_runner.invoke_agent")
    def test_mock_llm_writes_package_and_params(self, mock_ask, _dry):
        mock_ask.return_value = _llm_ok(json.dumps(LLM_PARAMS, ensure_ascii=False))
        out = plan_task_package(_task())
        self.assertTrue(out["planned"], out)
        self.assertIsNone(out["reason"])
        dest = Path(out["package_path"])
        self.assertTrue((dest / "task.json").is_file())
        self.assertTrue((dest / "README.md").is_file())
        self.assertTrue((dest / "scripts" / "fetch_quote.py").is_file())
        self.assertTrue((dest / "scripts" / "compute_threshold.py").is_file())
        pkg = json.loads((dest / "task.json").read_text(encoding="utf-8"))
        self.assertEqual(pkg["pipeline"], ["fetch_quote.py", "compute_threshold.py"])
        self.assertFalse(pkg["needs_harness"])
        self.assertEqual(pkg["spectrum"]["emit"], "silent_if_miss")
        # timeout 统一执行侧配置，不固化进构建物
        self.assertNotIn("timeout_sec", pkg)
        self.assertEqual(pkg["retry"], 1)
        self.assertEqual(pkg["params"]["symbol"], "000426.SZ")
        self.assertEqual(pkg["params"]["market"], "A")
        self.assertEqual(pkg["params"]["field"], "last")
        self.assertEqual(pkg["params"]["operator"], "below")
        self.assertEqual(pkg["params"]["threshold"], 38.6)

        env = os.environ.copy()
        env["MYFUND_TASK_DIR"] = str(dest)
        env["MYFUND_TASK_SNAPSHOT"] = json.dumps({"last": 30.0})
        env["PYTHONPATH"] = os.pathsep.join(
            [str(ROOT), str(ROOT / "app"), env.get("PYTHONPATH", "")]
        )
        proc = subprocess.run(
            [
                sys.executable,
                str(dest / "scripts" / "compute_threshold.py"),
                "--task-id",
                "101",
                "--date",
                "2026-08-27",
            ],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["data"]["hit"])

    @patch("app.automation_runner.invoke_agent")
    def test_llm_missing_params_not_planned(self, mock_ask):
        mock_ask.return_value = _llm_ok(
            json.dumps({"symbol": None, "threshold": None}, ensure_ascii=False)
        )
        out = plan_task_package(_task(tid=202))
        self.assertFalse(out["planned"])
        self.assertTrue(out["reason"])
        self.assertIsNone(out["package_path"])
        self.assertFalse((Path(_tasks) / "202").exists())

    def test_existing_dir_skipped(self):
        dest = Path(_tasks) / "101"
        dest.mkdir(parents=True)
        (dest / "README.md").write_text("hand-made", encoding="utf-8")
        out = plan_task_package(_task())
        self.assertFalse(out["planned"])
        self.assertEqual(out["reason"], "exists")
        self.assertEqual((dest / "README.md").read_text(encoding="utf-8"), "hand-made")

    @patch("app.build_planner._dry_run_fetch", return_value={"ok": True})
    @patch("app.automation_runner.invoke_agent")
    def test_py_compile_failure_not_planned(self, mock_ask, _dry):
        mock_ask.return_value = _llm_ok(json.dumps(LLM_PARAMS, ensure_ascii=False))

        def _boom(_path):
            raise SyntaxError("bad script")

        with patch("app.build_planner._py_compile_package", side_effect=_boom):
            out = plan_task_package(_task())
        self.assertFalse(out["planned"])
        self.assertTrue(out["reason"])
        self.assertFalse((Path(_tasks) / "101").exists())

    @patch("app.build_planner._dry_run_fetch")
    @patch("app.automation_runner.invoke_agent")
    def test_dry_run_failure_not_planned(self, mock_ask, mock_dry):
        mock_ask.return_value = _llm_ok(json.dumps(LLM_PARAMS, ensure_ascii=False))
        mock_dry.return_value = {"ok": False, "error": "upstream timeout"}
        out = plan_task_package(_task())
        self.assertFalse(out["planned"])
        self.assertIn("upstream timeout", str(out["reason"]))
        self.assertFalse((Path(_tasks) / "101").exists())

    def test_w2_w4_not_planned(self):
        out = plan_task_package(_task(task_type="W2_WATCH_REASON"))
        self.assertFalse(out["planned"])
        out = plan_task_package(_task(task_type="W4_PORTFOLIO_REVIEW"))
        self.assertFalse(out["planned"])

    @patch("app.build_planner._dry_run_fetch", return_value={"ok": True})
    @patch("app.automation_runner.invoke_agent")
    def test_w1_pipeline_event_and_judge(self, mock_ask, _dry):
        mock_ask.return_value = _llm_ok(
            json.dumps(
                {
                    "symbol": "AAPL",
                    "market": "US",
                    "field": "last",
                    "operator": "above",
                    "threshold": None,
                    "interval": "30m",
                },
                ensure_ascii=False,
            )
        )
        out = plan_task_package(
            _task(
                tid=202,
                task_type="W1_WATCH_TIME",
                name="盯住 Apple 至新品发布会",
                description="发布会窗口内提醒",
                symbols=["AAPL"],
            )
        )
        self.assertTrue(out["planned"], out)
        pkg = json.loads(
            (Path(out["package_path"]) / "task.json").read_text(encoding="utf-8")
        )
        self.assertEqual(pkg["pipeline"], ["fetch_quote.py", "compute_event.py"])
        self.assertTrue(pkg.get("judge"))
        self.assertEqual(pkg["params"]["symbol"], "AAPL")
        self.assertEqual(pkg["params"]["market"], "US")
        self.assertTrue((Path(out["package_path"]) / "scripts" / "compute_event.py").is_file())

    def test_f1_copies_preset_scripts_and_injects_user_id(self):
        dest = Path(_tasks) / "303"
        if dest.exists():
            shutil.rmtree(dest, ignore_errors=True)
        out = plan_task_package(
            _task(
                tid=303,
                task_type="F1_FUND_PREVIEW",
                name="基金盘前解读",
                description="穿透早报",
                symbols=[],
                user_id=7,
            )
        )
        self.assertTrue(out["planned"], out)
        pkg = json.loads(
            (Path(out["package_path"]) / "task.json").read_text(encoding="utf-8")
        )
        self.assertEqual(
            pkg["pipeline"],
            [
                "fetch_watchlist_funds.py",
                "fetch_fund_profiles.py",
                "fetch_market_quotes.py",
                "compute_exposure.py",
                "render_report.py",
            ],
        )
        self.assertIsNone(pkg["judge"])
        self.assertTrue(pkg["needs_harness"])
        self.assertEqual(pkg["harness_role"], "executor")
        # timeout 统一执行侧配置，不固化进构建物
        self.assertNotIn("timeout_sec", pkg)
        self.assertEqual(pkg["params"]["user_id"], 7)
        self.assertTrue(
            (Path(out["package_path"]) / "scripts" / "fetch_watchlist_funds.py").is_file()
        )
        self.assertTrue((Path(out["package_path"]) / "scripts" / "_common.py").is_file())


if __name__ == "__main__":
    unittest.main()
