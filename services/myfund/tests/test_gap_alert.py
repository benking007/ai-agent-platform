# -*- coding: utf-8 -*-
"""部分覆盖/缺口告警：同一指纹在窗口内不重复外发。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ["DB_ENGINE"] = "sqlite"
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"
os.environ["MYFUND_AGIM_ENABLED"] = "0"

from app.automation_orchestrator import _merge_specialist_unresolved_gaps  # noqa: E402
from app.gap_alert import (  # noqa: E402
    GAP_ALERT_WINDOW_SECONDS,
    claim_gap_alert,
    clear_gap_alert_dedupe,
    dedupe_gap_mappings,
    dedupe_gap_texts,
)
from app.orchestration_core import TokenBudget  # noqa: E402
from app.subagent_dispatch import SpecialistDispatchState  # noqa: E402
from app.workflow.kernel import NodeResult, WorkflowKernel  # noqa: E402
from app.workflow_notifications import (  # noqa: E402
    NOTIFICATION_DISCLAIMER,
    append_notification_footer,
)


class GapAlertDedupeTests(unittest.TestCase):
    def setUp(self):
        clear_gap_alert_dedupe()

    def test_texts_collapse_identical_and_near_rounds(self):
        kept = dedupe_gap_texts(
            [
                "日线缺失：600519 第 1 轮",
                "日线缺失：600519 第 2 轮",
                "  日线缺失：600519 第 1 轮  ",
                "财务数据缺失：000001",
                "",
            ]
        )
        self.assertEqual(
            kept,
            ["日线缺失：600519 第 1 轮", "财务数据缺失：000001"],
        )

    def test_claim_window_is_scoped_and_expires(self):
        self.assertTrue(claim_gap_alert("run:1:9", "日线缺失：600519 第 1 轮", now=10))
        self.assertFalse(claim_gap_alert("run:1:9", "日线缺失：600519 第 1 轮", now=11))
        self.assertTrue(claim_gap_alert("run:2:9", "日线缺失：600519 第 1 轮", now=11))
        self.assertFalse(
            claim_gap_alert("run:1:9", "日线缺失：600519 第 4 轮", now=12)
        )
        self.assertTrue(
            claim_gap_alert(
                "run:1:9",
                "日线缺失：600519 第 1 轮",
                now=10 + GAP_ALERT_WINDOW_SECONDS,
            )
        )

    def test_footer_drops_repeated_gap_lines(self):
        body = append_notification_footer(
            "摘要。",
            as_of="2026-10-30",
            gaps=[
                "日线缺失：600519 第 1 轮",
                "日线缺失：600519 第 8 轮",
                "财务数据缺失",
            ],
        )
        self.assertEqual(body.count("日线缺失"), 1)
        self.assertIn("财务数据缺失", body)
        self.assertIn(NOTIFICATION_DISCLAIMER, body)
        self.assertEqual(
            append_notification_footer(body, as_of="2026-10-30", gaps=["日线缺失：600519 第 1 轮"]),
            body,
        )

    def test_send_outcomes_suppresses_the_same_gap_footer(self):
        from app.workflow.nodes.notify import send_outcomes

        gaps = ["日线缺失：600519", "日线缺失：600519"]
        with (
            patch("app.notify.send_notification", return_value={"ok": True}) as send,
            patch(
                "app.workflow_notifications.summarize_notification",
                return_value="原有摘要。",
            ),
        ):
            send_outcomes(
                [{"id": "n", "channel": "email", "input_types": ["watch"]}],
                user_id=7,
                task={"id": 42, "name": "价格提醒"},
                content="直连哨兵材料。",
                run_id=9,
                material_gaps=gaps,
            )
            send_outcomes(
                [{"id": "n", "channel": "email", "input_types": ["watch"]}],
                user_id=7,
                task={"id": 42, "name": "价格提醒"},
                content="直连哨兵材料。",
                run_id=10,
                material_gaps=gaps,
            )
        first = send.call_args_list[0].args[2]["body"]
        second = send.call_args_list[1].args[2]["body"]
        self.assertIn("缺失：日线缺失：600519", first)
        self.assertEqual(first.count("日线缺失：600519"), 1)
        self.assertNotIn("缺失：", second)
        self.assertIn(NOTIFICATION_DISCLAIMER, second)

    def test_notify_run_result_dedupes_partial_gap_but_not_clean_success(self):
        from app.automation_runner import _notify_run_result

        task = {"id": 77, "user_id": 15, "name": "缺口任务", "notify_channel": None}
        other = {"id": 78, "user_id": 15, "name": "另一任务", "notify_channel": None}
        with (
            patch("app.notify.send_notification", return_value={"ok": True}) as send,
            patch("app.automation_runner._summarize_for_push", return_value="摘要"),
            patch("app.automation_runner._read_output_content", return_value="正文"),
        ):
            _notify_run_result(
                task,
                "partial",
                1,
                "x.md",
                "x.md",
                None,
                warning="日线缺失：600519 第 1 轮",
                outcome_status="partial",
            )
            _notify_run_result(
                task,
                "partial",
                2,
                "x.md",
                "x.md",
                None,
                warning="日线缺失：600519 第 2 轮",
                outcome_status="partial",
            )
            _notify_run_result(
                other,
                "partial",
                3,
                "x.md",
                "x.md",
                None,
                warning="日线缺失：600519 第 2 轮",
                outcome_status="partial",
            )
            _notify_run_result(task, "success", 4, "x.md", "x.md", None)
            _notify_run_result(task, "success", 5, "x.md", "x.md", None)
        self.assertEqual(send.call_count, 4)

    def test_blocking_failures_and_specialist_gaps_collapse_duplicates(self):
        kernel = SimpleNamespace(
            node_results=[
                NodeResult(
                    node_id="a",
                    type="data_script",
                    stage="material",
                    status="failed",
                    reason="日线缺失：600519 第 1 轮",
                ),
                NodeResult(
                    node_id="b",
                    type="data_script",
                    stage="material",
                    status="failed",
                    reason="日线缺失：600519 第 3 轮",
                ),
                NodeResult(
                    node_id="c",
                    type="data_script",
                    stage="material",
                    status="failed",
                    reason="财务数据缺失",
                ),
            ]
        )
        reasons = WorkflowKernel.blocking_data_failures(kernel)
        self.assertEqual(reasons, ["日线缺失：600519 第 1 轮", "财务数据缺失"])

        gap = {
            "subagent": "quote_specialist",
            "code": "coverage_gap",
            "dimension": "行情时点",
            "description": "日线缺失：600519 第 1 轮",
            "retryable": False,
        }
        near = dict(gap, description="日线缺失：600519 第 6 轮")
        distinct = dict(gap, code="fundamental_gap", description="财务数据缺失")
        self.assertEqual(len(dedupe_gap_mappings([gap, near, distinct])), 2)

        unresolved: list[dict] = []
        _merge_specialist_unresolved_gaps(
            unresolved, {"gaps": [gap, near, distinct]}
        )
        self.assertEqual(len(unresolved), 2)
        self.assertEqual(
            unresolved[0]["gap_id"],
            "specialist:quote_specialist:coverage_gap:1",
        )
        self.assertEqual(unresolved[0]["source"], "dispatch_subagent")
        self.assertIn("fundamental_gap", unresolved[1]["gap_id"])

        state = SpecialistDispatchState(
            parent_context={"user_id": 1},
            budget=TokenBudget(1000, 1000),
            usage_target={},
        )
        state.record(
            {
                "status": "partial",
                "subagent": "quote_specialist",
                "gaps": [gap, near],
                "tool_calls": [],
            },
            {"id": "1"},
        )
        self.assertEqual(len(state.snapshot()["gaps"]), 1)


if __name__ == "__main__":
    unittest.main()
