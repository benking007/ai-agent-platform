# -*- coding: utf-8 -*-
"""策略预设模板持久化、CRUD 与角色权限 API。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
_prev_db = os.environ.get("DB_PATH")
_prev_db_engine = os.environ.get("DB_ENGINE")
_prev_sched = os.environ.get("MYFUND_SCHEDULER_ENABLED")
os.environ["DB_PATH"] = _db.name
os.environ["DB_ENGINE"] = "sqlite"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

from app.db import get_conn, init_db  # noqa: E402
from app.main import app  # noqa: E402
from app.screen_spec import compile_screen_spec  # noqa: E402


def tearDownModule():
    if _prev_db is None:
        os.environ.pop("DB_PATH", None)
    else:
        os.environ["DB_PATH"] = _prev_db
    if _prev_db_engine is None:
        os.environ.pop("DB_ENGINE", None)
    else:
        os.environ["DB_ENGINE"] = _prev_db_engine
    if _prev_sched is None:
        os.environ.pop("MYFUND_SCHEDULER_ENABLED", None)
    else:
        os.environ["MYFUND_SCHEDULER_ENABLED"] = _prev_sched


class TemplateApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        admin = cls.client.post(
            "/api/auth/register",
            json={"username": "template_admin", "password": "pass1234"},
        )
        cls.admin_headers = {"Authorization": f"Bearer {admin.json()['token']}"}
        user = cls.client.post(
            "/api/auth/register",
            json={"username": "template_user", "password": "pass1234"},
        )
        cls.user_headers = {"Authorization": f"Bearer {user.json()['token']}"}
        with get_conn() as conn:
            conn.execute(
                "UPDATE user SET role = 'admin' WHERE username = ?",
                ("template_admin",),
            )

    def test_me_exposes_role_for_user_and_admin(self):
        user = self.client.get("/api/user/me", headers=self.user_headers)
        admin = self.client.get("/api/user/me", headers=self.admin_headers)
        self.assertEqual(user.status_code, 200, user.text)
        self.assertEqual(admin.status_code, 200, admin.text)
        self.assertEqual(user.json()["role"], "user")
        self.assertEqual(admin.json()["role"], "admin")

    def test_get_templates_and_category_filter(self):
        response = self.client.get("/api/templates", headers=self.user_headers)
        self.assertEqual(response.status_code, 200, response.text)
        items = response.json()["items"]
        keys = [item["key"] for item in items]
        self.assertGreaterEqual(len(items), 11)
        for expect in (
            "W1", "W2", "W3", "W3-CHG", "W4", "W5", "W6",
            "F1-EPS", "F1", "F2", "F3",
        ):
            self.assertIn(expect, keys)
        self.assertTrue(
            {"watch", "selfstock", "fund", "fundamental"}.issubset(
                {item["category"] for item in items}
            )
        )
        self.assertTrue(all(isinstance(item["var_defaults"], dict) for item in items))
        self.assertTrue(all(isinstance(item["schedule"], dict) for item in items))
        self.assertTrue(all(isinstance(item.get("card_config"), dict) for item in items))
        self.assertIn(
            "<标的>", next(item for item in items if item["key"] == "W1")["prompt"]
        )
        w3 = next(item for item in items if item["key"] == "W3")
        self.assertEqual(
            [c["key"] for c in w3["card_config"].get("conditions") or []],
            ["ema21", "rsi30", "vol2x", "custom"],
        )
        self.assertEqual(w3["card_config"].get("freq"), "30m")
        w6 = next(item for item in items if item["key"] == "W6")
        self.assertEqual(w6["card_config"].get("freq"), "daily")
        self.assertEqual(w6["card_config"].get("time"), "08:30")
        f1 = next(item for item in items if item["key"] == "F1")
        self.assertEqual(f1["category"], "fund")
        self.assertEqual(f1["card_config"].get("time"), "08:40")

        created = self.client.post(
            "/api/templates",
            headers=self.admin_headers,
            json=self._body(key="FILTER_ONLY", category="custom"),
        )
        self.assertEqual(created.status_code, 201, created.text)
        filtered = self.client.get(
            "/api/templates?category=custom", headers=self.user_headers
        )
        self.assertEqual(filtered.status_code, 200, filtered.text)
        self.assertEqual(
            [item["key"] for item in filtered.json()["items"]], ["FILTER_ONLY"]
        )

    def test_admin_crud(self):
        created = self.client.post(
            "/api/templates",
            headers=self.admin_headers,
            json=self._body(key="CRUD_TEMPLATE"),
        )
        self.assertEqual(created.status_code, 201, created.text)
        item = created.json()
        self.assertIsInstance(item["id"], int)
        self.assertEqual(item["key"], "CRUD_TEMPLATE")
        self.assertEqual(item["var_defaults"], {"标的": "Apple"})
        self.assertEqual(
            item["schedule"], {"planType": "repeat", "freq": "daily", "time": "10:00"}
        )
        self.assertEqual(item.get("card_config"), {})

        updated = self.client.put(
            f"/api/templates/{item['id']}",
            headers=self.admin_headers,
            json={"title": "已更新模板", "enabled": False, "sort_order": 99},
        )
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()["title"], "已更新模板")
        self.assertFalse(updated.json()["enabled"])
        self.assertEqual(updated.json()["sort_order"], 99)
        self.assertEqual(updated.json()["prompt"], item["prompt"])

        deleted = self.client.delete(
            f"/api/templates/{item['id']}", headers=self.admin_headers
        )
        self.assertEqual(deleted.status_code, 204, deleted.text)
        self.assertNotIn(
            item["id"],
            [
                row["id"]
                for row in self.client.get(
                    "/api/templates", headers=self.user_headers
                ).json()["items"]
            ],
        )

    def test_card_config_execution_kind_validation_and_legacy_compatibility(self):
        valid = self._body(key="VALID_EXECUTION_PROFILE")
        valid["card_config"] = {
            "execution_kind": "screen_only",
            "subject_type": "asset",
            "subject_scope": "universe",
            "pipeline": "screen_list",
            "requires_advice_safety": False,
        }
        created = self.client.post(
            "/api/templates", headers=self.admin_headers, json=valid
        )
        self.assertEqual(created.status_code, 201, created.text)
        self.assertEqual(
            created.json()["card_config"]["execution_kind"], "screen_only"
        )
        instantiated = self.client.post(
            "/api/automations",
            headers=self.user_headers,
            json={
                "name": "由 profile 模板创建",
                "task_type": "W1_WATCH_TIME",
                "schedule_type": "daily",
                "schedule_value": "09:00",
                "template_id": "VALID_EXECUTION_PROFILE",
                "status": "draft",
            },
        )
        self.assertEqual(instantiated.status_code, 201, instantiated.text)
        self.assertEqual(
            instantiated.json()["definition"]["execution_profile"],
            {
                "execution_kind": "screen_only",
                "subject_type": "asset",
                "subject_scope": "universe",
                "pipeline": "screen_list",
                "requires_advice_safety": False,
                "analysis_topk": 10,
                "schema_version": 1,
            },
        )

        invalid = self._body(key="INVALID_EXECUTION_PROFILE")
        invalid["card_config"] = {"execution_kind": "screen_sometimes"}
        rejected = self.client.post(
            "/api/templates", headers=self.admin_headers, json=invalid
        )
        self.assertEqual(rejected.status_code, 422, rejected.text)

        legacy = self.client.post(
            "/api/templates",
            headers=self.admin_headers,
            json=self._body(key="LEGACY_DIRTY_PROFILE"),
        )
        self.assertEqual(legacy.status_code, 201, legacy.text)
        legacy_id = legacy.json()["id"]
        with get_conn() as conn:
            conn.execute(
                "UPDATE task_template SET card_config = ? WHERE id = ?",
                ('{"execution_kind":"legacy_unknown"}', legacy_id),
            )
        readable = self.client.get("/api/templates", headers=self.user_headers)
        self.assertEqual(readable.status_code, 200, readable.text)
        dirty = next(
            item
            for item in readable.json()["items"]
            if item["id"] == legacy_id
        )
        self.assertEqual(dirty["card_config"]["execution_kind"], "legacy_unknown")
        edited = self.client.put(
            f"/api/templates/{legacy_id}",
            headers=self.admin_headers,
            json={"title": "旧模板仍可编辑"},
        )
        self.assertEqual(edited.status_code, 200, edited.text)
        self.assertEqual(edited.json()["title"], "旧模板仍可编辑")

    def test_declared_screen_fields_reach_task_and_strategy_revision(self):
        declaration = {
            "universe": {"mode": "screening"},
            "conditions": [
                {
                    "field_id": "close_vs_high",
                    "op": "gte",
                    "window": "20d",
                    "unit": "ratio",
                    "value": 1.0,
                    "missing": "drop",
                },
                {
                    "field_id": "volume_ratio",
                    "op": "gt",
                    "window": "5d",
                    "unit": "ratio",
                    "value": 1.5,
                    "missing": "drop",
                },
            ],
            "sort": {"field_id": "volume_ratio", "direction": "desc"},
            "labels": ["次日开盘关注"],
        }
        body = self._body(key="DECLARED_SCREEN_FIELDS")
        body["card_config"] = declaration
        template = self.client.post(
            "/api/templates", headers=self.admin_headers, json=body
        )
        self.assertEqual(template.status_code, 201, template.text)

        created = self.client.post(
            "/api/automations",
            headers=self.user_headers,
            json={
                "name": "结构化模板任务",
                "task_type": "W1_WATCH_TIME",
                "schedule_type": "daily",
                "schedule_value": "09:00",
                "template_id": "DECLARED_SCREEN_FIELDS",
                "status": "draft",
            },
        )
        self.assertEqual(created.status_code, 201, created.text)
        task = created.json()
        expected_universe = {"mode": "screening", "symbols": [], "filters": {}}
        self.assertEqual(task["definition"]["universe"], expected_universe)
        self.assertEqual(task["definition"]["conditions"], declaration["conditions"])
        self.assertEqual(task["definition"]["sort"], declaration["sort"])
        self.assertEqual(task["definition"]["labels"], declaration["labels"])
        with get_conn() as conn:
            revision = conn.execute(
                "SELECT definition_json FROM strategy_revision WHERE id = ?",
                (task["strategy_revision_id"],),
            ).fetchone()
        revision_definition = json.loads(revision["definition_json"])
        self.assertEqual(revision_definition["universe"], expected_universe)
        self.assertEqual(
            revision_definition["trigger"]["conditions"], declaration["conditions"]
        )
        self.assertEqual(revision_definition["sort"], declaration["sort"])
        self.assertEqual(revision_definition["labels"], declaration["labels"])

    def test_invalid_structured_condition_field_is_rejected_on_save(self):
        body = self._body(key="INVALID_SCREEN_FIELD")
        body["card_config"] = {
            "universe": {"mode": "screening"},
            "conditions": [
                {
                    "field_id": "invented_field",
                    "op": "gt",
                    "window": "5d",
                    "unit": "ratio",
                    "value": 1,
                    "missing": "drop",
                }
            ],
        }
        rejected = self.client.post(
            "/api/templates", headers=self.admin_headers, json=body
        )
        self.assertEqual(rejected.status_code, 422, rejected.text)
        self.assertIn("未注册 field_id", rejected.text)

        invalid_universe = self._body(key="INVALID_SCREEN_UNIVERSE")
        invalid_universe["card_config"] = {"universe": {"mode": "global"}}
        rejected = self.client.post(
            "/api/templates", headers=self.admin_headers, json=invalid_universe
        )
        self.assertEqual(rejected.status_code, 422, rejected.text)
        self.assertIn("snapshot", rejected.text)
        self.assertIn("dynamic", rejected.text)
        self.assertIn("screening", rejected.text)

        invalid_sort = self._body(key="INVALID_SCREEN_SORT")
        invalid_sort["card_config"] = {
            "sort": {"field_id": "invented_field", "direction": "desc"}
        }
        rejected = self.client.post(
            "/api/templates", headers=self.admin_headers, json=invalid_sort
        )
        self.assertEqual(rejected.status_code, 422, rejected.text)
        self.assertIn("排序 field_id 未注册", rejected.text)

        invalid_direction = self._body(key="INVALID_SCREEN_SORT_DIRECTION")
        invalid_direction["card_config"] = {
            "sort": {"field_id": "volume_ratio", "direction": "down"}
        }
        rejected = self.client.post(
            "/api/templates", headers=self.admin_headers, json=invalid_direction
        )
        self.assertEqual(rejected.status_code, 422, rejected.text)
        self.assertIn("direction", rejected.text)

    def test_no_screen_declaration_keeps_task_and_revision_byte_golden(self):
        body = self._body(key="NO_SCREEN_DECLARATION_GOLDEN")
        template_response = self.client.post(
            "/api/templates", headers=self.admin_headers, json=body
        )
        self.assertEqual(template_response.status_code, 201, template_response.text)
        template = template_response.json()
        created = self.client.post(
            "/api/automations",
            headers=self.user_headers,
            json={
                "name": "无声明模板任务",
                "task_type": "W1_WATCH_TIME",
                "schedule_type": "daily",
                "schedule_value": "09:00",
                "template_id": "NO_SCREEN_DECLARATION_GOLDEN",
                "status": "draft",
            },
        )
        self.assertEqual(created.status_code, 201, created.text)
        task = created.json()
        notification_config = {
            "channel": None,
            "status": "unresolved",
            "unresolved": [
                {
                    "field": "parameters.通知渠道",
                    "reason": "用户未提供通知渠道",
                    "blocking": False,
                }
            ],
        }
        template_snapshot = {
            "id": template["id"],
            "key": "NO_SCREEN_DECLARATION_GOLDEN",
            "task_type": "W1_WATCH_TIME",
            "prompt": "盯住 <标的>",
            "var_defaults": {"标的": "Apple"},
            "card_config": {},
        }
        expected_task_definition = {
            "schema_version": 1,
            "source": "template",
            "template_id": "NO_SCREEN_DECLARATION_GOLDEN",
            "plan_type": "repeat",
            "params": {"标的": "Apple"},
            "lifecycle_schema_version": 1,
            "completion_policy": "any_terminal",
            "template": template_snapshot,
            "notification_config": notification_config,
        }
        expected_revision_definition = {
            "schema_version": 1,
            "identity": {
                "task_id": task["id"],
                "name": "无声明模板任务",
                "task_type": "W1_WATCH_TIME",
                "source": "template",
                "template_id": "NO_SCREEN_DECLARATION_GOLDEN",
                "plugin": None,
            },
            "intent": {"description": "", "prompt": ""},
            "universe": {"mode": "snapshot", "symbols": [], "filters": {}},
            "trigger": {
                "plan_type": "repeat",
                "lifecycle_schema_version": 1,
                "completion_policy": "any_terminal",
                "schedule": {
                    "type": "daily",
                    "value": "09:00",
                    "timezone": "Asia/Shanghai",
                },
                "conditions": None,
            },
            "analysis": {
                "required_dimensions": [],
                "optional_dimensions": [],
                "metrics": [],
                "data_plan": {},
                "parameter_schema": {},
            },
            "parameters": {"标的": "Apple"},
            "output": {"contract": {}},
            "delivery": {"channel": None},
            "template": template_snapshot,
            "notification_config": notification_config,
        }
        with get_conn() as conn:
            row = conn.execute(
                "SELECT definition FROM automation_task WHERE id = ?", (task["id"],)
            ).fetchone()
            revision = conn.execute(
                "SELECT definition_json FROM strategy_revision WHERE id = ?",
                (task["strategy_revision_id"],),
            ).fetchone()
        self.assertEqual(
            row["definition"],
            json.dumps(expected_task_definition, ensure_ascii=False),
        )
        self.assertEqual(
            revision["definition_json"],
            json.dumps(
                expected_revision_definition,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ),
        )

    def test_breakout_20d_card_config_backfill_validates(self):
        body = self._body(key="breakout_20d")
        body["card_config"] = {
            "execution_kind": "screen_only",
            "subject_type": "asset",
            "subject_scope": "universe",
            "pipeline": "screen_list",
            "requires_advice_safety": False,
        }
        created = self.client.post(
            "/api/templates", headers=self.admin_headers, json=body
        )
        self.assertEqual(created.status_code, 201, created.text)

        historical = self.client.post(
            "/api/automations",
            headers=self.user_headers,
            json={
                "name": "回填前的突破任务",
                "task_type": "W1_WATCH_TIME",
                "schedule_type": "daily",
                "schedule_value": "09:00",
                "template_id": "breakout_20d",
                "status": "draft",
            },
        )
        self.assertEqual(historical.status_code, 201, historical.text)
        historical_revision_id = historical.json()["strategy_revision_id"]
        with get_conn() as conn:
            historical_definition = conn.execute(
                "SELECT definition_json FROM strategy_revision WHERE id = ?",
                (historical_revision_id,),
            ).fetchone()["definition_json"]

        init_db()
        item = next(
            item
            for item in self.client.get(
                "/api/templates", headers=self.user_headers
            ).json()["items"]
            if item["key"] == "breakout_20d"
        )
        card_config = item["card_config"]
        self.assertEqual(card_config["universe"], {"mode": "screening"})
        expected_conditions = [
            {
                "field_id": "close_vs_high",
                "op": "gte",
                "window": "20d",
                "unit": "ratio",
                "value": 1.0,
                "missing": "drop",
            },
            {
                "field_id": "volume_ratio",
                "op": "gt",
                "window": "5d",
                "unit": "ratio",
                "value": 1.5,
                "missing": "drop",
            },
            {
                "field_id": "amplitude_5d",
                "op": "lte",
                "window": "5d",
                "unit": "percent",
                "value": 10,
                "missing": "drop",
            },
        ]
        self.assertEqual(card_config["conditions"], expected_conditions)
        expected_sort = {"field_id": "volume_ratio", "direction": "desc"}
        expected_labels = ["次日开盘关注"]
        self.assertEqual(card_config["sort"], expected_sort)
        self.assertEqual(card_config["labels"], expected_labels)
        compiled = compile_screen_spec(
            card_config["universe"],
            card_config["conditions"],
            as_of="2026-09-08",
            sort=card_config["sort"],
        )
        self.assertEqual(compiled.sort.field_id, "volume_ratio")
        self.assertEqual(compiled.sort.direction, "desc")
        self.assertEqual(
            [predicate["field_id"] for predicate in card_config["conditions"]],
            ["close_vs_high", "volume_ratio", "amplitude_5d"],
        )
        with get_conn() as conn:
            unchanged_definition = conn.execute(
                "SELECT definition_json FROM strategy_revision WHERE id = ?",
                (historical_revision_id,),
            ).fetchone()["definition_json"]
        self.assertEqual(unchanged_definition, historical_definition)
        self.assertIsNone(json.loads(unchanged_definition)["trigger"]["conditions"])

        saved = self.client.put(
            f"/api/templates/{item['id']}",
            headers=self.admin_headers,
            json={"card_config": card_config},
        )
        self.assertEqual(saved.status_code, 200, saved.text)

        projected = self.client.post(
            "/api/automations",
            headers=self.user_headers,
            json={
                "name": "回填后的突破任务",
                "task_type": "W1_WATCH_TIME",
                "schedule_type": "daily",
                "schedule_value": "09:00",
                "template_id": "breakout_20d",
                "status": "draft",
            },
        )
        self.assertEqual(projected.status_code, 201, projected.text)
        with get_conn() as conn:
            projected_definition = json.loads(
                conn.execute(
                    "SELECT definition_json FROM strategy_revision WHERE id = ?",
                    (projected.json()["strategy_revision_id"],),
                ).fetchone()["definition_json"]
            )
        self.assertEqual(projected_definition["universe"]["mode"], "screening")
        self.assertEqual(
            projected_definition["trigger"]["conditions"], expected_conditions
        )
        self.assertEqual(projected_definition["sort"], expected_sort)
        self.assertEqual(projected_definition["labels"], expected_labels)

    def test_next_screen_only_card_config_backfills_validate_and_project(self):
        declarations = {
            "multi_ma_bullish": {
                "universe": {"mode": "screening"},
                "conditions": [
                    {
                        "field_id": "is_multi_ma_bullish",
                        "op": "eq",
                        "window": "60d",
                        "unit": "boolean",
                        "value": True,
                        "missing": "drop",
                    },
                    {
                        "field_id": "ma_slope",
                        "op": "gt",
                        "window": "60d",
                        "unit": "percent",
                        "value": 0,
                        "missing": "drop",
                    },
                    {
                        "field_id": "ma5_vs_ma60",
                        "op": "gt",
                        "window": "60d",
                        "unit": "percent",
                        "value": 0,
                        "missing": "drop",
                    },
                ],
                "sort": {"field_id": "ma5_vs_ma60", "direction": "asc"},
            },
            "growth_accelerator": {
                "universe": {"mode": "screening"},
                "conditions": [
                    {
                        "field_id": "profit_growth_acceleration",
                        "op": "gt",
                        "window": "latest_quarter",
                        "unit": "percentage_point",
                        "value": 0,
                        "missing": "drop",
                    },
                    {
                        "field_id": "revenue_growth_acceleration",
                        "op": "gt",
                        "window": "latest_quarter",
                        "unit": "percentage_point",
                        "value": 0,
                        "missing": "drop",
                    },
                    {
                        "field_id": "netprofit_growth_yoy",
                        "op": "gt",
                        "window": "latest_quarter",
                        "unit": "percent",
                        "value": 15,
                        "missing": "drop",
                    },
                ],
                "sort": {
                    "field_id": "profit_growth_acceleration",
                    "direction": "desc",
                },
            },
        }
        for template_key in declarations:
            body = self._body(key=template_key)
            body["card_config"] = {
                "execution_kind": "screen_only",
                "subject_type": "asset",
                "subject_scope": "universe",
                "pipeline": "screen_list",
                "requires_advice_safety": False,
            }
            created = self.client.post(
                "/api/templates", headers=self.admin_headers, json=body
            )
            self.assertEqual(created.status_code, 201, created.text)

        init_db()
        init_db()
        items = {
            item["key"]: item
            for item in self.client.get(
                "/api/templates", headers=self.user_headers
            ).json()["items"]
            if item["key"] in declarations
        }
        self.assertEqual(set(items), set(declarations))

        for template_key, declaration in declarations.items():
            with self.subTest(template_key=template_key):
                item = items[template_key]
                card_config = item["card_config"]
                self.assertEqual(card_config["universe"], declaration["universe"])
                self.assertEqual(card_config["conditions"], declaration["conditions"])
                self.assertEqual(card_config["sort"], declaration["sort"])
                compiled = compile_screen_spec(
                    card_config["universe"],
                    card_config["conditions"],
                    as_of="2026-09-08",
                    sort=card_config["sort"],
                )
                self.assertEqual(
                    [predicate.field_id for predicate in compiled.predicates],
                    [condition["field_id"] for condition in declaration["conditions"]],
                )
                self.assertEqual(
                    compiled.sort.model_dump(mode="json"), declaration["sort"]
                )

                saved = self.client.put(
                    f"/api/templates/{item['id']}",
                    headers=self.admin_headers,
                    json={"card_config": card_config},
                )
                self.assertEqual(saved.status_code, 200, saved.text)

                projected = self.client.post(
                    "/api/automations",
                    headers=self.user_headers,
                    json={
                        "name": f"{template_key} 回填后任务",
                        "task_type": "W1_WATCH_TIME",
                        "schedule_type": "daily",
                        "schedule_value": "09:00",
                        "template_id": template_key,
                        "status": "draft",
                    },
                )
                self.assertEqual(projected.status_code, 201, projected.text)
                task = projected.json()
                self.assertEqual(task["definition"]["universe"]["mode"], "screening")
                self.assertEqual(
                    task["definition"]["conditions"], declaration["conditions"]
                )
                self.assertEqual(task["definition"]["sort"], declaration["sort"])
                with get_conn() as conn:
                    revision_definition = json.loads(
                        conn.execute(
                            "SELECT definition_json FROM strategy_revision "
                            "WHERE id = ?",
                            (task["strategy_revision_id"],),
                        ).fetchone()["definition_json"]
                    )
                self.assertEqual(revision_definition["universe"]["mode"], "screening")
                self.assertEqual(
                    revision_definition["trigger"]["conditions"],
                    declaration["conditions"],
                )
                self.assertEqual(revision_definition["sort"], declaration["sort"])

        multi_ma = items["multi_ma_bullish"]
        manually_configured = dict(multi_ma["card_config"])
        manually_configured["sort"] = {
            "field_id": "ma5_vs_ma60",
            "direction": "desc",
        }
        saved = self.client.put(
            f"/api/templates/{multi_ma['id']}",
            headers=self.admin_headers,
            json={"card_config": manually_configured},
        )
        self.assertEqual(saved.status_code, 200, saved.text)
        enabled_before = saved.json()["enabled"]

        init_db()
        reloaded = next(
            item
            for item in self.client.get(
                "/api/templates", headers=self.user_headers
            ).json()["items"]
            if item["key"] == "multi_ma_bullish"
        )
        self.assertEqual(reloaded["card_config"], manually_configured)
        self.assertEqual(reloaded["enabled"], enabled_before)

    def test_non_admin_cannot_mutate(self):
        body = self._body(key="FORBIDDEN_TEMPLATE")
        created = self.client.post(
            "/api/templates", headers=self.admin_headers, json=body
        )
        self.assertEqual(created.status_code, 201, created.text)
        template_id = created.json()["id"]

        post = self.client.post("/api/templates", headers=self.user_headers, json=body)
        put = self.client.put(
            f"/api/templates/{template_id}",
            headers=self.user_headers,
            json={"title": "越权"},
        )
        delete = self.client.delete(
            f"/api/templates/{template_id}", headers=self.user_headers
        )
        self.assertEqual(post.status_code, 403, post.text)
        self.assertEqual(put.status_code, 403, put.text)
        self.assertEqual(delete.status_code, 403, delete.text)

    def test_seed_is_idempotent(self):
        init_db()
        init_db()
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT key, COUNT(*) AS n FROM task_template "
                "WHERE key IN ('W1', 'W2', 'W3', 'W4', 'W5', 'W6') "
                "GROUP BY key ORDER BY key"
            ).fetchall()
        self.assertEqual(
            [row["key"] for row in rows], ["W1", "W2", "W3", "W4", "W5", "W6"]
        )
        self.assertTrue(all(row["n"] == 1 for row in rows))

    @staticmethod
    def _body(*, key: str, category: str = "watch") -> dict:
        return {
            "key": key,
            "task_type": "W1_WATCH_TIME",
            "category": category,
            "title": "测试模板",
            "desc": "测试描述",
            "prompt": "盯住 <标的>",
            "var_defaults": {"标的": "Apple"},
            "schedule": {"planType": "repeat", "freq": "daily", "time": "10:00"},
            "enabled": True,
            "sort_order": 10,
        }


class F1EpsCheckTests(unittest.TestCase):
    def test_insert_f1_eps_passes_db_check(self):
        init_db()
        with get_conn() as conn:
            uid = conn.execute(
                "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                ("f1eps_user", "x"),
            ).lastrowid
            conn.execute(
                "INSERT INTO automation_task "
                "(user_id, name, description, task_type, schedule_type, schedule_value, "
                "symbols, proposal, clarification) "
                "VALUES (?, ?, '', 'F1_EPS', 'daily', '09:00', '[]', '{}', '[]')",
                (uid, "F1 EPS 任务"),
            )
            row = conn.execute(
                "SELECT task_type FROM automation_task WHERE name = ?",
                ("F1 EPS 任务",),
            ).fetchone()
        self.assertEqual(row["task_type"], "F1_EPS")


if __name__ == "__main__":
    unittest.main()
