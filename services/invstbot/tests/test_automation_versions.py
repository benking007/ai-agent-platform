"""P2 A6/B2/E2 automation versioning and feedback-loop regressions."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("MYFUND_DB_NAME", "myfund_test")
os.environ.setdefault("MYFUND_TEST_RESET", "1")
os.environ.setdefault("MYFUND_ALLOW_DEV_SECRET", "1")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from fastapi import HTTPException  # noqa: E402

from app.agent_prompts import AUTOMATION_PARENT_SYNTHESIS_PROMPT  # noqa: E402
from app.automation import (  # noqa: E402
    AutomationFeedbackCreate,
    AutomationPatch,
    AutomationRollback,
    get_automation,
    get_task_feedback,
    insert_automation,
    list_automation_versions,
    patch_automation,
    rollback_automation,
    submit_run_feedback,
)
from app.automation_feedback import (  # noqa: E402
    extract_feedback_preferences,
    load_task_feedback_context,
)
from app.automation_prompt_context import (  # noqa: E402
    append_bounded_execution_context,
    build_execution_context,
)
from app.automation_runner import (  # noqa: E402
    compose_final_prompt,
    run_automation_task,
)
from app.build_service import _write_active  # noqa: E402
from app.db import get_conn, init_db, table_columns  # noqa: E402
from app.scripts_runner import load_task_package  # noqa: E402


class AutomationVersionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        self.tasks = tempfile.TemporaryDirectory()
        self.addCleanup(self.tasks.cleanup)
        self.old_tasks_root = os.environ.get("MYFUND_TASKS_ROOT")
        os.environ["MYFUND_TASKS_ROOT"] = self.tasks.name
        self.addCleanup(self._restore_tasks_root)
        username = f"version_{uuid.uuid4().hex}"
        with get_conn() as conn:
            self.user_id = int(
                conn.execute(
                    "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                    (username, "x"),
                ).lastrowid
            )
        self.user = {"id": self.user_id, "username": username}

    def _restore_tasks_root(self):
        if self.old_tasks_root is None:
            os.environ.pop("MYFUND_TASKS_ROOT", None)
        else:
            os.environ["MYFUND_TASKS_ROOT"] = self.old_tasks_root

    def _write_package(self, task_id: int, mode: str) -> None:
        task_dir = Path(self.tasks.name) / str(task_id)
        task_dir.mkdir(parents=True, exist_ok=True)
        (task_dir / "task.json").write_text(
            json.dumps(
                {
                    "schema_version": 2,
                    "pipeline": [],
                    "params": {"mode": mode},
                    "task_draft": {"params": {"mode": mode}},
                },
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )

    def _built_task(self) -> dict:
        task = insert_automation(
            self.user_id,
            name="可回滚任务",
            description="v1 说明",
            task_type="CUSTOM_VERSIONED",
            schedule_type="daily",
            schedule_value="09:30",
            status="building",
            prompt="构建前",
            definition={
                "params": {"mode": "draft"},
                "creator_task_draft": {"unresolved": []},
            },
        )
        self.assertEqual(task["definition_version"], 0)
        self._write_package(task["id"], "v1")
        _write_active(
            task["id"],
            "PROMPT_V1",
            definition={
                "schema_version": 1,
                "params": {"mode": "v1"},
                "creator_task_draft": {
                    "required_dimensions": ["v1-dimension"],
                    "unresolved": [],
                },
            },
        )
        with get_conn() as conn:
            row = conn.execute(
                "SELECT * FROM automation_task WHERE id = ?", (task["id"],)
            ).fetchone()
        self.assertEqual(int(row["definition_version"]), 1)
        return {**task, "definition_version": 1, "status": "active"}

    def _feedback_task_and_run(self) -> tuple[dict, int]:
        task = insert_automation(
            self.user_id,
            name="金银反馈任务",
            description="跟踪金银报告",
            task_type="W6_SCHEDULED_REPORT",
            schedule_type="daily",
            schedule_value="18:00",
            status="active",
            prompt="输出金银报告",
            definition={"params": {"topic": "金银"}},
        )
        with get_conn() as conn:
            run_id = int(
                conn.execute(
                    "INSERT INTO automation_run "
                    "(task_id, user_id, task_name, status, trigger) "
                    "VALUES (?, ?, ?, 'success', 'manual')",
                    (task["id"], self.user_id, task["name"]),
                ).lastrowid
            )
        return task, run_id

    def test_edit_rollback_appends_version_and_execution_uses_v1_contract(self):
        task = self._built_task()
        self._write_package(task["id"], "v2")
        edited = patch_automation(
            task["id"],
            AutomationPatch(prompt="PROMPT_V2", description="v2 说明"),
            self.user,
        )
        self.assertEqual(edited["definition_version"], 2)
        self.assertEqual(edited["prompt"], "PROMPT_V2")

        rolled = rollback_automation(
            task["id"],
            AutomationRollback(version=1, expected_current_version=2),
            self.user,
        )
        self.assertEqual(rolled["task"]["definition_version"], 3)
        self.assertEqual(rolled["task"]["prompt"], "PROMPT_V1")
        self.assertEqual(rolled["task"]["description"], "v1 说明")
        self.assertEqual(rolled["rolled_back_to_version"], 1)
        self.assertEqual(load_task_package(task["id"])["params"], {"mode": "v1"})

        history = list_automation_versions(task["id"], self.user)
        self.assertEqual(history["current_version"], 3)
        self.assertEqual([item["version"] for item in history["versions"]], [3, 2, 1])
        self.assertEqual(history["versions"][0]["change_note"], "回滚到 v1")
        self.assertEqual(
            history["versions"][0]["strategy_revision_id"],
            history["versions"][2]["strategy_revision_id"],
        )

        captured: dict[str, object] = {}

        def execute(task_id, trigger, **kwargs):
            del trigger
            from app.automation_runner import _load_task
            from app.scripts_runner import task_definition_for_run

            runtime_task = _load_task(task_id)
            runtime = task_definition_for_run(
                task_id, runtime_task, load_task_package(task_id)
            )
            captured["prompt"] = runtime_task["prompt"]
            captured["params"] = runtime["params"]
            captured["revision_id"] = runtime_task["strategy_revision_id"]
            run_context = {
                "run_date": "2026-09-06",
                "timezone": "Asia/Shanghai",
                "window_start": "2026-09-06T00:00:00+08:00",
                "window_end": "2026-09-06T12:00:00+08:00",
            }
            compiled = compose_final_prompt(runtime_task, run_context=run_context)
            captured["dynamic_prompt"] = append_bounded_execution_context(
                compiled + ("\n运行契约基座。" * 400),
                build_execution_context(
                    run_context=run_context,
                    previous_run={
                        "reference": "run_id=100/final/report.md",
                        "conclusion": "上一轮仍有缺口",
                    },
                    current_data={"source": "current-run"},
                ),
                stage="finalize",
                fixed_prefix=AUTOMATION_PARENT_SYNTHESIS_PROMPT,
            )
            with get_conn() as conn:
                conn.execute(
                    "UPDATE automation_run SET status = 'success', finished_at = ? "
                    "WHERE id = ?",
                    ("2026-09-06 12:00:00", kwargs["run_id"]),
                )
            return {
                "skipped": False,
                "run_id": kwargs["run_id"],
                "status": "success",
                "output_name": None,
                "output_path": None,
                "error": None,
            }

        with patch("app.scripts_runner.run_task_with_scripts", side_effect=execute):
            result = run_automation_task(task["id"], "manual")
        self.assertEqual(result["status"], "success")
        self.assertEqual(captured["prompt"], "PROMPT_V1")
        self.assertEqual(captured["params"], {"mode": "v1"})
        self.assertEqual(captured["revision_id"], rolled["strategy_revision_id"])
        self.assertIn("PROMPT_V1", captured["dynamic_prompt"])
        self.assertNotIn("PROMPT_V2", captured["dynamic_prompt"])
        self.assertIn("2026-09-06", captured["dynamic_prompt"])
        self.assertIn("run_id=100/final/report.md", captured["dynamic_prompt"])

    def test_version_list_and_rollback_are_user_isolated_and_optimistic(self):
        task = self._built_task()
        patch_automation(task["id"], AutomationPatch(prompt="PROMPT_V2"), self.user)
        with get_conn() as conn:
            other_id = int(
                conn.execute(
                    "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                    (f"other_{uuid.uuid4().hex}", "x"),
                ).lastrowid
            )
        other = {"id": other_id, "username": "other"}
        with self.assertRaises(HTTPException) as hidden_list:
            list_automation_versions(task["id"], other)
        self.assertEqual(hidden_list.exception.status_code, 404)
        with self.assertRaises(HTTPException) as hidden_rollback:
            rollback_automation(task["id"], AutomationRollback(version=1), other)
        self.assertEqual(hidden_rollback.exception.status_code, 404)
        with self.assertRaises(HTTPException) as stale:
            rollback_automation(
                task["id"],
                AutomationRollback(version=1, expected_current_version=1),
                self.user,
            )
        self.assertEqual(stale.exception.status_code, 409)
        self.assertEqual(stale.exception.detail["current_version"], 2)

    def test_concurrent_edits_allocate_monotonic_unique_versions(self):
        task = self._built_task()

        def edit(index: int) -> int:
            result = patch_automation(
                task["id"],
                AutomationPatch(prompt=f"PROMPT_CONCURRENT_{index}"),
                self.user,
            )
            return int(result["definition_version"])

        with ThreadPoolExecutor(max_workers=2) as pool:
            versions = sorted(pool.map(edit, (1, 2)))
        self.assertEqual(versions, [2, 3])
        history = list_automation_versions(task["id"], self.user)
        self.assertEqual([item["version"] for item in history["versions"]], [3, 2, 1])
        self.assertEqual(len({item["version"] for item in history["versions"]}), 3)

    def test_listing_a_legacy_task_lazily_creates_baseline_version(self):
        task = self._built_task()
        with get_conn() as conn:
            conn.execute(
                "DELETE FROM automation_task_version WHERE task_id = ?", (task["id"],)
            )
            conn.execute(
                "UPDATE automation_task SET definition_version = 0 WHERE id = ?",
                (task["id"],),
            )

        history = list_automation_versions(task["id"], self.user)

        self.assertEqual(history["current_version"], 1)
        self.assertEqual(len(history["versions"]), 1)
        self.assertEqual(history["versions"][0]["change_note"], "A6 基线快照")
        self.assertEqual(history["versions"][0]["created_by"], "system:a6-migration")

    def test_package_edit_is_compensated_when_version_write_fails(self):
        task = self._built_task()
        package_path = Path(self.tasks.name) / str(task["id"]) / "task.json"
        before = package_path.read_bytes()

        with (
            patch(
                "app.automation_versions.record_automation_task_version",
                side_effect=RuntimeError("version insert failed"),
            ),
            self.assertRaisesRegex(RuntimeError, "version insert failed"),
        ):
            patch_automation(
                task["id"], AutomationPatch(symbols=["600519.SH"]), self.user
            )

        self.assertEqual(package_path.read_bytes(), before)
        with get_conn() as conn:
            row = conn.execute(
                "SELECT symbols, definition_version FROM automation_task WHERE id = ?",
                (task["id"],),
            ).fetchone()
        self.assertEqual(json.loads(row["symbols"]), [])
        self.assertEqual(int(row["definition_version"]), 1)

    def test_operational_status_and_enabled_stay_in_sync_without_versions(self):
        task = self._built_task()

        paused = patch_automation(
            task["id"], AutomationPatch(status="paused"), self.user
        )

        self.assertEqual(paused["status"], "paused")
        self.assertFalse(paused["enabled"])
        self.assertEqual(paused["definition_version"], 1)

        active = patch_automation(
            task["id"], AutomationPatch(status="active"), self.user
        )

        self.assertEqual(active["status"], "active")
        self.assertTrue(active["enabled"])

        paused_by_enabled = patch_automation(
            task["id"], AutomationPatch(enabled=False), self.user
        )

        self.assertEqual(paused_by_enabled["status"], "paused")
        self.assertFalse(paused_by_enabled["enabled"])
        history = list_automation_versions(task["id"], self.user)
        self.assertEqual([item["version"] for item in history["versions"]], [1])

    def test_schema_and_routes_include_automation_versions(self):
        with get_conn() as conn:
            self.assertIn("definition_version", table_columns(conn, "automation_task"))
            self.assertTrue(table_columns(conn, "automation_task_version"))
            self.assertTrue(table_columns(conn, "automation_task_feedback"))
        from app.main import app

        paths = set(app.openapi()["paths"])
        self.assertIn("/api/automations/{task_id}/versions", paths)
        self.assertIn("/api/automations/{task_id}/rollback", paths)
        self.assertIn("/api/automations/{task_id}/feedback", paths)
        self.assertIn("/api/automations/runs/{run_id}/feedback", paths)

    def test_feedback_create_update_aggregate_and_user_isolation(self):
        task, run_id = self._feedback_task_and_run()
        version_before = int(task["definition_version"])

        created = submit_run_feedback(
            run_id,
            AutomationFeedbackCreate(
                helpful=True,
                comment="下次多关注白银；结论部分更关注风险",
            ),
            self.user,
        )
        self.assertTrue(created["created"])
        self.assertEqual(created["aggregate"]["total"], 1)
        self.assertEqual(created["aggregate"]["helpful_count"], 1)
        self.assertEqual(
            created["feedback_preferences"],
            ["下次多关注白银", "结论部分更关注风险"],
        )

        updated = submit_run_feedback(
            run_id,
            AutomationFeedbackCreate(helpful=False, comment="以后重点分析回撤风险"),
            self.user,
        )
        self.assertFalse(updated["created"])
        self.assertEqual(updated["aggregate"]["total"], 1)
        self.assertEqual(updated["aggregate"]["helpful_count"], 0)
        self.assertEqual(updated["aggregate"]["unhelpful_count"], 1)
        self.assertEqual(updated["feedback_preferences"], ["以后重点分析回撤风险"])

        detail = get_automation(task["id"], self.user)
        self.assertEqual(detail["feedback_preferences"], ["以后重点分析回撤风险"])
        self.assertEqual(detail["definition_version"], version_before)

        with get_conn() as conn:
            other_id = int(
                conn.execute(
                    "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                    (f"feedback_other_{uuid.uuid4().hex}", "x"),
                ).lastrowid
            )
        other = {"id": other_id, "username": "feedback-other"}
        with self.assertRaises(HTTPException) as hidden_read:
            get_task_feedback(task["id"], limit=20, user=other)
        self.assertEqual(hidden_read.exception.status_code, 404)
        with self.assertRaises(HTTPException) as hidden_write:
            submit_run_feedback(
                run_id,
                AutomationFeedbackCreate(helpful=True),
                other,
            )
        self.assertEqual(hidden_write.exception.status_code, 404)

    def test_explicit_preferences_are_conservative_and_feed_b2_slot(self):
        self.assertEqual(
            extract_feedback_preferences("内容很丰富。多关注白银！更关注风险"),
            ["多关注白银", "更关注风险"],
        )
        self.assertEqual(extract_feedback_preferences("内容很丰富，数据可信"), [])

        task, run_id = self._feedback_task_and_run()
        submit_run_feedback(
            run_id,
            AutomationFeedbackCreate(
                helpful=True,
                comment="下次多关注白银，并说明来源时间",
            ),
            self.user,
        )
        persisted = load_task_feedback_context(task_id=task["id"], user_id=self.user_id)
        self.assertIn(f"run_id={run_id}", persisted)
        self.assertIn("来源：用户报告反馈", persisted)
        self.assertIn("下次多关注白银", persisted)

        runtime = {
            "run_date": "2026-09-07",
            "timezone": "Asia/Shanghai",
            "window_start": "2026-09-07T00:00:00+08:00",
            "window_end": "2026-09-07T18:00:00+08:00",
        }
        base = "# 报告任务\n" + ("保持分析角度自由，仅约束输出结构。" * 500)
        mocked_next_run_prompt = append_bounded_execution_context(
            base,
            build_execution_context(
                run_context=runtime,
                user_feedback=persisted,
            ),
            stage="finalize",
            fixed_prefix=AUTOMATION_PARENT_SYNTHESIS_PROMPT,
        )
        self.assertIn("用户反馈（偏好约束，非事实）", mocked_next_run_prompt)
        self.assertIn("下次多关注白银", mocked_next_run_prompt)
        self.assertIn(f"run_id={run_id}", mocked_next_run_prompt)


if __name__ == "__main__":
    unittest.main()
