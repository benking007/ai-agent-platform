"""Micro research budgets: strict validation, settings persistence and admin API."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("MYFUND_ALLOW_DEV_SECRET", "1")

from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from app import config
from app.auth import get_current_user
from app.db import get_conn
from app.db_engine import adapt_sql
from app.micro_research_admin import router
from app.micro_research_config import (
    LIMIT_BOUNDS,
    MICRO_RESEARCH_CONFIG_KEY,
    MicroResearchLimits,
    get_micro_research_config_document,
    get_micro_research_limits,
    save_micro_research_config,
)


class MicroResearchConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.engine_patch = patch.object(config, "DB_ENGINE", "sqlite")
        self.path_patch = patch.object(
            config, "DB_PATH", str(Path(self.temp_dir.name) / "settings.db")
        )
        self.engine_patch.start()
        self.path_patch.start()
        self.addCleanup(self.engine_patch.stop)
        self.addCleanup(self.path_patch.stop)

        api = FastAPI()
        api.include_router(router)

        def current_user(request: Request):
            token = request.headers.get("Authorization")
            if token == "Bearer admin":
                return {"id": 7, "role": "admin"}
            if token == "Bearer user":
                return {"id": 8, "role": "user"}
            raise HTTPException(status_code=401, detail="请先登录")

        # Keep the real get_admin_user dependency and test its role boundary.
        api.dependency_overrides[get_current_user] = current_user
        self.client = TestClient(api)
        self.addCleanup(self.client.close)
        self.path = "/api/admin/micro-research-config"
        self.admin_headers = {"Authorization": "Bearer admin"}

    def test_defaults_are_raised_frozen_and_independent(self):
        limits = MicroResearchLimits()
        self.assertEqual(
            limits.to_dict(),
            {
                "max_calls": 150,
                "max_repairs": 8,
                "max_seconds": 3_600,
                "max_total_tokens": 4_000_000,
                "max_output_tokens": 512_000,
                "max_context_chars": 400_000,
                "max_reply_tokens": 32_768,
                "max_tool_calls": 12,
            },
        )
        with self.assertRaises(FrozenInstanceError):
            limits.max_calls = 1
        modified_dict = limits.to_dict()
        modified_dict["max_calls"] = 99
        self.assertEqual(limits.max_calls, 150)
        self.assertEqual(MicroResearchLimits.from_dict({}), limits)
        self.assertEqual(
            MicroResearchLimits.from_dict({"future": 1}, strict=False), limits
        )

    def test_missing_table_read_falls_back_without_creating_schema(self):
        with self.assertLogs("app.micro_research_config", level="WARNING"):
            document = get_micro_research_config_document()
        self.assertEqual(document["config"], MicroResearchLimits().to_dict())
        self.assertEqual(document["defaults"], document["config"])
        self.assertEqual(document["source"], "default")
        self.assertIsNone(document["updated_by"])
        self.assertIsNone(document["updated_at"])
        self.assertEqual(document["bounds"]["max_seconds"]["max"], 14_400)
        self.assertEqual(document["effect"]["db_updates"], "next_micro_research_run")
        self.assertTrue(document["effect"]["ordinary_chat_unchanged"])
        with get_conn() as conn:
            row = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='app_settings'"
            ).fetchone()
        self.assertIsNone(row)

    def test_save_reload_merges_latest_and_keeps_prior_snapshot(self):
        first = save_micro_research_config({"max_calls": 200}, updated_by=7)
        snapshot = get_micro_research_limits()
        second = save_micro_research_config({"max_seconds": 7_200}, updated_by=9)
        self.assertEqual(first["config"]["max_calls"], 200)
        self.assertEqual(second["config"]["max_calls"], 200)
        self.assertEqual(second["config"]["max_seconds"], 7_200)
        self.assertEqual(second["updated_by"], 9)
        self.assertEqual(second["source"], "db")
        self.assertIsNotNone(second["updated_at"])
        self.assertEqual(get_micro_research_config_document(), second)
        self.assertEqual(snapshot.max_seconds, 3_600)
        self.assertEqual(get_micro_research_limits().max_seconds, 7_200)
        with get_conn() as conn:
            rows = conn.execute("SELECT k, v FROM app_settings").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["k"], MICRO_RESEARCH_CONFIG_KEY)
        self.assertEqual(json.loads(rows[0]["v"])["updated_by"], 9)

    def test_concurrent_partial_updates_do_not_overwrite_each_other(self):
        # Startup initializes SQLite before serving concurrent admin writes.
        # Exercise the first config-row update without racing WAL bootstrap.
        from app.maintenance import ensure_app_settings_table
        with get_conn() as conn:
            ensure_app_settings_table(conn)
        with ThreadPoolExecutor(max_workers=2) as workers:
            futures = [
                workers.submit(save_micro_research_config, {"max_calls": 250}, updated_by=7),
                workers.submit(save_micro_research_config, {"max_seconds": 8_000}, updated_by=8),
            ]
            for future in futures:
                future.result()
        limits = get_micro_research_limits()
        self.assertEqual(limits.max_calls, 250)
        self.assertEqual(limits.max_seconds, 8_000)

    def test_strict_scalar_types_unknown_fields_and_ranges(self):
        for value in (True, False, "150", 150.0, 1.5, None, [], {}):
            with self.subTest(value=value), self.assertRaises((TypeError, ValueError)):
                MicroResearchLimits.from_dict({"max_calls": value})
        with self.assertRaises(ValueError):
            MicroResearchLimits.from_dict({"max_call": 2})
        for field, (minimum, maximum) in LIMIT_BOUNDS.items():
            for value in (minimum - 1, maximum + 1):
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    save_micro_research_config({field: value}, updated_by=7)
        with self.assertRaises(ValueError):
            save_micro_research_config({}, updated_by=7)
        with self.assertRaises(TypeError):
            save_micro_research_config([], updated_by=7)

    def test_cross_field_validation_uses_latest_saved_values_and_rolls_back(self):
        save_micro_research_config({"max_total_tokens": 800_000}, updated_by=7)
        latest = save_micro_research_config({"max_output_tokens": 700_000}, updated_by=7)
        with self.assertRaises(ValueError):
            save_micro_research_config({"max_total_tokens": 600_000}, updated_by=8)
        self.assertEqual(get_micro_research_config_document(), latest)
        with self.assertRaises(ValueError):
            save_micro_research_config({"max_output_tokens": 1_024}, updated_by=8)
        valid = save_micro_research_config(
            {"max_output_tokens": 1_024, "max_reply_tokens": 1_024}, updated_by=8
        )
        self.assertEqual(valid["config"]["max_reply_tokens"], 1_024)

    def test_read_failure_or_corrupt_storage_uses_defaults(self):
        with patch("app.micro_research_config.get_conn", side_effect=RuntimeError("offline")):
            with self.assertLogs("app.micro_research_config", level="WARNING"):
                document = get_micro_research_config_document()
        self.assertEqual(document["source"], "default")
        self.assertEqual(document["config"], MicroResearchLimits().to_dict())

        save_micro_research_config({"max_calls": 250}, updated_by=7)
        for invalid in ("not-json", "[]", '{"config":{"max_calls":true}}'):
            with self.subTest(invalid=invalid):
                with get_conn() as conn:
                    conn.execute(
                        "UPDATE app_settings SET v = ? WHERE k = ?",
                        (invalid, MICRO_RESEARCH_CONFIG_KEY),
                    )
                with self.assertLogs("app.micro_research_config", level="WARNING"):
                    self.assertEqual(get_micro_research_limits(), MicroResearchLimits())

    def test_saving_repairs_corrupt_storage_and_keeps_existing_other_settings(self):
        save_micro_research_config({"max_calls": 250}, updated_by=7)
        with get_conn() as conn:
            conn.execute(
                "UPDATE app_settings SET v = ? WHERE k = ?",
                ("broken-json", MICRO_RESEARCH_CONFIG_KEY),
            )
            conn.execute("INSERT INTO app_settings (k, v) VALUES ('maintenance_mode', '1')")
        with self.assertLogs("app.micro_research_config", level="WARNING"):
            saved = save_micro_research_config({"max_seconds": 7_000}, updated_by=8)
        self.assertEqual(saved["config"]["max_seconds"], 7_000)
        self.assertEqual(saved["config"]["max_calls"], 150)
        self.assertEqual(saved["updated_by"], 8)
        self.assertEqual(get_micro_research_config_document(), saved)
        with get_conn() as conn:
            maintenance = conn.execute("SELECT v FROM app_settings WHERE k='maintenance_mode'").fetchone()
        self.assertEqual(maintenance["v"], "1")

    def test_mysql_upsert_adaptation_uses_no_op_duplicate_key_update(self):
        translated = adapt_sql(
            "INSERT INTO app_settings (k, v, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(k) DO UPDATE SET k = excluded.k"
        )
        self.assertIn("ON DUPLICATE KEY UPDATE k = VALUES(k)", translated)
        self.assertIn("VALUES (%s, %s, %s)", translated)
        self.assertNotIn("ON CONFLICT", translated)

    def test_admin_get_put_and_real_role_dependency(self):
        for method in (self.client.get, self.client.put):
            kwargs = {"json": {"max_calls": 200}} if method == self.client.put else {}
            self.assertEqual(method(self.path, **kwargs).status_code, 401)
            self.assertEqual(
                method(self.path, headers={"Authorization": "Bearer user"}, **kwargs).status_code,
                403,
            )
        response = self.client.put(
            self.path, headers=self.admin_headers, json={"max_calls": 300}
        )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["config"]["max_calls"], 300)
        self.assertEqual(body["updated_by"], 7)
        response = self.client.get(self.path, headers=self.admin_headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), body)

    def test_admin_rejects_invalid_json_values_and_reports_storage_failure(self):
        for payload in (
            {}, {"max_calls": True}, {"max_calls": "200"}, {"max_calls": 200.0},
            {"max_calls": None}, {"unknown": 3}, {"max_repairs": 31},
            {"max_total_tokens": 10_000}, [], "200",
        ):
            with self.subTest(payload=payload):
                response = self.client.put(self.path, headers=self.admin_headers, json=payload)
                self.assertEqual(response.status_code, 422, response.text)
                self.assertIn("detail", response.json())
        with patch("app.micro_research_admin.save_micro_research_config", side_effect=RuntimeError("offline")):
            with self.assertLogs("app.micro_research_admin", level="WARNING"):
                response = self.client.put(
                    self.path, headers=self.admin_headers, json={"max_calls": 300}
                )
        self.assertEqual(response.status_code, 503, response.text)


if __name__ == "__main__":
    unittest.main()
