# -*- coding: utf-8 -*-
"""Deterministic user scope resolution and chat-boundary injection tests."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock, patch

from app.agent_runtime import AgentResult
from app.chat import _run_chat_agent_job
from app.jobs import JobHandle
from app.scope_resolution import (
    ScopeRequest,
    resolve_scope,
    resolve_scope_from_message,
)


class _ScopeDatabaseMixin:
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="scope-resolution-")
        self.db_path = Path(self._tmp.name) / "scope.db"
        conn = sqlite3.connect(self.db_path)
        conn.executescript(
            """
            CREATE TABLE watchlist_group (
                id INTEGER PRIMARY KEY,
                user_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                is_default INTEGER NOT NULL DEFAULT 0,
                sort INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE watchlist_item (
                id INTEGER PRIMARY KEY,
                user_id INTEGER NOT NULL,
                type TEXT NOT NULL,
                symbol TEXT NOT NULL,
                name TEXT NOT NULL DEFAULT '',
                market TEXT,
                exchange TEXT,
                group_id INTEGER
            );
            CREATE TABLE portfolio (
                id INTEGER PRIMARY KEY,
                user_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                status TEXT NOT NULL,
                current_snapshot_id INTEGER
            );
            CREATE TABLE portfolio_snapshot (
                id INTEGER PRIMARY KEY,
                portfolio_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                as_of TEXT NOT NULL,
                source TEXT NOT NULL,
                positions_json TEXT NOT NULL
            );
            """
        )
        conn.executemany(
            "INSERT INTO watchlist_group (id, user_id, name, is_default, sort) "
            "VALUES (?, ?, ?, ?, ?)",
            [
                (1, 7, "默认", 1, 0),
                (2, 7, "稳健成长", 0, 1),
                (3, 99, "别人的组", 1, 0),
            ],
        )
        conn.executemany(
            "INSERT INTO watchlist_item "
            "(id, user_id, type, symbol, name, market, exchange, group_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (1, 7, "stock", "600519.SH", "贵州茅台", "CN", "SSE", 1),
                (2, 7, "fund", "000001", "华夏成长", "CN", "OF", 1),
                (3, 7, "fund", "110022", "易方达消费", "CN", "OF", 2),
                (4, 7, "us", "AAPL", "苹果", "US", "NASDAQ", 2),
                (5, 99, "stock", "000001.SZ", "别人的股票", "CN", "SZSE", 3),
            ],
        )
        positions = json.dumps(
            [
                {
                    "symbol": "510300",
                    "asset_type": "fund",
                    "market": "CN",
                    "currency": "CNY",
                    "quantity": "10",
                    "cost_amount": "42.5",
                    "metadata": {"name": "沪深300ETF", "weight": "0.6"},
                }
            ],
            ensure_ascii=False,
        )
        conn.execute(
            "INSERT INTO portfolio (id, user_id, name, status, current_snapshot_id) "
            "VALUES (10, 7, '真实账户', 'active', 20), "
            "(11, 7, '已归档', 'archived', 21), "
            "(12, 99, '别人的账户', 'active', 22)"
        )
        conn.executemany(
            "INSERT INTO portfolio_snapshot "
            "(id, portfolio_id, user_id, as_of, source, positions_json) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [
                (20, 10, 7, "2026-09-08", "broker", positions),
                (21, 11, 7, "2026-09-01", "manual", "[]"),
                (22, 12, 99, "2026-09-08", "broker", positions),
            ],
        )
        conn.commit()
        conn.close()
        self._conn_patch = patch(
            "app.scope_resolution.get_conn", side_effect=self._connection
        )
        self._conn_patch.start()

    def tearDown(self) -> None:
        self._conn_patch.stop()
        self._tmp.cleanup()

    @contextmanager
    def _connection(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()


class ScopeResolutionTests(_ScopeDatabaseMixin, unittest.TestCase):
    def test_full_watchlist_is_user_isolated_and_not_position_data(self):
        scope = resolve_scope(7, ScopeRequest(scope_type="watchlist_all"))

        self.assertEqual(scope["status"], "resolved")
        self.assertEqual(
            {item["symbol"] for item in scope["items"]},
            {"600519.SH", "000001", "110022", "AAPL"},
        )
        self.assertTrue(all(item["source"] == "watchlist" for item in scope["items"]))
        self.assertFalse(scope["semantics"]["has_position_data"])
        self.assertNotIn("别人的组", scope["groups"])

    def test_dynamic_group_name_resolves_only_that_group(self):
        scope = resolve_scope_from_message(7, "请复盘稳健成长这一组")

        self.assertIsNotNone(scope)
        assert scope is not None
        self.assertEqual(scope["scope_type"], "group")
        self.assertEqual(scope["group_name"], "稳健成长")
        self.assertEqual(
            {item["symbol"] for item in scope["items"]}, {"110022", "AAPL"}
        )
        self.assertTrue(all(item["source"] == "group" for item in scope["items"]))

    def test_exclusion_subtracts_from_whole_watchlist_fund_scope(self):
        scope = resolve_scope_from_message(
            7, "分析我的自选基金组合风险，除了易方达消费之外"
        )

        self.assertIsNotNone(scope)
        assert scope is not None
        self.assertEqual([item["symbol"] for item in scope["items"]], ["000001"])
        self.assertEqual(scope["excluded"][0]["matched_count"], 1)
        self.assertEqual(scope["excluded"][0]["items"][0]["symbol"], "110022")

    def test_portfolio_reads_real_current_positions_not_watchlist(self):
        scope = resolve_scope(7, {"scope_type": "portfolio"})

        self.assertEqual([item["symbol"] for item in scope["items"]], ["510300"])
        self.assertEqual(scope["items"][0]["source"], "position")
        self.assertEqual(scope["items"][0]["quantity"], "10")
        self.assertEqual(scope["items"][0]["cost_amount"], "42.5")
        self.assertTrue(scope["semantics"]["has_position_data"])

    def test_empty_scope_returns_explicit_degradation(self):
        scope = resolve_scope(8, {"scope_type": "watchlist_stocks"})

        self.assertEqual(scope["items"], [])
        self.assertTrue(scope["degraded"])
        self.assertEqual(scope["degradation"]["code"], "scope_empty")

    def test_query_failure_returns_explicit_degradation(self):
        conn = sqlite3.connect(self.db_path)
        conn.execute("DROP TABLE watchlist_item")
        conn.commit()
        conn.close()

        scope = resolve_scope(7, {"scope_type": "watchlist_all"})

        self.assertEqual(scope["items"], [])
        self.assertTrue(scope["degraded"])
        self.assertEqual(scope["degradation"]["code"], "scope_query_failed")


class ChatScopeBoundaryTests(_ScopeDatabaseMixin, unittest.IsolatedAsyncioTestCase):
    def _handle(self, name: str) -> JobHandle:
        root = Path(self._tmp.name) / name
        root.mkdir()
        return JobHandle(
            job_id=name,
            log_path=root / "log.txt",
            status_path=root / "status.json",
        )

    async def _capture_prompt(self, message: str, user_id: int) -> str:
        captured: dict[str, str] = {}

        async def fake_single(*args, **kwargs):
            del kwargs
            captured["prompt"] = args[1]
            return AgentResult(
                answer="ok",
                usage={"input_tokens": 1, "output_tokens": 1},
                finish_reason="stop",
            )

        with (
            patch("app.agent_runtime.run_agent", side_effect=fake_single),
            patch("app.automation_runner.charge_llm_result"),
            patch("app.memory.schedule_turn_distill"),
        ):
            outcome = await _run_chat_agent_job(
                self._handle(f"job-{user_id}"),
                message=message,
                symbols=None,
                model="flash",
                persona=None,
                user_id=user_id,
                image_paths=None,
                shadow_request_text=message,
            )
        self.assertEqual(outcome.payload["answer"], "ok")
        return captured["prompt"]

    async def test_watchlist_stock_phrase_injects_resolved_list(self):
        prompt = await self._capture_prompt("看看我的自选股", 7)

        self.assertTrue(prompt.startswith("【用户范围（确定性解析）】"))
        self.assertIn('"scope_type":"watchlist_stocks"', prompt)
        self.assertIn("600519.SH", prompt)
        self.assertIn("AAPL", prompt)
        self.assertNotIn("110022", prompt)

    async def test_empty_watchlist_injects_degradation_material(self):
        prompt = await self._capture_prompt("看看我的自选股", 8)

        self.assertIn('"status":"degraded"', prompt)
        self.assertIn('"code":"scope_empty"', prompt)
        self.assertIn("不得猜测标的", prompt)

    async def test_screen_routing_does_not_resolve_or_inject_scope(self):
        routing = {
            "schema_version": 1,
            "intent": "screen",
            "primary_reason_code": "screen_template_c2_unsupported",
            "terminal": {
                "code": "screen_template_c2_unsupported",
                "message": "该筛选模板数据未齐",
            },
        }
        resolver = Mock(side_effect=AssertionError("screen must skip scope resolver"))
        with patch("app.chat.resolve_scope_from_message", new=resolver):
            outcome = await _run_chat_agent_job(
                self._handle("screen-job"),
                message="从我的自选股筛选现金奶牛",
                symbols=None,
                model="flash",
                persona=None,
                user_id=7,
                image_paths=None,
                routing_decision=routing,
                shadow_request_text="从我的自选股筛选现金奶牛",
            )

        resolver.assert_not_called()
        self.assertEqual(
            outcome.payload["finish_reason"], "screen_template_c2_unsupported"
        )


if __name__ == "__main__":
    unittest.main()
