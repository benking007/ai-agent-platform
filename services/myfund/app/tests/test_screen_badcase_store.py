"""Screening and harness badcase schema, store, and admin API tests."""

from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app import agent_runtime, agent_tools
from app.agent_tool_registry import ToolSpec
from app.auth import get_current_user
from app.schema_mysql import MYSQL_SCHEMA, MYSQL_TABLES
from app.schema_sqlite import SCHEMA
from app.screen_badcase_admin import router
from app.screen_badcase_store import (
    FAIL_CATEGORIES,
    INFRASTRUCTURE_FAIL_CODES,
    LOCAL_GUARD_FAIL_CODES,
    counts_as_call_failure,
    infer_fail_category,
    insert_screen_badcase,
    list_screen_badcases,
    mark_reviewed,
    mark_verified,
    normalize_record_source,
    record_harness_badcase,
)


def _load_badcase_regression():
    path = Path(__file__).resolve().parents[2] / "scripts" / "badcase_regression.py"
    spec = importlib.util.spec_from_file_location("badcase_regression_under_test", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class ScreenBadcaseStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self._saved_source = os.environ.pop("MYFUND_BADCASE_SOURCE", None)
        self._saved_disable = os.environ.pop("MYFUND_BADCASE_DISABLE_WRITE", None)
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
        if self._saved_source is None:
            os.environ.pop("MYFUND_BADCASE_SOURCE", None)
        else:
            os.environ["MYFUND_BADCASE_SOURCE"] = self._saved_source
        if self._saved_disable is None:
            os.environ.pop("MYFUND_BADCASE_DISABLE_WRITE", None)
        else:
            os.environ["MYFUND_BADCASE_DISABLE_WRITE"] = self._saved_disable

    def _insert(self, **overrides) -> int:
        values = {
            "user_id": 7,
            "tool": "stock_screen",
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
        self.assertIn("tool              VARCHAR(64) NULL", MYSQL_SCHEMA)
        self.assertIn("'tool_call','upstream_io'", MYSQL_SCHEMA)
        self.assertIn("'upstream_timeout','upstream_http_error'", MYSQL_SCHEMA)
        self.assertIn("'validation','translation','semantic_mismatch'", MYSQL_SCHEMA)
        self.assertIn("idx_screen_badcase_tool_created", MYSQL_SCHEMA)
        self.assertIn("record_source     VARCHAR(32) NOT NULL DEFAULT 'prod'", MYSQL_SCHEMA)
        self.assertIn("record_source     TEXT NOT NULL DEFAULT 'prod'", SCHEMA)
        columns = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(screen_badcase)").fetchall()
        }
        self.assertEqual(
            columns,
            {
                "id",
                "created_at",
                "tool",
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
                "fail_category",
                "call_id",
                "owner",
                "fix_version",
                "regression_sample",
                "verified",
                "record_source",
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
            tool="fin_data_query",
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
        self.assertEqual(reviewed["verified_status"], "pending")
        self.assertFalse(reviewed["verified"])
        self.assertIsNone(reviewed["owner"])
        self.assertIsNone(reviewed["fix_version"])
        self.assertIsNone(reviewed["regression_sample"])
        self.assertEqual(reviewed["fail_category"], "semantic_mismatch")

    def test_new_fields_default_pending_and_can_mark_verified(self) -> None:
        badcase_id = self._insert()
        listed = list_screen_badcases()["items"][0]
        self.assertEqual(listed["id"], badcase_id)
        self.assertEqual(listed["verified_status"], "pending")
        self.assertFalse(listed["verified"])
        self.assertEqual(listed["fail_category"], infer_fail_category("empty_result"))
        self.assertIsNone(listed["owner"])
        self.assertIsNone(listed["fix_version"])
        self.assertIsNone(listed["regression_sample"])

        updated = mark_verified(
            badcase_id,
            note="回归通过",
            owner="factor-oncall",
            fix_version="abc1234",
            regression_sample="q=量比大于2",
        )
        self.assertIsNotNone(updated)
        self.assertTrue(updated["verified"])
        self.assertEqual(updated["verified_status"], "verified")
        self.assertEqual(updated["owner"], "factor-oncall")
        self.assertEqual(updated["fix_version"], "abc1234")
        self.assertEqual(updated["regression_sample"], "q=量比大于2")
        self.assertEqual(updated["review_note"], "回归通过")

        pending = list_screen_badcases(verified=False)
        self.assertEqual(pending["total"], 0)
        closed = list_screen_badcases(verified=True)
        self.assertEqual(closed["total"], 1)
        self.assertEqual(listed["record_source"], "prod")
        self.assertEqual(normalize_record_source(""), "prod")

    def test_record_source_is_independent_of_owner(self) -> None:
        os.environ["MYFUND_BADCASE_SOURCE"] = "regression"
        badcase_id = self._insert(owner="prod-oncall")
        listed = list_screen_badcases()["items"][0]
        self.assertEqual(listed["id"], badcase_id)
        self.assertEqual(listed["owner"], "prod-oncall")
        self.assertEqual(listed["record_source"], "regression")

        updated = mark_verified(badcase_id, owner="prod", note="改 owner 不能改来源")
        self.assertEqual(updated["owner"], "prod")
        self.assertEqual(updated["record_source"], "regression")

        filtered = list_screen_badcases(record_source="regression")
        self.assertEqual(filtered["total"], 1)
        prod_only = list_screen_badcases(record_source="prod")
        self.assertEqual(prod_only["total"], 0)

        row = self.conn.execute(
            "SELECT owner, record_source FROM screen_badcase WHERE id = ?",
            (badcase_id,),
        ).fetchone()
        self.assertEqual(row["owner"], "prod")
        self.assertEqual(row["record_source"], "regression")

    def test_insert_defaults_record_source_to_prod_without_env(self) -> None:
        os.environ.pop("MYFUND_BADCASE_SOURCE", None)
        badcase_id = self._insert(owner="factor-oncall")
        listed = list_screen_badcases()["items"][0]
        self.assertEqual(listed["id"], badcase_id)
        self.assertEqual(listed["owner"], "factor-oncall")
        self.assertEqual(listed["record_source"], "prod")

    def test_disable_write_skips_insert_and_harness_record(self) -> None:
        os.environ["MYFUND_BADCASE_DISABLE_WRITE"] = "1"
        inserted = insert_screen_badcase(
            user_id=7,
            surface="chat",
            trace_id="trace-disabled",
            task_id=None,
            raw_query="不应落库",
            stage="tool_call",
            fail_code="policy_blocked",
            reason="replay telemetry off",
        )
        harness = record_harness_badcase(
            "fin_data_query",
            "tool_call",
            "policy_blocked",
            "replay telemetry off",
            trace_id="trace-disabled-harness",
        )
        self.assertIsNone(inserted)
        self.assertIsNone(harness)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM screen_badcase").fetchone()[0], 0)

    def test_trace_and_call_id_deduplicates_fin_get_and_handler(self) -> None:
        first = insert_screen_badcase(
            user_id=7,
            tool="stock_screen",
            surface="chat",
            trace_id="trace-dup",
            task_id=None,
            raw_query="量比大于2",
            stage="upstream_io",
            fail_code="upstream_timeout",
            reason="timeout",
            call_id="call-shared",
        )
        duplicate = insert_screen_badcase(
            user_id=7,
            tool="stock_screen",
            surface="chat",
            trace_id="trace-dup",
            task_id=None,
            raw_query="量比大于2",
            stage="upstream_reject",
            fail_code="upstream_reject",
            reason="handler saw the same timeout",
            call_id="call-shared",
        )
        other = insert_screen_badcase(
            user_id=7,
            tool="stock_screen",
            surface="chat",
            trace_id="trace-dup",
            task_id=None,
            raw_query="量比大于2",
            stage="empty_result",
            fail_code="empty_result",
            reason="different event",
            call_id="call-other",
        )
        self.assertIsNotNone(first)
        self.assertIsNone(duplicate)
        self.assertIsNotNone(other)
        rows = self.conn.execute("SELECT id, call_id FROM screen_badcase").fetchall()
        self.assertEqual(len(rows), 2)
        self.assertEqual({row["call_id"] for row in rows}, {"call-shared", "call-other"})

    def test_list_filters_by_tool(self) -> None:
        stock_screen_id = self._insert(tool="stock_screen")
        self._insert(
            tool="fin_data_query",
            trace_id="trace-fin-data-query",
            stage="tool_call",
            fail_code="tool_exception",
        )

        filtered = list_screen_badcases(tool="stock_screen")

        self.assertEqual(filtered["total"], 1)
        self.assertEqual(filtered["items"][0]["id"], stock_screen_id)
        self.assertEqual(filtered["items"][0]["tool"], "stock_screen")

    def test_record_harness_badcase_deduplicates_for_sixty_seconds(self) -> None:
        values = {
            "tool": "fin_data_query",
            "stage": "upstream_io",
            "fail_code": "upstream_timeout",
            "reason": "read timed out",
            "surface": "automation",
            "trace_id": "trace-harness-dedupe",
            "task_id": 42,
            "user_id": 7,
            "tool_input": {"path": "/api/v1/test", "params": {"code": "1"}},
            "upstream_response": {"error": "ReadTimeout"},
        }

        first_id = record_harness_badcase(**values)
        duplicate_id = record_harness_badcase(**values)

        self.assertIsNotNone(first_id)
        self.assertIsNone(duplicate_id)
        rows = self.conn.execute("SELECT * FROM screen_badcase").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["tool"], "fin_data_query")
        self.assertEqual(json.loads(rows[0]["raw_query"]), values["tool_input"])
        self.assertEqual(json.loads(rows[0]["parsed_contract"]), values["tool_input"])

    def test_record_harness_badcase_is_fail_open(self) -> None:
        with (
            self.assertLogs("app.screen_badcase_store", level="WARNING"),
            patch(
                "app.screen_badcase_store.insert_screen_badcase",
                side_effect=RuntimeError("telemetry db down"),
            ),
        ):
            result = record_harness_badcase(
                "fin_data_query",
                "tool_call",
                "tool_exception",
                "handler exploded",
                trace_id="trace-fail-open",
            )

        self.assertIsNone(result)

    def test_infrastructure_fail_codes_are_recorded_but_excluded_from_rate(self) -> None:
        timeout_id = self._insert(
            stage="upstream_io",
            fail_code="upstream_timeout",
            reason="read timed out",
            trace_id="trace-infra-timeout",
        )
        reject_id = self._insert(
            stage="upstream_reject",
            fail_code="upstream_reject",
            reason="days overflow",
            trace_id="trace-call-reject",
        )
        self.assertFalse(counts_as_call_failure("upstream_timeout"))
        self.assertFalse(counts_as_call_failure("upstream_http_error"))
        self.assertTrue(counts_as_call_failure("upstream_reject"))
        items = {item["id"]: item for item in list_screen_badcases(limit=10)["items"]}
        self.assertFalse(items[timeout_id]["counts_as_call_failure"])
        self.assertEqual(items[timeout_id]["fail_code"], "upstream_timeout")
        self.assertEqual(items[timeout_id]["fail_category"], "upstream")
        self.assertTrue(items[reject_id]["counts_as_call_failure"])
        self.assertEqual(items[reject_id]["fail_code"], "upstream_reject")

    def test_local_guard_excluded_from_rate_without_new_category(self) -> None:
        """(e)(f) 本地拦截不计失败率；设施故障仍 false；真实业务错误仍 true。"""
        local_id = self._insert(
            tool="fin_data_query",
            stage="tool_call",
            fail_code="policy_blocked",
            reason="参数 days=400 超出上限 365",
            trace_id="trace-local-guard",
        )
        infra_id = self._insert(
            stage="upstream_io",
            fail_code="upstream_timeout",
            reason="read timed out",
            trace_id="trace-infra-still",
        )
        biz_id = self._insert(
            stage="upstream_reject",
            fail_code="upstream_reject",
            reason="无匹配行业",
            trace_id="trace-biz-still",
        )
        validation_id = self._insert(
            stage="upstream_reject",
            fail_code="validation",
            reason="上游缺参",
            trace_id="trace-upstream-validation",
        )
        self.assertFalse(counts_as_call_failure("policy_blocked"))
        self.assertFalse(counts_as_call_failure("upstream_timeout"))
        self.assertTrue(counts_as_call_failure("upstream_reject"))
        self.assertTrue(counts_as_call_failure("validation"))
        self.assertTrue(counts_as_call_failure("value_out_of_range"))
        self.assertEqual(infer_fail_category("policy_blocked"), "validation")
        self.assertEqual(
            FAIL_CATEGORIES,
            {"validation", "translation", "upstream", "semantic_mismatch"},
        )
        self.assertEqual(LOCAL_GUARD_FAIL_CODES, frozenset({"policy_blocked"}))
        self.assertTrue(
            {
                "upstream_timeout",
                "upstream_unreachable",
                "upstream_http_error",
                "upstream_unavailable",
            }.issubset(INFRASTRUCTURE_FAIL_CODES)
        )
        self.assertFalse(counts_as_call_failure("upstream_unavailable"))
        self.assertFalse(counts_as_call_failure("upstream_unreachable"))

        items = {item["id"]: item for item in list_screen_badcases(limit=20)["items"]}
        self.assertFalse(items[local_id]["counts_as_call_failure"])
        self.assertEqual(items[local_id]["fail_code"], "policy_blocked")
        self.assertEqual(items[local_id]["fail_category"], "validation")
        self.assertFalse(items[infra_id]["counts_as_call_failure"])
        self.assertTrue(items[biz_id]["counts_as_call_failure"])
        self.assertTrue(items[validation_id]["counts_as_call_failure"])
        self.assertEqual(
            set(items[local_id]),
            {
                "id",
                "created_at",
                "record_source",
                "tool",
                "user_id",
                "surface",
                "trace_id",
                "task_id",
                "raw_query",
                "stage",
                "fail_code",
                "fail_category",
                "counts_as_call_failure",
                "reason",
                "parsed_contract",
                "upstream_response",
                "reviewed",
                "review_note",
                "call_id",
                "owner",
                "fix_version",
                "regression_sample",
                "verified",
                "verified_status",
            },
        )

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


class HarnessBadcaseInstrumentationTests(unittest.IsolatedAsyncioTestCase):
    async def test_fin_get_records_upstream_failures_and_reraises_original(self) -> None:
        request = httpx.Request("GET", "http://fin-data.test/api/v1/test")
        failures = (
            (
                HTTPException(
                    status_code=502,
                    detail="fin-data 上游不可达: connection refused",
                ),
                "upstream_unreachable",
            ),
            (httpx.ReadTimeout("read timed out", request=request), "upstream_timeout"),
            (
                HTTPException(
                    status_code=502,
                    detail="fin-data 上游故障（可重试）(HTTP 503): unavailable",
                ),
                "upstream_http_error",
            ),
            (
                HTTPException(
                    status_code=502,
                    detail="fin-data 上游错误 (HTTP 503): unavailable",
                ),
                "upstream_http_error",
            ),
            (
                HTTPException(
                    status_code=502,
                    detail="上游拒绝该请求（参数/路径不合法，请修正后重试，勿原样重复）：HTTP 422 field required",
                ),
                "upstream_reject",
            ),
            (
                HTTPException(
                    status_code=502,
                    detail="fin-data 上游错误 (HTTP 400): query_is_empty",
                ),
                "upstream_reject",
            ),
            (
                httpx.HTTPStatusError(
                    "unprocessable",
                    request=request,
                    response=httpx.Response(422, text="field required", request=request),
                ),
                "upstream_reject",
            ),
            (
                httpx.HTTPStatusError(
                    "unavailable",
                    request=request,
                    response=httpx.Response(503, text="unavailable", request=request),
                ),
                "upstream_http_error",
            ),
        )
        for error, expected_code in failures:
            with self.subTest(expected_code=expected_code):
                token = agent_runtime.HARNESS_BADCASE_CONTEXT.set(
                    {
                        "tool": "fin_data_query",
                        "user_id": 7,
                        "surface": "automation",
                        "task_id": 42,
                        "trace_id": f"trace-{expected_code}",
                    }
                )
                try:
                    with (
                        patch.object(
                            agent_tools,
                            "_proxy_get",
                            new=AsyncMock(side_effect=error),
                        ),
                        patch.object(
                            agent_tools, "record_harness_badcase"
                        ) as record_badcase,
                        self.assertRaises(type(error)) as raised,
                    ):
                        await agent_tools._fin_get(
                            "/api/v1/test",
                            {"code": "000001", "empty": "", "none": None},
                        )
                finally:
                    agent_runtime.HARNESS_BADCASE_CONTEXT.reset(token)

                self.assertIs(raised.exception, error)
                record_badcase.assert_called_once()
                recorded = record_badcase.call_args
                self.assertEqual(
                    recorded.args[:3],
                    ("fin_data_query", "upstream_io", expected_code),
                )
                self.assertEqual(recorded.kwargs["trace_id"], f"trace-{expected_code}")
                self.assertEqual(
                    recorded.kwargs["tool_input"],
                    {"path": "/api/v1/test", "params": {"code": "000001"}},
                )

    async def test_run_handler_records_tool_exception_and_preserves_text(self) -> None:
        tool_name = "test_harness_exception"
        seen_context: dict = {}
        error = RuntimeError("handler exploded")

        async def failing_handler(_args: dict) -> str:
            seen_context.update(agent_runtime.HARNESS_BADCASE_CONTEXT.get() or {})
            raise error

        spec = ToolSpec(
            name=tool_name,
            description="test-only failing tool",
            schema={"type": "function", "parameters": {"type": "object"}},
            handler=failing_handler,
            icon="🧪",
        )
        context = {
            "user_id": 7,
            "task_id": 42,
            "_agent_run": {
                "surface": "automation",
                "trace_id": "trace-tool-exception",
            },
        }
        with (
            patch.dict(agent_runtime.TOOL_REGISTRY, {tool_name: spec}),
            patch.object(agent_runtime, "record_harness_badcase") as record_badcase,
        ):
            result = await agent_runtime._run_handler(
                tool_name,
                {"query": "boom"},
                None,
                context,
            )

        self.assertEqual(result, ("工具执行失败: handler exploded", "🧪"))
        self.assertEqual(
            seen_context,
            {
                "tool": tool_name,
                "user_id": 7,
                "surface": "automation",
                "task_id": 42,
                "trace_id": "trace-tool-exception",
            },
        )
        self.assertIsNone(agent_runtime.HARNESS_BADCASE_CONTEXT.get())
        record_badcase.assert_called_once()
        recorded = record_badcase.call_args
        self.assertEqual(
            recorded.args[:3],
            (tool_name, "tool_call", "tool_exception"),
        )
        self.assertEqual(recorded.kwargs["tool_input"], {"query": "boom"})


class ScreenBadcaseAdminTests(unittest.TestCase):
    def setUp(self) -> None:
        self._saved_source = os.environ.pop("MYFUND_BADCASE_SOURCE", None)
        self._saved_disable = os.environ.pop("MYFUND_BADCASE_DISABLE_WRITE", None)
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
        if self._saved_source is None:
            os.environ.pop("MYFUND_BADCASE_SOURCE", None)
        else:
            os.environ["MYFUND_BADCASE_SOURCE"] = self._saved_source
        if self._saved_disable is None:
            os.environ.pop("MYFUND_BADCASE_DISABLE_WRITE", None)
        else:
            os.environ["MYFUND_BADCASE_DISABLE_WRITE"] = self._saved_disable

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
            tool="stock_screen",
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
            params={
                "reviewed": "false",
                "fail_code": "empty_result",
                "tool": "stock_screen",
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["total"], 1)
        self.assertEqual(response.json()["items"][0]["tool"], "stock_screen")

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

        verified = self.client.post(
            f"/api/admin/screen-badcases/{badcase_id}/verify",
            json={
                "verified": True,
                "review_note": "已回归",
                "owner": "screen-oncall",
                "fix_version": "rel-2026-09-10",
                "regression_sample": "query=低估值",
            },
        )
        self.assertEqual(verified.status_code, 200, verified.text)
        item = verified.json()["item"]
        self.assertTrue(item["verified"])
        self.assertEqual(item["verified_status"], "verified")
        self.assertEqual(item["owner"], "screen-oncall")
        self.assertEqual(item["fix_version"], "rel-2026-09-10")
        self.assertEqual(item["regression_sample"], "query=低估值")
        listed = self.client.get(
            "/api/admin/screen-badcases", params={"verified": "true"}
        )
        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertEqual(listed.json()["total"], 1)
        missing_verify = self.client.post(
            "/api/admin/screen-badcases/999/verify", json={"verified": True}
        )
        self.assertEqual(missing_verify.status_code, 404)
        self.assertEqual(item["record_source"], "prod")


class BadcaseRegressionClassifyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = _load_badcase_regression()

    def _item(self, reason: str) -> dict:
        return {"reason": reason, "upstream_response": None, "regression_sample": None}

    def test_timeout_and_plain_text_are_inconclusive(self) -> None:
        timeout = self.mod.parse_replay_text("工具执行超时（30s）")
        self.assertEqual(timeout["inconclusive_reason"], "timeout")
        self.assertEqual(
            self.mod.classify(self._item('"error_code":"upstream_reject" HTTP 422'), timeout),
            "INCONCLUSIVE",
        )
        plain = self.mod.parse_replay_text("工具执行失败: connection reset")
        self.assertEqual(plain["inconclusive_reason"], "non_json")
        self.assertEqual(
            self.mod.classify(self._item('"error_code":"upstream_reject"'), plain),
            "INCONCLUSIVE",
        )
        broken = self.mod.parse_replay_text("{not-json")
        self.assertEqual(broken["inconclusive_reason"], "parse_error")
        self.assertEqual(self.mod.classify(self._item(""), broken), "INCONCLUSIVE")

    def test_error_code_only_json_is_not_fixed(self) -> None:
        parsed = self.mod.parse_replay_text(
            '{"error_code":"value_out_of_range","upstream_status":422}'
        )
        self.assertFalse(parsed["ok"])
        self.assertEqual(parsed["error_code"], "value_out_of_range")
        self.assertEqual(parsed["status"], "422")
        self.assertEqual(
            self.mod.classify(
                self._item('"error_code":"value_out_of_range" HTTP 422'),
                parsed,
            ),
            "STILL_FAILING",
        )

    def test_different_upstream_error_is_still_failing(self) -> None:
        parsed = self.mod.parse_replay_text(
            '{"ok":false,"error":"fin_data_upstream_http_error","status":502,'
            '"message":"HTTP 503 unavailable"}'
        )
        self.assertEqual(
            self.mod.classify(
                self._item('"error_code":"value_out_of_range" HTTP 422'),
                parsed,
            ),
            "STILL_FAILING",
        )

    def test_local_precheck_is_improved_but_not_verified(self) -> None:
        parsed = self.mod.parse_replay_text(
            '{"ok":false,"error":"fin_data_param_contract","status":400,"message":"days 越界"}'
        )
        item = self._item('"error_code":"upstream_reject" HTTP 422')
        self.assertEqual(self.mod.classify(item, parsed), "IMPROVED")
        body = self.mod.verify_body(item, "IMPROVED", parsed, "sample")
        self.assertFalse(body["verified"])
        self.assertIn("待人工核验", body["review_note"])

    def test_success_requires_semantic_and_http(self) -> None:
        ok = self.mod.parse_replay_text('{"items":[{"code":"000001"}],"count":1}')
        self.assertTrue(ok["ok"])
        self.assertEqual(self.mod.classify(self._item('"error":"upstream_reject"'), ok), "FIXED")
        http_fail = self.mod.parse_replay_text('{"items":[],"status":500}')
        self.assertFalse(http_fail["ok"])
        self.assertEqual(self.mod.classify(self._item(""), http_fail), "STILL_FAILING")
        body = self.mod.verify_body(self._item(""), "FIXED", ok, "sample")
        self.assertTrue(body["verified"])
        inconclusive_body = self.mod.verify_body(
            self._item(""),
            "INCONCLUSIVE",
            self.mod.parse_replay_text("超时"),
            "sample",
        )
        self.assertFalse(inconclusive_body["verified"])


if __name__ == "__main__":
    unittest.main()
