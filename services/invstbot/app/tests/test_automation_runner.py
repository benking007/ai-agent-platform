# -*- coding: utf-8 -*-
"""自动化 runner / 调度纯函数 / runs CRUD / generate 降级。"""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, call, patch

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
    global _orchestrator_patch
    os.environ["DB_PATH"] = _db.name
    os.environ["MYFUND_ARTIFACTS_ROOT"] = _artifacts
    os.environ["MYFUND_AGIM_ENABLED"] = "0"
    os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"
    _orchestrator_patch = patch(
        "app.automation_orchestrator.run_orchestrated_agent_phase",
        side_effect=_test_orchestrated_phase,
    )
    _orchestrator_patch.start()


def tearDownModule():
    _orchestrator_patch.stop()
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
from app.automation_orchestrator import _require_run_fence  # noqa: E402
from app.automation_runner import (  # noqa: E402
    _AutomationAgentTimeout,
    _complete_one_off_task,
    _distill_artifact,
    _finalize_run_safely,
    _is_valid_report,
    _load_task,
    _notify_run_result,
    _replay_finalization_retries,
    _run_async_sync_with_timeout,
    _strip_leading_process_text,
    _update_run,
    _running,
    compose_final_prompt,
    classify_report_outcome,
    invoke_agent,
    release_task,
    run_automation_task,
    try_acquire_task,
    _now_text,
    _normalize_lease_seconds,
    _try_db_lease,
)
from app.db import _migrate_automation_runtime, get_conn, init_db  # noqa: E402
from app.main import app, cleanup_orphaned_automation_runs  # noqa: E402
from app.background_tasks import set_background_tasks_accepting  # noqa: E402
from app.scheduler import _tick, join_scheduler_dispatches, next_run_for  # noqa: E402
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


def _test_orchestrated_phase(
    task, pkg, _run_root, prompt, user_id, context, *, invoke, **_kwargs
):
    """Explicit orchestrator double; production no longer falls back to invoke."""
    from app.scripts_runner import _executor_allowlist

    result = invoke(
        prompt,
        role=str(pkg.get("harness_role") or "executor"),
        user_id=user_id,
        context=context,
        tools_allowlist=_executor_allowlist(pkg, task),
    )
    if isinstance(result, dict):
        result = dict(result)
        result.setdefault("final_action", "accept" if result.get("ok") else "fail")
        result.setdefault("orchestration", {"state": "test_double"})
    return result


class NextRunForTests(unittest.TestCase):
    def test_aware_scheduler_interprets_naive_db_times_as_utc(self):
        task = {
            "schedule_type": "daily",
            "schedule_value": "08:30",
            "timezone": "Asia/Shanghai",
        }
        now = datetime(2026, 8, 27, 0, 31, tzinfo=timezone.utc)

        self.assertEqual(
            next_run_for(task, None, now=now),
            datetime(2026, 8, 27, 0, 30, tzinfo=timezone.utc),
        )
        self.assertEqual(
            next_run_for(task, "2026-08-27 00:30:00", now=now),
            datetime(2026, 8, 28, 0, 30, tzinfo=timezone.utc),
        )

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

    def test_once_plan_never_schedules_after_any_terminal_run(self):
        task = {
            "schedule_type": "daily",
            "schedule_value": "08:30",
            "definition": json.dumps({"plan_type": "once"}),
        }
        now = datetime(2026, 8, 27, 9, 0, 0)
        self.assertEqual(
            next_run_for(task, None, now=now), datetime(2026, 8, 27, 8, 30)
        )
        self.assertIsNone(
            next_run_for(task, datetime(2026, 8, 27, 8, 30), now=now)
        )


class ReportCleanupTests(unittest.TestCase):
    def test_strips_only_leading_process_paragraphs(self):
        raw = (
            "The manifest read isn't available in this context, but I have all the "
            "data I need from the snapshot. Let me produce the signal report.\n\n"
            "现在我开始整理最终正文。\n\n"
            "# 湖南黄金均线信号报告\n\n结论：当前信号偏强，仍需注意回撤风险。\n"
            "正文后段保留 Let me 作为引用，不应被删除。"
        )
        cleaned = _strip_leading_process_text(raw)
        self.assertTrue(cleaned.startswith("# 湖南黄金均线信号报告"))
        self.assertNotIn("The manifest read", cleaned)
        self.assertIn("正文后段保留 Let me", cleaned)
        self.assertTrue(_is_valid_report(cleaned))

    def test_strips_report_harness_process_preamble_and_separator(self):
        raw = (
            "数据已确认。我核对关键数值，材料足以成稿。\n\n"
            "我注意到历史窗口仍有一个数据缺口。\n\n"
            "现在撰写报告。\n\n"
            "---\n\n"
            "# 恒生电子均线信号监控报告\n\n"
            "**核心结论：卖出信号已触发。**\n"
        )

        cleaned = _strip_leading_process_text(raw)

        self.assertTrue(cleaned.startswith("# 恒生电子均线信号监控报告"))
        self.assertNotIn("数据已确认", cleaned)
        self.assertNotIn("现在撰写报告", cleaned)
        self.assertTrue(_is_valid_report(cleaned))

    def test_strips_run866_english_process_preamble_and_key_facts(self):
        raw = (
            "I have confirmed the global news source. The data is sufficient to "
            "write the report.\n\n"
            "Key facts:\n"
            "1. Run date is a non-trading day.\n"
            "2. No first-hand gold news was found.\n\n"
            "Let me write the report.\n\n"
            "# 金银市场早报\n\n**核心结论**：当日无匹配快讯。"
        )

        cleaned = _strip_leading_process_text(raw)

        self.assertTrue(cleaned.startswith("# 金银市场早报"))
        self.assertNotIn("I have confirmed", cleaned)
        self.assertNotIn("Key facts", cleaned)
        self.assertNotIn("Let me write", cleaned)

    def test_strips_run869_chinese_process_preamble_before_heading(self):
        raw = (
            "确认运行日 2026-09-06 为周日，快讯源健康但当日无金银相关条目。"
            "材料已足够成稿，无需再补取。让我确认一下行情数据时点——"
            "材料中伦敦金/银为 09-05（周五）收盘，上金所为 09-04。"
            "运行日 09-06 是周日，国际与上金所均休市，无当日盘中数据。\n\n"
            "材料充分，直接撰写报告。\n\n"
            "# 金银市场早报（2026-09-06）\n\n"
            "## 核心结论\n\n周日休市，当日无匹配快讯。\n\n"
            "| 品种 | 收盘价 |\n|---|---|\n| 伦敦金 | 4430.96 |\n\n"
            "> 说明：引用口径保持不变。"
        )

        cleaned = _strip_leading_process_text(raw)

        self.assertTrue(cleaned.startswith("# 金银市场早报（2026-09-06）"))
        self.assertNotIn("确认运行日", cleaned)
        self.assertNotIn("材料充分，直接撰写报告", cleaned)
        self.assertIn("| 品种 | 收盘价 |", cleaned)
        self.assertIn("> 说明：引用口径保持不变。", cleaned)

    def test_strips_run942_everything_needed_preamble_and_separator(self):
        raw = (
            "I have everything needed. Writing the report now.\n\n"
            "---\n\n"
            "# 黄金六因子信号简报（2026-09-11）\n\n"
            "**核心结论：进场信号仍有效。**\n"
        )
        cleaned = _strip_leading_process_text(raw)
        self.assertTrue(cleaned.startswith("# 黄金六因子信号简报"))
        self.assertNotIn("I have everything needed", cleaned)
        self.assertTrue(_is_valid_report(cleaned))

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

    def test_cron_supports_dom_month_lists_ranges_and_steps(self):
        listed = {
            "schedule_type": "cron",
            "schedule_value": "0,30 8 1,15 9-10 *",
        }
        now = datetime(2026, 9, 1, 8, 15)
        self.assertEqual(
            next_run_for(listed, None, now=now),
            datetime(2026, 9, 1, 8, 0),
        )
        self.assertEqual(
            next_run_for(listed, datetime(2026, 9, 1, 8, 0), now=now),
            datetime(2026, 9, 1, 8, 30),
        )
        stepped = {
            "schedule_type": "cron",
            "schedule_value": "*/15 8-9/1 15 10 *",
        }
        self.assertEqual(
            next_run_for(
                stepped,
                datetime(2026, 10, 15, 8, 30),
                now=datetime(2026, 10, 15, 8, 31),
            ),
            datetime(2026, 10, 15, 8, 45),
        )

    def test_cron_dom_and_dow_are_conjunctive_when_both_restricted(self):
        task = {"schedule_type": "cron", "schedule_value": "0 9 1 9 3"}
        result = next_run_for(task, None, now=datetime(2026, 8, 30, 12, 0))
        self.assertIsNotNone(result)
        self.assertNotEqual(result, datetime(2026, 9, 1, 9, 0))
        self.assertEqual((result.month, result.day, result.hour), (9, 1, 9))
        self.assertEqual((result.weekday() + 1) % 7, 3)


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
        task_cols = {
            r[1] for r in conn.execute("PRAGMA table_info(automation_task)").fetchall()
        }
        self.assertTrue(
            {"definition", "source", "template_id", "plugin"}.issubset(task_cols)
        )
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
        self.assertIn("## 标的", text)
        self.assertIn("## 参数", text)
        self.assertIn("## 完成判据", text)
        self.assertLessEqual(len(text), 400)
        self.assertIn("600519", text)
        self.assertIn("盘前", text)

    def test_legacy_definition_null_keeps_prompt_voice_inside_two_layers(self):
        text = compose_final_prompt(
            {
                "name": "存量均线监控",
                "description": "",
                "task_type": "CUSTOM_MA",
                "symbols": ["600519"],
                "definition": None,
                "prompt": "用交易员口吻先说 MA20 方向，再给失效价位。",
            }
        )
        self.assertIn("## 执行指引", text)
        self.assertIn("## 汇报指引", text)
        self.assertIn("用交易员口吻", text)
        self.assertIn("没有固定四段骨架", text)

    def test_factor_intent_hint_is_injected_into_automation_prompt_once(self):
        task = {
            "name": "茅台估值监控",
            "description": "茅台现在市盈率多少",
            "task_type": "CUSTOM",
            "symbols": ["600519"],
            "prompt": "## 执行指引\n\n检查茅台市盈率并给出结论。",
        }

        text = compose_final_prompt(task)

        self.assertEqual(text.count("【因子建议】"), 1)
        self.assertIn("#EP因子→earnings_to_price", text)
        self.assertIn("factor_insight", text)

        task["prompt"] += "\n\n【因子建议】已有路由提示。"
        already_injected = compose_final_prompt(task)
        self.assertEqual(already_injected.count("【因子建议】"), 1)

    def test_automation_routing_ignores_generic_wrapper_vocabulary(self):
        text = compose_final_prompt(
            {
                "name": "公告摘要",
                "description": "汇总茅台最近公告",
                "task_type": "CUSTOM",
                "symbols": ["600519"],
                "prompt": "## 执行指引\n\n按时间汇总公司公告。",
            }
        )

        self.assertNotIn("【因子建议】", text)
        self.assertNotIn("【#因子路由提示】", text)

    def test_runtime_context_is_bound_for_legacy_prompt(self):
        text = compose_final_prompt(
            {
                "name": "金银新闻",
                "description": "收集第一手金银新闻",
                "task_type": "CUSTOM",
                "symbols": [],
                "prompt": "## 执行指引\n\n- **目标**：收集第一手金银新闻",
            },
            run_context={
                "timezone": "Asia/Shanghai",
                "run_date": "2026-09-05",
                "window_start": "2026-09-05T00:00:00+08:00",
                "window_end": "2026-09-05T18:00:00+08:00",
            },
        )

        self.assertIn("### 本次运行上下文", text)
        self.assertIn("2026-09-05T18:00:00+08:00", text)

    def test_bound_strategy_revision_replaces_asset_prompt_policy(self):
        text = compose_final_prompt(
            {
                "name": "动态策略任务",
                "description": "用户原目标",
                "task_type": "CUSTOM",
                "symbols": [],
                "prompt": "## 执行指引\n\n只回答用户原目标",
                "_strategy_revision_bound": True,
                "strategy_revision_id": 42,
                "_strategy_revision_definition": {
                    "analysis": {
                        "required_dimensions": ["版本声明的必答维度"],
                        "optional_dimensions": ["版本声明的可选维度"],
                    }
                },
            }
        )

        self.assertIn("状态**：strategy_revision", text)
        self.assertIn("strategy revision 42", text)
        self.assertIn("版本声明的必答维度", text)
        self.assertNotIn("检查集中度、相关性和风格漂移", text)


class DistillArtifactTests(unittest.TestCase):
    def test_report_gate_rejects_process_and_requires_harness_structure(self):
        self.assertFalse(_is_valid_report("现在我需要继续补充数据。", "W6_SCHEDULED_REPORT"))
        self.assertFalse(_is_valid_report("普通正文，没有结构。", "F1_FUND_PREVIEW"))
        self.assertTrue(_is_valid_report("结论：风险可控，建议继续观察。", "F1_FUND_PREVIEW"))
        self.assertFalse(_is_valid_report('{"hit": true, "reason": "命中"}', "judge"))

    def test_declared_artifact_types_bypass_legacy_report_vocabulary(self):
        self.assertTrue(
            _is_valid_report(
                "MA5 横盘，不触发。",
                output_contract={"artifact_type": "rule_output"},
            )
        )
        self.assertTrue(
            _is_valid_report(
                '{"signal":"flat","hit":false}',
                output_contract={"artifact_type": "structured"},
            )
        )
        self.assertTrue(
            _is_valid_report(
                "指标 | 状态\n--- | ---\nMA5 | 横盘",
                output_contract={"artifact_type": "table"},
            )
        )
        self.assertFalse(
            _is_valid_report(
                "MA5 横盘",
                output_contract={"artifact_type": "unsupported"},
            )
        )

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


class StartupCleanupTests(unittest.TestCase):
    def test_running_rows_are_failed_on_startup(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute(
            "CREATE TABLE automation_run ("
            "id INTEGER PRIMARY KEY, status TEXT, error TEXT, finished_at TEXT)"
        )
        conn.execute(
            "INSERT INTO automation_run (id, status) VALUES (1, 'running')"
        )
        conn.execute(
            "INSERT INTO automation_run (id, status) VALUES (2, 'success')"
        )

        try:
            with patch("app.main.get_conn", return_value=conn):
                cleaned = cleanup_orphaned_automation_runs()
            running = conn.execute(
                "SELECT status, error, finished_at FROM automation_run WHERE id = 1"
            ).fetchone()
            success = conn.execute(
                "SELECT status, error, finished_at FROM automation_run WHERE id = 2"
            ).fetchone()
        finally:
            conn.close()

        self.assertEqual(cleaned, 1)
        self.assertEqual(running["status"], "failed")
        self.assertEqual(running["error"], "执行被服务重启中断")
        self.assertTrue(running["finished_at"])
        self.assertEqual(success["status"], "success")
        self.assertIsNone(success["error"])
        self.assertIsNone(success["finished_at"])

    def test_cleanup_db_failure_does_not_escape(self):
        with (
            patch("app.main.get_conn", side_effect=RuntimeError("db down")),
            self.assertLogs("app.main", level="WARNING") as captured,
        ):
            cleaned = cleanup_orphaned_automation_runs()

        self.assertEqual(cleaned, 0)
        self.assertIn("cleanup orphaned automation runs skipped", captured.output[0])

    def test_startup_cleanup_clears_task_leases(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute(
            "CREATE TABLE automation_run ("
            "id INTEGER PRIMARY KEY, status TEXT, error TEXT, finished_at TEXT)"
        )
        conn.execute(
            "CREATE TABLE automation_task ("
            "id INTEGER PRIMARY KEY, exec_lease_until TEXT)"
        )
        conn.execute(
            "INSERT INTO automation_run (id, status) VALUES (1, 'running')"
        )
        conn.execute(
            "INSERT INTO automation_task (id, exec_lease_until) "
            "VALUES (9, '2099-01-01 00:00:00')"
        )
        try:
            with patch("app.main.get_conn", return_value=conn):
                cleaned = cleanup_orphaned_automation_runs()
            lease = conn.execute(
                "SELECT exec_lease_until FROM automation_task WHERE id = 9"
            ).fetchone()["exec_lease_until"]
        finally:
            conn.close()
        self.assertEqual(cleaned, 1)
        self.assertIsNone(lease)


class LeaseSemanticsTests(unittest.TestCase):
    def test_invalid_lease_duration_falls_back_without_import_failure(self):
        self.assertEqual(_normalize_lease_seconds("invalid"), 2 * 3600)
        self.assertEqual(_normalize_lease_seconds(None), 2 * 3600)
        self.assertEqual(_normalize_lease_seconds("5"), 60)

    def test_lease_stores_expiry_and_blocks_until_expired(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute(
            "CREATE TABLE automation_task ("
            "id INTEGER PRIMARY KEY, exec_lease_until TEXT)"
        )
        conn.execute("INSERT INTO automation_task (id) VALUES (1)")
        try:
            with patch("app.automation_runner.get_conn", return_value=conn):
                self.assertTrue(_try_db_lease(1))
                lease = conn.execute(
                    "SELECT exec_lease_until FROM automation_task WHERE id = 1"
                ).fetchone()["exec_lease_until"]
                self.assertGreater(str(lease), _now_text())
                self.assertFalse(_try_db_lease(1))
                conn.execute(
                    "UPDATE automation_task SET exec_lease_until = '2000-01-01 00:00:00'"
                )
                self.assertTrue(_try_db_lease(1))
        finally:
            conn.close()


class AutomationLifecycleSafetyTests(unittest.TestCase):
    def test_outer_timeout_waits_for_cooperative_cleanup_and_revokes_fence(self):
        cleanup_finished = threading.Event()
        captured_context: list[dict] = []

        async def slow(context):
            captured_context.append(context)
            try:
                await asyncio.sleep(5)
            finally:
                cleanup_finished.set()

        with self.assertRaises(_AutomationAgentTimeout):
            _run_async_sync_with_timeout(
                slow,
                context={},
                timeout_sec=0.01,
                role_key="test",
            )

        self.assertTrue(cleanup_finished.wait(0.1))
        self.assertFalse(captured_context[0]["_run_fence"].is_set())

    def test_late_worker_cannot_write_after_timeout_fence_revocation(self):
        release_worker = threading.Event()
        worker_finished = threading.Event()
        with tempfile.TemporaryDirectory(prefix="run-fence-") as tmpdir:
            late_path = Path(tmpdir) / "late.json"

            async def stubborn(context):
                try:
                    await asyncio.sleep(5)
                except asyncio.CancelledError:
                    await asyncio.to_thread(release_worker.wait, 1.0)
                try:
                    _require_run_fence(context)
                    late_path.write_text("stale", encoding="utf-8")
                finally:
                    worker_finished.set()

            with self.assertRaises(_AutomationAgentTimeout):
                _run_async_sync_with_timeout(
                    stubborn,
                    context={},
                    timeout_sec=0.01,
                    role_key="late-writer-test",
                )
            release_worker.set()
            self.assertTrue(worker_finished.wait(1.0))
            self.assertFalse(late_path.exists())

    def test_run_update_is_fenced_by_task_run_and_running_status(self):
        cursor = MagicMock(rowcount=1)
        conn = MagicMock()
        conn.execute.return_value = cursor
        manager = MagicMock()
        manager.__enter__.return_value = conn
        with patch("app.automation_runner.get_conn", return_value=manager):
            _update_run(
                12,
                task_id=34,
                status="success",
                finished_at="2026-09-03 10:00:00",
            )

        sql, params = conn.execute.call_args.args
        self.assertIn("id = ? AND task_id = ? AND status = 'running'", sql)
        self.assertEqual(params[-2:], [12, 34])

    def test_failed_db_finalization_is_queued_and_replayed(self):
        with tempfile.TemporaryDirectory(prefix="finalize-retry-") as tmpdir:
            payload = {
                "task_id": 1,
                "user_id": 2,
                "status": "failed",
                "trigger": "manual",
                "started_at": "2026-09-03 10:00:00",
                "finished_at": "2026-09-03 10:00:01",
                "output_path": None,
                "output_name": None,
                "error": "db disconnected",
            }
            with (
                patch("app.automation_runner.config.OBSERVABILITY_DIR", tmpdir),
                patch(
                    "app.automation_runner._finalize_run",
                    side_effect=RuntimeError("db down"),
                ),
            ):
                run_id = _finalize_run_safely(77, **payload)

            queue = Path(tmpdir) / "automation_finalization_retry.jsonl"
            self.assertEqual(run_id, 77)
            self.assertTrue(queue.is_file())
            self.assertIn('"status": "failed"', queue.read_text(encoding="utf-8"))

            with (
                patch("app.automation_runner.config.OBSERVABILITY_DIR", tmpdir),
                patch("app.automation_runner._finalize_run", return_value=77) as replay,
            ):
                _replay_finalization_retries()
            replay.assert_called_once()
            self.assertFalse(queue.exists())

    def test_scheduler_logs_each_gathered_task_exception(self):
        due = [{"id": 11, "user_id": 1}, {"id": 12, "user_id": 2}]

        def run_task(task_id, _trigger, *_args):
            if task_id == 11:
                raise RuntimeError("worker exploded")
            return {"status": "success"}

        with (
            patch("app.build_service.expire_stale_builds"),
            patch("app.automation_runner.collect_due_tasks", return_value=due),
            patch("app.automation_runner.run_automation_task", side_effect=run_task),
            self.assertLogs("myfund.scheduler", level="ERROR") as captured,
        ):
            # 同进程里更早的 TestClient 停机会拒绝新后台任务；扫描本身仍要能派发。
            set_background_tasks_accepting(True)

            async def _run() -> None:
                await _tick()
                await join_scheduler_dispatches()

            asyncio.run(_run())

        logs = "\n".join(captured.output)
        self.assertIn("task_id=11", logs)
        self.assertIn("worker exploded", logs)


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
        assert {
            "outcome_status",
            "report_quality_score",
            "report_quality_band",
        }.issubset(run_cols), run_cols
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
        self.assertIn("## 完成判据", items[0]["prompt"])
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

    def test_once_task_completes_after_first_scheduled_terminal_result(self):
        created = self._create(name="单次任务", plan_type="once")
        _complete_one_off_task(created, "schedule", {"status": "success"})
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, enabled FROM automation_task WHERE id = ?",
                (created["id"],),
            ).fetchone()
        self.assertEqual(row["status"], "completed")
        self.assertFalse(bool(row["enabled"]))

    def test_once_task_completes_after_partial_terminal_result(self):
        created = self._create(name="单次部分完成", plan_type="once")
        _complete_one_off_task(created, "schedule", {"status": "partial"})
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, enabled FROM automation_task WHERE id = ?",
                (created["id"],),
            ).fetchone()
        self.assertEqual(row["status"], "completed")
        self.assertFalse(bool(row["enabled"]))

    def test_once_completion_policy_success_only_retries_non_success(self):
        for status in ("failed", "partial", "silent"):
            with self.subTest(status=status):
                created = self._create(
                    name=f"仅成功关闭-{status}",
                    plan_type="once",
                    completion_policy="success_only",
                )
                _complete_one_off_task(created, "schedule", {"status": status})
                with get_conn() as conn:
                    row = conn.execute(
                        "SELECT status, enabled FROM automation_task WHERE id = ?",
                        (created["id"],),
                    ).fetchone()
                self.assertEqual(row["status"], "active")
                self.assertTrue(bool(row["enabled"]))

        completed = self._create(
            name="仅成功关闭-success",
            plan_type="once",
            completion_policy="success_only",
        )
        runtime_task = _load_task(completed["id"])
        self.assertEqual(runtime_task["completion_policy"], "success_only")
        _complete_one_off_task(runtime_task, "schedule", {"status": "success"})
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, enabled FROM automation_task WHERE id = ?",
                (completed["id"],),
            ).fetchone()
        self.assertEqual(row["status"], "completed")
        self.assertFalse(bool(row["enabled"]))

    def test_once_completion_policy_publishable_retries_silent_and_failed(self):
        for status in ("silent", "failed"):
            with self.subTest(status=status):
                created = self._create(
                    name=f"可发布关闭-{status}",
                    plan_type="once",
                    completion_policy="publishable",
                )
                _complete_one_off_task(created, "schedule", {"status": status})
                with get_conn() as conn:
                    row = conn.execute(
                        "SELECT status, enabled FROM automation_task WHERE id = ?",
                        (created["id"],),
                    ).fetchone()
                self.assertEqual(row["status"], "active")
                self.assertTrue(bool(row["enabled"]))

        for status in ("success", "partial"):
            with self.subTest(status=status):
                completed = self._create(
                    name=f"可发布关闭-{status}",
                    plan_type="once",
                    completion_policy="publishable",
                )
                _complete_one_off_task(completed, "schedule", {"status": status})
                with get_conn() as conn:
                    row = conn.execute(
                        "SELECT status, enabled FROM automation_task WHERE id = ?",
                        (completed["id"],),
                    ).fetchone()
                self.assertEqual(row["status"], "completed")
                self.assertFalse(bool(row["enabled"]))

    def test_paused_once_task_can_run_and_complete(self):
        created = self._create(name="暂停后手动单次", plan_type="once")
        with get_conn() as conn:
            conn.execute(
                "UPDATE automation_task SET status = 'paused', enabled = 0 WHERE id = ?",
                (created["id"],),
            )
        paused = {**created, "status": "paused", "enabled": False}
        _complete_one_off_task(paused, "manual", {"status": "success"})
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, enabled FROM automation_task WHERE id = ?",
                (created["id"],),
            ).fetchone()
        self.assertEqual(row["status"], "completed")
        self.assertFalse(bool(row["enabled"]))

    def test_once_task_completes_after_manual_terminal_result(self):
        created = self._create(name="单次手动任务", plan_type="once")
        _complete_one_off_task(created, "manual", {"status": "success"})
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, enabled FROM automation_task WHERE id = ?",
                (created["id"],),
            ).fetchone()
        self.assertEqual(row["status"], "completed")
        self.assertFalse(bool(row["enabled"]))

    def test_once_task_with_manual_terminal_run_is_not_due(self):
        from app.automation_runner import collect_due_task_ids

        created = self._create(
            name="单次手动完成后不调度",
            plan_type="once",
            schedule_value="00:01",
        )
        with get_conn() as conn:
            task_row = conn.execute(
                "SELECT user_id FROM automation_task WHERE id = ?", (created["id"],)
            ).fetchone()
            conn.execute(
                "INSERT INTO automation_run "
                "(task_id, user_id, task_name, status, trigger, started_at, finished_at) "
                "VALUES (?, ?, ?, 'success', 'manual', ?, ?)",
                (
                    created["id"],
                    task_row["user_id"],
                    created["name"],
                    "2026-09-03 10:00:00",
                    "2026-09-03 10:01:00",
                ),
            )

        due = collect_due_task_ids(now=datetime(2026, 9, 3, 23, 59, 0))

        self.assertNotIn(created["id"], due)

    def test_repeat_task_manual_run_does_not_shift_schedule(self):
        from app.automation_runner import collect_due_task_ids

        created = self._create(
            name="重复任务手动运行不影响定时",
            plan_type="repeat",
            schedule_value="00:01",
        )
        with get_conn() as conn:
            task_row = conn.execute(
                "SELECT user_id FROM automation_task WHERE id = ?", (created["id"],)
            ).fetchone()
            conn.execute(
                "INSERT INTO automation_run "
                "(task_id, user_id, task_name, status, trigger, started_at, finished_at) "
                "VALUES (?, ?, ?, 'success', 'manual', ?, ?)",
                (
                    created["id"],
                    task_row["user_id"],
                    created["name"],
                    "2026-09-03 10:00:00",
                    "2026-09-03 10:01:00",
                ),
            )

        due = collect_due_task_ids(now=datetime(2026, 9, 3, 23, 59, 0))

        self.assertIn(created["id"], due)

    def test_once_task_waiting_for_user_remains_confirmable(self):
        created = self._create(name="单次待确认", plan_type="once")
        _complete_one_off_task(created, "schedule", {"status": "waiting_user"})
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, enabled FROM automation_task WHERE id = ?",
                (created["id"],),
            ).fetchone()
        self.assertEqual(row["status"], "active")
        self.assertTrue(bool(row["enabled"]))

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
        self.assertRegex(row["output_name"], r"^立即跑_\d{8}_\d{4}\.md$")
        mock_ask.assert_called()
        roles = [c.kwargs.get("role") for c in mock_ask.call_args_list]
        self.assertIn("executor", roles)
        # 无 notify_channel / params.notify 时合成路径默认不推送，不调用 summarize。
        self.assertNotIn("summarize", roles)
        backends = [c.kwargs.get("backend") for c in mock_ask.call_args_list]
        self.assertTrue(all(b is None for b in backends))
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
    def test_run_empty_answer_becomes_emergency_partial_report(self, mock_ask):
        mock_ask.return_value = _fail_result("无 answer")
        created = self._create(name="空答案", task_type="W2_WATCH_REASON")
        res = self.client.post(
            f"/api/automations/{created['id']}/run", headers=self.headers
        )
        self.assertEqual(res.status_code, 202, res.text)
        data = self._wait_task_runs(created["id"])
        row = data["runs"][0]
        self.assertEqual(row["status"], "partial")
        self.assertEqual(row["outcome_status"], "emergency")
        self.assertFalse(row["publishable"])
        self.assertIsNone(row["error"])
        self.assertTrue(row["output_name"])

    def test_legacy_success_without_outcome_maps_to_success(self):
        created = self._create(name="历史成功映射")
        with get_conn() as conn:
            user_id = conn.execute(
                "SELECT user_id FROM automation_task WHERE id = ?", (created["id"],)
            ).fetchone()["user_id"]
            conn.execute(
                "INSERT INTO automation_run "
                "(task_id, user_id, task_name, status, trigger) "
                "VALUES (?, ?, ?, 'success', 'manual')",
                (created["id"], user_id, "历史成功映射"),
            )
        listed = self.client.get(
            "/api/automations/runs",
            headers=self.headers,
            params={"task_id": created["id"]},
        )
        self.assertEqual(listed.status_code, 200, listed.text)
        row = listed.json()["runs"][0]
        self.assertEqual(row["status"], "success")
        self.assertEqual(row["outcome_status"], "success")
        self.assertIsNone(row["report_quality_score"])

    def test_report_outcome_classification(self):
        self.assertEqual(
            classify_report_outcome(
                status="success", finalization_method="emergency"
            ),
            "emergency",
        )
        self.assertEqual(
            classify_report_outcome(status="success", quality_band="warn"),
            "partial",
        )
        self.assertEqual(
            classify_report_outcome(status="success", quality_band="pass"),
            "success",
        )
        self.assertEqual(
            classify_report_outcome(
                status="success", quality_band="warn", quality_to_outcome=False
            ),
            "success",
        )
        self.assertIsNone(classify_report_outcome(status="failed"))

    @patch("app.notify.send_notification")
    @patch("app.automation_runner._summarize_for_push", return_value="已有材料摘要")
    @patch("app.automation_runner._read_output_content", return_value="# 报告\n正文")
    def test_emergency_notification_is_not_labeled_success(
        self, _read, _summary, send
    ):
        _notify_run_result(
            {"id": 1, "user_id": 7, "name": "金银新闻"},
            "success",
            88,
            "report.md",
            "report.md",
            None,
            warning="当日证据不足",
            outcome_status="emergency",
            report_quality_score=42,
            report_quality_band="warn",
        )

        payload = send.call_args.args[2]
        self.assertEqual(payload["title"], "【数据待补】金银新闻")
        self.assertNotIn("质量 warn/42", payload["body"])
        self.assertEqual(payload["outcome_status"], "emergency")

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
                "warning",
                "outcome_status",
                "publishable",
                "report_quality_score",
                "report_quality_band",
                "created_at",
                "pending",
                "confirm_answer",
                "confirmed_at",
                "proposal",
                "proposal_status",
            },
        )

    @patch("app.automation_runner.invoke_agent")
    def test_generate_fallback_task_draft(self, mock_ask):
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
        body = res.json()
        self.assertIn("## 执行指引", body["prompt"])
        self.assertIn("## 汇报指引", body["prompt"])
        self.assertEqual(body["task_draft"]["contract"], "TaskDraft")
        self.assertEqual(body["task_draft"]["objective"]["value"], "测试降级")
        self.assertEqual(
            body["task_draft"]["universe"]["symbols"]["value"], ["AAPL"]
        )
        self.assertTrue(body["task_draft"]["completion_criteria"])
        self.assertEqual(body["task_draft"]["clarification"]["field"], "schedule")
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
                    "max_iter": kwargs.get("max_iter"),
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
            self.assertEqual(captured[-1]["max_iter"], 100)
            self.assertIsNone(captured[-1]["tools_allowlist"])
            invoke_agent("hi", role="")
            self.assertEqual(captured[-1]["role"], "invest")
            invoke_agent("hi", role=None)
            self.assertEqual(captured[-1]["role"], "invest")
            invoke_agent("hi", role="executor")
            self.assertEqual(captured[-1]["role"], "executor")
            allow = captured[-1]["tools_allowlist"]
            self.assertIn("quote_a_realtime", allow)
            self.assertIn("read_run_file", allow)
            self.assertIn("read_snapshot_file", allow)
            self.assertIn("fin_data_query", allow)
            self.assertIn("list_skills", allow)
            self.assertIn("web_search", allow)
            self.assertNotIn("ask_user", allow)
            invoke_agent("need", backend="auto", role="creator")
            self.assertEqual(captured[-1]["role"], "creator")
            self.assertEqual(captured[-1]["backend"], "pro")
            invoke_agent(
                "emit",
                role="executor",
                emit="silent_if_miss",
                max_iter=4,
                timeout_sec=30,
            )
            self.assertEqual(captured[-1]["max_iter"], 100)
            from dataclasses import replace

            from app.automation_config import AutomationEngineConfig

            child_config = replace(
                AutomationEngineConfig.defaults(), child_max_rounds=14
            )
            with patch(
                "app.automation_config.get_automation_config",
                return_value=child_config,
            ):
                invoke_agent("child", role="automation_child", max_iter=6)
            self.assertEqual(captured[-1]["max_iter"], 14)

    def test_invoke_agent_timeout_fails_run_and_releases_lock(self):
        from dataclasses import replace

        from app.automation_config import AutomationEngineConfig

        cancel_events = []
        events_lock = threading.Lock()

        async def slow_llm(*_args, **_kwargs):
            cancelled = threading.Event()
            with events_lock:
                cancel_events.append(cancelled)
            try:
                await asyncio.sleep(5)
            finally:
                cancelled.set()

        fast_config = replace(
            AutomationEngineConfig.defaults(), wall_timeout_sec=0.1
        )
        with (
            patch(
                "app.automation_config.get_automation_config",
                return_value=fast_config,
            ),
            patch(
                "app.agent_runtime.chat_completion",
                side_effect=slow_llm,
            ) as mock_llm,
            patch("app.llm.resolve_model_timeout_sec", return_value=5.0),
            patch("app.scripts_runner._executor_allowlist", return_value=[]),
            patch("app.automation_runner._notify_run_result"),
        ):
            direct_started = time.monotonic()
            direct = invoke_agent(
                "超时测试 prompt", role="executor", tools_allowlist=[]
            )
            direct_elapsed = time.monotonic() - direct_started

            self.assertFalse(direct["ok"])
            self.assertEqual(direct["answer"], "")
            self.assertIn("超时", direct["error"])
            self.assertEqual(direct["model"], "flash")
            self.assertEqual(direct["usage"], {})
            self.assertEqual(mock_llm.call_count, 1)
            self.assertLess(direct_elapsed, 0.5)
            self.assertTrue(cancel_events[0].wait(0.5))

            created = self._create(name="整体超时", task_type="W2_WATCH_REASON")
            task_id = created["id"]
            run_started = time.monotonic()
            run_result = run_automation_task(task_id, "manual")
            run_elapsed = time.monotonic() - run_started

            self.assertFalse(run_result.get("skipped"))
            self.assertEqual(run_result["status"], "failed")
            self.assertIn("超时", run_result["error"] or "")
            self.assertEqual(mock_llm.call_count, 2)
            self.assertLess(run_elapsed, 0.5)
            self.assertTrue(cancel_events[1].wait(0.5))

        with get_conn() as conn:
            run_row = conn.execute(
                "SELECT status, error FROM automation_run WHERE id = ?",
                (run_result["run_id"],),
            ).fetchone()
        self.assertEqual(run_row["status"], "failed")
        self.assertIn("超时", run_row["error"] or "")
        with get_conn() as conn:
            running_count = conn.execute(
                "SELECT COUNT(*) AS n FROM automation_run "
                "WHERE task_id = ? AND status = 'running'",
                (task_id,),
            ).fetchone()["n"]
        self.assertEqual(running_count, 0)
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

    def test_invoke_agent_retries_share_one_wall_deadline(self):
        from dataclasses import replace

        from app.automation_config import AutomationEngineConfig

        class _Failure:
            answer = ""
            error = "上游失败"
            usage = None

        def slow_failure(*_args, **_kwargs):
            time.sleep(0.06)
            return _Failure()

        fast_config = replace(
            AutomationEngineConfig.defaults(),
            wall_timeout_sec=0.1,
            retry_attempts=3,
        )
        with (
            patch(
                "app.automation_config.get_automation_config",
                return_value=fast_config,
            ),
            patch(
                "app.automation_runner.run_agent_sync",
                side_effect=slow_failure,
            ) as mock_run,
        ):
            started = time.monotonic()
            out = invoke_agent("重试整体墙钟", role="executor", tools_allowlist=[])
            elapsed = time.monotonic() - started

        self.assertFalse(out["ok"])
        self.assertIn("超时", out["error"])
        self.assertEqual(mock_run.call_count, 1)
        self.assertLess(elapsed, 0.3)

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
