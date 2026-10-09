# -*- coding: utf-8 -*-
"""一刀切自动化管线：预算、manifest 安全与旧 task.json 冒烟。"""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import unittest
import uuid
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_workspace = tempfile.mkdtemp(prefix="myfund-unified-workspace-")
_tasks = tempfile.mkdtemp(prefix="myfund-unified-tasks-")
os.environ["MYFUND_ARTIFACTS_ROOT"] = _workspace
os.environ["MYFUND_TASKS_ROOT"] = _tasks
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"

from app import config  # noqa: E402
from app.agent_tools import invoke_tool  # noqa: E402
from app.automation_runner import (  # noqa: E402
    effective_agent_wall_timeout,
    run_automation_task,
)
from app.llm import resolve_default_backend  # noqa: E402
from app.run_workspace import (  # noqa: E402
    RunWorkspaceError,
    RunWorkspacePathError,
    build_run_injection,
    create_run_workspace,
    read_manifest,
    read_run_file,
    record_judge_result,
    record_stage_output,
    write_run_report,
)


class RunWorkspaceTests(unittest.TestCase):
    def test_legacy_run_does_not_fabricate_a_current_strategy_snapshot(self):
        create_run_workspace(9, 44, 101, task_definition={"pipeline": []})
        with self.assertRaisesRegex(RunWorkspaceError, "拒绝用当前配置补写"):
            create_run_workspace(
                9,
                44,
                101,
                task_definition={"pipeline": []},
                strategy_snapshot={"schema_version": 1},
            )

    def test_run_contract_is_recursively_redacted_and_immutable(self):
        task_definition = {
            "pipeline": ["fetch.py"],
            "params": {
                "window": 20,
                "provider": {"api_key": "hidden", "max_tokens": 2048},
            },
        }
        strategy_snapshot = {
            "schema_version": 1,
            "definition_hash": "definition-v1",
            "definition": {"trigger": {"conditions": {"token": "hidden"}}},
            "execution": {"pipeline": ["fetch.py"]},
        }
        root = create_run_workspace(
            8,
            43,
            100,
            task_definition=task_definition,
            config_snapshot={"wall_timeout_sec": 600, "client_secret": "hidden"},
            strategy_snapshot=strategy_snapshot,
        )
        # Idempotent recovery with the exact same contract remains allowed.
        self.assertEqual(
            create_run_workspace(
                8,
                43,
                100,
                task_definition=task_definition,
                config_snapshot={"wall_timeout_sec": 600, "client_secret": "hidden"},
                strategy_snapshot=strategy_snapshot,
            ),
            root,
        )
        manifest = read_manifest(root)
        rendered = json.dumps(manifest, ensure_ascii=False)
        self.assertNotIn("hidden", rendered)
        self.assertIn("task_definition_hash", manifest)
        self.assertIn("config_hash", manifest)
        self.assertIn("strategy_hash", manifest)
        self.assertEqual(
            manifest["task_definition"]["params"]["provider"]["max_tokens"], 2048
        )

        with self.assertRaisesRegex(RunWorkspaceError, "已冻结"):
            create_run_workspace(
                8,
                43,
                100,
                task_definition={**task_definition, "pipeline": ["changed.py"]},
            )
        with self.assertRaisesRegex(RunWorkspaceError, "已冻结"):
            create_run_workspace(
                8,
                43,
                100,
                strategy_snapshot={**strategy_snapshot, "schema_version": 2},
            )
        with self.assertRaisesRegex(RunWorkspaceError, "已冻结"):
            create_run_workspace(
                8,
                43,
                100,
                config_snapshot={"wall_timeout_sec": 601},
            )

    def test_manifest_injection_and_current_run_path_guard(self):
        root = create_run_workspace(
            7,
            42,
            99,
            task_definition={"pipeline": ["fetch.py"]},
            config_snapshot={"max_iter": 100, "wall_timeout_sec": 600},
        )
        record_stage_output(
            root,
            index=1,
            stage="fetch.py",
            result={"ok": True, "data": {"symbol": "600519", "blob": "X" * 5000}},
            input_stage=True,
        )
        record_judge_result(
            root,
            {"continue": True, "reason": "命中", "evidence": {"hit": True}},
        )
        report = write_run_report(root, "# 报告\n\n结论：完成。")

        injection = build_run_injection(root)
        self.assertIn(str(root / "manifest.json"), injection)
        self.assertIn("read_run_file", injection)
        self.assertIn("优先使用 inputs/", injection)
        self.assertNotIn("X" * 2100, injection)
        self.assertEqual(read_run_file(root, report), "# 报告\n\n结论：完成。")
        with self.assertRaises(RunWorkspacePathError):
            read_run_file(root, "../other-run/manifest.json")

        allowed = asyncio.run(
            invoke_tool(
                "read_run_file",
                {"path": str(root / "manifest.json")},
                context={"_run_workspace": str(root), "user_id": 7},
            )
        )
        denied = asyncio.run(
            invoke_tool(
                "read_run_file",
                {"path": "/etc/passwd"},
                context={"_run_workspace": str(root), "user_id": 7},
            )
        )
        self.assertIn('"schema_version": 2', allowed)
        self.assertIn("当前运行目录", denied)


class ModelAndBudgetTests(unittest.TestCase):
    def test_default_backend_uses_default_alias_and_falls_back_flash(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute(
            "CREATE TABLE model (id INTEGER, key TEXT, enabled INTEGER, "
            "is_default INTEGER, sort_order INTEGER)"
        )
        conn.execute(
            "INSERT INTO model VALUES (1, 'configured-default', 1, 1, 0)"
        )
        with patch("app.db.get_conn", return_value=nullcontext(conn)):
            self.assertEqual(resolve_default_backend(), "configured-default")
        with patch("app.db.get_conn", side_effect=RuntimeError("no table")):
            self.assertEqual(resolve_default_backend(), "flash")
        conn.close()

    def test_wall_clock_defaults_600_and_is_not_uplifted_by_llm_timeout(self):
        self.assertEqual(float(config.AUTOMATION_AGENT_TIMEOUT_SEC), 600.0)
        with patch("app.llm.resolve_model_timeout_sec", return_value=1200.0):
            self.assertEqual(effective_agent_wall_timeout("default", 100.0), 100.0)
            self.assertEqual(effective_agent_wall_timeout("default", 600.0), 600.0)


class LegacyTaskSmokeTests(unittest.TestCase):
    def test_old_timeout_task_runs_unified_main_flow_with_mock_llm(self):
        task_id = 91001
        task_dir = Path(_tasks) / str(task_id)
        task_dir.mkdir(parents=True, exist_ok=True)
        (task_dir / "task.json").write_text(
            json.dumps(
                {
                    "name": "旧任务冒烟",
                    "pipeline": [],
                    "judge": None,
                    "needs_harness": False,
                    "harness_role": "executor",
                    "timeout_sec": 60,
                    "emit": "silent_if_miss",
                    "on_no_trigger": "silent",
                    "params": {"symbol": "600519"},
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        task = {
            "id": task_id,
            "user_id": 7,
            "name": "旧任务冒烟",
            "description": "验证 timeout_sec=60 被忽略",
            "prompt": "## 目标\n验证旧任务兼容",
            "task_type": "W3_CONDITION",
            "symbols": '["600519"]',
        }
        finalized: list[dict] = []

        def _finalize(run_id, **kwargs):
            finalized.append(kwargs)
            return int(run_id or 501)

        def _orchestrate(_task, pkg, _root, prompt, user_id, context, *, invoke):
            return invoke(
                prompt,
                role=str(pkg.get("harness_role") or "executor"),
                user_id=user_id,
                context=context,
                tools_allowlist=[],
            )

        from app.db import get_conn
        from app.tests import set_points_balance

        with get_conn() as conn:
            conn.execute(
                "INSERT IGNORE INTO user (id, username, password_hash) VALUES (7, ?, ?)",
                (f"unified-smoke-{uuid.uuid4().hex}", "test"),
            )
        set_points_balance(7, 1_000_000)
        with (
            patch("app.automation_runner.try_acquire_task", return_value=True),
            patch("app.automation_runner._load_task", return_value=task),
            patch("app.automation_runner._insert_run", return_value=501),
            patch("app.automation_runner._finalize_run", side_effect=_finalize),
            patch("app.automation_runner.settle_stale_runs"),
            patch("app.automation_runner._try_snapshot_injection", return_value=""),
            patch("app.automation_runner._notify_run_result"),
            patch("app.automation_runner.charge_automation_run"),
            patch("app.points.get_balance", return_value=1000),
            patch(
                "app.automation_orchestrator.run_orchestrated_agent_phase",
                side_effect=_orchestrate,
            ),
            patch(
                "app.automation_runner.automation_config_snapshot",
                return_value={
                    "backend": "configured-default",
                    "max_iter": 100,
                    "wall_timeout_sec": 600,
                },
            ),
            patch(
                "app.automation_runner.invoke_agent",
                return_value={
                    "ok": True,
                    "answer": "# 兼容报告\n\n结论：旧 task.json 已由统一 Agent 管线完成。",
                    "error": "",
                    "model": "configured-default",
                    "usage": None,
                },
            ) as mock_agent,
        ):
            out = run_automation_task(task_id, "manual")

        self.assertEqual(out["status"], "success", out)
        self.assertRegex(out["output_name"], r"^旧任务冒烟_\d{8}_\d{4}\.md$")
        self.assertEqual(mock_agent.call_count, 1)
        self.assertEqual(mock_agent.call_args.kwargs.get("role"), "executor")
        self.assertIn("manifest:", mock_agent.call_args.args[0])
        manifest = json.loads(Path(out["manifest_path"]).read_text(encoding="utf-8"))
        self.assertNotIn("timeout_sec", manifest["task_definition"])
        self.assertNotIn("emit", manifest["task_definition"])
        self.assertFalse(manifest["task_definition"]["needs_harness"])
        self.assertIn("data_plan", manifest["task_definition"])
        self.assertEqual(
            manifest["task_definition"]["data_plan"]["quotes"]["symbols"],
            ["600519"],
        )
        self.assertEqual(manifest["config"]["max_iter"], 100)
        self.assertEqual(finalized[-1]["status"], "success")


if __name__ == "__main__":
    unittest.main()
