"""ScreenSpecV1 compiler, legacy adapters, and template precompile tests."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from datetime import datetime
from zoneinfo import ZoneInfo

from pydantic import ValidationError

with tempfile.NamedTemporaryFile(
    suffix="-screen-spec-test.db", delete=False
) as _db_file:
    _db_path = _db_file.name
os.environ["DB_ENGINE"] = "sqlite"
os.environ["DB_PATH"] = _db_path
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"

from app.automation import TaskDraftSemantics, TaskUniverse
from app.screen_spec import (
    CN_TRADING_TZ,
    PREDICATE_FIELD_REGISTRY,
    ScreenSpecCompileError,
    china_trading_as_of,
    compile_screen_spec,
    predicate_source,
    project_template_screen_fields,
    validate_screen_spec,
)
from app.templates import TemplateCreate, TemplateUpdate


def tearDownModule():
    for suffix in ("", "-shm", "-wal"):
        Path(f"{_db_path}{suffix}").unlink(missing_ok=True)


UNIVERSE = {
    "mode": "screening",
    "asset_type": "stock",
    "filters": {"market": "A"},
}


class ScreenSpecCompilerTests(unittest.TestCase):
    def test_valid_typed_compilation_and_registry_owned_source(self):
        spec = compile_screen_spec(
            UNIVERSE,
            [
                {
                    "field_id": "main_net_inflow",
                    "op": "gt",
                    "window": "5d",
                    "unit": "wan_yuan",
                    "value": 1000,
                    "missing": "flag",
                }
            ],
            kind="screen_then_analyze",
            as_of="2026-09-08",
            sort={"field_id": "main_net_inflow", "direction": "desc"},
            limit=50,
        )

        payload = spec.model_dump(mode="json")
        self.assertEqual(payload["schema_version"], 1)
        self.assertEqual(payload["stage"], "screen")
        self.assertEqual(payload["kind"], "screen_then_analyze")
        self.assertEqual(payload["as_of"], "2026-09-08")
        self.assertEqual(payload["scope"], "A")
        self.assertEqual(predicate_source("main_net_inflow"), "moneyflow")
        self.assertNotIn("source", payload["predicates"][0])
        self.assertEqual(
            validate_screen_spec(payload).universe.mode, spec.universe.mode
        )

    def test_default_as_of_uses_china_trading_date_across_midnight(self):
        shanghai_after_midnight = datetime(
            2026, 9, 10, 0, 15, tzinfo=ZoneInfo("Asia/Shanghai")
        )
        utc_still_previous_civil_day = datetime(
            2026, 9, 9, 16, 30, tzinfo=ZoneInfo("UTC")
        )
        naive_shanghai = datetime(2026, 9, 10, 0, 5)

        self.assertEqual(china_trading_as_of(shanghai_after_midnight).isoformat(), "2026-09-10")
        self.assertEqual(
            china_trading_as_of(utc_still_previous_civil_day).isoformat(), "2026-09-10"
        )
        self.assertEqual(china_trading_as_of(naive_shanghai).isoformat(), "2026-09-10")
        self.assertEqual(utc_still_previous_civil_day.date().isoformat(), "2026-09-09")
        self.assertEqual(CN_TRADING_TZ.key, "Asia/Shanghai")

        spec = compile_screen_spec(
            UNIVERSE,
            [
                {
                    "field_id": "volume_ratio",
                    "op": "gt",
                    "window": "20d",
                    "unit": "ratio",
                    "value": 1.5,
                    "missing": "flag",
                }
            ],
            now=utc_still_previous_civil_day,
        )
        self.assertEqual(spec.as_of.isoformat(), "2026-09-10")

    def test_amplitude_5d_compiles_with_registered_capabilities(self):
        spec = compile_screen_spec(
            UNIVERSE,
            [
                {
                    "field_id": "amplitude_5d",
                    "op": "lte",
                    "window": "5d",
                    "unit": "percent",
                    "value": 10,
                }
            ],
            as_of="2026-09-08",
        )

        predicate = spec.predicates[0]
        self.assertEqual(predicate.field_id, "amplitude_5d")
        self.assertEqual(predicate.op, "lte")
        self.assertEqual(predicate.window, "5d")
        self.assertEqual(predicate.unit, "percent")
        self.assertEqual(predicate.value, 10)
        self.assertEqual(predicate_source("amplitude_5d"), "kline_local")

    def test_new_c2_fields_register_exact_capabilities_and_reject_invalid_ones(self):
        all_comparison_ops = frozenset(
            {"gt", "gte", "lt", "lte", "eq", "ne", "between"}
        )
        expected = {
            "ma_slope": ("factor_library", {"60d"}, {"percent"}),
            "ma5_vs_ma60": ("factor_library", {"60d"}, {"percent"}),
            "revenue_growth_acceleration": (
                "financial",
                {"latest_quarter"},
                {"percentage_point"},
            ),
            "netprofit_growth_yoy": (
                "financial",
                {"latest_quarter", "ttm"},
                {"percent"},
            ),
        }
        for field_id, (source, windows, units) in expected.items():
            with self.subTest(field_id=field_id):
                registration = PREDICATE_FIELD_REGISTRY[field_id]
                self.assertEqual(registration.source, source)
                self.assertEqual(registration.ops, all_comparison_ops)
                self.assertEqual(registration.windows, frozenset(windows))
                self.assertEqual(registration.units, frozenset(units))
                self.assertEqual(predicate_source(field_id), source)

        valid_predicates = [
            {
                "field_id": "ma_slope",
                "op": "gt",
                "window": "60d",
                "unit": "percent",
                "value": 0,
            },
            {
                "field_id": "ma5_vs_ma60",
                "op": "between",
                "window": "60d",
                "unit": "percent",
                "value": [0, 20],
            },
            {
                "field_id": "revenue_growth_acceleration",
                "op": "gte",
                "window": "latest_quarter",
                "unit": "percentage_point",
                "value": 0,
            },
            {
                "field_id": "netprofit_growth_yoy",
                "op": "gt",
                "window": "latest_quarter",
                "unit": "percent",
                "value": 15,
            },
        ]
        compiled = compile_screen_spec(
            UNIVERSE,
            valid_predicates,
            as_of="2026-09-08",
            sort={"field_id": "ma5_vs_ma60", "direction": "asc"},
        )
        self.assertEqual(
            [predicate.field_id for predicate in compiled.predicates],
            [predicate["field_id"] for predicate in valid_predicates],
        )
        between = compiled.predicates[1]
        self.assertEqual(between.op, "between")
        self.assertEqual(list(between.value), [0, 20])
        with self.assertRaises(ScreenSpecCompileError) as caught:
            compile_screen_spec(
                UNIVERSE,
                [
                    {
                        "field_id": "ma5_vs_ma60",
                        "op": "between",
                        "window": "60d",
                        "unit": "percent",
                        "value": 10,
                    }
                ],
                as_of="2026-09-08",
            )
        self.assertIn("op=between 时 value 必须是两个边界值", str(caught.exception))
        ttm = compile_screen_spec(
            UNIVERSE,
            [
                {
                    "field_id": "netprofit_growth_yoy",
                    "op": "gt",
                    "window": "ttm",
                    "unit": "percent",
                    "value": 15,
                }
            ],
            as_of="2026-09-08",
        )
        self.assertEqual(ttm.predicates[0].window, "ttm")

        invalid_predicates = (
            (
                {
                    "field_id": "ma_slope",
                    "op": "gt",
                    "window": "20d",
                    "unit": "percent",
                    "value": 0,
                },
                "field_id=ma_slope 不支持 window=20d",
            ),
            (
                {
                    "field_id": "ma5_vs_ma60",
                    "op": "gt",
                    "window": "60d",
                    "unit": "ratio",
                    "value": 0,
                },
                "field_id=ma5_vs_ma60 不支持 unit=ratio",
            ),
            (
                {
                    "field_id": "revenue_growth_acceleration",
                    "op": "gt",
                    "window": "ttm",
                    "unit": "percentage_point",
                    "value": 0,
                },
                "field_id=revenue_growth_acceleration 不支持 window=ttm",
            ),
            (
                {
                    "field_id": "netprofit_growth_yoy",
                    "op": "crosses_above",
                    "window": "latest_quarter",
                    "unit": "percent",
                    "value": 15,
                },
                "field_id=netprofit_growth_yoy 不支持 op=crosses_above",
            ),
        )
        for predicate, expected_error in invalid_predicates:
            with self.subTest(predicate=predicate):
                with self.assertRaises(ScreenSpecCompileError) as caught:
                    compile_screen_spec(
                        UNIVERSE,
                        [predicate],
                        as_of="2026-09-08",
                    )
                self.assertIn(expected_error, str(caught.exception))

    def test_template_projection_validates_sort_and_output_labels(self):
        declaration = {
            "universe": UNIVERSE,
            "conditions": [
                {
                    "field_id": "close_vs_high",
                    "op": "gte",
                    "window": "20d",
                    "unit": "ratio",
                    "value": 1.0,
                }
            ],
            "sort": {"field_id": "volume_ratio", "direction": "desc"},
            "labels": [" 次日开盘关注 ", "次日开盘关注"],
        }

        projected = project_template_screen_fields(declaration)
        spec = compile_screen_spec(
            projected["universe"],
            projected["conditions"],
            as_of="2026-09-08",
            sort=projected["sort"],
        )

        self.assertEqual(spec.sort.field_id, "volume_ratio")
        self.assertEqual(spec.sort.direction, "desc")
        self.assertEqual(projected["labels"], ["次日开盘关注"])

        with self.assertRaisesRegex(ValidationError, "排序 field_id 未注册"):
            project_template_screen_fields(
                {"sort": {"field_id": "invented_field", "direction": "desc"}}
            )
        with self.assertRaisesRegex(ValidationError, "direction"):
            project_template_screen_fields(
                {"sort": {"field_id": "volume_ratio", "direction": "down"}}
            )
        with self.assertRaisesRegex(ValueError, "labels 必须是字符串列表"):
            project_template_screen_fields({"labels": "次日开盘关注"})

    def test_amplitude_5d_rejects_invalid_capabilities_and_unknown_field(self):
        invalid_predicates = (
            (
                {
                    "field_id": "amplitude_5d",
                    "op": "lte",
                    "window": "10d",
                    "unit": "percent",
                    "value": 10,
                },
                "不支持 window=10d",
            ),
            (
                {
                    "field_id": "amplitude_5d",
                    "op": "lte",
                    "window": "5d",
                    "unit": "ratio",
                    "value": 0.1,
                },
                "不支持 unit=ratio",
            ),
            (
                {
                    "field_id": "amplitude_unknown",
                    "op": "lte",
                    "window": "5d",
                    "unit": "percent",
                    "value": 10,
                },
                "未注册 field_id: amplitude_unknown",
            ),
        )

        for predicate, expected_error in invalid_predicates:
            with self.subTest(predicate=predicate):
                with self.assertRaises(ScreenSpecCompileError) as caught:
                    compile_screen_spec(
                        UNIVERSE,
                        [predicate],
                        as_of="2026-09-08",
                    )
                self.assertIn(expected_error, str(caught.exception))

    def test_close_vs_high_gte_compiles_for_new_high(self):
        spec = compile_screen_spec(
            UNIVERSE,
            [
                {
                    "field_id": "close_vs_high",
                    "op": "gte",
                    "window": "20d",
                    "unit": "ratio",
                    "value": 1.0,
                }
            ],
            as_of="2026-09-08",
        )

        predicate = spec.predicates[0]
        self.assertEqual(predicate.field_id, "close_vs_high")
        self.assertEqual(predicate.op, "gte")
        self.assertEqual(predicate.window, "20d")
        self.assertEqual(predicate.unit, "ratio")
        self.assertEqual(predicate.value, 1.0)

    def test_all_three_legacy_shapes_compile(self):
        list_spec = compile_screen_spec(
            UNIVERSE,
            ["rsi30", {"key": "vol2x", "label": "量比"}],
            as_of="2026-09-08",
        )
        preset_spec = compile_screen_spec(
            UNIVERSE,
            {"logic": "AND", "preset": ["ema21", "net_inflow"]},
            as_of="2026-09-08",
        )
        full_spec = compile_screen_spec(
            UNIVERSE,
            {
                "logic": "OR",
                "preset": ["rsi30"],
                "custom": "换手率大于5%",
                "action": "notify",
            },
            as_of="2026-09-08",
        )

        self.assertEqual(
            [item.field_id for item in list_spec.predicates],
            ["rsi", "volume_ratio"],
        )
        self.assertEqual(
            [item.field_id for item in preset_spec.predicates],
            ["close_vs_ema", "main_net_inflow"],
        )
        self.assertEqual(full_spec.logic, "OR")
        self.assertEqual(
            [item.field_id for item in full_spec.predicates],
            ["rsi", "turnover_rate"],
        )
        self.assertNotIn("action", full_spec.model_dump(mode="json"))

    def test_template_ui_custom_sentinel_is_a_supported_noop(self):
        spec = compile_screen_spec(
            UNIVERSE,
            [
                {"key": "ema21", "label": "跌破 EMA21"},
                {"key": "custom", "label": "自定义"},
            ],
            as_of="2026-09-08",
        )
        self.assertEqual([item.field_id for item in spec.predicates], ["close_vs_ema"])

    def test_unsupported_clause_rejects_whole_spec_with_parsed_audit(self):
        with self.assertRaises(ScreenSpecCompileError) as caught:
            compile_screen_spec(
                UNIVERSE,
                [
                    "rsi30",
                    {
                        "field_id": "rsi",
                        "op": "lt",
                        "window": "14d",
                        "unit": "score",
                        "value": 20,
                        "source": "free_text_override",
                    },
                ],
                as_of="2026-09-08",
            )
        error = caught.exception
        self.assertEqual(len(error.parsed_predicates), 1)
        self.assertEqual(error.parsed_predicates[0]["field_id"], "rsi")
        self.assertEqual(len(error.unsupported_clauses), 1)
        self.assertIn("source 不接受输入", str(error))

    def test_task_draft_remains_the_only_fact_source(self):
        draft = TaskDraftSemantics(
            conditions={"logic": "AND", "preset": ["rsi30"]},
            universe=TaskUniverse.model_validate(UNIVERSE),
        )
        before = draft.model_dump(mode="json")
        compiled = compile_screen_spec(
            draft.universe,
            draft.conditions,
            as_of="2026-09-08",
        )
        after = draft.model_dump(mode="json")

        self.assertEqual(after, before)
        self.assertNotIn("screen_spec", after)
        self.assertEqual(compiled.universe.model_dump(mode="json"), before["universe"])

    def test_template_save_models_precompile_only_when_conditions_are_present(self):
        legacy = TemplateCreate(
            key="LEGACY_NO_CONDITIONS",
            task_type="CUSTOM",
            title="legacy",
            prompt="legacy",
            card_config={"arbitrary_legacy_ui": True},
        )
        self.assertTrue(legacy.card_config["arbitrary_legacy_ui"])

        valid = TemplateCreate(
            key="VALID_SCREEN",
            task_type="CUSTOM",
            title="valid",
            prompt="valid",
            card_config={
                "conditions": {"logic": "AND", "preset": ["rsi30"]},
                "universe": UNIVERSE,
                "sort": {"field_id": "volume_ratio", "direction": "desc"},
                "labels": ["次日开盘关注"],
            },
        )
        self.assertNotIn("screen_spec", valid.card_config)

        with self.assertRaisesRegex(ValidationError, "未支持 preset"):
            TemplateCreate(
                key="INVALID_SCREEN",
                task_type="CUSTOM",
                title="invalid",
                prompt="invalid",
                card_config={
                    "conditions": {
                        "logic": "AND",
                        "preset": ["invented_condition"],
                    }
                },
            )
        with self.assertRaisesRegex(ValidationError, "未支持 custom 条件"):
            TemplateUpdate(
                card_config={
                    "conditions": {
                        "logic": "AND",
                        "preset": ["rsi30"],
                        "custom": "让模型随便挑一批股票",
                        "action": "brief",
                    }
                }
            )


if __name__ == "__main__":
    unittest.main()
