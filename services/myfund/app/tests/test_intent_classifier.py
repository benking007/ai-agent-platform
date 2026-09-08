"""Stage-B routing classifier and isolated shadow-path regressions."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

with tempfile.NamedTemporaryFile(
    suffix="-routing-shadow-test.db", delete=False
) as _db_file:
    _db_path = _db_file.name
os.environ["DB_ENGINE"] = "sqlite"
os.environ["DB_PATH"] = _db_path
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"

from app.chat import (
    ChatIn,
    _record_routing_shadow_event,
    _resolve_session_mode,
    chat,
)
from app.db import get_conn, init_db
from app.intent_classifier import (
    ROUTING_SHADOW_TIMEOUT_MS,
    ResolvedRoutingEntityV1,
    _timeout_from_env,
    classify_routing_decision,
    resolve_routing_entities,
)
from app.knowledge import _clear_catalog_cache
from app.orchestration_core import decide_adaptive_research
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


class RoutingShadowIsolationTests(unittest.TestCase):
    @staticmethod
    def _existing_decision(text: str):
        return decide_adaptive_research(text)

    def _resolve_with_classifier(self, text: str, side_effect):
        expected = self._existing_decision(text)
        collected: list[dict] = []
        config = SimpleNamespace(wave_profile={}, child_cap=3)
        with (
            patch("app.chat.get_automation_config", return_value=config),
            patch("app.intent_classifier.resolve_routing_entities", return_value=()),
            patch(
                "app.intent_classifier.classify_routing_decision",
                side_effect=side_effect,
            ),
        ):
            mode, extra, actual = _resolve_session_mode(
                None,
                None,
                text,
                routing_shadow_out=collected,
            )
        self.assertEqual(actual.as_dict(), expected.as_dict())
        self.assertEqual(mode, "adaptive")
        self.assertEqual(extra, "")
        self.assertEqual(collected, [])

    @staticmethod
    def _new_user() -> int:
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                (f"routing-shadow-{uuid.uuid4().hex}", "test"),
            )
            user_id = int(cur.lastrowid)
            conn.execute(
                "INSERT INTO user_point_account (user_id, balance) VALUES (?, 10)",
                (user_id,),
            )
        return user_id

    def _submit_with_classifier(self, side_effect):
        captured: dict = {}

        def _start(message, symbols=None, session_key=None, model="auto", **kwargs):
            captured.update(
                message=message,
                symbols=symbols,
                session_key=session_key,
                model=model,
                **kwargs,
            )
            return {
                "job_id": f"shadow-job-{uuid.uuid4().hex}",
                "model": model,
                "trace_id": "trace-shadow-isolation",
            }

        with (
            patch("app.chat.start_chat_job", side_effect=_start),
            patch(
                "app.chat._with_automations_context", side_effect=lambda _id, msg: msg
            ),
            patch("app.chat.resolve_effective_model", return_value="flash"),
            patch("app.chat.is_enabled_model", return_value=True),
            patch("app.intent_classifier.resolve_routing_entities", return_value=()),
            patch(
                "app.intent_classifier.classify_routing_decision",
                side_effect=side_effect,
            ),
        ):
            response = asyncio.run(
                chat(
                    ChatIn(message="扫描全市场20日突破"),
                    {"id": self._new_user()},
                )
            )
        return response, captured

    def test_classifier_exception_keeps_existing_decision_unchanged(self):
        with self.assertLogs("app.chat", level="WARNING") as captured:
            self._resolve_with_classifier(
                "扫描全市场20日突破", RuntimeError("shadow classifier failed")
            )
        self.assertTrue(
            any("routing shadow failed" in line for line in captured.output)
        )

    def test_classifier_timeout_keeps_existing_decision_and_time_boundary(self):
        def _slow_classifier(*_args, **_kwargs):
            time.sleep(0.2)
            return classify_routing_decision("扫描全市场20日突破")

        started = time.monotonic()
        with (
            patch("app.intent_classifier.ROUTING_SHADOW_TIMEOUT_MS", 5),
            self.assertLogs("app.chat", level="WARNING") as captured,
        ):
            self._resolve_with_classifier("扫描全市场20日突破", _slow_classifier)
        self.assertLess(time.monotonic() - started, 0.15)
        self.assertTrue(
            any("routing shadow timeout" in line for line in captured.output)
        )

    def test_shadow_exception_and_timeout_do_not_change_chat_response(self):
        def _slow_classifier(*_args, **_kwargs):
            time.sleep(0.2)
            return classify_routing_decision("扫描全市场20日突破")

        cases = (
            RuntimeError("shadow classifier failed"),
            _slow_classifier,
        )
        for side_effect in cases:
            with self.subTest(side_effect=side_effect):
                with patch("app.intent_classifier.ROUTING_SHADOW_TIMEOUT_MS", 5):
                    response, captured = self._submit_with_classifier(side_effect)
                self.assertEqual(
                    set(response), {"job_id", "session_id", "model", "trace_id"}
                )
                self.assertEqual(response["model"], "flash")
                self.assertEqual(response["trace_id"], "trace-shadow-isolation")
                self.assertEqual(captured["message"], "扫描全市场20日突破")
                self.assertEqual(captured["mode"], "adaptive")
                self.assertNotIn("routing_shadow", captured)

    def test_chat_shadow_uses_original_text_not_context_enriched_prompt(self):
        collected: list[dict] = []
        config = SimpleNamespace(wave_profile={}, child_cap=3)
        with (
            patch("app.chat.get_automation_config", return_value=config),
            patch("app.intent_classifier.run_routing_shadow") as shadow_call,
        ):
            _resolve_session_mode(
                None,
                None,
                "扫描全市场20日突破",
                routing_message="扫描全市场20日突破\n\n[自动化上下文]已有任务",
                routing_shadow_out=collected,
            )

        self.assertEqual(shadow_call.call_args.args[0], "扫描全市场20日突破")

    def test_free_text_shadow_builds_difference_against_existing_decision(self):
        collected: list[dict] = []
        config = SimpleNamespace(wave_profile={}, child_cap=3)
        with (
            patch("app.chat.get_automation_config", return_value=config),
            patch("app.intent_classifier.resolve_routing_entities", return_value=()),
        ):
            _resolve_session_mode(
                None,
                None,
                "扫描全市场20日突破",
                routing_shadow_out=collected,
            )

        self.assertEqual(len(collected), 1)
        self.assertEqual(collected[0]["routing_decision"]["intent"], "screen")
        self.assertTrue(collected[0]["intent_differs"])
        self.assertEqual(collected[0]["existing_decision"]["effective_mode"], "single")

    def test_chat_shadow_difference_is_recorded_as_hidden_event(self):
        path = Path(tempfile.mkdtemp(prefix="routing-shadow-")) / "job.log"
        path.write_text("", encoding="utf-8")
        handle = SimpleNamespace(job_id="run-1", log_path=path, events=[])
        trace_events: list[dict] = []
        trace_writer = SimpleNamespace(record_event=trace_events.append)
        run_identity = SimpleNamespace(
            run_id="run-1", trace_id="trace-1", session_id="session-1"
        )
        shadow = {
            "routing_decision": {
                "intent": "screen",
                "primary_reason_code": "high_confidence_free_text_screen",
                "evidence_codes": ["text_screen:scan_full_market"],
                "resolved_entities": [],
                "schema_version": 1,
            },
            "existing_decision": {"effective_mode": "single"},
            "existing_intent": "aggregate",
            "intent_differs": True,
        }

        _record_routing_shadow_event(handle, trace_writer, run_identity, shadow)

        self.assertEqual(len(handle.events), 1)
        event = handle.events[0]
        self.assertEqual(event["kind"], "routing_shadow")
        self.assertTrue(event["routing_shadow"]["intent_differs"])
        self.assertEqual(event["run_id"], "run-1")
        self.assertEqual(event["session_id"], "session-1")
        self.assertEqual(trace_events, [event])
        log_line = path.read_text(encoding="utf-8").strip()
        self.assertTrue(log_line.startswith("[event] "))
        self.assertEqual(
            json.loads(log_line.removeprefix("[event] "))["kind"], "routing_shadow"
        )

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
