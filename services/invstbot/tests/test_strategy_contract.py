# -*- coding: utf-8 -*-
"""Strategy contract stability, separation and secret-redaction tests."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.strategy_contract import (  # noqa: E402
    build_strategy_definition,
    build_strategy_snapshot,
    content_fingerprint,
    public_strategy_value,
    strategy_fingerprint,
)


def _task() -> dict:
    return {
        "id": 42,
        "name": "组合周检",
        "description": "检查集中度和风格漂移",
        "task_type": "W4_PORTFOLIO_REVIEW",
        "schedule_type": "cron",
        "schedule_value": "30 8 * * 1",
        "timezone": "Asia/Shanghai",
        "symbols": json.dumps(["000001", "110011"]),
        "prompt": "给出可核验结论",
        "notify_channel": "wechat",
        "definition": {
            "schema_version": 1,
            "source": "conversation",
            "plan_type": "repeat",
            "universe": {
                "mode": "snapshot",
                "symbols": ["000001", "110011"],
            },
            "conditions": {"drawdown_gt": 0.1},
            "required_dimensions": ["concentration", "style_drift"],
            "metrics": ["hhi"],
            "params": {
                "window": 60,
                "provider": {"api_key": "must-not-leak", "max_tokens": 2048},
            },
            "output_contract": {"sections": ["结论", "证据", "风险"]},
        },
    }


class StrategyContractTests(unittest.TestCase):
    def test_fingerprint_is_stable_across_mapping_order(self):
        left = {"b": 2, "a": {"y": 2, "x": 1}}
        right = {"a": {"x": 1, "y": 2}, "b": 2}
        self.assertEqual(content_fingerprint(left), content_fingerprint(right))

    def test_redaction_is_recursive_without_dropping_budget_fields(self):
        value = public_strategy_value(
            {
                "token": "top",
                "_dir": "/tmp/private",
                "nested": {
                    "client-secret": "nested",
                    "Authorization": "Bearer hidden",
                    "max_tokens": 4096,
                    "items": [{"password": "hidden", "window": 20}],
                },
            }
        )
        rendered = json.dumps(value, ensure_ascii=False)
        self.assertNotIn("top", rendered)
        self.assertNotIn("nested", rendered.split('"nested":', 1)[-1])
        self.assertNotIn("Bearer hidden", rendered)
        self.assertNotIn("/tmp/private", rendered)
        self.assertNotIn("password", rendered)
        self.assertEqual(value["nested"]["max_tokens"], 4096)

    def test_snapshot_separates_strategy_from_compiled_execution(self):
        snapshot = build_strategy_snapshot(
            _task(),
            {
                "schema_version": 2,
                "pipeline": ["fetch.py", "analyze.py"],
                "judge": {"type": "condition"},
                "needs_harness": True,
                "harness_role": "executor",
                "params": {"api_key": "hidden", "lookback": 30},
                "_dir": "/private/task",
            },
            execution_assets=[
                {"path": "scripts/fetch.py", "sha256": "abc", "size": 42}
            ],
        )
        self.assertEqual(snapshot["schema_version"], 1)
        self.assertEqual(
            snapshot["definition"]["trigger"]["schedule"]["timezone"],
            "Asia/Shanghai",
        )
        self.assertEqual(
            snapshot["definition"]["analysis"]["required_dimensions"],
            ["concentration", "style_drift"],
        )
        self.assertEqual(snapshot["execution"]["pipeline"], ["fetch.py", "analyze.py"])
        self.assertEqual(snapshot["execution"]["params"], {"lookback": 30})
        self.assertEqual(snapshot["execution"]["assets"][0]["sha256"], "abc")
        self.assertEqual(
            snapshot["definition_hash"],
            content_fingerprint(build_strategy_definition(_task())),
        )
        rendered = json.dumps(snapshot, ensure_ascii=False)
        self.assertNotIn("hidden", rendered)
        self.assertNotIn("/private/task", rendered)

    def test_material_strategy_change_changes_definition_fingerprint(self):
        before = build_strategy_snapshot(_task(), {"schema_version": 2})
        changed = _task()
        changed["schedule_value"] = "30 9 * * 1"
        after = build_strategy_snapshot(changed, {"schema_version": 2})
        self.assertNotEqual(before["definition_hash"], after["definition_hash"])
        self.assertNotEqual(strategy_fingerprint(before), strategy_fingerprint(after))

    def test_portfolio_snapshot_is_optional_and_hashed(self):
        without_portfolio = build_strategy_snapshot(_task(), {"schema_version": 2})
        self.assertNotIn("portfolio", without_portfolio)
        with_portfolio = build_strategy_snapshot(
            _task(),
            {"schema_version": 2},
            portfolio_snapshot={
                "snapshot_id": 7,
                "version": 3,
                "as_of": "2026-09-05 15:00:00",
                "positions": [{"symbol": "510300", "quantity": "10"}],
            },
        )
        self.assertEqual(with_portfolio["portfolio"]["snapshot"]["snapshot_id"], 7)
        self.assertEqual(len(with_portfolio["portfolio"]["snapshot_hash"]), 64)


if __name__ == "__main__":
    unittest.main()
