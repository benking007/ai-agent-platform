# -*- coding: utf-8 -*-
"""Automation configuration persistence/cache and tool-group policy."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
_artifacts = tempfile.mkdtemp(prefix="myfund-auto-config-art-")
_previous = {
    key: os.environ.get(key)
    for key in ("DB_ENGINE", "DB_PATH", "MYFUND_ARTIFACTS_ROOT")
}
os.environ["DB_ENGINE"] = "sqlite"
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_ARTIFACTS_ROOT"] = _artifacts

from app import config  # noqa: E402
from app.artifacts import write_artifact  # noqa: E402
from app.automation_config import (  # noqa: E402
    AutomationEngineConfig,
    get_automation_config,
    get_automation_config_document,
    invalidate_automation_config_cache,
    save_automation_config,
)
from app.automation_policy import (  # noqa: E402
    AUTOMATION_PROMPT_FETCH_TOOLS,
    filter_executor_tools,
)
from app.automation_runner import automation_artifact_stem  # noqa: E402
from app.db import get_conn, init_db  # noqa: E402


def tearDownModule():
    for key, value in _previous.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


class AutomationConfigTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        with get_conn() as conn:
            conn.execute("DELETE FROM automation_config")
        invalidate_automation_config_cache()

    @staticmethod
    def _payload(**updates):
        payload = AutomationEngineConfig.defaults().to_dict()
        payload.update(updates)
        return payload

    def test_db_overrides_env_defaults_and_save_invalidates_cache(self):
        with patch.object(config, "AUTOMATION_AGENT_MAX_ITER", 111):
            invalidate_automation_config_cache()
            self.assertEqual(get_automation_config().max_rounds, 111)

        saved = save_automation_config(self._payload(max_rounds=222), updated_by=9)
        self.assertEqual(saved.config.max_rounds, 222)
        with patch.object(config, "AUTOMATION_AGENT_MAX_ITER", 333):
            invalidate_automation_config_cache()
            self.assertEqual(get_automation_config().max_rounds, 222)

        cached = get_automation_config()
        direct = cached.to_dict()
        direct["max_rounds"] = 444
        with get_conn() as conn:
            conn.execute(
                "UPDATE automation_config SET payload = ? WHERE id = 1",
                (json.dumps(direct),),
            )
        self.assertEqual(get_automation_config().max_rounds, 222)
        save_automation_config(self._payload(max_rounds=555), updated_by=10)
        self.assertEqual(get_automation_config().max_rounds, 555)

    def test_disabled_tool_group_is_removed_from_executor_allowlist(self):
        groups = AutomationEngineConfig.defaults().tool_groups
        groups["market_quotes"] = False
        filtered = filter_executor_tools(AUTOMATION_PROMPT_FETCH_TOOLS, groups)
        self.assertNotIn("quote_a_realtime", filtered)
        self.assertNotIn("kline_a_daily", filtered)
        self.assertIn("research", filtered)
        self.assertIn("fin_data_query", filtered)

    def test_missing_row_uses_budget_defaults_without_persisting(self):
        document = get_automation_config_document(force=True)

        self.assertEqual(document.source, "defaults")
        self.assertEqual(document.config.child_max_rounds, 14)
        self.assertEqual(document.config.token_budget_input, 450_000)
        with get_conn() as conn:
            self.assertIsNone(
                conn.execute("SELECT id FROM automation_config WHERE id = 1").fetchone()
            )

    def test_budget_defaults_preserve_stored_values_and_fill_missing_fields(self):
        for overrides, expected in (
            ({}, (14, 450_000)),
            ({"child_max_rounds": 18, "token_budget_input": 400_000}, (18, 400_000)),
            ({"child_max_rounds": 14, "token_budget_input": 450_000}, (14, 450_000)),
        ):
            with self.subTest(overrides=overrides):
                payload = self._payload()
                payload.pop("child_max_rounds")
                payload.pop("token_budget_input")
                payload.update(overrides)
                encoded = json.dumps(payload)
                with get_conn() as conn:
                    conn.execute("DELETE FROM automation_config")
                    conn.execute(
                        "INSERT INTO automation_config "
                        "(id, payload, updated_by, updated_at) VALUES (1, ?, 9, ?)",
                        (encoded, "2026-09-06 12:00:00"),
                    )

                document = get_automation_config_document(force=True)

                self.assertEqual(document.source, "db")
                self.assertEqual(
                    (document.config.child_max_rounds, document.config.token_budget_input),
                    expected,
                )
                with get_conn() as conn:
                    stored = conn.execute(
                        "SELECT payload FROM automation_config WHERE id = 1"
                    ).fetchone()
                self.assertEqual(stored["payload"], encoded)

    def test_cost_governance_defaults_and_validation(self):
        defaults = AutomationEngineConfig.defaults()
        self.assertEqual(defaults.token_budget_input, 450_000)
        self.assertEqual(defaults.token_budget_output, 24_000)
        self.assertEqual(defaults.orchestrator_rounds, 1)
        self.assertEqual(defaults.child_count, 2)
        self.assertEqual(defaults.child_cap, 2)
        self.assertEqual(defaults.child_timeout_soft, 150)
        self.assertEqual(defaults.child_timeout_hard, 180)
        self.assertEqual(defaults.child_max_rounds, 14)
        self.assertEqual(AutomationEngineConfig.from_payload(defaults.to_dict()), defaults)
        self.assertEqual(defaults.cache_discount_percent, 95)
        self.assertEqual(defaults.compress_threshold_chars, 80_000)
        self.assertEqual(defaults.tool_result_file_threshold_chars, 2_000)
        self.assertEqual(
            AutomationEngineConfig.from_payload(
                self._payload(cache_discount_percent=0)
            ).cache_discount_percent,
            0,
        )
        self.assertEqual(
            AutomationEngineConfig.from_payload(
                self._payload(cache_discount_percent=100)
            ).cache_discount_percent,
            100,
        )
        with self.assertRaisesRegex(ValueError, "cache_discount_percent"):
            AutomationEngineConfig.from_payload(
                self._payload(cache_discount_percent=101)
            )
        with self.assertRaisesRegex(ValueError, "compress_threshold_chars"):
            AutomationEngineConfig.from_payload(
                self._payload(
                    context_input_budget_chars=70_000,
                    compress_threshold_chars=80_000,
                )
            )
        with self.assertRaisesRegex(ValueError, "tool_result_file_threshold_chars"):
            AutomationEngineConfig.from_payload(
                self._payload(tool_result_file_threshold_chars=0)
            )
        with self.assertRaisesRegex(ValueError, "child_max_rounds"):
            AutomationEngineConfig.from_payload(self._payload(child_max_rounds=3))
        self.assertEqual(
            AutomationEngineConfig.from_payload(
                self._payload(token_budget_input=500_000)
            ).token_budget_input,
            500_000,
        )
        with self.assertRaisesRegex(ValueError, "token_budget_input"):
            AutomationEngineConfig.from_payload(
                self._payload(token_budget_input=500_001)
            )

    def test_validation_contract_defaults_merge_and_validate_nested_policy(self):
        payload = self._payload()
        payload["validation_contract"] = {
            "child_result_limits": {"facts": 7},
            "numeric_tolerances": {
                "by_metric_unit": {
                    "price|元": {
                        "evidence": {"absolute": 0.01, "relative": 0}
                    }
                }
            },
        }

        resolved = AutomationEngineConfig.from_payload(payload).validation_contract

        self.assertEqual(resolved["child_result_limits"]["facts"], 7)
        self.assertEqual(resolved["child_result_limits"]["calculations"], 64)
        self.assertEqual(
            resolved["numeric_tolerances"]["evidence"]["absolute"], 0.0001
        )
        with self.assertRaisesRegex(ValueError, "dimension_limit"):
            AutomationEngineConfig.from_payload(
                self._payload(
                    validation_contract={"report_quality": {"dimension_limit": 0}}
                )
            )

    def test_notification_defaults_override_and_validation(self):
        defaults = AutomationEngineConfig.defaults().notify
        self.assertEqual(
            defaults,
            {
                "max_attempts": 3,
                "backoff_seconds": 30.0,
                "cross_channel_fallback": False,
                "retry_poll_interval_sec": 15.0,
            },
        )
        resolved = AutomationEngineConfig.from_payload(
            self._payload(
                notify={
                    "max_attempts": 7,
                    "backoff_seconds": 45,
                    "cross_channel_fallback": True,
                    "retry_poll_interval_sec": 20,
                }
            )
        ).notify
        self.assertEqual(resolved["max_attempts"], 7)
        self.assertEqual(resolved["backoff_seconds"], 45)
        self.assertTrue(resolved["cross_channel_fallback"])
        self.assertEqual(resolved["retry_poll_interval_sec"], 20)
        for notify in (
            {"max_attempts": 0},
            {"max_attempts": 1.5},
            {"backoff_seconds": 3601},
            {"cross_channel_fallback": 1},
            {"retry_poll_interval_sec": 4},
        ):
            with self.subTest(notify=notify), self.assertRaisesRegex(
                ValueError, "notify"
            ):
                AutomationEngineConfig.from_payload(self._payload(notify=notify))

    def test_legacy_snapshot_missing_nested_settings_warns_and_uses_defaults(self):
        payload = self._payload()
        payload.pop("validation_contract")
        payload.pop("notify")
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO automation_config "
                "(id, payload, updated_by, updated_at) VALUES (1, ?, 9, ?)",
                (json.dumps(payload), "2026-09-06 12:00:00"),
            )
        invalidate_automation_config_cache()

        with self.assertLogs("app.automation_config", level="WARNING") as captured:
            document = get_automation_config_document(force=True)

        self.assertEqual(document.source, "db")
        self.assertEqual(document.config.validation_contract["child_result_limits"]["facts"], 128)
        self.assertEqual(document.config.notify["max_attempts"], 3)
        warning = "\n".join(captured.output)
        self.assertIn("validation_contract", warning)
        self.assertIn("notify", warning)

    def test_config_read_failure_logs_and_uses_production_aligned_defaults(self):
        invalidate_automation_config_cache()
        with (
            patch(
                "app.automation_config.get_conn", side_effect=RuntimeError("db down")
            ),
            self.assertLogs("app.automation_config", level="WARNING") as captured,
        ):
            document = get_automation_config_document(force=True)

        self.assertFalse(document.storage_available)
        self.assertEqual(document.config.token_budget_input, 450_000)
        self.assertEqual(document.config.child_max_rounds, 14)
        self.assertEqual(document.config.child_timeout_soft, 150)
        self.assertEqual(document.config.child_timeout_hard, 180)
        self.assertIn("production-aligned safe defaults", "\n".join(captured.output))

    def test_artifact_name_uses_task_name_and_minute_timestamp(self):
        fixed = datetime(2026, 9, 2, 9, 44, 59)
        stem = automation_artifact_stem("盘前自选股解读", fixed)
        result = write_artifact(7, stem, "# 报告\n结论：测试。", "md")
        self.assertEqual(result["name"], "盘前自选股解读_20260902_0944.md")
        path = Path(_artifacts) / "7" / "artifacts" / result["path"]
        self.assertTrue(path.is_file())


if __name__ == "__main__":
    unittest.main()
