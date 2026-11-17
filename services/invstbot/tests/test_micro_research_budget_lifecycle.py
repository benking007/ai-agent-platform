"""A run's frozen budget controls its worker lease across config changes."""
from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from app import config, micro_research_store as store
from app.db import _TRANSACTION_CONNECTION, get_conn, table_columns
from app.micro_research_config import MICRO_RESEARCH_CONFIG_KEY, MicroResearchLimits
from app.time_semantics import format_utc_storage, parse_timestamp


class MicroResearchBudgetLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.now = datetime(2026, 11, 4, tzinfo=timezone.utc)
        self.patches = [
            patch.object(config, "DB_ENGINE", "sqlite"),
            patch.object(config, "DB_PATH", str(Path(self.temp.name) / "test.db")),
            patch.object(config, "MICRO_RESEARCH_DIR", Path(self.temp.name) / "work", create=True),
            patch.object(store, "utc_now", return_value=self.now),
            patch("app.time_semantics.utc_now", return_value=self.now),
        ]
        for item in self.patches:
            item.start()
        with get_conn() as conn:
            conn.executescript("""
                CREATE TABLE user(id INTEGER PRIMARY KEY);
                INSERT INTO user VALUES(1);
                CREATE TABLE app_settings(k TEXT PRIMARY KEY,v TEXT NOT NULL,updated_at TEXT);
            """)
        self.app = store.create_app(1, "观察", "观察公开行情")

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.temp.cleanup()

    def _config(self, limits: MicroResearchLimits) -> None:
        with get_conn() as conn:
            conn.execute("INSERT OR REPLACE INTO app_settings(k,v,updated_at) VALUES(?,?,?)",
                         (MICRO_RESEARCH_CONFIG_KEY, json.dumps({"config": limits.to_dict(), "updated_by": 1}),
                          format_utc_storage(self.now)))

    def _row(self, run_id: str) -> dict:
        with get_conn() as conn:
            return dict(conn.execute("SELECT * FROM micro_research_run WHERE id=?", (run_id,)).fetchone())

    def test_create_snapshots_defaults_outside_transaction_without_schema_change(self):
        original = store.get_micro_research_limits

        def resolve():
            self.assertIsNone(_TRANSACTION_CONNECTION.get())
            return original()

        with patch.object(store, "get_micro_research_limits", side_effect=resolve) as resolve_limits:
            run = store.create_run(1, self.app["id"])
        resolve_limits.assert_called_once_with()
        defaults = {
            "max_calls": 150, "max_repairs": 8, "max_seconds": 3600,
            "max_total_tokens": 4_000_000, "max_output_tokens": 512_000,
            "max_context_chars": 400_000, "max_reply_tokens": 32_768,
            "max_tool_calls": 12,
        }
        self.assertEqual(run["limits"], defaults)
        self.assertEqual(run["progress"], [{"stage": "prepare", "message": "准备生成", "limits": defaults,
                                            "quality_version": 2, "quality": {"vision_mode": "advisory"}}])
        self.assertEqual(parse_timestamp(run["lease_expires_at"]), self.now + timedelta(seconds=120))
        row = self._row(run["id"])
        self.assertEqual(store.run_limits(row).to_dict(), defaults)
        self.assertEqual(store.run_limits(run).to_dict(), defaults)
        self.assertEqual(store.get_run(1, self.app["id"], run["id"])["limits"], defaults)
        with get_conn() as conn:
            self.assertEqual(table_columns(conn, "micro_research_run"), {
                "id", "app_id", "user_id", "bot_id", "prompt", "workspace", "status", "progress",
                "usage", "billing", "self_test", "error", "artifact_hash", "created_at", "updated_at",
                "lease_expires_at",
            })

    def test_default_running_run_remains_live_after_ten_minutes(self):
        run = store.create_run(1, self.app["id"])
        self.assertTrue(store.claim_run(1, self.app["id"], run["id"]))
        self.assertEqual(store.expired_run_contexts(self.now + timedelta(minutes=12)), [])
        self.assertEqual(store.expired_run_contexts(self.now + timedelta(minutes=61)), [])
        self.assertEqual(store.get_run(1, self.app["id"], run["id"])["status"], "running")
        self.assertEqual(store.expired_run_contexts(self.now + timedelta(seconds=3721)), [
            {"user_id": 1, "app_id": self.app["id"], "run_id": run["id"], "status": "running"},
        ])

    def test_delayed_claim_uses_snapshot_after_admin_reduces_budget(self):
        original = MicroResearchLimits(max_calls=90, max_seconds=2400)
        self._config(original)
        run = store.create_run(1, self.app["id"])
        self._config(MicroResearchLimits(max_calls=2, max_seconds=60))
        claimed_at = self.now + timedelta(seconds=90)
        with patch.object(store, "utc_now", return_value=claimed_at), patch.object(
            store, "get_micro_research_limits", side_effect=AssertionError("claim must not read live config")
        ):
            self.assertTrue(store.claim_run(1, self.app["id"], run["id"]))
        result = store.load_run_context(1, self.app["id"], run["id"])["run"]
        self.assertEqual(result["limits"], original.to_dict())
        deadline = claimed_at + timedelta(seconds=2520)
        self.assertEqual(parse_timestamp(result["lease_expires_at"]), deadline)
        self.assertEqual(store.expired_run_contexts(claimed_at + timedelta(minutes=12)), [])
        self.assertEqual(store.expired_run_contexts(deadline + timedelta(seconds=1))[0]["run_id"], run["id"])
        # A second claim cannot keep extending a running worker's lease.
        with patch.object(store, "utc_now", return_value=claimed_at + timedelta(minutes=1)):
            self.assertFalse(store.claim_run(1, self.app["id"], run["id"]))
        self.assertEqual(self._row(run["id"])["lease_expires_at"], format_utc_storage(deadline))

    def test_admin_change_affects_next_run_only(self):
        old = store.create_run(1, self.app["id"])
        updated = MicroResearchLimits(max_calls=6, max_seconds=180)
        self._config(updated)
        self.assertEqual(store.get_run(1, self.app["id"], old["id"])["limits"], MicroResearchLimits().to_dict())
        store.finish_run(1, self.app["id"], old["id"], "failed")
        new = store.create_run(1, self.app["id"])
        self.assertEqual(new["limits"], updated.to_dict())
        self.assertEqual(parse_timestamp(new["lease_expires_at"]), self.now + timedelta(seconds=120))

    def test_legacy_claim_uses_legacy_budget_and_running_deadline_is_unchanged(self):
        run = store.create_run(1, self.app["id"])
        old_deadline = self.now + timedelta(seconds=660)
        with get_conn() as conn:
            conn.execute("UPDATE micro_research_run SET progress='[]',lease_expires_at=? WHERE id=?",
                         (format_utc_storage(old_deadline), run["id"]))
        claimed_at = self.now + timedelta(minutes=5)
        with patch.object(store, "utc_now", return_value=claimed_at):
            self.assertTrue(store.claim_run(1, self.app["id"], run["id"]))
        result = store.load_run_context(1, self.app["id"], run["id"])["run"]
        self.assertEqual(result["limits"], {
            "max_calls": 24, "max_repairs": 3, "max_seconds": 600,
            "max_total_tokens": 180_000, "max_output_tokens": 48_000,
            "max_context_chars": 180_000, "max_reply_tokens": 16_000, "max_tool_calls": 12,
        })
        self.assertEqual(parse_timestamp(result["lease_expires_at"]), claimed_at + timedelta(seconds=720))
        # The deploy/read path does not rewrite already running legacy leases.
        with get_conn() as conn:
            conn.execute("UPDATE micro_research_run SET lease_expires_at=? WHERE id=?",
                         (format_utc_storage(old_deadline), run["id"]))
        self.assertFalse(store.claim_run(1, self.app["id"], run["id"]))
        store.load_run_context(1, self.app["id"], run["id"])
        self.assertEqual(self._row(run["id"])["lease_expires_at"], format_utc_storage(old_deadline))
        self.assertEqual(store.expired_run_contexts(old_deadline + timedelta(seconds=1))[0]["run_id"], run["id"])

    def test_recovery_rechecks_lease_after_an_expired_queued_run_is_claimed(self):
        run = store.create_run(1, self.app["id"])
        scanned_at = self.now + timedelta(seconds=121)
        selected = store.expired_run_contexts(scanned_at)
        self.assertEqual(selected[0]["status"], "queued")
        finalize_billing = Mock(return_value={"status": "refunded", "points": 0})
        with patch.object(store, "utc_now", return_value=scanned_at):
            self.assertTrue(store.claim_run(1, self.app["id"], run["id"]))
            result = store.fail_run_with_billing(
                1, selected[0]["app_id"], selected[0]["run_id"], finalize_billing,
                error="generation_interrupted", only_if_expired=True,
            )
        self.assertEqual(result["status"], "running")
        self.assertIsNone(result["error"])
        self.assertEqual(parse_timestamp(result["lease_expires_at"]), scanned_at + timedelta(seconds=3720))
        finalize_billing.assert_not_called()

    def test_recovery_fails_an_expired_running_run_and_retries_pending_refund(self):
        run = store.create_run(1, self.app["id"])
        self.assertTrue(store.claim_run(1, self.app["id"], run["id"]))
        finalize_billing = Mock(return_value={"status": "refund_pending", "points": 0})
        with patch.object(store, "utc_now", return_value=self.now + timedelta(seconds=3721)):
            result = store.fail_run_with_billing(
                1, self.app["id"], run["id"], finalize_billing,
                error="generation_interrupted", only_if_expired=True,
            )
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error"], "generation_interrupted")
        finalize_billing.assert_called_once_with()
        # A failed refund remains eligible regardless of its old lease time.
        refunded = Mock(return_value={"status": "refunded", "points": 0})
        result = store.fail_run_with_billing(
            1, self.app["id"], run["id"], refunded,
            error="generation_interrupted", only_if_expired=True,
        )
        self.assertEqual(result["billing"]["status"], "refunded")
        refunded.assert_called_once_with()
        settled = Mock()
        store.fail_run_with_billing(1, self.app["id"], run["id"], settled,
                                   error="generation_interrupted", only_if_expired=True)
        settled.assert_not_called()

    def test_invalid_or_partial_snapshot_falls_back_without_loading_current_config(self):
        valid = MicroResearchLimits().to_dict()
        partial = dict(valid)
        partial.pop("max_seconds")
        invalid = dict(valid, max_seconds="3600")
        wrong_total = dict(valid, max_total_tokens=10000)
        cases = [None, "broken JSON", [], {}, [None],
                 [{"stage": "prepare", "limits": partial}],
                 [{"stage": "prepare", "limits": invalid}],
                 [{"stage": "prepare", "limits": wrong_total}],
                 [{"stage": "generating", "limits": valid}],
                 [{"stage": "prepare", "limits": dict(valid, unexpected=1)}]]
        with patch.object(store, "get_micro_research_limits", side_effect=AssertionError("not a config read")):
            for progress in cases:
                with self.subTest(progress=progress):
                    self.assertEqual(store.run_limits({"progress": progress}), store.LEGACY_RUN_LIMITS)
