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
_observability = tempfile.mkdtemp(prefix="myfund-planner-observability-")
_prev_tasks = os.environ.get("MYFUND_TASKS_ROOT")
_prev_observability = os.environ.get("MYFUND_OBSERVABILITY_DIR")
os.environ["MYFUND_TASKS_ROOT"] = _tasks
os.environ["MYFUND_OBSERVABILITY_DIR"] = _observability
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"


def setUpModule():
    os.environ["MYFUND_TASKS_ROOT"] = _tasks
    os.environ["MYFUND_OBSERVABILITY_DIR"] = _observability
    os.environ["MYFUND_AGIM_ENABLED"] = "0"
    os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"


def tearDownModule():
    if _prev_tasks is None:
        os.environ.pop("MYFUND_TASKS_ROOT", None)
    else:
        os.environ["MYFUND_TASKS_ROOT"] = _prev_tasks
    if _prev_observability is None:
        os.environ.pop("MYFUND_OBSERVABILITY_DIR", None)
    else:
        os.environ["MYFUND_OBSERVABILITY_DIR"] = _prev_observability
    shutil.rmtree(_tasks, ignore_errors=True)
    shutil.rmtree(_observability, ignore_errors=True)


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
    "## 标的\n000426.SZ\n"
    "## 参数\n低于 38.6；每30分钟；通知渠道：wechat\n"
    "## 完成判据\n明确是否触发、最新价与阈值\n"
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
    def test_build_creator_quality_uses_billing_ref_and_task_id(self, mock_ask):
        from app.automation_creator import fallback_task_draft

        task = _task(tid=73)
        valid = json.dumps(fallback_task_draft(task), ensure_ascii=False)
        mock_ask.side_effect = [
            _llm_ok("{bad json"),
            _llm_ok(valid),
        ]

        generate_prompt(
            task,
            build_started_at="2026-09-06 08:30:00",
            return_metadata=True,
        )

        records = [
            json.loads(line)
            for line in (Path(_observability) / "creator_quality.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
        ]
        event = next(
            item
            for item in reversed(records)
            if item.get("task_id") == 73 and item.get("source") == "build"
        )
        self.assertEqual(
            event["request_ref"], "build:73:2026-09-06 08:30:00:prompt"
        )
        self.assertEqual(event["format_failure_count"], 1)
        self.assertEqual(event["llm_response_count"], 2)
        self.assertFalse(event["fallback_hit"])
        self.assertGreaterEqual(event["required_question_count"], 1)

    @patch("app.automation_runner.invoke_agent")
    def test_non_json_creator_output_degrades_to_markdown_with_metadata(self, mock_ask):
        mock_ask.return_value = _llm_ok(FOUR)
        bundle = generate_prompt(_task(), return_metadata=True)
        self.assertIn("## 执行指引", bundle["prompt"])
        self.assertIn("## 汇报指引", bundle["prompt"])
        self.assertFalse(bundle["prompt"].lstrip().startswith("{"))
        self.assertEqual(bundle["task_draft"]["contract"], "TaskDraft")
        self.assertTrue(bundle["task_draft"]["unresolved"])
        kwargs = mock_ask.call_args
        self.assertEqual(kwargs.kwargs.get("role") or kwargs[1].get("role"), "creator")

    @patch("app.automation_runner.invoke_agent")
    def test_llm_failure_raises(self, mock_ask):
        mock_ask.return_value = {"ok": False, "answer": "", "error": "boom"}
        with self.assertRaises(RuntimeError):
            generate_prompt(_task())

    @patch("app.automation_runner.invoke_agent")
    def test_non_json_creator_output_is_normalized_to_task_draft(self, mock_ask):
        free_prompt = "随便写点没有四段标题的话" + ("，继续补充" * 100)
        mock_ask.return_value = _llm_ok(free_prompt)
        bundle = generate_prompt(_task(), return_metadata=True)
        self.assertEqual(bundle["task_draft"]["contract"], "TaskDraft")
        self.assertNotIn(free_prompt, bundle["prompt"])
        self.assertIn("股价低于 38.6 时提醒", bundle["prompt"])
        self.assertTrue(
            any(
                item["field"] == "$"
                for item in bundle["task_draft"]["unresolved"]
            )
        )

    @patch("app.automation_runner.invoke_agent")
    def test_template_prompt_skips_llm(self, mock_ask):
        out = generate_prompt(_task(), template_prompt=FOUR)
        mock_ask.assert_not_called()
        self.assertIn("## 执行指引", out)
        self.assertIn("## 汇报指引", out)
        self.assertIn("### 目标", out)
        self.assertIn("兴业银锡跌破 38.6", out)
        self.assertIn("通知渠道", out)


class PlanTaskPackageTests(unittest.TestCase):
    def tearDown(self):
        for task_id in (101, 202, 303, 404, 505, 606, 707, 808, 909):
            shutil.rmtree(Path(_tasks) / str(task_id), ignore_errors=True)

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
        self.assertEqual(pkg["schema_version"], 2)
        self.assertEqual(pkg["pipeline"], ["fetch_quote.py", "compute_threshold.py"])
        self.assertTrue(pkg["needs_harness"])
        self.assertNotIn("spectrum", pkg)
        self.assertEqual(
            pkg["script_sources"]["fetch_quote.py"],
            "templates/task_scripts/fetch_quote.py",
        )
        self.assertEqual(pkg["classification"]["type"], "W3_CONDITION")
        self.assertEqual(pkg["run_context"]["binding"], "per_run")
        self.assertEqual(pkg["run_context"]["run_date"], "{{run_date}}")
        # timeout 统一执行侧配置，不固化进构建物
        self.assertNotIn("timeout_sec", pkg)
        self.assertEqual(pkg["retry"], 1)
        self.assertEqual(pkg["params"]["symbol"], "000426.SZ")
        self.assertEqual(pkg["params"]["market"], "A")
        self.assertEqual(pkg["params"]["field"], "last")
        self.assertEqual(pkg["params"]["operator"], "below")
        self.assertEqual(pkg["params"]["threshold"], 38.6)
        self.assertIn("threshold", pkg["allowed_params"])
        self.assertEqual(
            pkg["parameter_schema"]["allowed_params"], pkg["allowed_params"]
        )
        self.assertEqual(pkg["data_plan"]["quotes"]["symbols"], ["000426.SZ"])
        self.assertEqual(pkg["data_plan"]["quotes"]["markets"]["000426.SZ"], "A")
        self.assertFalse(pkg["data_plan"]["financials"])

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
    def test_w6_missing_symbol_builds_and_reports_no_data(self, mock_ask):
        mock_ask.return_value = _llm_ok(
            json.dumps({"symbol": None, "threshold": None}, ensure_ascii=False)
        )
        out = plan_task_package(
            _task(tid=202, task_type="W6_SCHEDULED_REPORT", symbols=[])
        )
        self.assertTrue(out["planned"], out)
        dest = Path(out["package_path"])
        pkg = json.loads((dest / "task.json").read_text(encoding="utf-8"))
        self.assertIsNone(pkg["params"]["symbol"])
        self.assertEqual(pkg["pipeline"], ["fetch_multi.py", "render_report.py"])
        self.assertEqual(pkg["data_plan"]["quotes"]["symbols"], [])
        self.assertTrue(pkg["data_plan"]["financials"])
        self.assertTrue(pkg["data_plan"]["research"])
        self.assertTrue(pkg["data_plan"]["news"])

        env = os.environ.copy()
        env["MYFUND_TASK_DIR"] = str(dest)
        env["MYFUND_TASK_SNAPSHOT"] = json.dumps(
            {"ok": True, "data": {"quotes": []}}, ensure_ascii=False
        )
        proc = subprocess.run(
            [
                sys.executable,
                str(dest / "scripts" / "render_report.py"),
                "--task-id",
                "202",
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
        report = json.dumps(payload["data"], ensure_ascii=False)
        self.assertIn("未取到行情", report)

    @patch("app.build_planner._dry_run_fetch", return_value={"ok": True})
    @patch("app.automation_runner.invoke_agent")
    def test_existing_dir_is_rebuilt_in_place(self, mock_ask, _dry):
        mock_ask.return_value = _llm_ok(json.dumps(LLM_PARAMS, ensure_ascii=False))
        dest = Path(_tasks) / "101"
        dest.mkdir(parents=True)
        (dest / "README.md").write_text("hand-made", encoding="utf-8")
        (dest / "stale.txt").write_text("old", encoding="utf-8")
        out = plan_task_package(_task())
        self.assertTrue(out["planned"], out)
        self.assertNotEqual((dest / "README.md").read_text(encoding="utf-8"), "hand-made")
        self.assertFalse((dest / "stale.txt").exists())
        self.assertTrue((dest / "task.json").is_file())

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
    def test_dry_run_failure_is_warning_and_still_planned(self, mock_ask, mock_dry):
        mock_ask.return_value = _llm_ok(json.dumps(LLM_PARAMS, ensure_ascii=False))
        mock_dry.return_value = {"ok": False, "error": "upstream timeout"}
        out = plan_task_package(_task())
        self.assertTrue(out["planned"], out)
        self.assertIsNone(out["reason"])
        self.assertTrue((Path(_tasks) / "101" / "task.json").is_file())

    def test_types_without_default_scripts_build_as_agent_tasks(self):
        for task_id, task_type in ((404, "W2_WATCH_REASON"), (505, "W4_PORTFOLIO_REVIEW")):
            out = plan_task_package(_task(tid=task_id, task_type=task_type))
            self.assertTrue(out["planned"], out)
            pkg = json.loads(
                (Path(out["package_path"]) / "task.json").read_text(encoding="utf-8")
            )
            self.assertEqual(pkg["pipeline"], [])
            self.assertTrue(pkg["needs_harness"])

    def test_unknown_type_builds_empty_agent_pipeline(self):
        out = plan_task_package(
            _task(
                tid=606,
                task_type="MY_CUSTOM_RESEARCH",
                params={"topic": "低空经济"},
                parameter_schema={"allowed_params": ["topic", "window"]},
            )
        )
        self.assertTrue(out["planned"], out)
        pkg = json.loads(
            (Path(out["package_path"]) / "task.json").read_text(encoding="utf-8")
        )
        self.assertEqual(pkg["task_type"], "MY_CUSTOM_RESEARCH")
        self.assertEqual(pkg["pipeline"], [])
        self.assertEqual(pkg["params"], {"topic": "低空经济"})
        self.assertEqual(pkg["allowed_params"], ["topic", "window"])
        self.assertTrue(pkg["needs_harness"])

    def test_data_plan_infers_optional_categories_from_task_intent(self):
        out = plan_task_package(
            _task(
                tid=707,
                task_type="MY_CUSTOM_RESEARCH",
                name="资金流与技术走势复盘",
                description="结合 K线、财务、研报和新闻",
                symbols=["AAPL"],
                params={"symbols": ["AAPL"]},
            )
        )
        self.assertTrue(out["planned"], out)
        pkg = json.loads(
            (Path(out["package_path"]) / "task.json").read_text(encoding="utf-8")
        )
        plan = pkg["data_plan"]
        self.assertEqual(plan["quotes"]["markets"]["AAPL"], "US")
        self.assertTrue(plan["financials"])
        self.assertTrue(plan["research"])
        self.assertTrue(plan["news"])
        self.assertTrue(plan["moneyflow"])
        self.assertEqual(plan["kline"], {"enabled": True, "window": "60d"})

    @patch("app.build_planner._dry_run_fetch", return_value={"ok": True})
    @patch("app.automation_runner.invoke_agent")
    def test_data_plan_reuses_parameter_extraction_llm_response(self, mock_ask, _dry):
        mock_ask.return_value = _llm_ok(
            json.dumps(
                {
                    **LLM_PARAMS,
                    "data_plan": {
                        "financials": True,
                        "research": False,
                        "news": False,
                        "moneyflow": True,
                        "kline": {"enabled": True, "window": "120d"},
                    },
                },
                ensure_ascii=False,
            )
        )
        out = plan_task_package(_task(tid=808))
        self.assertTrue(out["planned"], out)
        pkg = json.loads(
            (Path(out["package_path"]) / "task.json").read_text(encoding="utf-8")
        )
        self.assertEqual(mock_ask.call_count, 1)
        self.assertTrue(pkg["data_plan"]["financials"])
        self.assertTrue(pkg["data_plan"]["moneyflow"])
        self.assertEqual(
            pkg["data_plan"]["kline"], {"enabled": True, "window": "120d"}
        )

    @patch("app.build_planner._dry_run_fetch", return_value={"ok": True})
    @patch("app.automation_runner.invoke_agent")
    def test_explicit_task_draft_overrides_extraction_and_reaches_package(
        self, mock_ask, _dry
    ):
        mock_ask.return_value = _llm_ok(json.dumps(LLM_PARAMS, ensure_ascii=False))
        task = _task(
            tid=909,
            params={"threshold": 12.5, "period": 14},
            source="watchlist",
            template_id="W3",
            plan_type="once",
            conditions={"logic": "AND", "preset": ["rsi30"]},
            universe={
                "mode": "snapshot",
                "asset_type": "stock",
                "symbols": ["000426.SZ"],
            },
            required_dimensions=["price", "signal"],
            optional_dimensions=["news"],
            metrics=[{"key": "rsi", "period": 14}],
            output_contract={"format": "brief"},
            prompt="## 执行指引\n\n筛选低位信号。\n\n## 汇报指引\n\n用候选卡片展示。",
        )
        out = plan_task_package(task)
        self.assertTrue(out["planned"], out)
        pkg = json.loads(
            (Path(out["package_path"]) / "task.json").read_text(encoding="utf-8")
        )
        self.assertEqual(pkg["params"]["threshold"], 12.5)
        self.assertEqual(pkg["params"]["period"], 14)
        self.assertEqual(pkg["conditions"]["preset"], ["rsi30"])
        self.assertEqual(pkg["universe"]["mode"], "snapshot")
        self.assertEqual(pkg["required_dimensions"], ["price", "signal"])
        self.assertEqual(pkg["metrics"][0]["key"], "rsi")
        self.assertEqual(pkg["output_contract"], {"format": "brief"})
        self.assertEqual(pkg["prompt_format"], "markdown")
        self.assertIn("## 执行指引", pkg["agent_prompt_markdown"])
        self.assertEqual(pkg["task_draft"]["plan_type"], "once")
        self.assertEqual(
            pkg["completion_criteria"]["required_dimensions"],
            ["price", "signal"],
        )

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

    def test_fund_explicit_params_override_defaults(self):
        out = plan_task_package(
            _task(
                tid=707,
                task_type="F1_FUND_PREVIEW",
                user_id=7,
                params={
                    "user_id": 9,
                    "port_threshold": 3.5,
                    "full_holdings": True,
                },
            )
        )
        self.assertTrue(out["planned"], out)
        pkg = json.loads(
            (Path(out["package_path"]) / "task.json").read_text(encoding="utf-8")
        )
        self.assertEqual(pkg["params"]["user_id"], 9)
        self.assertEqual(pkg["params"]["port_threshold"], 3.5)
        self.assertTrue(pkg["params"]["full_holdings"])


class DryRunFetchEnvTests(unittest.TestCase):
    """P2-16：构建期试跑与运行期 run_script 共用同一份子进程环境白名单。"""

    def test_dry_run_fetch_does_not_inherit_service_secrets(self):
        from app.build_planner import _dry_run_fetch

        with tempfile.TemporaryDirectory() as tmp:
            probe = Path(tmp) / "fetch_probe.py"
            probe.write_text(
                "import json, os\n"
                "print(json.dumps({'ok': True, 'data': {"
                "'jwt': os.environ.get('JWT_SECRET', ''), "
                "'db': os.environ.get('MYFUND_DB_PASSWORD', ''), "
                "'params': os.environ.get('MYFUND_TASK_PARAMS', ''), "
                "'dotenv': os.environ.get('MYFUND_DISABLE_DOTENV', ''), "
                "'pp': os.environ.get('PYTHONPATH', '')}}))\n",
                encoding="utf-8",
            )
            from app.script_subprocess import spawn_task_script as real_spawn

            captured: dict = {}

            def _spy(argv, extra_env, timeout_sec):
                proc = real_spawn(argv, extra_env, timeout_sec)
                captured["stdout"] = proc.stdout
                return proc

            with (
                patch.dict(
                    os.environ,
                    {"JWT_SECRET": "parent-secret", "MYFUND_DB_PASSWORD": "pw"},
                    clear=False,
                ),
                patch("app.build_planner.spawn_task_script", side_effect=_spy),
            ):
                out = _dry_run_fetch(probe, {"symbol": "600519.SH"}, 1)
        self.assertTrue(out.get("ok"), out)
        data = json.loads(captured["stdout"].strip().splitlines()[-1])["data"]
        self.assertEqual(data["jwt"], "")
        self.assertEqual(data["db"], "")
        self.assertEqual(json.loads(data["params"])["symbol"], "600519.SH")
        self.assertEqual(data["dotenv"], "1")
        self.assertIn(str(ROOT), data["pp"])

    def test_dry_run_fetch_timeout_kills_process_group(self):
        from app.build_planner import _dry_run_fetch

        with tempfile.TemporaryDirectory() as tmp:
            probe = Path(tmp) / "fetch_sleep.py"
            probe.write_text(
                "import subprocess, sys, time\n"
                "child = subprocess.Popen("
                "[sys.executable, '-c', 'import time; time.sleep(30)'])\n"
                "open(sys.argv[-1], 'w').write(str(child.pid))\n"
                "time.sleep(30)\n",
                encoding="utf-8",
            )
            pid_file = Path(tmp) / "child.pid"
            with patch("app.build_planner.spawn_task_script") as spawn:
                from app.script_subprocess import spawn_task_script

                spawn.side_effect = lambda argv, env, timeout_sec: spawn_task_script(
                    argv + [str(pid_file)], env, 1
                )
                out = _dry_run_fetch(probe, {}, 1)
            self.assertFalse(out["ok"])
            self.assertIn("超时", out["error"])
            grandchild = int(pid_file.read_text())
        # 进程组已被整体 SIGKILL：孙进程不再存活。
        import time

        for _ in range(50):
            try:
                os.kill(grandchild, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        else:
            os.kill(grandchild, 9)
            self.fail("grandchild survived dry-run timeout")


if __name__ == "__main__":
    unittest.main()
