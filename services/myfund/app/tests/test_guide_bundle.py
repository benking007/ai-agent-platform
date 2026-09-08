"""C3a GuideBundle snapshot and observation-only regression tests."""

from __future__ import annotations

import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

with tempfile.NamedTemporaryFile(
    suffix="-guide-bundle-test.db", delete=False
) as _db_file:
    _db_path = _db_file.name
os.environ["DB_ENGINE"] = "sqlite"
os.environ["DB_PATH"] = _db_path
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"

from app.agent_orchestrator import (
    ORCHESTRATED_REPORT_SYSTEM,
    _child_research_prompt,
)
from app.guide_bundle import (
    GuideSnapshotCache,
    build_guide_snapshot,
    guide_snapshot_metrics,
    observe_guide_snapshots,
)


def tearDownModule():
    for suffix in ("", "-shm", "-wal"):
        Path(f"{_db_path}{suffix}").unlink(missing_ok=True)


GUIDE_SOURCE = """# 股票分析指南

## 输出报告结构

### A：基本面
核对盈利质量。

### B：估值
核对估值分位。

## 其他说明
保留建议边界。
"""


class GuideBundleTests(unittest.TestCase):
    def test_same_run_is_idempotent_with_one_source_read(self):
        cache = GuideSnapshotCache()
        with patch(
            "app.guide_bundle._read_guide_file", return_value=GUIDE_SOURCE
        ) as reader:
            first = build_guide_snapshot(
                "run-1", "stock", request_text="分析股票基本面", cache=cache
            )
            second = build_guide_snapshot(
                "run-1", "stock", request_text="后来请求估值", cache=cache
            )

        self.assertIs(first, second)
        self.assertEqual(reader.call_count, 1)
        self.assertRegex(first.content_hash, r"^[0-9a-f]{64}$")
        self.assertEqual(first.source_kind, "guide_file")
        metrics = guide_snapshot_metrics("run-1", "stock", cache=cache)
        self.assertEqual(metrics.source_read_count, 1)
        self.assertEqual(metrics.view_build_count, 0)
        self.assertEqual(metrics.consumer_injection_count, 0)

    def test_single_flight_and_cache_key_isolate_runs(self):
        cache = GuideSnapshotCache()
        with patch(
            "app.guide_bundle._read_guide_file", return_value=GUIDE_SOURCE
        ) as reader:
            with ThreadPoolExecutor(max_workers=4) as pool:
                same_run = list(
                    pool.map(
                        lambda _: build_guide_snapshot(
                            "run-concurrent", "stock", cache=cache
                        ),
                        range(4),
                    )
                )
            other_run = build_guide_snapshot("run-other", "stock", cache=cache)

        self.assertTrue(all(item is same_run[0] for item in same_run))
        self.assertEqual(reader.call_count, 2)
        self.assertEqual(same_run[0].run_id, "run-concurrent")
        self.assertEqual(other_run.run_id, "run-other")
        self.assertIsNot(same_run[0], other_run)
        self.assertEqual(
            guide_snapshot_metrics(
                "run-concurrent", "stock", cache=cache
            ).source_read_count,
            1,
        )
        self.assertEqual(
            guide_snapshot_metrics("run-other", "stock", cache=cache).source_read_count,
            1,
        )

    def test_read_failure_returns_none_and_is_cached(self):
        cache = GuideSnapshotCache()
        with patch(
            "app.guide_bundle._read_guide_file", side_effect=OSError("unavailable")
        ) as reader:
            first = build_guide_snapshot("run-failed", "stock", cache=cache)
            second = build_guide_snapshot("run-failed", "stock", cache=cache)

        self.assertIsNone(first)
        self.assertIsNone(second)
        self.assertEqual(reader.call_count, 1)
        self.assertEqual(
            guide_snapshot_metrics(
                "run-failed", "stock", cache=cache
            ).source_read_count,
            1,
        )

    def test_bound_strategy_revision_keeps_resolver_priority(self):
        task = {
            "_strategy_revision_bound": True,
            "strategy_revision_id": 27,
            "_strategy_revision_definition": {
                "analysis": {
                    "required_dimensions": ["盈利质量"],
                    "optional_dimensions": ["估值"],
                }
            },
        }
        cache = GuideSnapshotCache()
        with patch("app.guide_bundle._read_guide_file") as reader:
            snapshot = build_guide_snapshot(
                "run-strategy", "stock", task=task, cache=cache
            )

        reader.assert_not_called()
        self.assertEqual(snapshot.source_kind, "strategy_revision")
        self.assertEqual(snapshot.revision_id, "27")
        self.assertEqual(
            guide_snapshot_metrics(
                "run-strategy", "stock", cache=cache
            ).source_read_count,
            1,
        )

    def test_hook_records_internal_observation_without_public_events(self):
        context = {}
        with patch("app.guide_bundle._read_guide_file", return_value=GUIDE_SOURCE):
            snapshots = observe_guide_snapshots(
                context,
                run_id="run-observe",
                request_text="全面分析 600519 贵州茅台",
                symbols=["600519.SH"],
            )

        self.assertEqual([item.guide_type for item in snapshots], ["stock"])
        observations = context["_guide_snapshot_observations"]
        self.assertEqual(observations[0]["event"], "guide_snapshot")
        self.assertEqual(observations[0]["metrics"]["stock"]["source_read_count"], 1)
        self.assertNotIn("events", context)

    def test_existing_executor_first_call_contract_is_unchanged(self):
        assignment = {
            "public_label": "基本面",
            "objective": "分析基本面",
            "named_dimensions": ["基本面"],
            "source_requirements": ["fina_indicator"],
            "guide_type": "stock",
            "tool_scope": {"allowed_tools": ["load_analysis_guide", "fina_indicator"]},
            "budget": {},
        }
        child_prompt = _child_research_prompt("分析贵州茅台", assignment)

        self.assertIn("首个工具调用必须是", child_prompt)
        self.assertIn('load_analysis_guide({"guide":"stock"})', child_prompt)
        self.assertIn(
            "若 guide_types 非空，首个工具调用必须", ORCHESTRATED_REPORT_SYSTEM
        )


if __name__ == "__main__":
    unittest.main()
