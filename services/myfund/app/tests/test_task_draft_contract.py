"""R1-B 创建链路：TaskDraft 契约、构建透传与单次调度。"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_tasks = tempfile.mkdtemp(prefix="myfund-task-draft-")
_prev_tasks = os.environ.get("MYFUND_TASKS_ROOT")
os.environ["MYFUND_TASKS_ROOT"] = _tasks
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"


def tearDownModule():
    if _prev_tasks is None:
        os.environ.pop("MYFUND_TASKS_ROOT", None)
    else:
        os.environ["MYFUND_TASKS_ROOT"] = _prev_tasks
    shutil.rmtree(_tasks, ignore_errors=True)


from app.automation import (
    ALLOWED_TRANSITIONS,
    AUTOMATION_LIFECYCLE_SCHEMA_VERSION,
    AUTOMATION_STATE_TRANSITIONS,
    AutomationCreate,
    _raise_if_not_runnable,
    can_transition,
    resolve_create_definition,
    validate_schedule_fields,
)
from app.build_planner import plan_task_package
from app.scheduler import next_run_for


class TaskDraftContractTests(unittest.TestCase):
    def test_legacy_task_draft_without_execution_profile_stays_compatible(self):
        body = AutomationCreate(
            name="旧草案",
            task_type="CUSTOM_RESEARCH",
            schedule_type="daily",
            schedule_value="09:05",
        )
        self.assertIsNone(body.execution_profile)
        self.assertNotIn("execution_profile", resolve_create_definition(body))

    def test_non_screen_template_execution_profile_reaches_definition(self):
        template = {
            "id": 17,
            "key": "SCREEN_TEMPLATE",
            "task_type": "CUSTOM_RESEARCH",
            "schedule": {"planType": "repeat"},
            "var_defaults": {},
            "card_config": {
                "execution_kind": "single_asset_research",
                "subject_type": "asset",
                "subject_scope": "single",
                "pipeline": "aggregate",
                "requires_advice_safety": True,
            },
        }
        body = AutomationCreate(
            name="模板筛选",
            task_type="CUSTOM_RESEARCH",
            schedule_type="daily",
            schedule_value="09:05",
            template_id="SCREEN_TEMPLATE",
        )
        with patch("app.templates.get_template_definition", return_value=template):
            definition = resolve_create_definition(body)
        self.assertEqual(
            definition["execution_profile"],
            {
                "execution_kind": "single_asset_research",
                "subject_type": "asset",
                "subject_scope": "single",
                "pipeline": "aggregate",
                "requires_advice_safety": True,
                "analysis_topk": 10,
                "schema_version": 1,
            },
        )

    def test_create_model_declares_semantics_and_forbids_unknown_fields(self):
        body = AutomationCreate(
            name="统一草案",
            task_type="CUSTOM_RESEARCH",
            schedule_type="daily",
            schedule_value="9:05",
            source="custom",
            plan_type="once",
            params={"topic": "低空经济"},
            conditions={"logic": "AND"},
            universe={"mode": "screening", "filters": {"market": "A"}},
            required_dimensions=["capital_flow"],
            optional_dimensions=["news"],
            metrics=[{"key": "net_inflow"}],
            output_contract={"format": "brief"},
        )
        self.assertEqual(body.schedule_value, "09:05")
        self.assertEqual(body.universe.mode, "screening")
        self.assertIsNone(body.lifecycle_schema_version)
        self.assertIsNone(body.completion_policy)
        persisted = resolve_create_definition(body)
        self.assertEqual(persisted["lifecycle_schema_version"], 1)
        self.assertEqual(persisted["completion_policy"], "any_terminal")
        with self.assertRaises(ValidationError):
            AutomationCreate(
                name="静默字段",
                task_type="CUSTOM",
                schedule_type="daily",
                schedule_value="09:00",
                silently_lost=True,
            )

    def test_versioned_lifecycle_contract_declares_every_legal_edge(self):
        expected = {
            "draft": {"building", "pending_approval", "rejected"},
            "pending_approval": {"building", "rejected"},
            "building": {"active", "failed"},
            "active": {"paused", "completed"},
            "paused": {"active", "completed"},
            "failed": {"building"},
            "rejected": set(),
            "completed": set(),
        }
        self.assertEqual(AUTOMATION_LIFECYCLE_SCHEMA_VERSION, 1)
        self.assertIs(
            ALLOWED_TRANSITIONS,
            AUTOMATION_STATE_TRANSITIONS[AUTOMATION_LIFECYCLE_SCHEMA_VERSION],
        )
        self.assertEqual(
            {state: set(targets) for state, targets in ALLOWED_TRANSITIONS.items()},
            expected,
        )
        for source, targets in expected.items():
            for destination in expected:
                self.assertEqual(
                    can_transition(source, destination),
                    destination in targets,
                    f"unexpected lifecycle edge {source} -> {destination}",
                )

    def test_paused_task_is_manually_runnable(self):
        _raise_if_not_runnable({"status": "paused"})

    def test_creation_schedule_validation_matches_scheduler(self):
        for kind, value in (
            ("daily", "25:00"),
            ("interval", "0m"),
            ("cron", "0 8 32 * *"),
            ("cron", "0 8 31 2 *"),
            ("cron", "0 8 * 1-13 *"),
        ):
            with self.assertRaises(ValueError):
                validate_schedule_fields(kind, value)
        self.assertEqual(
            validate_schedule_fields("cron", "15 7 * * 1-5")[:2],
            ("cron", "15 7 * * 1-5"),
        )
        self.assertEqual(
            validate_schedule_fields("cron", "0,30 8 1,15 9,10 *")[:2],
            ("cron", "0,30 8 1,15 9,10 *"),
        )

    def test_cron_validation_reports_the_invalid_field(self):
        with self.assertRaisesRegex(ValueError, "日期超出范围"):
            validate_schedule_fields("cron", "0 8 32 * *")
        with self.assertRaisesRegex(ValueError, "日期、月份与星期组合永远不会触发"):
            validate_schedule_fields("cron", "0 8 31 2 *")

    def test_task_draft_reaches_task_json(self):
        task_id = 99101
        out = plan_task_package(
            {
                "id": task_id,
                "name": "资金流筛选",
                "description": "筛选资金流异动",
                "task_type": "CUSTOM_RESEARCH",
                "schedule_type": "daily",
                "schedule_value": "09:00",
                "params": {"min_inflow": 1000000},
                "source": "auto",
                "template_id": "flow-alt",
                "plugin": "capital-flow",
                "plan_type": "once",
                "conditions": {"logic": "AND", "preset": ["net_inflow"]},
                "universe": {
                    "mode": "screening",
                    "asset_type": "stock",
                    "filters": {"market": "A"},
                },
                "required_dimensions": ["capital_flow"],
                "optional_dimensions": ["news"],
                "metrics": [{"key": "net_inflow"}],
                "output_contract": {"format": "brief"},
                "execution_profile": {
                    "execution_kind": "market_aggregate",
                    "subject_type": "market",
                    "subject_scope": "universe",
                    "pipeline": "aggregate",
                    "requires_advice_safety": False,
                },
            }
        )
        self.assertTrue(out["planned"], out)
        pkg = json.loads(
            (Path(out["package_path"]) / "task.json").read_text(encoding="utf-8")
        )
        self.assertEqual(pkg["params"], {"min_inflow": 1000000})
        self.assertEqual(pkg["universe"]["mode"], "screening")
        self.assertEqual(pkg["required_dimensions"], ["capital_flow"])
        self.assertEqual(pkg["output_contract"], {"format": "brief"})
        self.assertEqual(pkg["task_draft"]["plugin"], "capital-flow")
        self.assertEqual(pkg["execution_profile"]["analysis_topk"], 10)
        self.assertEqual(
            pkg["task_draft"]["execution_profile"], pkg["execution_profile"]
        )

    def test_once_plan_has_no_second_due_time(self):
        task = {
            "schedule_type": "daily",
            "schedule_value": "08:30",
            "definition": json.dumps({"plan_type": "once"}),
        }
        now = datetime(2026, 9, 3, 9, 0)  # noqa: DTZ001 -- scheduler stores local naive timestamps
        self.assertIsNotNone(next_run_for(task, None, now=now))
        self.assertIsNone(next_run_for(task, "2026-09-03 08:30:00", now=now))

    def test_once_completion_policies_control_retry_schedule(self):
        base = {
            "schedule_type": "daily",
            "schedule_value": "08:30",
            "definition": {"plan_type": "once"},
        }
        last = "2026-09-03 08:30:00"
        now = datetime(2026, 9, 3, 9, 0)
        self.assertIsNone(
            next_run_for(base, last, now=now, last_run_status="failed")
        )
        success_only = {
            **base,
            "definition": {
                "plan_type": "once",
                "completion_policy": "success_only",
            },
        }
        self.assertEqual(
            next_run_for(
                success_only, last, now=now, last_run_status="partial"
            ),
            datetime(2026, 9, 4, 8, 30),
        )
        self.assertIsNone(
            next_run_for(
                success_only, last, now=now, last_run_status="success"
            )
        )
        publishable = {
            **base,
            "definition": {
                "plan_type": "once",
                "completion_policy": "publishable",
            },
        }
        self.assertEqual(
            next_run_for(publishable, last, now=now, last_run_status="silent"),
            datetime(2026, 9, 4, 8, 30),
        )
        self.assertIsNone(
            next_run_for(publishable, last, now=now, last_run_status="partial")
        )


if __name__ == "__main__":
    unittest.main()
