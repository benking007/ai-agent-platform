"""Routing classifier regressions after chat-side shadow retirement."""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

with tempfile.NamedTemporaryFile(
    suffix="-routing-shadow-test.db", delete=False
) as _db_file:
    _db_path = _db_file.name
os.environ["DB_ENGINE"] = "sqlite"
os.environ["DB_PATH"] = _db_path
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"

from app.chat import _resolve_session_mode
from app.db import get_conn, init_db
from app.intent_classifier import (
    ROUTING_SHADOW_TIMEOUT_MS,
    ResolvedRoutingEntityV1,
    _timeout_from_env,
    classify_routing_decision,
    resolve_routing_entities,
    run_routing_shadow,
)
from app.knowledge import _clear_catalog_cache
from app.scripts_runner import _record_automation_routing_shadow


def tearDownModule():
    _clear_catalog_cache()
    for suffix in ("", "-shm", "-wal"):
        Path(f"{_db_path}{suffix}").unlink(missing_ok=True)


class RoutingClassifierTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def test_shadow_timeout_default_and_environment_override(self):
        self.assertEqual(ROUTING_SHADOW_TIMEOUT_MS, 300)
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MYFUND_ROUTING_SHADOW_TIMEOUT_MS", None)
            self.assertEqual(_timeout_from_env(), 300)
        with patch.dict(
            os.environ, {"MYFUND_ROUTING_SHADOW_TIMEOUT_MS": "425"}, clear=False
        ):
            self.assertEqual(_timeout_from_env(), 425)
        with patch.dict(
            os.environ, {"MYFUND_ROUTING_SHADOW_TIMEOUT_MS": "5000"}, clear=False
        ):
            self.assertEqual(_timeout_from_env(), 1000)

    def test_screen_profile_and_high_confidence_free_text_are_positive(self):
        profile_decision = classify_routing_decision(
            "执行突破模板",
            execution_profile={"execution_kind": "screen_only"},
        )
        self.assertEqual(profile_decision.intent, "screen")
        self.assertEqual(
            profile_decision.primary_reason_code, "execution_profile_screen"
        )
        self.assertIn("execution_kind:screen_only", profile_decision.evidence_codes)

        free_text = classify_routing_decision("扫描全市场20日突破")
        self.assertEqual(free_text.intent, "screen")
        self.assertEqual(
            free_text.primary_reason_code, "high_confidence_free_text_screen"
        )
        self.assertIn("guard:no_analysis_verb", free_text.evidence_codes)

    def test_asset_and_task_creation_guards_beat_free_text_screen(self):
        cases = (
            ("筛选600519.SH标的", (), False, "guard:explicit_asset_code"),
            ("自动选股并分析结果", (), False, "guard:analysis_verb:分析"),
            (
                "扫描全市场后看看贵州茅台",
                (
                    ResolvedRoutingEntityV1(
                        entity_type="stock",
                        code="600519.SH",
                        name="贵州茅台",
                        source="security_catalog",
                    ),
                ),
                False,
                "guard:resolved_asset_entity",
            ),
        )
        for text, entities, task_creation, expected_evidence in cases:
            with self.subTest(text=text):
                decision = classify_routing_decision(
                    text,
                    resolved_entities=entities,
                    task_creation=task_creation,
                )
                self.assertEqual(decision.intent, "asset_analysis")
                self.assertIn(expected_evidence, decision.evidence_codes)

        auto = classify_routing_decision("@auto 自动选股并筛选强势标的")
        self.assertEqual(auto.intent, "task_creation")
        self.assertNotEqual(auto.intent, "screen")

    def test_routing_decision_v1_serializes_required_envelope(self):
        decision = classify_routing_decision("自动选股")
        self.assertEqual(
            set(decision.model_dump(mode="json")),
            {
                "intent",
                "primary_reason_code",
                "evidence_codes",
                "resolved_entities",
                "schema_version",
            },
        )
        self.assertEqual(decision.schema_version, 1)

    def test_adapter_uses_existing_security_catalog_for_stock_name_guard(self):
        with get_conn() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO security_catalog "
                "(code, name, type, market, exchange, kw) VALUES (?, ?, ?, ?, ?, ?)",
                ("600519", "贵州茅台", "stock", "CN", "SSE", "贵州茅台"),
            )
        _clear_catalog_cache()

        entities = resolve_routing_entities("自动选股看看贵州茅台", user_id=0)
        decision = classify_routing_decision(
            "自动选股看看贵州茅台", resolved_entities=entities
        )

        self.assertEqual(len(entities), 1)
        self.assertEqual(entities[0].code, "600519.SH")
        self.assertEqual(decision.intent, "asset_analysis")
        self.assertIn("guard:resolved_asset_entity", decision.evidence_codes)


class ChatRoutingRetirementTests(unittest.TestCase):
    def test_chat_resolution_never_calls_stage_b_shadow(self):
        with patch("app.intent_classifier.run_routing_shadow") as shadow:
            mode, extra, decision = _resolve_session_mode(
                None,
                None,
                "600519 全面分析",
                symbols=["600519"],
            )

        shadow.assert_not_called()
        self.assertEqual(mode, "adaptive")
        self.assertEqual(extra, "")
        self.assertEqual(decision.effective_mode.value, "single")
        self.assertEqual(
            decision.reasons, ("adaptive_goal:chat_single_after_retirement",)
        )


class RoutingShadowIsolationTests(unittest.TestCase):
    def test_classifier_exception_remains_isolated_for_non_chat_callers(self):
        events: list[dict] = []
        with (
            patch(
                "app.intent_classifier.classify_routing_decision",
                side_effect=RuntimeError("shadow classifier failed"),
            ),
            self.assertLogs("app.intent_classifier", level="WARNING") as captured,
        ):
            result = run_routing_shadow(
                "扫描全市场20日突破",
                existing_decision={"effective_mode": "single"},
                existing_intent="aggregate",
                event_sink=events.append,
            )

        self.assertIsNone(result)
        self.assertEqual(events, [])
        self.assertTrue(
            any("routing shadow failed" in line for line in captured.output)
        )

    def test_classifier_timeout_remains_bounded_for_non_chat_callers(self):
        def slow_entities():
            time.sleep(0.2)
            return ()

        started = time.monotonic()
        with self.assertLogs("app.intent_classifier", level="WARNING") as captured:
            result = run_routing_shadow(
                "扫描全市场20日突破",
                existing_decision={"effective_mode": "single"},
                existing_intent="aggregate",
                entity_adapter=slow_entities,
                timeout_ms=5,
            )

        self.assertIsNone(result)
        self.assertLess(time.monotonic() - started, 0.15)
        self.assertTrue(
            any("routing shadow timeout" in line for line in captured.output)
        )

    def test_comparison_payload_is_still_available_to_automation(self):
        events: list[dict] = []
        result = run_routing_shadow(
            "扫描全市场20日突破",
            existing_decision={"effective_mode": "single"},
            existing_intent="aggregate",
            event_sink=events.append,
        )

        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result["routing_decision"]["intent"], "screen")
        self.assertTrue(result["intent_differs"])
        self.assertEqual(events, [result])


class AutomationRoutingShadowTests(unittest.TestCase):
    def test_automation_shadow_difference_record_uses_structured_log(self):
        task = {
            "prompt": "执行突破模板",
            "symbols": "[]",
        }
        package = {"execution_profile": {"execution_kind": "screen_only"}}
        with (
            patch("app.intent_classifier.resolve_routing_entities", return_value=()),
            self.assertLogs("app.scripts_runner", level="INFO") as captured,
        ):
            _record_automation_routing_shadow(
                task,
                package,
                run_id=71,
                task_id=19,
                trigger="manual",
                user_id=3,
            )

        encoded = next(
            line.split("routing_shadow ", 1)[1]
            for line in captured.output
            if "routing_shadow " in line
        )
        event = json.loads(encoded)
        self.assertEqual(event["surface"], "automation")
        self.assertEqual(event["run_id"], 71)
        self.assertEqual(event["intent"], "screen")
        self.assertFalse(event["intent_differs"])


if __name__ == "__main__":
    unittest.main()
