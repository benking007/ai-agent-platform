"""Isolated SQLite coverage for MyBot budgets and once-only legacy upgrades."""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import re
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from app import mybot_models as models
from app.mybot_model_policy import (
    DEFAULT_INPUT_TOKENS, DEFAULT_OUTPUT_TOKENS, DEEP_INPUT_TOKENS,
    DEEP_OUTPUT_TOKENS, input_tokens_for_effort, output_tokens_for_effort,
)
from app.schema_migrations import ensure_schema_migrations_table


_DDL = """
CREATE TABLE model (
 id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL UNIQUE,
 name TEXT NOT NULL DEFAULT '', backend TEXT NOT NULL DEFAULT '',
 provider TEXT NOT NULL DEFAULT 'deepseek', base_url TEXT NOT NULL DEFAULT '',
 api_key TEXT NOT NULL DEFAULT '', timeout_sec REAL DEFAULT 60,
 max_tokens INTEGER, temperature REAL, top_p REAL, seed INTEGER,
 extra_config TEXT DEFAULT '{}', price_per_1k_input REAL DEFAULT 1,
 price_per_1k_output REAL DEFAULT 2, thinking_level TEXT DEFAULT 'high',
 step_reflect INTEGER DEFAULT 1, enabled INTEGER DEFAULT 1,
 sort_order INTEGER DEFAULT 0, is_default INTEGER DEFAULT 0,
 catalog TEXT DEFAULT 'myfund', updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""


def database(path=":memory:"):
    conn = sqlite3.connect(path, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.executescript(_DDL)
    models.ensure_mybot_model_schema(conn)
    ensure_schema_migrations_table(conn)
    return conn


def legacy_rows(conn):
    for key, backend, temperature in (
        ("mybot_flash", "deepseek-v4-flash", 0.2),
        ("mybot_pro", "deepseek-v4-pro", 0.3),
    ):
        conn.execute(
            "INSERT INTO model(key,name,backend,provider,max_tokens,temperature,top_p,seed,catalog,base_url,api_key) "
            "VALUES (?,?,?,'deepseek',393216,?,0.9,42,'mybot','https://api.deepseek.com/v1','synthetic-key')",
            (key, key, backend, temperature),
        )
    conn.commit()


def row(conn, key="mybot_flash"):
    return dict(conn.execute("SELECT * FROM model WHERE key = ?", (key,)).fetchone())


class MybotModelPolicyTests(unittest.TestCase):
    def setUp(self):
        self.conn = database()
        self.addCleanup(self.conn.close)

    def test_pure_budget_helpers_and_effort_normalization(self):
        self.assertEqual((DEFAULT_OUTPUT_TOKENS, DEEP_OUTPUT_TOKENS), (65536, 131072))
        self.assertEqual((DEFAULT_INPUT_TOKENS, DEEP_INPUT_TOKENS), (131072, 262144))
        for level in (None, "", "high", "low", "custom"):
            self.assertEqual(output_tokens_for_effort(level), 65536)
            self.assertEqual(input_tokens_for_effort(level), 131072)
        self.assertEqual(output_tokens_for_effort(" MAX "), 131072)
        self.assertEqual(input_tokens_for_effort(" MAX "), 262144)

    def test_seed_config_changes_only_mybot_defaults(self):
        payload = json.loads((Path(__file__).parents[1] / "model_defaults.json").read_text())
        for item in payload["models"]:
            self.assertEqual(item["max_tokens"], 393216)
            self.assertEqual(item["seed"], 42)
            self.assertEqual(item["top_p"], 0.9)
        for item in payload["mybot"]["models"]:
            self.assertEqual(item["thinking_level"], "high")
            self.assertEqual(item["max_tokens"], 65536)
            for field in ("temperature", "top_p", "seed"):
                self.assertIsNone(item[field])
        self.assertEqual(payload["mybot"]["models"][0]["backend"], "deepseek-flash")

    def test_new_seed_canonicalizes_flash_and_preserves_connection_and_myfund(self):
        self.conn.execute(
            "INSERT INTO model(key,backend,base_url,api_key,timeout_sec,max_tokens,temperature,top_p,seed,is_default) "
            "VALUES ('flash','deepseek-v4-flash','https://api.deepseek.com/v1','source-test-key',120,393216,0.2,0.9,42,1)"
        )
        before = row(self.conn, "flash")
        with self.conn:
            models.seed_mybot_models(self.conn)
        after = row(self.conn)
        self.assertEqual(after["backend"], "deepseek-flash")
        self.assertEqual(after["max_tokens"], 65536)
        self.assertEqual(after["base_url"], "https://api.deepseek.com/v1")
        self.assertEqual(after["api_key"], "source-test-key")
        self.assertEqual(after["timeout_sec"], 120)
        self.assertEqual(row(self.conn, "flash"), before)

    def test_custom_source_backend_is_not_rewritten(self):
        self.conn.execute("INSERT INTO model(key,backend,provider) VALUES ('flash','custom-backend','custom')")
        with self.conn:
            models.seed_mybot_models(self.conn)
        self.assertEqual(row(self.conn)["backend"], "custom-backend")
        self.assertEqual(row(self.conn)["provider"], "custom")

    def test_third_party_source_does_not_get_a_different_backend_id(self):
        self.conn.execute("INSERT INTO model(key,backend,provider,base_url) VALUES ('flash','deepseek-v4-flash','deepseek','https://proxy.example/v1')")
        with self.conn:
            models.seed_mybot_models(self.conn)
        self.assertEqual(row(self.conn)["backend"], "deepseek-v4-flash")
        self.assertEqual(row(self.conn)["base_url"], "https://proxy.example/v1")

    def test_startup_and_listing_seed_do_not_automatically_apply_data_migration(self):
        legacy_rows(self.conn)
        before = row(self.conn)
        with self.conn:
            models.seed_mybot_models(self.conn)
        self.assertEqual(row(self.conn), before)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0], 0)

    def test_existing_legacy_rows_upgrade_without_touching_selection_or_connection(self):
        legacy_rows(self.conn)
        self.conn.execute("INSERT INTO mybot_model_pref(id,selected_key) VALUES (1,'mybot_pro')")
        with self.conn:
            models.upgrade_mybot_model_policy(self.conn)
            models.seed_mybot_models(self.conn)
        for key in ("mybot_flash", "mybot_pro"):
            current = row(self.conn, key)
            self.assertEqual(current["max_tokens"], 65536)
            self.assertEqual(current["api_key"], "synthetic-key")
            self.assertEqual(current["base_url"], "https://api.deepseek.com/v1")
            for field in ("temperature", "top_p", "seed"):
                self.assertIsNone(current[field])
        self.assertEqual(self.conn.execute("SELECT selected_key FROM mybot_model_pref").fetchone()[0], "mybot_pro")

    def test_marker_preserves_later_explicit_admin_choice_even_if_it_matches_old_defaults(self):
        legacy_rows(self.conn)
        with self.conn:
            models.upgrade_mybot_model_policy(self.conn)
            self.conn.execute(
                "UPDATE model SET backend='deepseek-v4-flash',max_tokens=393216,temperature=0.2,top_p=0.9,seed=42 "
                "WHERE key='mybot_flash'"
            )
        before = row(self.conn)
        with self.conn:
            models.seed_mybot_models(self.conn)
        self.assertEqual(row(self.conn), before)

    def test_any_custom_parameter_or_identity_prevents_legacy_row_rewrite(self):
        cases = {
            "max_tokens": 4096, "temperature": 0.5, "top_p": 0.8, "seed": 7,
            "thinking_level": "max", "backend": "custom", "provider": "custom",
            "extra_config": '{"reasoning_effort":"max"}', "catalog": "myfund",
            "base_url": "https://proxy.example/v1",
        }
        for field, value in cases.items():
            with self.subTest(field=field):
                conn = database()
                self.addCleanup(conn.close)
                legacy_rows(conn)
                conn.execute(f"UPDATE model SET {field} = ? WHERE key='mybot_flash'", (value,))
                before = row(conn)
                with conn:
                    models.upgrade_mybot_model_policy(conn)
                self.assertEqual(row(conn), before)

    def test_custom_model_key_and_myfund_rows_remain_unchanged(self):
        legacy_rows(self.conn)
        self.conn.execute("UPDATE model SET key='custom-bot' WHERE key='mybot_flash'")
        self.conn.execute("UPDATE model SET catalog='myfund' WHERE key='mybot_pro'")
        before = [dict(item) for item in self.conn.execute("SELECT * FROM model ORDER BY id")]
        with self.conn:
            models.upgrade_mybot_model_policy(self.conn)
        self.assertEqual([dict(item) for item in self.conn.execute("SELECT * FROM model ORDER BY id")], before)

    def test_failed_upgrade_rolls_back_marker_and_already_updated_first_row(self):
        legacy_rows(self.conn)
        conn = self.conn

        class FailSecondUpdate:
            def __getattr__(self, name):
                return getattr(conn, name)

            def execute(self, sql, args=()):
                if sql.startswith("UPDATE model") and "mybot_pro" in args:
                    raise RuntimeError("synthetic second update failure")
                return conn.execute(sql, args)

        with self.assertRaises(RuntimeError), self.conn:
            models.upgrade_mybot_model_policy(FailSecondUpdate())
        self.assertEqual(row(self.conn)["max_tokens"], 393216)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0], 0)
        with self.conn:
            self.assertTrue(models.upgrade_mybot_model_policy(self.conn))

    def test_concurrent_upgrades_claim_once_with_real_sqlite_connections(self):
        with tempfile.TemporaryDirectory() as temp:
            path = str(Path(temp) / "models.db")
            conn = database(path)
            legacy_rows(conn)
            conn.close()
            barrier = threading.Barrier(2)
            results, errors = [], []

            def run():
                owned = sqlite3.connect(path, timeout=5)
                owned.row_factory = sqlite3.Row
                try:
                    barrier.wait(5)
                    with owned:
                        results.append(models.upgrade_mybot_model_policy(owned))
                except Exception as exc:
                    errors.append(exc)
                finally:
                    owned.close()

            threads = [threading.Thread(target=run) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(10)
                self.assertFalse(thread.is_alive())
            self.assertEqual(errors, [])
            self.assertCountEqual(results, [True, False])

    def test_create_uses_effort_budget_and_never_overrides_explicit_cap(self):
        self.assertEqual(models.MybotModelWrite(key="custom").max_tokens, 65536)
        deep = models.MybotModelWrite(key="custom", thinking_level="max")
        self.assertEqual(deep.max_tokens, 131072)
        self.assertIsNone(deep.temperature)
        self.assertIsNone(deep.top_p)
        self.assertIsNone(deep.seed)
        self.assertEqual(models.MybotModelWrite(key="custom", thinking_level="max", max_tokens=4096).max_tokens, 4096)
        self.assertIsNone(models.MybotModelWrite(key="custom", thinking_level="max", max_tokens=None).max_tokens)

    def test_api_effort_switch_follows_standard_budget_but_preserves_custom_cap(self):
        legacy_rows(self.conn)
        with self.conn:
            models.upgrade_mybot_model_policy(self.conn)
        model_id = row(self.conn)["id"]

        @contextmanager
        def scope():
            with self.conn:
                yield self.conn

        with patch.object(models, "get_conn", side_effect=scope):
            deep = models.update_mybot_model(model_id, models.MybotModelPatch(thinking_level="max"), {})
            self.assertEqual(deep["max_tokens"], 131072)
            explicit = models.update_mybot_model(model_id, models.MybotModelPatch(thinking_level="high", max_tokens=4096), {})
            self.assertEqual(explicit["max_tokens"], 4096)
            custom = models.update_mybot_model(model_id, models.MybotModelPatch(thinking_level="max"), {})
            self.assertEqual(custom["max_tokens"], 4096)

    def test_create_rejects_deepseek_output_overflow_but_accepts_boundary_and_other_providers(self):
        @contextmanager
        def scope():
            with self.conn:
                yield self.conn

        with patch.object(models, "get_conn", side_effect=scope):
            with self.assertRaises(HTTPException) as rejected:
                models.create_mybot_model(models.MybotModelWrite(
                    key="overflow", provider=" DeepSeek ", backend=" deepseek-flash ", max_tokens=400000,
                ), {})
            self.assertEqual(rejected.exception.status_code, 422)
            self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM model").fetchone()[0], 0)
            valid = models.create_mybot_model(models.MybotModelWrite(
                key="valid", provider="deepseek", backend="deepseek-flash", max_tokens=393216,
            ), {})
            self.assertEqual(valid["max_tokens"], 393216)
            custom = models.create_mybot_model(models.MybotModelWrite(
                key="custom", provider="custom", backend="custom-model", max_tokens=1000000,
            ), {})
            self.assertEqual(custom["max_tokens"], 1000000)

    def test_patch_validates_merged_provider_backend_and_output_cap_before_write(self):
        self.conn.execute(
            "INSERT INTO model(key,backend,provider,max_tokens,catalog) VALUES ('custom-id','deepseek-flash','deepseek',65536,'mybot')"
        )
        self.conn.commit()
        model_id = row(self.conn, "custom-id")["id"]

        @contextmanager
        def scope():
            with self.conn:
                yield self.conn

        with patch.object(models, "get_conn", side_effect=scope):
            with self.assertRaises(HTTPException) as rejected:
                models.update_mybot_model(model_id, models.MybotModelPatch(max_tokens=400000), {})
            self.assertEqual(rejected.exception.status_code, 422)
            self.assertEqual(row(self.conn, "custom-id")["max_tokens"], 65536)
            valid = models.update_mybot_model(model_id, models.MybotModelPatch(max_tokens=393216), {})
            self.assertEqual(valid["max_tokens"], 393216)
            custom = models.update_mybot_model(model_id, models.MybotModelPatch(provider="custom", max_tokens=1000000), {})
            self.assertEqual(custom["max_tokens"], 1000000)
            with self.assertRaises(HTTPException) as merged_rejected:
                models.update_mybot_model(model_id, models.MybotModelPatch(provider="deepseek"), {})
            self.assertEqual(merged_rejected.exception.status_code, 422)
            self.assertEqual(row(self.conn, "custom-id")["provider"], "custom")
            restored = models.update_mybot_model(model_id, models.MybotModelPatch(provider="deepseek", max_tokens=393216), {})
            self.assertEqual(restored["max_tokens"], 393216)

    def test_manual_mysql_migration_predicates_match_compatibility_upgrade(self):
        legacy_rows(self.conn)
        sql = (Path(__file__).parents[1] / "migrations" / models.MODEL_POLICY_MIGRATION).read_text()
        self.assertIn("START TRANSACTION;", sql)
        self.assertIn("SET @mybot_policy_claimed = ROW_COUNT();", sql)
        self.assertIn("COMMIT;", sql)
        for statement in re.findall(r"UPDATE model[\s\S]*?;", sql):
            self.conn.execute(statement.replace("@mybot_policy_claimed", "1"))
        self.assertEqual(row(self.conn)["backend"], "deepseek-flash")
        self.assertEqual(row(self.conn)["max_tokens"], 65536)
        self.assertEqual(row(self.conn, "mybot_pro")["max_tokens"], 65536)

    def test_myfund_null_backfill_does_not_fill_an_arbitrarily_named_mybot_row(self):
        from app.models import seed_default_models

        self.conn.execute("INSERT INTO model(key,backend,catalog) VALUES ('flash','custom-bot','mybot')")
        self.conn.execute("INSERT INTO model(key,backend,catalog) VALUES ('pro','deepseek-v4-pro','myfund')")
        with self.conn:
            seed_default_models(self.conn)
        for name in ("max_tokens", "temperature", "top_p", "seed"):
            self.assertIsNone(row(self.conn, "flash")[name])
        ordinary = row(self.conn, "pro")
        self.assertEqual(ordinary["max_tokens"], 393216)
        self.assertEqual(ordinary["temperature"], 0.3)
        self.assertEqual(ordinary["top_p"], 0.9)
        self.assertEqual(ordinary["seed"], 42)

    def test_myfund_null_backfill_remains_compatible_with_old_table_without_catalog(self):
        from app.models import seed_default_models

        self.conn.execute("DROP INDEX idx_model_catalog")
        self.conn.execute("ALTER TABLE model DROP COLUMN catalog")
        self.conn.execute("INSERT INTO model(key,backend) VALUES ('flash','deepseek-v4-flash')")
        with self.conn:
            seed_default_models(self.conn)
        self.assertEqual(row(self.conn, "flash")["max_tokens"], 393216)


if __name__ == "__main__":
    unittest.main()
