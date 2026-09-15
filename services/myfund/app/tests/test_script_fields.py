"""Offline field discovery, API, script protocol and dual-dialect migrations."""

import contextlib
import importlib.util
import io
import json
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import config
from app.auth import get_current_user
from app.automation import router
from app.db import get_conn, init_db
from app.schema_mysql import MYSQL_SCHEMA, MYSQL_TABLES
from app.schema_sqlite import SCHEMA
from app.script_field_schema import script_field_ddl
from app.script_fields import (
    cache_fields,
    cached_fields,
    discover_fields,
    merge_outputs,
)
from app.workflow_sentinels import evaluate_sentinels, execute_script


def definition():
    return {
        "params": {
            "workflow": {
                "version": 1,
                "mode": "workflow",
                "nodes": [
                    {
                        "id": "w",
                        "type": "watch",
                        "data": {
                            "scriptKey": "market_quote",
                            "params": {"symbol": "600519.SH"},
                            "intervalSec": 60,
                            "field": "last",
                            "op": "gt",
                            "value": 100,
                            "action": "trigger_run",
                            "offHours": True,  # Field discovery is independent of sessions.
                        },
                    },
                    {
                        "id": "d",
                        "type": "data_script",
                        "data": {
                            "scriptKey": "market_quote",
                            "params": {"symbol": "600519.SH"},
                        },
                    },
                    {
                        "id": "g",
                        "type": "gate",
                        "data": {
                            "field": "last",
                            "op": "gt",
                            "value": 100,
                            "onMiss": "silent",
                        },
                    },
                    {"id": "p", "type": "prompt", "data": {"text": "行情报告"}},
                    {"id": "o", "type": "output", "data": {"format": "markdown"}},
                ],
                "edges": [
                    {"id": str(i), "source": a, "target": b}
                    for i, (a, b) in enumerate(zip("wdgp", "dgpo"))
                ],
            }
        }
    }


class DiscoveryTests(unittest.TestCase):
    def test_depth_types_and_samples(self):
        fields = discover_fields(
            {
                "last": 1273.5,
                "ready": True,
                "name": "中文" * 120,
                "quote": {"last": 5, "deep": {"hidden": 1}},
                "records": [{"last": 1}],
                "missing": None,
            }
        )
        indexed = {field["path"]: field for field in fields}
        self.assertEqual(
            list(indexed),
            [
                "last",
                "ready",
                "name",
                "quote",
                "quote.last",
                "quote.deep",
                "records",
                "missing",
            ],
        )
        self.assertEqual(
            indexed["last"], {"path": "last", "type": "number", "example": "1273.5"}
        )
        self.assertEqual(indexed["ready"]["type"], "bool")
        self.assertEqual(indexed["ready"]["example"], "true")
        self.assertEqual(len(indexed["name"]["example"]), 200)
        for key in ("quote", "quote.deep", "records", "missing"):
            self.assertEqual(indexed[key]["type"], "object")
        self.assertEqual(indexed["missing"]["example"], "null")

    def test_nonobjects_and_unaddressable_keys(self):
        for data in (None, 1, "x", []):
            self.assertEqual(discover_fields(data), [])
        self.assertEqual(
            discover_fields({"a.b": 1, "": 2, "white space": 3, "x" * 129: 4}), []
        )
        self.assertEqual(discover_fields({"x" * 128: {"y": 1}})[0]["path"], "x" * 128)
        self.assertEqual(len(discover_fields({"x" * 128: {"y": 1}})), 1)

    def test_declaration_wins_and_order_is_stable(self):
        declared = [
            {
                "path": "z",
                "type": "number",
                "label": "声明",
                "unit": "元",
                "example": "10",
            },
            {"path": "a", "type": "string"},
            {"path": "z", "label": "重复"},
        ]
        found = discover_fields({"z": False, "c": 3, "b": 2})
        merged = merge_outputs(declared, found)
        self.assertEqual([f["path"] for f in merged], ["z", "a", "b", "c"])
        self.assertEqual(merged[0], declared[0])
        self.assertEqual(merged[2]["type"], "number")
        self.assertEqual(len(declared), 3)

    def test_cache_outage_does_not_change_verdict_or_live_fields(self):
        with (
            patch(
                "app.workflow_sentinels.execute_script",
                return_value={"ok": True, "data": {"last": 200}},
            ),
            patch("app.script_fields.get_conn", side_effect=RuntimeError("offline")),
            self.assertLogs("app.script_fields", "WARNING"),
        ):
            result = evaluate_sentinels(definition(), 1)
            self.assertEqual(cached_fields(), {})
        self.assertTrue(result["hit"])
        self.assertEqual(set(result["scriptFields"]), {"w", "d"})


class FieldIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if config.DB_ENGINE != "mysql" or config.MYFUND_DB_NAME != "myfund_test_local":
            raise AssertionError("Run via run_tests.sh against myfund_test_local only")
        init_db()
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO user (id, username, password_hash) VALUES (1, ?, ?)",
                ("field_test", "unused"),
            )
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_current_user] = lambda: {"id": 1}
        cls.client = TestClient(app)

    def setUp(self):
        with get_conn() as conn:
            conn.execute("DELETE FROM script_field_cache")

    def test_mysql_upsert_keeps_other_paths_and_refreshes_type_sample_time(self):
        with patch("app.script_fields.time.time", return_value=100):
            cache_fields(
                "fixture", discover_fields({"last": 1, "quote": {"last": 2}, "Last": 3})
            )
        with patch("app.script_fields.time.time", return_value=200):
            cache_fields("fixture", discover_fields({"last": False}))
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM script_field_cache WHERE script_key = ?", ("fixture",)
            ).fetchall()
        indexed = {row["path"]: dict(row) for row in rows}
        self.assertEqual(set(indexed), {"last", "Last", "quote", "quote.last"})
        self.assertEqual(
            (
                indexed["last"]["type"],
                indexed["last"]["sample"],
                indexed["last"]["updated_at"],
            ),
            ("bool", "false", 200),
        )
        self.assertEqual(indexed["quote.last"]["updated_at"], 100)
        cache_fields("x" * 65, discover_fields({"last": 4}))
        self.assertNotIn("x" * 65, cached_fields())

    def test_mysql_init_db_is_idempotent_and_preserves_cache(self):
        with get_conn() as conn:
            conn.execute("DROP TABLE script_field_cache")
        init_db()
        cache_fields("fixture", discover_fields({"last": 7}))
        for _ in range(2):
            init_db()
        self.assertIn("script_field_cache", MYSQL_TABLES)
        self.assertIn(script_field_ddl(True), MYSQL_SCHEMA)
        self.assertEqual(cached_fields()["fixture"][0]["example"], "7")

    def test_library_endpoint_metadata_and_cache_order(self):
        cache_fields("market_quote", discover_fields({"last": False, "z": 1, "a": 2}))
        cache_fields("metadata_free", discover_fields({"discovered": True}))
        with tempfile.TemporaryDirectory(dir=config.SERVICE_DIR) as folder:
            root = Path(folder)
            templates = root / "templates/task_scripts"
            templates.mkdir(parents=True)
            for name, metadata in {
                "market_quote": json.loads(
                    (
                        config.SERVICE_DIR / "templates/task_scripts/market_quote.json"
                    ).read_text()
                ),
                "metadata_free": {},
                "schema_only": {"paramsSchema": {"type": "object"}},
                "outputs_only": {"outputs": [{"path": "x", "type": "number"}]},
            }.items():
                (templates / f"{name}.py").write_text("pass\n")
                (templates / f"{name}.json").write_text(json.dumps(metadata))
            with patch.object(config, "SERVICE_DIR", root):
                response = self.client.get("/api/automations/script-library")
        self.assertEqual(response.status_code, 200)
        items = {item["scriptKey"]: item for item in response.json()["scripts"]}
        quote = items["market_quote"]
        self.assertEqual(
            set(quote),
            {
                "scriptKey",
                "title",
                "titleEn",
                "description",
                "descriptionEn",
                "paramsSchema",
                "source",
                "outputs",
                "metadataMissing",
                "internal",
                "watchVisible",
            },
        )
        self.assertFalse(quote["metadataMissing"])
        self.assertFalse(quote["internal"])
        self.assertIs(quote["watchVisible"], True)
        self.assertIs(items["metadata_free"]["watchVisible"], False)
        self.assertEqual(quote["outputs"][2]["type"], "number")
        self.assertEqual([f["path"] for f in quote["outputs"]][-2:], ["a", "z"])
        declared = json.loads(
            (
                config.SERVICE_DIR / "templates/task_scripts/market_quote.json"
            ).read_text()
        )["outputs"]
        self.assertEqual(quote["outputs"][:-2], declared)
        self.assertEqual(
            quote["outputs"][-2:],
            [
                {"path": "a", "type": "number", "example": "2", "labelEn": ""},
                {"path": "z", "type": "number", "example": "1", "labelEn": ""},
            ],
        )
        self.assertTrue(items["metadata_free"]["metadataMissing"])
        self.assertEqual(items["metadata_free"]["outputs"][0]["type"], "bool")
        self.assertFalse(items["schema_only"]["metadataMissing"])
        self.assertEqual(items["schema_only"]["outputs"], [])
        self.assertFalse(items["outputs_only"]["metadataMissing"])
        self.assertEqual(items["outputs_only"]["outputs"][0]["labelEn"], "")
        for field in ("title", "titleEn", "descriptionEn"):
            self.assertEqual(items["metadata_free"][field], "")

    def create_task(self):
        response = self.client.post(
            "/api/automations",
            json={
                "name": "字段测试",
                "task_type": "workflow",
                "source": "workflow",
                "schedule_type": "interval",
                "schedule_value": "60s",
                "params": definition()["params"],
            },
        )
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["id"]

    def test_watch_test_uses_each_nodes_live_output_once(self):
        task_id = self.create_task()
        cache_fields("market_quote", discover_fields({"cached_only": 3}))
        with patch(
            "app.workflow_sentinels.execute_script",
            side_effect=[
                {"ok": True, "data": {"last": 200}},
                {"ok": True, "data": {"last": 201, "quote": {"last": 202}}},
            ],
        ) as execute:
            response = self.client.post(f"/api/automations/{task_id}/watch/test")
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(set(result), {"hit", "results", "materials", "scriptFields"})
        self.assertTrue(result["hit"])
        self.assertEqual(execute.call_count, 2)
        self.assertEqual(
            result["scriptFields"]["w"],
            [{"path": "last", "type": "number", "example": "200"}],
        )
        self.assertEqual(
            result["scriptFields"]["d"][-1],
            {"path": "quote.last", "type": "number", "example": "202"},
        )
        self.assertEqual(set(result["scriptFields"]), {"w", "d"})
        self.assertIn("201", result["materials"])
        self.assertIn(
            "quote.last", [f["path"] for f in cached_fields()["market_quote"]]
        )

    def test_skipped_and_failed_nodes_do_not_leak_cached_or_declared_fields(self):
        task_id = self.create_task()
        for output, expected in [
            (
                {"ok": True, "data": {"last": 1}},
                {"w": [{"path": "last", "type": "number", "example": "1"}]},
            ),
            ({"ok": False, "data": {"bad": 9}, "error": "failed"}, {}),
        ]:
            with patch(
                "app.workflow_sentinels.execute_script", return_value=output
            ) as execute:
                result = self.client.post(
                    f"/api/automations/{task_id}/watch/test"
                ).json()
            self.assertFalse(result["hit"])
            self.assertEqual(result["scriptFields"], expected)
            execute.assert_called_once()
        self.assertNotIn("bad", [f["path"] for f in cached_fields()["market_quote"]])

    def test_watch_filter_and_no_workflow(self):
        with patch(
            "app.workflow_sentinels.execute_script",
            return_value={"ok": True, "data": {"last": 200}},
        ) as execute:
            result = evaluate_sentinels(definition(), 1, watch_ids=set())
        execute.assert_called_once()
        self.assertEqual(set(result["scriptFields"]), {"d"})
        self.assertEqual(evaluate_sentinels({}, 1)["scriptFields"], {})


class SqliteFieldTests(unittest.TestCase):
    def test_sqlite_init_db_migration_and_upsert_are_idempotent(self):
        with tempfile.TemporaryDirectory(dir=config.SERVICE_DIR) as folder:
            db_path = str(Path(folder) / "fields.db")
            with (
                patch.object(config, "DB_ENGINE", "sqlite"),
                patch.object(config, "DB_PATH", db_path),
            ):
                init_db()
                # Emulate an existing SQLite installation predating the cache.
                with get_conn() as conn:
                    conn.execute("DROP TABLE script_field_cache")
                init_db()
                cache_fields(
                    "fixture", discover_fields({"last": 1, "long": "中" * 250})
                )
                init_db()
                cache_fields("fixture", discover_fields({"last": True}))
                fields = {f["path"]: f for f in cached_fields()["fixture"]}
                self.assertEqual(fields["last"]["type"], "bool")
                self.assertEqual(fields["last"]["example"], "true")
                self.assertEqual(len(fields["long"]["example"]), 200)
        self.assertIn(script_field_ddl(False), SCHEMA)

    def test_sqlite_ddl_twice_preserves_primary_key(self):
        with sqlite3.connect(":memory:") as conn:
            conn.executescript(script_field_ddl(False))
            conn.execute(
                "INSERT INTO script_field_cache VALUES ('x', 'last', 'number', '1', 1)"
            )
            conn.executescript(script_field_ddl(False))
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO script_field_cache VALUES ('x', 'last', 'number', '2', 2)"
                )
            self.assertEqual(
                conn.execute("SELECT sample FROM script_field_cache").fetchone()[0], "1"
            )


class CommonScriptProtocolTests(unittest.TestCase):
    def test_five_scripts_accept_workflow_params_and_match_metadata_offline(self):
        root = config.SERVICE_DIR / "templates/task_scripts"
        quote = {
            "symbol": "sh600519",
            "name": "贵州茅台",
            "last": 200,
            "prev_close": 199,
            "change": 1,
            "change_percent": 0.5,
            "time": "fixture",
            "source": "fixture",
        }
        sdk = Mock()
        sdk.quote.return_value = quote
        sdk.kline.return_value = [{"close": 200}]
        sdk.money_flow.return_value = {
            "symbol": "600519",
            "unit": "元",
            "records": [],
            "source": "fixture",
        }
        sdk.news.return_value = {"count": 0, "records": [], "source": "fixture"}
        for key in (
            "market_quote",
            "fetch_quote",
            "fetch_kline",
            "fetch_moneyflow",
            "fetch_news",
        ):
            with (
                self.subTest(script=key),
                patch.dict(sys.modules, {"tasksdk": sdk}),
                patch.object(sys, "path", [str(root), *sys.path]),
            ):
                spec = importlib.util.spec_from_file_location(
                    f"field_test_{key}", root / f"{key}.py"
                )
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                params = (
                    {"page_size": 3}
                    if key == "fetch_news"
                    else {"symbol": "600519.SH", "market": "A"}
                )
                if key == "fetch_kline":
                    params["days"] = 3
                stdout = io.StringIO()
                with (
                    patch.object(
                        sys,
                        "argv",
                        [key, "--task-id", "1", "--params", json.dumps(params)],
                    ),
                    contextlib.redirect_stdout(stdout),
                ):
                    module.main()
                output = json.loads(stdout.getvalue())
                self.assertTrue(output["ok"], output)
                metadata = json.loads((root / f"{key}.json").read_text())
                self.assertEqual(
                    {f["path"] for f in metadata["outputs"]}, set(output["data"])
                )
                self.assertIn("paramsSchema", metadata)
        sdk.quote.assert_called_with("600519.SH", market="A")
        sdk.kline.assert_called_with("600519.SH", market="A", days=3)
        sdk.news.assert_called_with(page_size=3)

    def test_real_fake_script_subprocess_discovers_without_second_run(self):
        with tempfile.TemporaryDirectory(dir=config.SERVICE_DIR) as folder:
            root = Path(folder)
            path = root / "templates/task_scripts/fixture.py"
            path.parent.mkdir(parents=True)
            path.write_text(
                'import json\nprint(json.dumps({"ok": True, "data": {"quote": {"last": 7}}}))\n'
            )
            node = {
                "id": "d",
                "type": "data_script",
                "data": {"scriptKey": "fixture", "params": {}},
            }
            with patch.object(config, "SERVICE_DIR", root):
                result = execute_script(
                    node, 1, threading.Event(), time.monotonic() + 10
                )
            self.assertTrue(result["ok"], result)
            self.assertEqual(discover_fields(result["data"])[-1]["path"], "quote.last")
