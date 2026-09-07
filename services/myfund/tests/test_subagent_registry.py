"""Subagent registry schema, CRUD, versioning, cache, seeds, and dry-run tests."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("MYFUND_DB_NAME", "myfund_test")
os.environ.setdefault("MYFUND_TEST_RESET", "1")
os.environ.setdefault("MYFUND_ALLOW_DEV_SECRET", "1")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.auth import get_current_user
from app.db import get_conn, init_db, table_columns
from app.schema_mysql import MYSQL_SCHEMA, MYSQL_TABLES
from app.subagent_admin import (
    collect_subagent_run_stats,
    invalidate_subagent_run_stats_cache,
    router,
)
from app.subagent_registry import (
    AUTOMATION_TOOL_GROUPS,
    get_enabled_subagents,
    get_subagent,
    invalidate_subagent_registry_cache,
    seed_builtin_subagents,
)


class SubagentRegistryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        init_db()
        cls.app = FastAPI()
        cls.app.include_router(router)
        cls.client = TestClient(cls.app)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.client.close()

    def setUp(self) -> None:
        self.app.dependency_overrides[get_current_user] = lambda: {
            "id": 7,
            "role": "admin",
        }

    def tearDown(self) -> None:
        self.app.dependency_overrides.clear()
        invalidate_subagent_registry_cache()
        invalidate_subagent_run_stats_cache()

    def _create(self, name: str | None = None) -> dict:
        response = self.client.post(
            "/api/admin/subagents",
            json={
                "name": name or f"custom_{uuid.uuid4().hex[:12]}",
                "display_name": "事件数据核验员",
                "description": "核验指定标的当日公告日期与行情异动是否对应，仅用于事件回证。",
                "model_alias": "flash",
                "tool_groups_override": {
                    "market_quotes": True,
                    "research_news": True,
                    "general_data_web": False,
                },
                "params_schema": {
                    "type": "object",
                    "properties": {"symbol": {"type": "string"}},
                    "required": ["symbol"],
                    "additionalProperties": False,
                    "examples": [{"symbol": "600519.SH"}],
                },
            },
        )
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def test_schema_and_seed_are_idempotent_and_specific(self) -> None:
        with get_conn() as conn:
            self.assertTrue(table_columns(conn, "subagent_registry"))
            self.assertTrue(table_columns(conn, "subagent_registry_version"))
            self.assertEqual(seed_builtin_subagents(conn), 0)
            rows = conn.execute(
                "SELECT name, description, model_alias, tool_groups_override "
                "FROM subagent_registry WHERE name IN (?, ?, ?, ?, ?) ORDER BY name",
                (
                    "data_fetcher",
                    "news_sentinel",
                    "quant_analyst",
                    "compliance_guard",
                    "data_verifier",
                ),
            ).fetchall()
        self.assertEqual(len(rows), 5)
        self.assertTrue(all(len(row["description"]) >= 24 for row in rows))
        aliases = {row["name"]: row["model_alias"] for row in rows}
        self.assertEqual(aliases["news_sentinel"], "pro")
        self.assertEqual(aliases["quant_analyst"], "pro")
        self.assertEqual(aliases["data_fetcher"], "flash")
        self.assertIn("subagent_registry", MYSQL_TABLES)
        self.assertIn("subagent_registry_version", MYSQL_TABLES)
        self.assertIn("CREATE TABLE IF NOT EXISTS subagent_registry", MYSQL_SCHEMA)

    def test_admin_auth_crud_cache_versions_rollback_and_dry_run(self) -> None:
        self.app.dependency_overrides.clear()
        unauthenticated = self.client.get("/api/admin/subagents")
        self.assertEqual(unauthenticated.status_code, 401)
        self.app.dependency_overrides[get_current_user] = lambda: {
            "id": 8,
            "role": "user",
        }
        forbidden = self.client.get("/api/admin/subagents")
        self.assertEqual(forbidden.status_code, 403)
        self.app.dependency_overrides[get_current_user] = lambda: {
            "id": 7,
            "role": "admin",
        }

        listed = self.client.get("/api/admin/subagents")
        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertGreaterEqual(listed.json()["total"], 5)

        created = self._create()
        subagent_id = created["id"]
        self.assertEqual(created["version"], 1)
        self.assertTrue(created["readonly"])
        self.assertIn("quote_a_realtime", created["resolved_tools"])
        self.assertIsNotNone(get_subagent(created["name"], force=True))

        duplicate = self.client.post(
            "/api/admin/subagents",
            json={
                "name": created["name"],
                "display_name": "重复",
                "description": "只核验指定行情日期和来源口径，不执行其他金融任务。",
            },
        )
        self.assertEqual(duplicate.status_code, 409, duplicate.text)

        invalid = self.client.post(
            "/api/admin/subagents",
            json={
                "name": f"bad_{uuid.uuid4().hex[:8]}",
                "display_name": "宽泛角色",
                "description": "处理金融问题",
            },
        )
        self.assertEqual(invalid.status_code, 422, invalid.text)

        updated = self.client.patch(
            f"/api/admin/subagents/{subagent_id}",
            json={
                "display_name": "公告行情核验员",
                "expected_version": 1,
                "change_note": "收窄职责展示名",
            },
        )
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()["version"], 2)
        self.assertEqual(
            get_subagent(created["name"])["display_name"], "公告行情核验员"
        )

        stale = self.client.patch(
            f"/api/admin/subagents/{subagent_id}",
            json={"display_name": "过期写入", "expected_version": 1},
        )
        self.assertEqual(stale.status_code, 409, stale.text)

        disabled = self.client.post(
            f"/api/admin/subagents/{subagent_id}/enabled",
            json={"enabled": False, "expected_version": 2},
        )
        self.assertEqual(disabled.status_code, 200, disabled.text)
        self.assertEqual(disabled.json()["version"], 3)
        self.assertIsNone(get_subagent(created["name"]))
        self.assertIsNotNone(get_subagent(created["name"], include_disabled=True))

        enabled = self.client.post(
            f"/api/admin/subagents/{subagent_id}/enabled",
            json={"enabled": True, "expected_version": 3},
        )
        self.assertEqual(enabled.status_code, 200, enabled.text)
        self.assertEqual(enabled.json()["version"], 4)

        dry_run = self.client.post(
            f"/api/admin/subagents/{subagent_id}/dry-run", json={}
        )
        self.assertEqual(dry_run.status_code, 200, dry_run.text)
        preview = dry_run.json()["result"]
        self.assertEqual(preview["status"], "config_valid")
        self.assertEqual(preview["execution"], "preview_only")
        self.assertEqual(preview["params"], {"symbol": "600519.SH"})
        self.assertNotIn("memory_save", preview["tools"])

        deleted = self.client.request(
            "DELETE",
            f"/api/admin/subagents/{subagent_id}",
            json={"expected_version": 4},
        )
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertFalse(deleted.json()["subagent"]["enabled"])
        self.assertEqual(deleted.json()["subagent"]["version"], 5)

        history = self.client.get(f"/api/admin/subagents/{subagent_id}/versions")
        self.assertEqual(history.status_code, 200, history.text)
        self.assertEqual(
            [item["version"] for item in history.json()["versions"]],
            [5, 4, 3, 2, 1],
        )
        v1 = self.client.get(f"/api/admin/subagents/{subagent_id}/versions/1")
        self.assertEqual(v1.status_code, 200, v1.text)
        self.assertEqual(v1.json()["snapshot"]["display_name"], "事件数据核验员")

        rolled = self.client.post(
            f"/api/admin/subagents/{subagent_id}/versions/1/rollback",
            json={"expected_version": 5},
        )
        self.assertEqual(rolled.status_code, 200, rolled.text)
        self.assertEqual(rolled.json()["subagent"]["version"], 6)
        self.assertTrue(rolled.json()["subagent"]["enabled"])
        self.assertEqual(rolled.json()["subagent"]["display_name"], "事件数据核验员")

    def test_runtime_fallback_and_tool_group_contract(self) -> None:
        invalidate_subagent_registry_cache()
        with patch(
            "app.subagent_registry.get_conn", side_effect=RuntimeError("db unavailable")
        ):
            fallback = get_enabled_subagents(force=True)
        self.assertEqual(len(fallback), 5)
        self.assertTrue(all(not row["storage_available"] for row in fallback))
        self.assertEqual(
            set(fallback[0]["tool_groups_override"]), set(AUTOMATION_TOOL_GROUPS)
        )

    def test_run_stats_count_chat_and_automation_specialist_spans(self) -> None:
        records = {
            "chat": [
                {
                    "kind": "subagent_terminal",
                    "subagent": "data_fetcher",
                    "trace_id": "trace-chat-parent",
                    "span_trace_id": "trace-data-chat",
                    "dispatch_id": "dispatch-chat",
                    "created_at": "2026-09-06T01:00:00Z",
                },
                {
                    "kind": "subagent_terminal",
                    "subagent": "news_sentinel",
                    "trace_id": "trace-chat-parent",
                    "span_trace_id": "trace-news-chat",
                    "dispatch_id": "dispatch-news",
                    "created_at": "2026-09-06T02:00:00Z",
                },
            ],
            "automation": [
                {
                    "kind": "subagent_terminal",
                    "subagent": "data_fetcher",
                    "trace_id": "trace-auto-parent",
                    "span_trace_id": "trace-data-auto",
                    "dispatch_id": "dispatch-auto",
                    "created_at": "2026-09-07T03:00:00Z",
                }
            ],
        }
        with tempfile.TemporaryDirectory(prefix="myfund-subagent-stats-") as temp:
            root = Path(temp)
            chat_path = root / "7" / "chat" / "job-1" / "trace.jsonl"
            auto_path = root / "7" / "automation" / "task-1" / "run-1" / "events.jsonl"
            chat_path.parent.mkdir(parents=True)
            auto_path.parent.mkdir(parents=True)
            chat_path.write_text(
                "\n".join(json.dumps(item) for item in records["chat"]) + "\n",
                encoding="utf-8",
            )
            auto_path.write_text(
                "\n".join(json.dumps(item) for item in records["automation"]) + "\n",
                encoding="utf-8",
            )
            with patch("app.subagent_admin.config.ARTIFACTS_ROOT", root):
                first = collect_subagent_run_stats(["data_fetcher"], force=True)
                second = collect_subagent_run_stats(["news_sentinel"])

                self.assertEqual(first["data_fetcher"]["trace_count"], 2)
                self.assertEqual(first["data_fetcher"]["execution_count"], 2)
                self.assertEqual(
                    first["data_fetcher"]["last_trace_id"], "trace-data-auto"
                )
                self.assertEqual(second["news_sentinel"]["trace_count"], 1)

                listed = self.client.get("/api/admin/subagents?include_stats=true")
                self.assertEqual(listed.status_code, 200, listed.text)
                by_name = {item["name"]: item for item in listed.json()["items"]}
                self.assertEqual(by_name["data_fetcher"]["run_stats"]["trace_count"], 2)


if __name__ == "__main__":
    unittest.main()
