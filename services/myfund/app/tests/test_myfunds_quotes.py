# -*- coding: utf-8 -*-
"""myfunds_quotes：估值口径与净值口径分列，离线 mock 上游。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as _db:
    _db_path = _db.name
_prev_db_path = os.environ.get("DB_PATH")
os.environ["DB_PATH"] = _db_path
os.environ["MYFUND_AGIM_ENABLED"] = "0"


def setUpModule():
    os.environ["DB_PATH"] = _db_path
    os.environ["MYFUND_AGIM_ENABLED"] = "0"


def tearDownModule():
    if _prev_db_path is None:
        os.environ.pop("DB_PATH", None)
    else:
        os.environ["DB_PATH"] = _prev_db_path


from app.agent_tools import (  # noqa: E402
    TOOL_REGISTRY,
    _myfunds_quote_item,
    invoke_tool,
)
from app.db import get_conn, init_db  # noqa: E402


def _row_id(row) -> int:
    return int(row["id"])


class MyfundsQuotesTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.uid = cls._ensure_user("myfunds_quotes_owner")
        cls.other_uid = cls._ensure_user("myfunds_quotes_other")

    @classmethod
    def _ensure_user(cls, username: str) -> int:
        with get_conn() as conn:
            row = conn.execute(
                "SELECT id FROM user WHERE username = ?", (username,)
            ).fetchone()
            if row is not None:
                return _row_id(row)
            conn.execute(
                "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                (username, "x"),
            )
            row = conn.execute(
                "SELECT id FROM user WHERE username = ?", (username,)
            ).fetchone()
        return _row_id(row)

    def setUp(self):
        with get_conn() as conn:
            conn.execute(
                "DELETE FROM holdings WHERE user_id IN (?, ?)",
                (self.uid, self.other_uid),
            )
            conn.execute(
                "INSERT INTO holdings ("
                "user_id, asset_type, gold_sub_type, symbol, name, market, "
                "currency, quantity, cost_price, cost_amount, buy_date, "
                "account, note, status"
                ") VALUES (?, 'stock', NULL, '600519', '贵州茅台', 'CN', 'CNY', "
                "'2', '1000', '2000', '2026-01-01', '华泰', '不该出现', 'active')",
                (self.uid,),
            )
            conn.execute(
                "INSERT INTO holdings ("
                "user_id, asset_type, gold_sub_type, symbol, name, market, "
                "currency, quantity, cost_price, cost_amount, buy_date, "
                "account, note, status"
                ") VALUES (?, 'fund', NULL, '000001', '华夏成长混合', 'CN', 'CNY', "
                "'100', '1.5', '150.5', '2026-01-01', '支付宝', NULL, 'active')",
                (self.uid,),
            )
            conn.execute(
                "INSERT INTO holdings ("
                "user_id, asset_type, gold_sub_type, symbol, name, market, "
                "currency, quantity, cost_price, cost_amount, buy_date, "
                "account, note, status"
                ") VALUES (?, 'us', NULL, 'AAPL', 'Apple', 'US', 'USD', "
                "'5', '180', '900', '2026-01-01', 'IB', NULL, 'active')",
                (self.uid,),
            )
            conn.execute(
                "INSERT INTO holdings ("
                "user_id, asset_type, gold_sub_type, symbol, name, market, "
                "currency, quantity, cost_price, cost_amount, buy_date, "
                "account, note, status"
                ") VALUES (?, 'stock', NULL, '000002', '别人的股票', 'CN', 'CNY', "
                "'1', '10', '10', '2026-01-01', NULL, NULL, 'active')",
                (self.other_uid,),
            )

    def _quotes_payload(self):
        return {
            "items": {
                "600519": {
                    "price": "1500",
                    "prev_close": "1490",
                    "change_pct": "0.671141",
                    "quote_time": "2026-09-12 10:00:00",
                    "source": "mock",
                },
                "000001": {
                    "price": "1.2",
                    "prev_close": "1.18",
                    "change_pct": "1.694915",
                    "nav_date": "2026-09-09",
                    "estimate_nav": "1.21",
                    "estimate_change_pct": "0.85",
                    "estimate_time": "2026-09-12T10:00:00+08:00",
                    "source": "mock",
                },
                "AAPL": {
                    "price": "200",
                    "prev_close": "198",
                    "change_pct": "1.010101",
                    "quote_time": "2026-09-12 10:00:00",
                    "source": "mock",
                },
                "000002": {
                    "price": "12",
                    "prev_close": "11",
                    "change_pct": "9.09",
                    "source": "leak",
                },
            }
        }

    def _fx_payload(self):
        return {"USDCNY": "7.2", "HKDCNY": "0.92", "source": "mock"}

    async def _invoke(self, args=None, user_id=None, **kwargs):
        async def fake_quotes(**_kw):
            return self._quotes_payload()

        async def fake_fx(**_kw):
            return self._fx_payload()

        with patch("app.holdings.list_holding_quotes", new=fake_quotes), patch(
            "app.holdings.get_holding_fx", new=fake_fx
        ):
            text = await invoke_tool(
                "myfunds_quotes",
                args or {},
                context={"user_id": self.uid if user_id is None else user_id},
                **kwargs,
            )
        return json.loads(text)

    async def test_registry_description_splits_estimate_and_nav(self):
        spec = TOOL_REGISTRY["myfunds_quotes"]
        self.assertIn("用户持仓数据", spec.description)
        self.assertIn("estimate_nav", spec.description)
        self.assertIn("today_pnl_estimate", spec.description)
        self.assertIn("nav", spec.description)
        self.assertIn("today_pnl_nav", spec.description)
        self.assertIn("估值", spec.description)
        self.assertIn("净值", spec.description)
        self.assertEqual(spec.access, "read")
        self.assertEqual(spec.credential_scope, "user")

    async def test_fund_and_stock_fields_are_not_mixed(self):
        body = await self._invoke()
        self.assertTrue(body.get("ok"), body)
        self.assertEqual(body.get("user_id"), self.uid)
        by_symbol = {it["symbol"]: it for it in body.get("items") or []}
        self.assertNotIn("000002", by_symbol)

        fund = by_symbol["000001"]
        self.assertEqual(fund["nav"], 1.2)
        self.assertEqual(fund["nav_date"], "2026-09-09")
        self.assertEqual(fund["prev_nav"], 1.18)
        self.assertEqual(fund["estimate_nav"], 1.21)
        self.assertAlmostEqual(fund["today_pnl_nav"], 2.0)
        self.assertAlmostEqual(fund["today_pnl_estimate"], 3.0)
        self.assertNotEqual(fund["today_pnl_nav"], fund["today_pnl_estimate"])
        self.assertNotIn("price", fund)
        self.assertNotIn("today_pnl", fund)
        self.assertNotIn("note", fund)

        stock = by_symbol["600519"]
        self.assertEqual(stock["price"], 1500)
        self.assertEqual(stock["prev_close"], 1490)
        self.assertAlmostEqual(stock["today_pnl"], 20)
        self.assertNotIn("nav", stock)
        self.assertNotIn("estimate_nav", stock)
        self.assertNotIn("today_pnl_nav", stock)
        self.assertNotIn("today_pnl_estimate", stock)
        self.assertNotIn("note", stock)

        summary = body.get("summary") or {}
        self.assertEqual(summary.get("basis"), "market")
        self.assertAlmostEqual(summary["today_pnl_cny"], 92)
        self.assertAlmostEqual(summary["today_pnl_estimate_cny"], 3.0)
        self.assertNotEqual(summary["today_pnl_cny"], summary["today_pnl_estimate_cny"])
        guide = body.get("field_guide") or {}
        self.assertIn("0.2 = 20%", guide.get("summary_pnl_rate", ""))

    async def test_context_overrides_spoofed_user_id(self):
        body = json.loads(
            await self._call_raw({"user_id": self.other_uid}, context_user=self.uid)
        )
        symbols = {it["symbol"] for it in body.get("items") or []}
        self.assertIn("600519", symbols)
        self.assertNotIn("000002", symbols)
        self.assertEqual(body.get("user_id"), self.uid)

    async def _call_raw(self, args, context_user):
        async def fake_quotes(**_kw):
            return self._quotes_payload()

        async def fake_fx(**_kw):
            return self._fx_payload()

        with patch("app.holdings.list_holding_quotes", new=fake_quotes), patch(
            "app.holdings.get_holding_fx", new=fake_fx
        ):
            return await invoke_tool(
                "myfunds_quotes",
                args,
                context={"user_id": context_user},
            )

    async def test_missing_user_context(self):
        text = await invoke_tool("myfunds_quotes", {"only_funds": True})
        body = json.loads(text)
        self.assertEqual(body.get("error"), "缺少用户上下文")

    async def test_only_funds_excludes_equities(self):
        body = await self._invoke({"only_funds": True})
        symbols = {it["symbol"] for it in body.get("items") or []}
        self.assertEqual(symbols, {"000001"})
        self.assertTrue(body.get("only_funds"))

    def test_quote_item_helper_does_not_bleed_fields(self):
        fund = _myfunds_quote_item(
            {
                "id": 1,
                "symbol": "000001",
                "name": "华夏成长混合",
                "asset_type": "fund",
                "quantity": "10",
                "cost_amount": "12",
                "cost_price": "1.2",
                "buy_date": "2026-01-01",
                "currency": "CNY",
            },
            {
                "price": "1.3",
                "prev_close": "1.2",
                "change_pct": "8.33",
                "nav_date": "2026-09-09",
                "estimate_nav": "1.31",
                "estimate_change_pct": "1.1",
            },
        )
        self.assertIn("nav", fund)
        self.assertIn("today_pnl_nav", fund)
        self.assertIn("estimate_nav", fund)
        self.assertIn("today_pnl_estimate", fund)
        self.assertNotIn("price", fund)
        self.assertNotEqual(fund["today_pnl_nav"], fund["today_pnl_estimate"])

        gold = _myfunds_quote_item(
            {
                "id": 2,
                "symbol": "AU9999",
                "asset_type": "gold",
                "quantity": "2",
                "cost_amount": "1000",
                "buy_date": "2026-01-01",
                "currency": "CNY",
            },
            {"price": "520", "prev_close": "500", "change_pct": "4"},
        )
        self.assertIn("price", gold)
        self.assertNotIn("estimate_nav", gold)
        self.assertNotIn("nav", gold)


if __name__ == "__main__":
    unittest.main()
