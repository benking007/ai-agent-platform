"""Condition-screening badcase schema, store, and admin API tests."""

from __future__ import annotations

import json
import sqlite3
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.auth import get_current_user
from app.schema_mysql import MYSQL_SCHEMA, MYSQL_TABLES
from app.schema_sqlite import SCHEMA
from app.screen_badcase_admin import router
from app.screen_badcase_store import (
    insert_screen_badcase,
    list_screen_badcases,
    mark_reviewed,
)


class ScreenBadcaseStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.connection_patch = patch(
            "app.screen_badcase_store.get_conn", return_value=self.conn
        )
        self.connection_patch.start()

    def tearDown(self) -> None:
        self.connection_patch.stop()
        self.conn.close()

    def _insert(self, **overrides) -> int:
        values = {
            "user_id": 7,
            "surface": "automation",
            "trace_id": "trace-test",
            "task_id": 42,
            "raw_query": "市盈率小于 10",
            "stage": "empty_result",
            "fail_code": "empty_result",
            "reason": "条件可能过严",
            "parsed_contract": {"pe_ttm": {"lt": 10}},
            "upstream_response": {"items": []},
        }
        values.update(overrides)
        badcase_id = insert_screen_badcase(**values)
        self.assertIsNotNone(badcase_id)
        return int(badcase_id)

    def test_schema_is_registered_for_mysql_and_sqlite(self) -> None:
        self.assertIn("screen_badcase", MYSQL_TABLES)
        self.assertIn("CREATE TABLE IF NOT EXISTS screen_badcase", MYSQL_SCHEMA)
        self.assertIn("DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)", MYSQL_SCHEMA)
        self.assertIn("idx_screen_badcase_fail_code", MYSQL_SCHEMA)
        self.assertIn("idx_screen_badcase_reviewed_created", MYSQL_SCHEMA)
        columns = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(screen_badcase)").fetchall()
        }
        self.assertEqual(
            columns,
            {
                "id",
                "created_at",
                "user_id",
                "surface",
                "trace_id",
                "task_id",
                "raw_query",
                "stage",
                "fail_code",
                "reason",
                "parsed_contract",
                "upstream_response",
                "reviewed",
                "review_note",
            },
        )

    def test_admin_router_is_registered_in_main_app(self) -> None:
        from app.main import app
        from app.screen_badcase_admin import router as screen_badcase_router

        self.assertTrue(
            any(
                getattr(included, "original_router", None) is screen_badcase_router
                for included in app.routes
            )
        )

    def test_insert_list_filter_paginate_and_mark_reviewed(self) -> None:
        first_id = self._insert()
        second_id = self._insert(
            user_id=None,
            surface="chat",
            trace_id="trace-chat",
            task_id=None,
            raw_query="不存在的复合指标",
            stage="upstream_reject",
            fail_code="upstream_reject",
            reason="上游拒绝条件",
        )
        self.conn.execute(
            "UPDATE screen_badcase SET created_at = ? WHERE id = ?",
            ("2026-09-08 12:00:00.000000", first_id),
        )
        self.conn.execute(
            "UPDATE screen_badcase SET created_at = ? WHERE id = ?",
            ("2026-09-09 12:00:00.000000", second_id),
        )
        self.conn.commit()

        page = list_screen_badcases(limit=1, offset=0)
        self.assertEqual(page["total"], 2)
        self.assertEqual([item["id"] for item in page["items"]], [second_id])

        filtered = list_screen_badcases(
            reviewed=False,
            fail_code="empty_result",
            from_dt="2026-09-08 00:00:00",
            to_dt="2026-09-08 23:59:59.999999",
        )
        self.assertEqual(filtered["total"], 1)
        self.assertEqual(filtered["items"][0]["id"], first_id)
        self.assertEqual(
            json.loads(filtered["items"][0]["parsed_contract"]),
            {"pe_ttm": {"lt": 10}},
        )

        reviewed = mark_reviewed(first_id, "已复盘：补充字段映射")
        repeated = mark_reviewed(first_id, "已复盘：补充字段映射")
        self.assertEqual(reviewed, repeated)
        self.assertTrue(reviewed["reviewed"])
        self.assertEqual(reviewed["review_note"], "已复盘：补充字段映射")

    def test_insert_failure_is_silent(self) -> None:
        with (
            self.assertLogs("app.screen_badcase_store", level="WARNING"),
            patch(
                "app.screen_badcase_store.get_conn",
                side_effect=RuntimeError("db down"),
            ),
        ):
            result = insert_screen_badcase(
                user_id=1,
                surface="chat",
                trace_id="trace-failed",
                task_id=None,
                raw_query="低估值",
                stage="empty_result",
                fail_code="empty_result",
                reason="没有命中",
            )
        self.assertIsNone(result)


class ScreenBadcaseAdminTests(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.connection_patch = patch(
            "app.screen_badcase_store.get_conn", return_value=self.conn
        )
        self.connection_patch.start()
        self.app = FastAPI()
        self.app.include_router(router)
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        self.client.close()
        self.app.dependency_overrides.clear()
        self.connection_patch.stop()
        self.conn.close()

    def _use_role(self, role: str) -> None:
        self.app.dependency_overrides[get_current_user] = lambda: {
            "id": 1,
            "role": role,
        }

    def test_endpoints_require_admin_and_support_review_flow(self) -> None:
        self.assertEqual(self.client.get("/api/admin/screen-badcases").status_code, 401)
        self._use_role("user")
        self.assertEqual(self.client.get("/api/admin/screen-badcases").status_code, 403)

        self._use_role("admin")
        badcase_id = insert_screen_badcase(
            user_id=8,
            surface="chat",
            trace_id="trace-api",
            task_id=None,
            raw_query="连续三年高增长",
            stage="empty_result",
            fail_code="empty_result",
            reason="条件可能过严",
        )
        response = self.client.get(
            "/api/admin/screen-badcases",
            params={"reviewed": "false", "fail_code": "empty_result"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["total"], 1)

        reviewed = self.client.post(
            f"/api/admin/screen-badcases/{badcase_id}/review",
            json={"review_note": "确认是条件过严"},
        )
        self.assertEqual(reviewed.status_code, 200, reviewed.text)
        self.assertTrue(reviewed.json()["item"]["reviewed"])
        self.assertEqual(reviewed.json()["item"]["review_note"], "确认是条件过严")

        filtered = self.client.get(
            "/api/admin/screen-badcases", params={"reviewed": "true"}
        )
        self.assertEqual(filtered.status_code, 200, filtered.text)
        self.assertEqual(filtered.json()["total"], 1)
        missing = self.client.post(
            "/api/admin/screen-badcases/999/review", json={"review_note": None}
        )
        self.assertEqual(missing.status_code, 404)


if __name__ == "__main__":
    unittest.main()
