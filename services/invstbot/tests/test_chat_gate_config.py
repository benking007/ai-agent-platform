"""Ordinary invest chat gate persistence, API, audit, and precedence."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as _db_file:
    _db_name = _db_file.name
_gate_env_names = (
    "MYFUND_CHAT_MAX_CONCURRENT_JOBS",
    "MYFUND_CHAT_AGENT_TIMEOUT_SEC",
    "MYFUND_CHAT_FINALIZATION_TIMEOUT_SEC",
    "MYFUND_CHAT_TOOL_TIMEOUT_SEC",
    "MYFUND_CHAT_MAX_ITER",
    "MYFUND_CHAT_RETRY_MAX",
    "MYFUND_CHAT_TOOL_FAILURE_STREAK_LIMIT",
    "MYFUND_CHAT_ORCHESTRATION_INPUT_BUDGET_TOKENS",
    "MYFUND_CHAT_ORCHESTRATION_OUTPUT_BUDGET_TOKENS",
    "MYFUND_CHAT_ORCHESTRATION_PLANNER_INPUT_RESERVE_TOKENS",
    "MYFUND_CHAT_ORCHESTRATION_PLANNER_OUTPUT_RESERVE_TOKENS",
    "MYFUND_CHAT_ORCHESTRATION_FINAL_INPUT_RESERVE_TOKENS",
    "MYFUND_CHAT_ORCHESTRATION_FINAL_OUTPUT_RESERVE_TOKENS",
    "MYFUND_CHAT_ORCHESTRATION_PLANNER_TIMEOUT_SEC",
    "MYFUND_CHAT_ORCHESTRATION_CHILD_TIMEOUT_SOFT_SEC",
    "MYFUND_CHAT_ORCHESTRATION_CHILD_TIMEOUT_HARD_SEC",
    "MYFUND_CHAT_ORCHESTRATION_CHILD_MAX_ROUNDS",
    "MYFUND_CHAT_ORCHESTRATION_REQUIRED_COVERAGE_THRESHOLD",
    "MYFUND_CHAT_ORCHESTRATION_GUIDE_ACCOUNTABILITY_THRESHOLD",
    "MYFUND_CHAT_ORCHESTRATION_REQUEST_COVERAGE_THRESHOLD",
)
_previous = {
    key: os.environ.get(key)
    for key in (
        "DB_ENGINE",
        "DB_PATH",
        "MYFUND_AGIM_ENABLED",
        "MYFUND_SCHEDULER_ENABLED",
        "MYFUND_ALLOW_DEV_SECRET",
        "MYFUND_ALLOW_LEGACY_REGISTER",
        *_gate_env_names,
    )
}
os.environ["DB_ENGINE"] = "sqlite"
os.environ["DB_PATH"] = _db_name
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"
os.environ["MYFUND_ALLOW_DEV_SECRET"] = "1"
os.environ["MYFUND_ALLOW_LEGACY_REGISTER"] = "1"
for _name in _gate_env_names:
    os.environ.pop(_name, None)

from fastapi.testclient import TestClient

from app import config
from app.automation_config import (
    get_automation_config_document,
    invalidate_automation_config_cache,
    save_automation_config,
)
from app.automation_policy import AUTOMATION_TOOL_GROUPS
from app.chat_gate_config import (
    ensure_chat_gate_config_tables,
    get_chat_gate_config_document,
    save_chat_gate_config,
)
from app.db import get_conn, init_db
from app.main import app


def tearDownModule():
    for key, value in _previous.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
    try:
        os.unlink(_db_name)
    except OSError:
        pass


class ChatGateConfigTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        admin = cls.client.post(
            "/api/auth/register",
            json={"username": "gate_admin", "password": "pass1234"},
        )
        if admin.status_code != 201:
            raise AssertionError(admin.text)
        cls.admin_id = int(admin.json()["id"])
        cls.admin_headers = {"Authorization": f"Bearer {admin.json()['token']}"}
        regular = cls.client.post(
            "/api/auth/register",
            json={"username": "gate_user", "password": "pass1234"},
        )
        if regular.status_code != 201:
            raise AssertionError(regular.text)
        cls.user_headers = {"Authorization": f"Bearer {regular.json()['token']}"}
        with get_conn() as conn:
            conn.execute("UPDATE user SET role = 'admin' WHERE id = ?", (cls.admin_id,))

    def setUp(self):
        with get_conn() as conn:
            conn.execute("DELETE FROM chat_gate_config_audit")
            conn.execute("DELETE FROM chat_gate_config")
            conn.execute("DELETE FROM automation_config")
        invalidate_automation_config_cache()

    def test_get_contract_defaults_and_admin_auth(self):
        denied = self.client.get(
            "/api/admin/chat-gate-config", headers=self.user_headers
        )
        self.assertEqual(denied.status_code, 403)
        self.assertEqual(
            self.client.get("/api/admin/chat-gate-config").status_code, 401
        )

        response = self.client.get(
            "/api/admin/chat-gate-config", headers=self.admin_headers
        )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(
            body["config"],
            {
                "max_concurrent_jobs": 10,
                "main_wall_timeout_sec": 600.0,
                "finalization_timeout_sec": 300.0,
                "tool_timeout_sec": 120.0,
                "max_rounds": 100,
                "llm_error_400_max_attempts": 5,
                "tool_failure_streak_limit": 5,
                "orchestration_input_budget_tokens": 512_000,
                "orchestration_output_budget_tokens": 48_000,
                "orchestration_planner_input_reserve_tokens": 8_000,
                "orchestration_planner_output_reserve_tokens": 2_048,
                "orchestration_final_input_reserve_tokens": 240_000,
                "orchestration_final_output_reserve_tokens": 24_000,
                "orchestration_planner_timeout_sec": 30.0,
                "orchestration_child_timeout_soft_sec": 120.0,
                "orchestration_child_timeout_hard_sec": 150.0,
                "orchestration_child_max_rounds": 10,
                "orchestration_required_coverage_threshold": 1.0,
                "orchestration_guide_accountability_threshold": 1.0,
                "orchestration_request_coverage_threshold": 1.0,
                "humanizer_enabled": 1,
                "humanizer_timeout_sec": 180.0,
                "humanizer_max_output_tokens": 12_000,
            },
        )
        self.assertEqual(set(body["sources"].values()), {"default"})
        self.assertEqual(body["effect"]["db_updates"], "next_chat_job")
        self.assertEqual(body["effect"]["environment_updates"], "service_restart")
        self.assertTrue(body["effect"]["running_jobs_unchanged"])

    def test_harness_aggregate_contract_and_admin_auth(self):
        self.assertEqual(self.client.get("/api/admin/harness-config").status_code, 401)
        denied = self.client.get("/api/admin/harness-config", headers=self.user_headers)
        self.assertEqual(denied.status_code, 403)

        automation_payload = get_automation_config_document(force=True).config.to_dict()
        automation_payload["tool_groups"]["research_news"] = False
        save_automation_config(automation_payload, updated_by=self.admin_id)

        response = self.client.get(
            "/api/admin/harness-config", headers=self.admin_headers
        )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(
            set(body), {"chat_gate", "automation_engine", "micro_research", "tool_groups"}
        )
        self.assertEqual(body["chat_gate"], get_chat_gate_config_document().to_dict())
        automation_response = self.client.get(
            "/api/admin/automation-config", headers=self.admin_headers
        )
        self.assertEqual(body["automation_engine"], automation_response.json())
        self.assertEqual(
            [(item["name"], item["members"]) for item in body["tool_groups"]],
            [(name, list(members)) for name, members in AUTOMATION_TOOL_GROUPS.items()],
        )
        self.assertFalse(
            next(
                item for item in body["tool_groups"] if item["name"] == "research_news"
            )["enabled"]
        )
        self.assertTrue(all(item["description"] for item in body["tool_groups"]))

    def test_sqlite_migration_is_idempotent(self):
        with get_conn() as conn:
            ensure_chat_gate_config_tables(conn)
            ensure_chat_gate_config_tables(conn)
            config_columns = {
                row[1]
                for row in conn.execute(
                    "PRAGMA table_info(chat_gate_config)"
                ).fetchall()
            }
            audit_columns = {
                row[1]
                for row in conn.execute(
                    "PRAGMA table_info(chat_gate_config_audit)"
                ).fetchall()
            }
        self.assertTrue(
            {"id", "payload", "updated_by", "updated_at"}.issubset(config_columns)
        )
        self.assertTrue(
            {"config_key", "old_value", "new_value", "changed_by"}.issubset(
                audit_columns
            )
        )

    def test_put_partial_roundtrip_and_per_field_audit(self):
        response = self.client.put(
            "/api/admin/chat-gate-config",
            headers=self.admin_headers,
            json={"max_concurrent_jobs": 8, "tool_timeout_sec": 180},
        )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["config"]["max_concurrent_jobs"], 8)
        self.assertEqual(body["config"]["tool_timeout_sec"], 180.0)
        self.assertEqual(set(body["sources"].values()), {"db"})
        self.assertEqual(body["updated_by"], self.admin_id)

        fetched = self.client.get(
            "/api/admin/chat-gate-config", headers=self.admin_headers
        )
        self.assertEqual(fetched.status_code, 200, fetched.text)
        self.assertEqual(fetched.json()["config"], body["config"])

        with get_conn() as conn:
            rows = conn.execute(
                "SELECT config_key, old_value, new_value, changed_by "
                "FROM chat_gate_config_audit ORDER BY id"
            ).fetchall()
        self.assertEqual(len(rows), 2)
        self.assertEqual(
            [(row["config_key"], row["old_value"], row["new_value"]) for row in rows],
            [
                ("max_concurrent_jobs", "10", "8"),
                ("tool_timeout_sec", "120", "180"),
            ],
        )
        self.assertTrue(all(int(row["changed_by"]) == self.admin_id for row in rows))

    def test_orchestration_fields_roundtrip_and_cross_validation(self):
        response = self.client.put(
            "/api/admin/chat-gate-config",
            headers=self.admin_headers,
            json={
                "orchestration_planner_timeout_sec": 45,
                "orchestration_child_max_rounds": 7,
                "orchestration_required_coverage_threshold": 0.9,
            },
        )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            response.json()["config"]["orchestration_planner_timeout_sec"],
            45.0,
        )
        self.assertEqual(
            response.json()["config"]["orchestration_child_max_rounds"], 7
        )
        self.assertEqual(
            response.json()["config"]["orchestration_required_coverage_threshold"],
            0.9,
        )
        invalid = self.client.put(
            "/api/admin/chat-gate-config",
            headers=self.admin_headers,
            json={"orchestration_child_timeout_soft_sec": 151},
        )
        self.assertEqual(invalid.status_code, 422, invalid.text)

        expanded = self.client.put(
            "/api/admin/chat-gate-config",
            headers=self.admin_headers,
            json={"orchestration_input_budget_tokens": 1_000_000},
        )
        self.assertEqual(expanded.status_code, 200, expanded.text)
        partial_against_db = self.client.put(
            "/api/admin/chat-gate-config",
            headers=self.admin_headers,
            json={"orchestration_final_input_reserve_tokens": 700_000},
        )
        self.assertEqual(partial_against_db.status_code, 200, partial_against_db.text)

    def test_legacy_json_documents_warn_and_fill_new_defaults(self):
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO chat_gate_config "
                "(id, payload, updated_by, updated_at) VALUES (1, ?, ?, ?)",
                (json.dumps({"max_concurrent_jobs": 7}), self.admin_id, "2026-09-06"),
            )
            conn.execute(
                "INSERT INTO automation_config "
                "(id, payload, updated_by, updated_at) VALUES (1, ?, ?, ?)",
                (json.dumps({"max_rounds": 88}), self.admin_id, "2026-09-06"),
            )

        with self.assertLogs("app.chat_gate_config", level="WARNING") as chat_logs:
            chat_document = get_chat_gate_config_document()
        self.assertIn("missing orchestration fields", "\n".join(chat_logs.output))
        self.assertEqual(chat_document.config.orchestration_input_budget_tokens, 512_000)
        self.assertEqual(chat_document.config.orchestration_child_max_rounds, 10)
        self.assertEqual(chat_document.sources["max_concurrent_jobs"], "db")
        self.assertEqual(
            chat_document.sources["orchestration_input_budget_tokens"], "default"
        )

        with self.assertLogs("app.automation_config", level="WARNING") as logs:
            automation_document = get_automation_config_document(force=True)
        self.assertIn("missing core parameter fields", "\n".join(logs.output))
        self.assertEqual(automation_document.config.stall_similarity, 0.9)
        self.assertTrue(automation_document.config.quality_to_outcome)

    def test_put_ranges_are_422(self):
        invalid = {
            "max_concurrent_jobs": 51,
            "main_wall_timeout_sec": 59,
            "finalization_timeout_sec": 901,
            "tool_timeout_sec": 9,
            "max_rounds": 501,
            "llm_error_400_max_attempts": 11,
            "tool_failure_streak_limit": 0,
        }
        for key, value in invalid.items():
            with self.subTest(key=key):
                response = self.client.put(
                    "/api/admin/chat-gate-config",
                    headers=self.admin_headers,
                    json={key: value},
                )
                self.assertEqual(response.status_code, 422, response.text)
        empty = self.client.put(
            "/api/admin/chat-gate-config", headers=self.admin_headers, json={}
        )
        self.assertEqual(empty.status_code, 422, empty.text)

    def test_environment_and_process_overrides_take_priority_over_db(self):
        save_chat_gate_config({"max_concurrent_jobs": 8}, updated_by=self.admin_id)
        with patch.dict(
            os.environ, {"MYFUND_CHAT_MAX_CONCURRENT_JOBS": "12"}, clear=False
        ):
            document = get_chat_gate_config_document()
            self.assertEqual(document.config.max_concurrent_jobs, 12)
            self.assertEqual(document.sources["max_concurrent_jobs"], "env")

        with patch.object(config, "CHAT_MAX_CONCURRENT_JOBS", 11):
            document = get_chat_gate_config_document()
            self.assertEqual(document.config.max_concurrent_jobs, 11)
            self.assertEqual(document.sources["max_concurrent_jobs"], "process")
        self.assertEqual(get_chat_gate_config_document().config.max_concurrent_jobs, 8)

    def test_chat_gate_update_does_not_touch_automation_config(self):
        automation_before = save_automation_config(
            get_automation_config_document(force=True).config.to_dict(),
            updated_by=self.admin_id,
        ).to_dict()
        save_chat_gate_config({"max_rounds": 120}, updated_by=self.admin_id)
        automation_after = get_automation_config_document(force=True).to_dict()
        self.assertEqual(automation_after, automation_before)


if __name__ == "__main__":
    unittest.main()
