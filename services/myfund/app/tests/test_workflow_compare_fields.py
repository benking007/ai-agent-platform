"""Field comparisons through save/test APIs, evaluation and script metadata."""

import hashlib
import json
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import config
from app.auth import get_current_user
from app.automation import router
from app.db import get_conn, init_db
from app.tests.test_workflow_sentinels import definition, graph
from app.workflow_runner import parse_workflow
from app.workflow_sentinels import compare, evaluate_sentinels, signal_key


class CompareFieldTests(unittest.TestCase):
    def test_all_six_operators_hit_and_miss_with_numeric_strings(self):
        for op, right, expected in [
            ("gt", 1, True),
            ("gt", 2, False),
            ("gte", 2, True),
            ("gte", 3, False),
            ("lt", 3, True),
            ("lt", 2, False),
            ("lte", 2, True),
            ("lte", 1, False),
            ("eq", 2, True),
            ("eq", 3, False),
            ("ne", 3, True),
            ("ne", 2, False),
        ]:
            with self.subTest(op=op, right=right):
                result = compare(
                    {"quote": {"last": "2", "ma20": right}},
                    {"field": "quote.last", "op": op, "compareField": "quote.ma20"},
                )
                self.assertEqual(result[:2], (True, expected))
                self.assertIn("：命中" if expected else "：未命中", result[2])

    def test_reason_has_both_fields_and_full_readings(self):
        spec = {"field": "last", "op": "lt", "compareField": "ma20"}
        self.assertEqual(
            compare({"last": 1272.75, "ma20": 1297.563}, spec),
            (True, True, "last lt ma20：命中（1272.75 < 1297.563）"),
        )
        self.assertEqual(
            compare({"last": 1300, "ma20": 1297.563}, spec),
            (True, False, "last lt ma20：未命中（1300 < 1297.563）"),
        )

    def test_either_missing_or_invalid_operand_degrades_even_for_ne(self):
        spec = {"field": "last", "op": "ne", "compareField": "ma20"}
        for field in ("last", "ma20"):
            for value in (
                None,
                "",
                " ",
                "bad",
                [],
                {},
                True,
                "NaN",
                "Infinity",
                10**400,
            ):
                with self.subTest(field=field, value=value):
                    result = compare({"last": 1, "ma20": 2, field: value}, spec)
                    self.assertEqual(result[:2], (False, False))
                    self.assertIn(field, result[2].split("：", 1)[1])
            data = {"last": 1, "ma20": 2}
            del data[field]
            self.assertEqual(compare(data, spec)[:2], (False, False))
            self.assertIn(f"{field} 缺失", compare(data, spec)[2])
        self.assertEqual(compare(None, spec)[:2], (False, False))
        self.assertEqual(
            compare({"last": 1, "ma20": None}, spec)[2],
            "last ne ma20：读数缺失（ma20 为空）",
        )

    def test_compare_field_wins_over_value_including_missing_reading(self):
        for ma20, expected in (
            (2, (True, True)),
            (0, (True, False)),
            (None, (False, False)),
        ):
            with self.subTest(ma20=ma20):
                result = compare(
                    {"last": 1, "ma20": ma20},
                    {"field": "last", "op": "lt", "compareField": "ma20", "value": 0},
                )
                self.assertEqual(result[:2], expected)
                self.assertIn("compareField 优先，已忽略 value", result[2])

    def test_constant_state_comparison_is_unchanged(self):
        self.assertEqual(
            compare(
                {"ma_align": "bear"}, {"field": "ma_align", "op": "eq", "value": "bear"}
            )[:2],
            (True, True),
        )
        self.assertEqual(
            compare({"last": "2"}, {"field": "last", "op": "eq", "value": 2})[:2],
            (True, False),
        )

    def test_validate_watch_and_gate_without_value(self):
        for op in ("gt", "gte", "lt", "lte", "eq", "ne"):
            d = definition()
            for node in d["params"]["workflow"]["nodes"]:
                if node["type"] in {"watch", "gate"}:
                    node["data"].pop("value")
                    node["data"].update(compareField="quote.ma20", op=op)
            with self.subTest(op=op):
                parse_workflow(d)

    def test_reject_invalid_compare_path_and_unsupported_operators(self):
        for kind in ("watch", "gate"):
            for extra in (
                *(
                    {"compareField": value}
                    for value in (None, "", "a..b", "a b", 1, [])
                ),
                {"compareField": "ma20", "op": "contains"},
                {"compareField": "ma20", "op": "truthy"},
            ):
                with self.subTest(kind=kind, extra=extra):
                    d = definition()
                    node = next(
                        n for n in d["params"]["workflow"]["nodes"] if n["type"] == kind
                    )
                    node["data"].update(extra)
                    with self.assertRaisesRegex(ValueError, "compareField"):
                        parse_workflow(d)

    def test_gate_uses_both_fields_from_nearest_script_not_watch(self):
        d = definition()
        gate = next(n for n in d["params"]["workflow"]["nodes"] if n["type"] == "gate")
        gate["data"].update(op="lt", compareField="ma20")
        with (
            patch("app.workflow_sentinels.cache_fields"),
            patch(
                "app.workflow_sentinels.execute_script",
                side_effect=[
                    {"ok": True, "data": {"last": 200, "ma20": 0}},
                    {"ok": True, "data": {"last": 1272.75, "ma20": 1297.563}},
                ],
            ),
        ):
            result = evaluate_sentinels(d, 1)
        self.assertTrue(result["hit"])
        self.assertIn("1272.75 < 1297.563", result["results"][-1]["reason"])

    def test_signal_identity_includes_comparison_field_and_preserves_legacy(self):
        node = graph()["nodes"][0]
        legacy = hashlib.sha256(
            json.dumps(
                {
                    key: node["data"].get(key)
                    for key in ("scriptKey", "params", "field", "op", "value")
                },
                sort_keys=True,
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        self.assertEqual(signal_key(node), legacy)
        node["data"]["compareField"] = "ma20"
        ma20 = signal_key(node)
        self.assertNotEqual(ma20, legacy)
        node["data"]["value"] = 999
        self.assertEqual(signal_key(node), ma20)
        node["data"]["compareField"] = "ma60"
        self.assertNotEqual(signal_key(node), ma20)


class CompareFieldApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if config.DB_ENGINE != "mysql" or config.MYFUND_DB_NAME != "myfund_test_local":
            raise AssertionError("Run via run_tests.sh against myfund_test_local only")
        init_db()
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO user (id, username, password_hash) VALUES (1, ?, ?)",
                ("compare_field_test", "unused"),
            )
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_current_user] = lambda: {"id": 1}
        cls.client = TestClient(app)
        cls.addClassCleanup(cls.client.close)

    def test_save_and_watch_test_for_watch_and_gate_all_verdicts(self):
        for kind in ("watch", "gate"):
            for with_value in (False, True):
                d = definition(watch=kind == "watch", gate=kind == "gate")
                node = next(
                    n for n in d["params"]["workflow"]["nodes"] if n["type"] == kind
                )
                node["data"].update(op="lt", compareField="ma20", value=0)
                if not with_value:
                    node["data"].pop("value")
                response = self.client.post(
                    "/api/automations",
                    json={
                        "name": "字段比较",
                        "task_type": "workflow",
                        "source": "workflow",
                        "schedule_type": "interval",
                        "schedule_value": "60s",
                        "params": d["params"],
                    },
                )
                self.assertEqual(response.status_code, 201, response.text)
                task_id = response.json()["id"]
                for readings, ok, hit, reason in (
                    (
                        {"last": 1272.75, "ma20": "1297.563"},
                        True,
                        True,
                        "命中（1272.75 < 1297.563）",
                    ),
                    ({"last": 1300, "ma20": 1297.563}, True, False, "未命中"),
                    ({"last": 1272.75}, False, False, "ma20 缺失"),
                    ({"ma20": 1297.563}, False, False, "last 缺失"),
                    ({"last": 1272.75, "ma20": None}, False, False, "ma20 为空"),
                    ({"last": "bad", "ma20": 1297.563}, False, False, "last 不可转"),
                ):
                    with self.subTest(
                        kind=kind, with_value=with_value, readings=readings
                    ):
                        with patch(
                            "app.workflow_sentinels.execute_script",
                            return_value={"ok": True, "data": readings},
                        ):
                            response = self.client.post(
                                f"/api/automations/{task_id}/watch/test"
                            )
                        self.assertEqual(response.status_code, 200, response.text)
                        out = response.json()
                        self.assertIs(out["hit"], hit)
                        result = next(
                            r for r in out["results"] if r["nodeId"] == node["id"]
                        )
                        self.assertIs(result["ok"], ok)
                        self.assertIs(result["hit"], hit)
                        self.assertIn(reason, result["reason"])
                        self.assertEqual("已忽略 value" in result["reason"], with_value)
                self.assertEqual(
                    self.client.get(f"/api/automations/{task_id}/signals").json()[
                        "states"
                    ],
                    [],
                )

    def test_library_transmits_roles_options_and_keeps_discovery_fallback(self):
        with patch(
            "app.workflow_sentinels.cached_fields",
            return_value={
                "tech_snapshot": [
                    {"path": "discovered", "type": "number", "example": "1"}
                ],
            },
        ):
            response = self.client.get("/api/automations/script-library")
        self.assertEqual(response.status_code, 200)
        scripts = {s["scriptKey"]: s for s in response.json()["scripts"]}
        for key in (
            "tech_snapshot",
            "market_quote",
            "fetch_quote",
            "fetch_kline",
            "fetch_moneyflow",
            "fetch_news",
            "fetch_industry",
            "fetch_multi",
        ):
            declared = json.loads(
                (config.SERVICE_DIR / f"templates/task_scripts/{key}.json").read_text()
            )["outputs"]
            self.assertEqual(scripts[key]["outputs"][: len(declared)], declared)
            for field in declared:
                self.assertIn(field["role"], {"threshold", "base", "state", "meta"})
                if field["role"] == "state":
                    self.assertTrue(field["options"])
                    for option in field["options"]:
                        self.assertEqual(set(option), {"value", "label", "labelEn"})
                        self.assertTrue(all(option.values()))
                else:
                    self.assertNotIn("options", field)
        discovered = scripts["tech_snapshot"]["outputs"][-1]
        self.assertEqual(discovered["path"], "discovered")
        self.assertNotIn("role", discovered)

    def test_tech_snapshot_frozen_roles_and_enum_labels(self):
        metadata = json.loads(
            (
                config.SERVICE_DIR / "templates/task_scripts/tech_snapshot.json"
            ).read_text()
        )
        fields = {f["path"]: f for f in metadata["outputs"]}
        roles = {
            "threshold": "last change_percent macd_dif macd_dea macd_hist kdj_k kdj_d kdj_j rsi6 rsi14 turnover_rate volume_ratio pe_ttm pe pb total_mv vol vol_ratio_5d",
            "base": "ma5 ma10 ma20 ma60 vol_ma5 boll_upper boll_mid boll_lower prev_close",
            "state": "price_vs_ma20 ma_align ma5_cross_ma20 macd_cross kdj_cross boll_pos boll_break vol_state",
            "meta": "name as_of adj price_source",
        }
        for role, names in roles.items():
            self.assertEqual(
                {path for path, f in fields.items() if f["role"] == role},
                set(names.split()),
            )
        states = {
            "price_vs_ma20": {"above": "高于 MA20", "below": "低于 MA20"},
            "ma_align": {"golden": "多头排列", "bear": "空头排列", "mixed": "均线交织"},
            "ma5_cross_ma20": {
                "golden": "MA5 上穿 MA20",
                "dead": "MA5 下穿 MA20",
                "none": "未发生",
            },
            "macd_cross": {"golden": "金叉", "dead": "死叉", "none": "未发生"},
            "kdj_cross": {"golden": "金叉", "dead": "死叉", "none": "未发生"},
            "boll_pos": {
                "upper": "触及或超出上轨",
                "mid": "在中轨",
                "lower": "触及或超出下轨",
                "inside": "轨内",
            },
            "boll_break": {
                "up": "向上突破上轨",
                "down": "向下突破下轨",
                "none": "未突破",
            },
            "vol_state": {"heavy": "放量", "light": "缩量", "normal": "正常"},
        }
        for path, expected in states.items():
            self.assertEqual(
                {o["value"]: o["label"] for o in fields[path]["options"]}, expected
            )
            self.assertEqual(len(fields[path]["options"]), len(expected))
