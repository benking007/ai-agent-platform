"""我的持仓 CRUD 单测。"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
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


from fastapi.testclient import TestClient

from app import config as app_config
from app import holdings as holdings_module
from app.db import get_conn, init_db
from myfund_legacy.main import app

PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc``\x00\x00"
    b"\x00\x04\x00\x01\xf6\x178U\x00\x00\x00\x00IEND\xaeB`\x82"
)


class HoldingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        cls.headers = cls._auth_headers("holdings_owner")
        cls.other_headers = cls._auth_headers("holdings_other")

    @classmethod
    def _auth_headers(cls, username: str) -> dict[str, str]:
        response = cls.client.post(
            "/api/auth/register",
            json={"username": username, "password": "pass1234"},
        )
        if response.status_code >= 400:
            response = cls.client.post(
                "/api/auth/login",
                json={"username": username, "password": "pass1234"},
            )
        return {"Authorization": f"Bearer {response.json()['token']}"}

    def setUp(self):
        with get_conn() as conn:
            conn.execute("DELETE FROM holdings")
        holdings_module._FX_CACHE.update({"expires_at": 0.0, "value": None})
        holdings_module._SGE_QUOTE_CACHE.update({"expires_at": 0.0, "value": None})
        holdings_module._AUTD_QUOTE_CACHE.update({"expires_at": 0.0, "value": None})
        holdings_module._ESTIMATE_REFRESH_INFLIGHT.clear()

    def _create(self, payload: dict, headers: dict[str, str] | None = None):
        return self.client.post(
            "/api/holdings",
            json=payload,
            headers=headers or self.headers,
        )

    def test_create_fills_cost_amount_and_cost_price(self):
        price_only = self._create(
            {
                "asset_type": "stock",
                "symbol": "600519",
                "name": "贵州茅台",
                "quantity": "2.5",
                "cost_price": "12.4",
            }
        )
        self.assertEqual(price_only.status_code, 201, price_only.text)
        self.assertEqual(price_only.json()["cost_amount"], "31")
        self.assertEqual(price_only.json()["cost_price"], "12.4")

        amount_only = self._create(
            {
                "asset_type": "fund",
                "symbol": "000001",
                "quantity": "4",
                "cost_amount": "10",
            }
        )
        self.assertEqual(amount_only.status_code, 201, amount_only.text)
        self.assertEqual(amount_only.json()["cost_price"], "2.5")
        self.assertEqual(amount_only.json()["cost_amount"], "10")

    def test_validation_errors_are_400(self):
        cases = (
            {
                "asset_type": "crypto",
                "symbol": "BTC",
                "quantity": "1",
                "cost_price": "1",
            },
            {
                "asset_type": "gold",
                "symbol": "AU9999",
                "quantity": "1",
                "cost_price": "500",
            },
            {
                "asset_type": "stock",
                "symbol": "ZERO",
                "quantity": "0",
                "cost_price": "1",
            },
            {
                "asset_type": "stock",
                "symbol": "NEGATIVE",
                "quantity": "-1",
                "cost_price": "1",
            },
            {
                "asset_type": "stock",
                "symbol": "NO_COST",
                "quantity": "1",
            },
            {
                "asset_type": "stock",
                "symbol": "BAD_COST",
                "quantity": "1",
                "cost_amount": "not-a-number",
            },
        )
        for payload in cases:
            with self.subTest(payload=payload):
                response = self._create(payload)
                self.assertEqual(response.status_code, 400, response.text)

    def test_duplicate_asset_returns_409(self):
        payload = {
            "asset_type": "gold",
            "gold_sub_type": "physical",
            "symbol": "AU9999",
            "quantity": "1",
            "cost_amount": "500",
        }
        self.assertEqual(self._create(payload).status_code, 201)
        duplicate = self._create(payload)
        self.assertEqual(duplicate.status_code, 409, duplicate.text)

    def test_users_are_isolated_and_foreign_writes_are_hidden(self):
        created = self._create(
            {
                "asset_type": "us",
                "symbol": "AAPL",
                "quantity": "3",
                "cost_price": "200",
            }
        )
        holding_id = created.json()["id"]

        other_list = self.client.get(
            "/api/holdings",
            headers=self.other_headers,
        )
        self.assertEqual(other_list.status_code, 200, other_list.text)
        self.assertEqual(other_list.json(), {"items": []})

        foreign_update = self.client.put(
            f"/api/holdings/{holding_id}",
            json={"quantity": "4"},
            headers=self.other_headers,
        )
        self.assertEqual(foreign_update.status_code, 404, foreign_update.text)
        foreign_delete = self.client.delete(
            f"/api/holdings/{holding_id}",
            headers=self.other_headers,
        )
        self.assertEqual(foreign_delete.status_code, 404, foreign_delete.text)

    def test_update_recalculates_costs(self):
        created = self._create(
            {
                "asset_type": "hk",
                "symbol": "00700",
                "quantity": "2",
                "cost_price": "10",
            }
        )
        holding_id = created.json()["id"]

        price_update = self.client.put(
            f"/api/holdings/{holding_id}",
            json={"quantity": "3", "cost_price": "12", "note": "核心持仓"},
            headers=self.headers,
        )
        self.assertEqual(price_update.status_code, 200, price_update.text)
        self.assertEqual(price_update.json()["cost_amount"], "36")
        self.assertEqual(price_update.json()["note"], "核心持仓")

        amount_update = self.client.put(
            f"/api/holdings/{holding_id}",
            json={"cost_amount": "48"},
            headers=self.headers,
        )
        self.assertEqual(amount_update.status_code, 200, amount_update.text)
        self.assertEqual(amount_update.json()["cost_price"], "16")

        quantity_update = self.client.put(
            f"/api/holdings/{holding_id}",
            json={"quantity": "4"},
            headers=self.headers,
        )
        self.assertEqual(quantity_update.status_code, 200, quantity_update.text)
        self.assertEqual(quantity_update.json()["cost_amount"], "64")

    def test_delete_holding(self):
        created = self._create(
            {
                "asset_type": "fund",
                "symbol": "DELETE_ME",
                "quantity": "1",
                "cost_amount": "10",
            }
        )
        holding_id = created.json()["id"]
        deleted = self.client.delete(
            f"/api/holdings/{holding_id}",
            headers=self.headers,
        )
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertEqual(deleted.json(), {"deleted": holding_id})
        listed = self.client.get("/api/holdings", headers=self.headers)
        self.assertEqual(listed.json(), {"items": []})

    def test_quotes_returns_active_equities_and_tolerates_missing_fields(self):
        for payload in (
            {
                "asset_type": "stock",
                "symbol": "600519",
                "name": "贵州茅台",
                "quantity": "2",
                "cost_price": "1000",
            },
            {
                "asset_type": "hk",
                "symbol": "00700",
                "name": "腾讯控股",
                "market": "HK",
                "currency": "HKD",
                "quantity": "3",
                "cost_price": "300",
            },
            {
                "asset_type": "us",
                "symbol": "AAPL",
                "name": "Apple",
                "market": "US",
                "currency": "USD",
                "quantity": "1",
                "cost_price": "180",
            },
            {
                "asset_type": "fund",
                "symbol": "000001",
                "quantity": "10",
                "cost_price": "1",
            },
        ):
            self.assertEqual(self._create(payload).status_code, 201)

        calls = []

        async def fake_fetch(symbols):
            calls.append(list(symbols))
            return {
                "sh600519": {
                    "last": 1500.25,
                    "prev_close": 1490,
                    "change_percent": 0.6879,
                    "time": "2026-09-10T10:00:01+08:00",
                },
                "hk00700": {"last": 612.0},
                # AAPL 模拟单个标的无返回；该项应缺省，不能拖垮整批响应。
            }

        async def empty_fund_snaps(codes):
            return {}

        async def empty_estimates(codes, generate=True):
            return {}

        with patch.object(
            holdings_module, "fetch_realtime_map", new=fake_fetch
        ), patch.object(
            holdings_module, "fetch_live_nav_snapshots", new=empty_fund_snaps
        ), patch.object(
            holdings_module, "_fetch_fund_estimates", new=empty_estimates
        ):
            response = self.client.get(
                "/api/holdings/quotes", headers=self.headers
            )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(len(calls), 1)
        self.assertLessEqual(len(calls[0]), 100)
        body = response.json()["items"]
        self.assertEqual(set(body), {"600519", "00700"})
        self.assertEqual(
            body["600519"],
            {
                "price": "1500.25",
                "prev_close": "1490",
                "change_pct": "0.6879",
                "quote_time": "2026-09-10T10:00:01+08:00",
                "source": "qt.gtimg.cn",
            },
        )
        self.assertEqual(body["00700"]["price"], "612")
        self.assertIsNone(body["00700"]["prev_close"])
        self.assertIsNone(body["00700"]["change_pct"])
        self.assertNotIn("AAPL", body)
        self.assertNotIn("000001", body)

        async def fake_fund_snaps(codes):
            calls.append(["fund", *list(codes)])
            return {
                "000001": {
                    "nav": 1.2345,
                    "unit_nav": 1.2345,
                    "nav_date": "2026-09-09",
                    "change_pct": 0.41,
                    "previous_nav": 1.2295,
                    "nav_source": "ifund",
                    "accum_nav": 2.5,
                    "previous_accum": 2.48,
                }
            }

        with patch.object(
            holdings_module, "fetch_realtime_map", new=fake_fetch
        ), patch.object(
            holdings_module, "fetch_live_nav_snapshots", new=fake_fund_snaps
        ), patch.object(
            holdings_module, "_fetch_fund_estimates", new=empty_estimates
        ):
            with_funds = self.client.get(
                "/api/holdings/quotes", headers=self.headers
            )
            stocks_only = self.client.get(
                "/api/holdings/quotes?include_funds=false",
                headers=self.headers,
            )

        self.assertEqual(with_funds.status_code, 200, with_funds.text)
        fund_body = with_funds.json()["items"]
        self.assertEqual(
            fund_body["000001"],
            {
                "price": "1.2345",
                "prev_close": "1.2295",
                "accum_nav": "2.5",
                "previous_accum": "2.48",
                "nav_date": "2026-09-09",
                "change_pct": "0.41",
                "quote_time": "2026-09-09",
                "source": "ifund",
                "estimate_nav": None,
                "estimate_change_pct": None,
                "estimate_time": None,
                "estimate_disclaimer": None,
            },
        )
        self.assertEqual(set(stocks_only.json()["items"]), {"600519", "00700"})
        self.assertNotIn("000001", stocks_only.json()["items"])

    def test_quotes_batches_at_most_one_hundred_symbols(self):
        with get_conn() as conn:
            user_id = conn.execute(
                "SELECT id FROM user WHERE username = ?", ("holdings_owner",)
            ).fetchone()["id"]
            conn.executemany(
                "INSERT INTO holdings "
                "(user_id, asset_type, symbol, name, market, currency, quantity, "
                "cost_price, cost_amount) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        user_id,
                        "stock",
                        f"{index:06d}",
                        "",
                        "CN",
                        "CNY",
                        "1",
                        "1",
                        "1",
                    )
                    for index in range(205)
                ],
            )

        calls = []

        async def fake_fetch(symbols):
            calls.append(list(symbols))
            return {}

        with patch.object(
            holdings_module, "fetch_realtime_map", new=fake_fetch
        ):
            response = self.client.get(
                "/api/holdings/quotes", headers=self.headers
            )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual([len(batch) for batch in calls], [100, 100, 5])

    def test_create_allows_null_quantity_with_cost_amount(self):
        created = self._create(
            {
                "asset_type": "stock",
                "symbol": "601318",
                "name": "中国平安",
                "cost_amount": "1800",
            }
        )
        self.assertEqual(created.status_code, 201, created.text)
        body = created.json()
        self.assertIsNone(body["quantity"])
        self.assertIsNone(body["cost_price"])
        self.assertEqual(body["cost_amount"], "1800")

        filled = self.client.put(
            f"/api/holdings/{body['id']}",
            json={"quantity": "10"},
            headers=self.headers,
        )
        self.assertEqual(filled.status_code, 200, filled.text)
        self.assertEqual(filled.json()["quantity"], "10")
        self.assertEqual(filled.json()["cost_price"], "180")
        self.assertEqual(filled.json()["cost_amount"], "1800")

    def test_null_quantity_requires_cost_amount(self):
        response = self._create(
            {
                "asset_type": "fund",
                "symbol": "161725",
                "name": "招商中证白酒",
            }
        )
        self.assertEqual(response.status_code, 400, response.text)

    def test_quotes_fund_failure_does_not_break_equities(self):
        self.assertEqual(
            self._create(
                {
                    "asset_type": "stock",
                    "symbol": "600519",
                    "quantity": "1",
                    "cost_price": "1000",
                }
            ).status_code,
            201,
        )
        self.assertEqual(
            self._create(
                {
                    "asset_type": "fund",
                    "symbol": "BADFUND",
                    "quantity": "10",
                    "cost_amount": "10",
                }
            ).status_code,
            201,
        )
        self.assertEqual(
            self._create(
                {
                    "asset_type": "fund",
                    "symbol": "000001",
                    "quantity": "8",
                    "cost_amount": "10",
                }
            ).status_code,
            201,
        )

        async def fake_fetch(symbols):
            return {"sh600519": {"last": 1500, "prev_close": 1490}}

        async def fake_fund_snaps(codes):
            out = {}
            for code in codes:
                if str(code) == "000001":
                    out["000001"] = {
                        "nav": 1.1,
                        "unit_nav": 1.1,
                        "nav_date": "2026-09-08",
                        "nav_source": "ifund",
                    }
            return out

        async def empty_estimates(codes, generate=True):
            return {}

        with patch.object(
            holdings_module, "fetch_realtime_map", new=fake_fetch
        ), patch.object(
            holdings_module, "fetch_live_nav_snapshots", new=fake_fund_snaps
        ), patch.object(
            holdings_module, "_fetch_fund_estimates", new=empty_estimates
        ):
            response = self.client.get("/api/holdings/quotes", headers=self.headers)

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()["items"]
        self.assertEqual(body["600519"]["price"], "1500")
        self.assertEqual(body["000001"]["price"], "1.1")
        self.assertEqual(body["000001"]["nav_date"], "2026-09-08")
        self.assertIsNone(body["000001"]["prev_close"])
        self.assertIsNone(body["000001"]["estimate_nav"])
        self.assertNotIn("BADFUND", body)

        async def boom_funds(codes):
            raise RuntimeError("ifund down")

        with patch.object(
            holdings_module, "fetch_realtime_map", new=fake_fetch
        ), patch.object(
            holdings_module, "fetch_live_nav_snapshots", new=boom_funds
        ), patch.object(
            holdings_module, "_fetch_fund_estimates", new=empty_estimates
        ):
            degraded = self.client.get("/api/holdings/quotes", headers=self.headers)
        self.assertEqual(degraded.status_code, 200, degraded.text)
        self.assertIn("600519", degraded.json()["items"])
        self.assertNotIn("000001", degraded.json()["items"])

    def test_quotes_fund_estimate_fields_are_injected(self):
        self.assertEqual(
            self._create(
                {
                    "asset_type": "stock",
                    "symbol": "600519",
                    "quantity": "1",
                    "cost_price": "1000",
                }
            ).status_code,
            201,
        )
        self.assertEqual(
            self._create(
                {
                    "asset_type": "fund",
                    "symbol": "000001",
                    "quantity": "10",
                    "cost_price": "1",
                }
            ).status_code,
            201,
        )
        self.assertEqual(
            self._create(
                {
                    "asset_type": "fund",
                    "symbol": "000002",
                    "quantity": "8",
                    "cost_price": "1",
                }
            ).status_code,
            201,
        )

        async def fake_fetch(symbols):
            return {"sh600519": {"last": 1500, "prev_close": 1490}}

        async def fake_fund_snaps(codes):
            return {
                "000001": {
                    "nav": 1.2,
                    "unit_nav": 1.2,
                    "nav_date": "2026-09-09",
                    "previous_nav": 1.18,
                    "nav_source": "ifund",
                },
                "000002": {
                    "nav": 2.0,
                    "unit_nav": 2.0,
                    "nav_date": "2026-09-09",
                    "previous_nav": 1.99,
                    "nav_source": "ifund",
                },
            }

        async def fake_estimates(codes, generate=True):
            return {
                "000001": {
                    "est_nav": "1.21",
                    "est_change_pct": "0.85",
                    "est_time": "2026-09-10T10:00:00+08:00",
                    "disclaimer": "净值估算仅供参考，实际涨跌幅以基金公司公布为准，不构成投资建议",
                },
                "000002": {
                    "est_nav": None,
                    "est_change_pct": None,
                    "est_time": None,
                },
            }

        with patch.object(
            holdings_module, "fetch_realtime_map", new=fake_fetch
        ), patch.object(
            holdings_module, "fetch_live_nav_snapshots", new=fake_fund_snaps
        ), patch.object(
            holdings_module, "_fetch_fund_estimates", new=fake_estimates
        ):
            response = self.client.get("/api/holdings/quotes", headers=self.headers)

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()["items"]
        self.assertEqual(body["000001"]["estimate_nav"], "1.21")
        self.assertEqual(body["000001"]["estimate_change_pct"], "0.85")
        self.assertEqual(body["000001"]["estimate_time"], "2026-09-10T10:00:00+08:00")
        self.assertEqual(
            body["000001"]["estimate_disclaimer"],
            "净值估算仅供参考，实际涨跌幅以基金公司公布为准，不构成投资建议",
        )
        self.assertIsNone(body["000002"]["estimate_nav"])
        self.assertIsNone(body["000002"]["estimate_change_pct"])
        self.assertIsNone(body["000002"]["estimate_time"])
        self.assertNotIn("estimate_nav", body["600519"])
        self.assertNotIn("estimate_change_pct", body["600519"])
        self.assertNotIn("estimate_time", body["600519"])
        self.assertNotIn("estimate_disclaimer", body["600519"])

    def test_quotes_generate_estimates_zero_does_not_call_estimate(self):
        self.assertEqual(
            self._create(
                {
                    "asset_type": "fund",
                    "symbol": "000001",
                    "quantity": "10",
                    "cost_price": "1",
                }
            ).status_code,
            201,
        )
        self.assertEqual(
            self._create(
                {
                    "asset_type": "fund",
                    "symbol": "000002",
                    "quantity": "8",
                    "cost_price": "1",
                }
            ).status_code,
            201,
        )
        estimate_calls = []

        async def fake_fetch(symbols):
            return {}

        async def fake_fund_snaps(codes):
            return {
                "000001": {
                    "nav": 1.2,
                    "unit_nav": 1.2,
                    "nav_date": "2026-09-09",
                    "previous_nav": 1.18,
                    "nav_source": "ifund",
                },
                "000002": {
                    "nav": 2.0,
                    "unit_nav": 2.0,
                    "nav_date": "2026-09-09",
                    "previous_nav": 1.99,
                    "nav_source": "ifund",
                },
            }

        def fake_cache(codes):
            return {
                "000001": {
                    "est_nav": 1.21,
                    "est_change_pct": 0.85,
                    "est_time": "2026-09-10T10:00:00+08:00",
                }
            }

        async def boom_estimate(code, write_cache=False, **_kwargs):
            estimate_calls.append({"code": code, "write_cache": write_cache})
            raise AssertionError("estimate() should not run when generate_estimates=0")

        with patch.object(
            holdings_module, "fetch_realtime_map", new=fake_fetch
        ), patch.object(
            holdings_module, "fetch_live_nav_snapshots", new=fake_fund_snaps
        ), patch.object(
            holdings_module, "read_estimate_cache_many", new=fake_cache
        ), patch.object(
            holdings_module, "estimate", new=boom_estimate
        ):
            response = self.client.get(
                "/api/holdings/quotes?generate_estimates=0",
                headers=self.headers,
            )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(estimate_calls, [])
        body = response.json()["items"]
        self.assertEqual(body["000001"]["estimate_nav"], "1.21")
        self.assertEqual(body["000001"]["estimate_change_pct"], "0.85")
        self.assertEqual(body["000001"]["estimate_time"], "2026-09-10T10:00:00+08:00")
        self.assertIsNone(body["000002"]["estimate_nav"])
        self.assertIsNone(body["000002"]["estimate_change_pct"])
        self.assertIsNone(body["000002"]["estimate_time"])

    def test_quotes_generate_estimates_default_calls_estimate_on_cache_miss(self):
        self.assertEqual(
            self._create(
                {
                    "asset_type": "fund",
                    "symbol": "000001",
                    "quantity": "10",
                    "cost_price": "1",
                }
            ).status_code,
            201,
        )
        estimate_calls = []

        async def fake_fetch(symbols):
            return {}

        async def fake_fund_snaps(codes):
            return {
                "000001": {
                    "nav": 1.2,
                    "unit_nav": 1.2,
                    "nav_date": "2026-09-09",
                    "previous_nav": 1.18,
                    "nav_source": "ifund",
                }
            }

        def empty_cache(codes):
            return {}

        async def fake_estimate(code, write_cache=False, **_kwargs):
            estimate_calls.append({"code": code, "write_cache": write_cache})
            return {
                "est_nav": 1.33,
                "est_change_pct": 1.2,
                "est_time": "2026-09-10T10:01:00+08:00",
            }

        with patch.object(
            holdings_module, "fetch_realtime_map", new=fake_fetch
        ), patch.object(
            holdings_module, "fetch_live_nav_snapshots", new=fake_fund_snaps
        ), patch.object(
            holdings_module, "read_estimate_cache_many", new=empty_cache
        ), patch.object(
            holdings_module, "estimate", new=fake_estimate
        ):
            default_resp = self.client.get(
                "/api/holdings/quotes", headers=self.headers
            )
            explicit_resp = self.client.get(
                "/api/holdings/quotes?generate_estimates=1",
                headers=self.headers,
            )

        self.assertEqual(default_resp.status_code, 200, default_resp.text)
        self.assertEqual(explicit_resp.status_code, 200, explicit_resp.text)
        self.assertEqual(
            estimate_calls,
            [
                {"code": "000001", "write_cache": True},
                {"code": "000001", "write_cache": True},
            ],
        )
        default_body = default_resp.json()["items"]
        explicit_body = explicit_resp.json()["items"]
        self.assertEqual(default_body["000001"]["estimate_nav"], "1.33")
        self.assertEqual(default_body["000001"]["estimate_change_pct"], "1.2")
        self.assertEqual(explicit_body["000001"]["estimate_nav"], "1.33")
        self.assertEqual(explicit_body["000001"]["estimate_change_pct"], "1.2")

    def test_quotes_only_funds_skips_equity_and_gold(self):
        for payload in (
            {
                "asset_type": "stock",
                "symbol": "600519",
                "quantity": "1",
                "cost_price": "1000",
            },
            {
                "asset_type": "fund",
                "symbol": "000001",
                "quantity": "10",
                "cost_price": "1",
            },
            {
                "asset_type": "gold",
                "gold_sub_type": "physical",
                "symbol": "AU9999",
                "quantity": "1",
                "cost_amount": "800",
            },
            {
                "asset_type": "gold",
                "gold_sub_type": "accumulated",
                "symbol": "ICBC",
                "bank_code": "ICBC",
                "quantity": "2",
                "cost_amount": "1600",
            },
        ):
            self.assertEqual(self._create(payload).status_code, 201)

        realtime_calls = []
        sge_calls = []
        autd_calls = []

        async def boom_fetch(symbols):
            realtime_calls.append(list(symbols))
            raise AssertionError("only_funds 不应调用 fetch_realtime_map")

        async def boom_sge():
            sge_calls.append(1)
            raise AssertionError("only_funds 不应调用 _fetch_sge_quote")

        async def boom_autd():
            autd_calls.append(1)
            raise AssertionError("only_funds 不应调用 _fetch_autd_quote")

        async def fake_fund_snaps(codes):
            return {
                "000001": {
                    "nav": 1.2,
                    "unit_nav": 1.2,
                    "nav_date": "2026-09-09",
                    "previous_nav": 1.18,
                    "nav_source": "ifund",
                }
            }

        async def empty_estimates(codes, generate=True):
            return {}

        with patch.object(
            holdings_module, "fetch_realtime_map", new=boom_fetch
        ), patch.object(
            holdings_module, "_fetch_sge_quote", new=boom_sge
        ), patch.object(
            holdings_module, "_fetch_autd_quote", new=boom_autd
        ), patch.object(
            holdings_module, "fetch_live_nav_snapshots", new=fake_fund_snaps
        ), patch.object(
            holdings_module, "_fetch_fund_estimates", new=empty_estimates
        ):
            response = self.client.get(
                "/api/holdings/quotes?only_funds=true",
                headers=self.headers,
            )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(set(response.json()["items"]), {"000001"})
        self.assertEqual(realtime_calls, [])
        self.assertEqual(sge_calls, [])
        self.assertEqual(autd_calls, [])

        async def fake_fetch(symbols):
            realtime_calls.append(list(symbols))
            return {"sh600519": {"last": 1500, "prev_close": 1490}}

        async def fake_sge():
            sge_calls.append(1)
            return {
                "price": "801",
                "prev_close": "800",
                "change_pct": "0.12",
                "quote_time": "2026-09-10 10:00:05",
                "source": "sge",
            }

        async def fake_autd():
            autd_calls.append(1)
            return {
                "price": "790",
                "prev_close": "788",
                "change_pct": "0.25",
                "quote_time": "2026-09-10 10:00:06",
                "source": "autd",
            }

        with patch.object(
            holdings_module, "fetch_realtime_map", new=fake_fetch
        ), patch.object(
            holdings_module, "_fetch_sge_quote", new=fake_sge
        ), patch.object(
            holdings_module, "_fetch_autd_quote", new=fake_autd
        ), patch.object(
            holdings_module, "fetch_live_nav_snapshots", new=fake_fund_snaps
        ), patch.object(
            holdings_module, "_fetch_fund_estimates", new=empty_estimates
        ):
            default = self.client.get("/api/holdings/quotes", headers=self.headers)

        self.assertEqual(default.status_code, 200, default.text)
        self.assertEqual(
            set(default.json()["items"]),
            {"600519", "000001", "AU9999", "ICBC"},
        )
        self.assertTrue(realtime_calls)
        self.assertTrue(sge_calls)
        self.assertTrue(autd_calls)

    def test_quotes_only_funds_overrides_include_funds_false(self):
        self.assertEqual(
            self._create(
                {
                    "asset_type": "stock",
                    "symbol": "600519",
                    "quantity": "1",
                    "cost_price": "1000",
                }
            ).status_code,
            201,
        )
        self.assertEqual(
            self._create(
                {
                    "asset_type": "fund",
                    "symbol": "000001",
                    "quantity": "10",
                    "cost_price": "1",
                }
            ).status_code,
            201,
        )

        realtime_calls = []

        async def boom_fetch(symbols):
            realtime_calls.append(list(symbols))
            raise AssertionError("only_funds 优先时不应调用 fetch_realtime_map")

        async def fake_fund_snaps(codes):
            return {
                "000001": {
                    "nav": 1.2,
                    "unit_nav": 1.2,
                    "nav_date": "2026-09-09",
                    "previous_nav": 1.18,
                    "nav_source": "ifund",
                }
            }

        async def empty_estimates(codes, generate=True):
            return {}

        with patch.object(
            holdings_module, "fetch_realtime_map", new=boom_fetch
        ), patch.object(
            holdings_module, "fetch_live_nav_snapshots", new=fake_fund_snaps
        ), patch.object(
            holdings_module, "_fetch_fund_estimates", new=empty_estimates
        ):
            response = self.client.get(
                "/api/holdings/quotes?only_funds=true&include_funds=0",
                headers=self.headers,
            )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(set(response.json()["items"]), {"000001"})
        self.assertNotIn("600519", response.json()["items"])
        self.assertEqual(realtime_calls, [])

    def test_fx_success_is_stringified_and_cached(self):
        calls = 0

        async def fake_fx_payload():
            nonlocal calls
            calls += 1
            return {
                "source": "qt.gtimg.cn",
                "fetched_at": "2026-09-10T10:00:02+08:00",
                "items": [
                    {
                        "symbol": "whUSDCNY",
                        "last": 7.1234,
                        "time": "2026-09-10T10:00:01+08:00",
                    },
                    {
                        "symbol": "whHKDCNY",
                        "last": 0.9123,
                        "time": "2026-09-10T10:00:02+08:00",
                    },
                ],
            }

        with patch.object(
            holdings_module, "_fetch_fx_payload", new=fake_fx_payload
        ):
            first = self.client.get("/api/holdings/fx", headers=self.headers)
            second = self.client.get("/api/holdings/fx", headers=self.headers)

        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(calls, 1)
        self.assertEqual(
            first.json(),
            {
                "USDCNY": "7.1234",
                "HKDCNY": "0.9123",
                "ts": "2026-09-10T10:00:02+08:00",
                "source": "qt.gtimg.cn",
            },
        )

    def test_fx_unavailable_returns_nulls_without_500(self):
        async def fake_fx_payload():
            raise RuntimeError("fin-data unavailable")

        with patch.object(
            holdings_module, "_fetch_fx_payload", new=fake_fx_payload
        ):
            response = self.client.get("/api/holdings/fx", headers=self.headers)

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertIsNone(body["USDCNY"])
        self.assertIsNone(body["HKDCNY"])
        self.assertIsInstance(body["ts"], str)
        self.assertEqual(body["source"], "unavailable")

    def test_gold_banks_returns_mvp_list(self):
        response = self.client.get("/api/holdings/gold-banks", headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        banks = response.json()["banks"]
        self.assertTrue(banks)
        codes = [row["code"] for row in banks]
        names = [row["name"] for row in banks]
        self.assertIn("ICBC", codes)
        self.assertTrue(all(isinstance(name, str) and name for name in names))

    def test_gold_implied_last_close_is_rejected(self):
        implied = {
            "current_price": 812.5,
            "last_close": 800,
            "change_percent": 1.56,
            "field_flags": {
                "last_close": {"trusted": False, "status": "implied_from_pct"}
            },
        }
        item = holdings_module._gold_quote_item(implied, {}, source="sge")
        self.assertEqual(item["price"], "812.5")
        self.assertIsNone(item["prev_close"])

        trusted = holdings_module._gold_quote_item(
            {
                **implied,
                "field_flags": {
                    "last_close": {"trusted": True, "status": "source_value"}
                },
            },
            {},
            source="sge",
        )
        self.assertEqual(trusted["prev_close"], "800")

        overlay = holdings_module._gold_quote_item(
            {
                **implied,
                "field_flags": {
                    "last_close": {"trusted": True, "status": "jin.js_overlay"}
                },
            },
            {},
            source="fallback",
        )
        self.assertEqual(overlay["prev_close"], "800")

        settlement = holdings_module._gold_quote_item(
            {**implied, "settlement": 801.2},
            {},
            source="sge",
        )
        self.assertEqual(settlement["prev_close"], "801.2")

    def test_quotes_physical_gold_uses_sge(self):
        self.assertEqual(
            self._create(
                {
                    "asset_type": "gold",
                    "gold_sub_type": "physical",
                    "symbol": "AU9999",
                    "name": "实物金条（AU9999）",
                    "quantity": "10",
                    "cost_amount": "5000",
                }
            ).status_code,
            201,
        )

        async def fake_sge():
            return {
                "price": "812.5",
                "prev_close": "800",
                "change_pct": "1.56",
                "quote_time": "2026-09-10 10:00:01",
                "source": "eastmoney",
            }

        async def boom_autd():
            raise AssertionError("积存金取数不应被调用")

        with patch.object(
            holdings_module, "_fetch_sge_quote", new=fake_sge
        ), patch.object(
            holdings_module, "_fetch_autd_quote", new=boom_autd
        ):
            response = self.client.get("/api/holdings/quotes", headers=self.headers)

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            response.json()["items"]["AU9999"],
            {
                "price": "812.5",
                "prev_close": "800",
                "change_pct": "1.56",
                "quote_time": "2026-09-10 10:00:01",
                "source": "eastmoney",
            },
        )

    def test_quotes_accumulated_gold_uses_autd(self):
        self.assertEqual(
            self._create(
                {
                    "asset_type": "gold",
                    "gold_sub_type": "accumulated",
                    "symbol": "ICBC",
                    "bank_code": "ICBC",
                    "name": "工商银行积存金",
                    "quantity": "8.123",
                    "cost_amount": "4000",
                }
            ).status_code,
            201,
        )

        async def boom_sge():
            raise AssertionError("实物金取数不应被调用")

        async def fake_autd():
            return {
                "price": "780.12",
                "prev_close": None,
                "change_pct": "0.21",
                "quote_time": "2026-09-10 10:00:03",
                "source": "autd",
            }

        with patch.object(
            holdings_module, "_fetch_sge_quote", new=boom_sge
        ), patch.object(
            holdings_module, "_fetch_autd_quote", new=fake_autd
        ):
            response = self.client.get("/api/holdings/quotes", headers=self.headers)

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()["items"]["ICBC"]
        self.assertEqual(body["price"], "780.12")
        self.assertIsNone(body["prev_close"])
        self.assertEqual(body["source"], "autd")

    def test_sge_failure_uses_short_negative_cache(self):
        calls = {"n": 0}

        class BoomClient:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get(self, *args, **kwargs):
                calls["n"] += 1
                raise RuntimeError("sge down")

        with patch("app.holdings.httpx.AsyncClient", return_value=BoomClient()):
            first = asyncio.run(holdings_module._fetch_sge_quote())
            second = asyncio.run(holdings_module._fetch_sge_quote())
        self.assertIsNone(first)
        self.assertIsNone(second)
        self.assertEqual(calls["n"], 1)
        remaining = holdings_module._SGE_QUOTE_CACHE["expires_at"] - time.monotonic()
        self.assertLess(remaining, holdings_module._GOLD_QUOTE_FAIL_TTL_SECONDS + 0.5)
        self.assertGreater(remaining, 0)

    def test_quotes_gold_single_failure_does_not_break_batch(self):
        self.assertEqual(
            self._create(
                {
                    "asset_type": "stock",
                    "symbol": "600519",
                    "quantity": "1",
                    "cost_price": "1000",
                }
            ).status_code,
            201,
        )
        self.assertEqual(
            self._create(
                {
                    "asset_type": "gold",
                    "gold_sub_type": "physical",
                    "symbol": "AU9999",
                    "quantity": "2",
                    "cost_amount": "1000",
                }
            ).status_code,
            201,
        )
        self.assertEqual(
            self._create(
                {
                    "asset_type": "gold",
                    "gold_sub_type": "accumulated",
                    "symbol": "CCB",
                    "bank_code": "CCB",
                    "quantity": "3",
                    "cost_amount": "1500",
                }
            ).status_code,
            201,
        )

        async def fake_fetch(symbols):
            return {"sh600519": {"last": 1500, "prev_close": 1490}}

        async def boom_sge():
            raise RuntimeError("sge down")

        async def fake_autd():
            return {
                "price": "770",
                "prev_close": "768",
                "change_pct": "0.26",
                "quote_time": "2026-09-10 10:00:04",
                "source": "autd",
            }

        with patch.object(
            holdings_module, "fetch_realtime_map", new=fake_fetch
        ), patch.object(
            holdings_module, "_fetch_sge_quote", new=boom_sge
        ), patch.object(
            holdings_module, "_fetch_autd_quote", new=fake_autd
        ):
            response = self.client.get("/api/holdings/quotes", headers=self.headers)

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()["items"]
        self.assertEqual(body["600519"]["price"], "1500")
        self.assertEqual(body["CCB"]["price"], "770")
        self.assertNotIn("AU9999", body)

    def test_quotes_gold_and_stock_coexist(self):
        for payload in (
            {
                "asset_type": "stock",
                "symbol": "600519",
                "quantity": "1",
                "cost_price": "1000",
            },
            {
                "asset_type": "gold",
                "gold_sub_type": "physical",
                "symbol": "AU9999",
                "quantity": "1",
                "cost_amount": "800",
            },
            {
                "asset_type": "gold",
                "gold_sub_type": "accumulated",
                "symbol": "CMB",
                "bank_code": "CMB",
                "quantity": "2",
                "cost_amount": "1600",
            },
        ):
            self.assertEqual(self._create(payload).status_code, 201)

        async def fake_fetch(symbols):
            return {
                "sh600519": {
                    "last": 1500,
                    "prev_close": 1490,
                    "change_percent": 0.67,
                    "time": "2026-09-10T10:00:01+08:00",
                }
            }

        async def fake_sge():
            return {
                "price": "801",
                "prev_close": "800",
                "change_pct": "0.12",
                "quote_time": "2026-09-10 10:00:05",
                "source": "sge",
            }

        async def fake_autd():
            return {
                "price": "790",
                "prev_close": "788",
                "change_pct": "0.25",
                "quote_time": "2026-09-10 10:00:06",
                "source": "autd",
            }

        with patch.object(
            holdings_module, "fetch_realtime_map", new=fake_fetch
        ), patch.object(
            holdings_module, "_fetch_sge_quote", new=fake_sge
        ), patch.object(
            holdings_module, "_fetch_autd_quote", new=fake_autd
        ):
            full = self.client.get("/api/holdings/quotes", headers=self.headers)
            stocks_only = self.client.get(
                "/api/holdings/quotes?include_funds=false",
                headers=self.headers,
            )

        self.assertEqual(full.status_code, 200, full.text)
        body = full.json()["items"]
        self.assertEqual(set(body), {"600519", "AU9999", "CMB"})
        self.assertEqual(body["AU9999"]["source"], "sge")
        self.assertEqual(body["CMB"]["source"], "autd")
        self.assertEqual(set(stocks_only.json()["items"]), {"600519", "AU9999", "CMB"})

    def test_gold_price_physical_uses_sge(self):
        async def fake_sge():
            return {
                "price": "812.5",
                "prev_close": "800",
                "change_pct": "1.56",
                "quote_time": "2026-09-10 10:00:01",
                "source": "eastmoney",
            }

        async def boom_autd():
            raise AssertionError("积存金取数不应被调用")

        with patch.object(
            holdings_module, "_fetch_sge_quote", new=fake_sge
        ), patch.object(
            holdings_module, "_fetch_autd_quote", new=boom_autd
        ):
            response = self.client.get(
                "/api/holdings/gold-price?sub=physical",
                headers=self.headers,
            )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            response.json(),
            {
                "price": "812.5",
                "ts": "2026-09-10 10:00:01",
                "source": "eastmoney",
            },
        )

    def test_gold_price_accumulated_uses_autd(self):
        async def boom_sge():
            raise AssertionError("实物金取数不应被调用")

        async def fake_autd():
            return {
                "price": "780.12",
                "prev_close": None,
                "change_pct": "0.21",
                "quote_time": "2026-09-10 10:00:03",
                "source": "autd",
            }

        with patch.object(
            holdings_module, "_fetch_sge_quote", new=boom_sge
        ), patch.object(
            holdings_module, "_fetch_autd_quote", new=fake_autd
        ):
            response = self.client.get(
                "/api/holdings/gold-price?sub=accumulated",
                headers=self.headers,
            )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            response.json(),
            {
                "price": "780.12",
                "ts": "2026-09-10 10:00:03",
                "source": "autd",
            },
        )

    def test_gold_price_invalid_sub_is_400(self):
        missing = self.client.get("/api/holdings/gold-price", headers=self.headers)
        self.assertEqual(missing.status_code, 400, missing.text)
        bad = self.client.get(
            "/api/holdings/gold-price?sub=future",
            headers=self.headers,
        )
        self.assertEqual(bad.status_code, 400, bad.text)

    def test_gold_price_failure_returns_nulls(self):
        async def boom_sge():
            raise RuntimeError("sge down")

        async def empty_autd():
            return None

        with patch.object(holdings_module, "_fetch_sge_quote", new=boom_sge):
            physical = self.client.get(
                "/api/holdings/gold-price?sub=physical",
                headers=self.headers,
            )
        with patch.object(holdings_module, "_fetch_autd_quote", new=empty_autd):
            accumulated = self.client.get(
                "/api/holdings/gold-price?sub=accumulated",
                headers=self.headers,
            )

        self.assertEqual(physical.status_code, 200, physical.text)
        self.assertEqual(
            physical.json(),
            {"price": None, "ts": None, "source": None},
        )
        self.assertEqual(accumulated.status_code, 200, accumulated.text)
        self.assertEqual(
            accumulated.json(),
            {"price": None, "ts": None, "source": None},
        )

    def _ocr(self, filename: str, data: bytes, content_type: str, vision=None):
        upload_root = Path(tempfile.mkdtemp(prefix="holdings-ocr-"))
        with ExitStack() as stack:
            stack.enter_context(patch.object(app_config, "UPLOAD_DIR", upload_root))
            if vision is not None:
                stack.enter_context(
                    patch.object(
                        holdings_module, "_vision_parse_holding_image", new=vision
                    )
                )
            return self.client.post(
                "/api/holdings/ocr",
                files={"file": (filename, data, content_type)},
                headers=self.headers,
            )

    def test_ocr_recognizes_multiple_rows_including_gold(self):
        rows = [
            {
                "asset_type": "stock",
                "symbol": "600519",
                "name": "贵州茅台",
                "quantity": "2",
                "cost_price": "1000",
                "market_value": "3000",
                "profit": "1000",
                "currency": "CNY",
            },
            {
                "asset_type": "gold",
                "gold_sub_type": "accumulated",
                "symbol": "ICBC",
                "name": "工商银行积存金",
                "quantity": "8.123",
                "market_value": "6400",
                "profit": "120",
                "currency": "CNY",
                "bank_code": "ICBC",
            },
        ]

        def fake_vision(image_path):
            self.assertTrue(str(image_path))
            return json.dumps(rows)

        response = self._ocr("shot.png", PNG_1X1, "image/png", vision=fake_vision)
        self.assertEqual(response.status_code, 200, response.text)
        items = response.json()["items"]
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["asset_type"], "stock")
        self.assertEqual(items[0]["symbol"], "600519")
        self.assertEqual(items[0]["quantity"], "2")
        self.assertEqual(items[1]["asset_type"], "gold")
        self.assertEqual(items[1]["gold_sub_type"], "accumulated")
        self.assertEqual(items[1]["bank_code"], "ICBC")
        listed = self.client.get("/api/holdings", headers=self.headers)
        self.assertEqual(listed.json(), {"items": []})

    def test_ocr_empty_array(self):
        def fake_vision(image_path):
            return "[]"

        response = self._ocr("empty.png", PNG_1X1, "image/png", vision=fake_vision)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {"items": []})

    def test_ocr_strips_json_fence(self):
        def fake_vision(image_path):
            return (
                "```json\n"
                '[{"asset_type":"fund","symbol":"000001","name":"华夏成长",'
                '"quantity":"100","market_value":"120","profit":"10","currency":"CNY"}]\n'
                "```"
            )

        response = self._ocr("fence.png", PNG_1X1, "image/png", vision=fake_vision)
        self.assertEqual(response.status_code, 200, response.text)
        items = response.json()["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["asset_type"], "fund")
        self.assertEqual(items[0]["symbol"], "000001")
        self.assertEqual(items[0]["name"], "华夏成长")

    def test_ocr_non_json_is_422(self):
        def fake_vision(image_path):
            return "这不是 JSON，是一段说明文字。"

        response = self._ocr("bad.png", PNG_1X1, "image/png", vision=fake_vision)
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(response.json()["detail"], "识别失败，请手工录入")

    def test_ocr_rejects_illegal_file_type(self):
        response = self._ocr("note.txt", b"hello holdings", "text/plain")
        self.assertEqual(response.status_code, 400, response.text)

    def test_ocr_fills_fund_symbol_from_name(self):
        def fake_vision(_path):
            return json.dumps(
                [
                    {
                        "asset_type": "fund",
                        "symbol": "",
                        "name": "大成高鑫股票A",
                        "quantity": "100",
                        "currency": "CNY",
                    }
                ]
            )

        def fake_resolve(asset_type, name):
            self.assertEqual(asset_type, "fund")
            self.assertEqual(name, "大成高鑫股票A")
            return "000628"

        with patch.object(holdings_module, "_resolve_symbol_by_name", new=fake_resolve):
            response = self._ocr("fund.png", PNG_1X1, "image/png", vision=fake_vision)
        self.assertEqual(response.status_code, 200, response.text)
        item = response.json()["items"][0]
        self.assertEqual(item["symbol"], "000628")
        self.assertEqual(item["name"], "大成高鑫股票A")

    def test_ocr_keeps_empty_symbol_when_name_unresolved(self):
        def fake_vision(_path):
            return json.dumps(
                [
                    {
                        "asset_type": "fund",
                        "symbol": "",
                        "name": "不存在的基金XYZ",
                        "currency": "CNY",
                    }
                ]
            )

        def fake_resolve(asset_type, name):
            self.assertEqual(asset_type, "fund")
            self.assertEqual(name, "不存在的基金XYZ")
            return None

        with patch.object(holdings_module, "_resolve_symbol_by_name", new=fake_resolve):
            response = self._ocr("miss.png", PNG_1X1, "image/png", vision=fake_vision)
        self.assertEqual(response.status_code, 200, response.text)
        item = response.json()["items"][0]
        self.assertEqual(item["symbol"], "")
        self.assertEqual(item["name"], "不存在的基金XYZ")

    def test_ocr_fills_stock_symbol_from_name(self):
        def fake_vision(_path):
            return json.dumps(
                [
                    {
                        "asset_type": "stock",
                        "symbol": "",
                        "name": "贵州茅台",
                        "quantity": "2",
                        "currency": "CNY",
                    }
                ]
            )

        def fake_resolve(asset_type, name):
            self.assertEqual(asset_type, "stock")
            self.assertEqual(name, "贵州茅台")
            return "600519"

        with patch.object(holdings_module, "_resolve_symbol_by_name", new=fake_resolve):
            response = self._ocr("stock.png", PNG_1X1, "image/png", vision=fake_vision)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["items"][0]["symbol"], "600519")

    def test_ocr_skips_name_lookup_when_symbol_present(self):
        called: list[tuple[str, str]] = []

        def fake_vision(_path):
            return json.dumps(
                [
                    {
                        "asset_type": "fund",
                        "symbol": "000001",
                        "name": "华夏成长",
                        "currency": "CNY",
                    }
                ]
            )

        def fake_resolve(asset_type, name):
            called.append((asset_type, name))
            return "999999"

        with patch.object(holdings_module, "_resolve_symbol_by_name", new=fake_resolve):
            response = self._ocr(
                "has-code.png", PNG_1X1, "image/png", vision=fake_vision
            )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(called, [])
        self.assertEqual(response.json()["items"][0]["symbol"], "000001")


class HoldingEstimateSWRTests(unittest.TestCase):
    def setUp(self):
        holdings_module._ESTIMATE_REFRESH_INFLIGHT.clear()

    def tearDown(self):
        holdings_module._ESTIMATE_REFRESH_INFLIGHT.clear()

    def test_miss_calls_estimate_with_write_cache(self):
        estimate_calls = []

        def empty_cache(codes):
            return {}

        async def fake_estimate(code, write_cache=False, **_kwargs):
            estimate_calls.append({"code": code, "write_cache": write_cache})
            return {
                "est_nav": 1.11,
                "est_change_pct": 0.5,
                "est_time": "2026-09-10T10:00:00+08:00",
            }

        spawn_calls = []

        def boom_spawn(*_args, **_kwargs):
            spawn_calls.append(True)
            raise AssertionError("miss path should not spawn background refresh")

        with patch.object(
            holdings_module, "read_estimate_cache_many", new=empty_cache
        ), patch.object(
            holdings_module, "estimate", new=fake_estimate
        ), patch.object(
            holdings_module, "_spawn_holding_estimate_refresh", new=boom_spawn
        ):
            result = asyncio.run(holdings_module._fetch_fund_estimates(["020406"]))

        self.assertEqual(estimate_calls, [{"code": "020406", "write_cache": True}])
        self.assertEqual(spawn_calls, [])
        self.assertEqual(result["020406"]["est_nav"], "1.11")
        self.assertEqual(result["020406"]["est_change_pct"], "0.5")

    def test_stale_cache_returns_old_value_and_spawns_refresh(self):
        spawn_calls = []
        estimate_calls = []

        def stale_cache(codes):
            return {
                "021363": {
                    "est_nav": 2.22,
                    "est_change_pct": -0.3,
                    "est_time": "2026-09-09T10:00:00+08:00",
                    "updated_at": "2020-01-01T00:00:00+00:00",
                    "name": "过期基金",
                }
            }

        async def boom_estimate(*_args, **_kwargs):
            estimate_calls.append(True)
            raise AssertionError("stale cache should not call estimate synchronously")

        def fake_spawn(code, name=""):
            spawn_calls.append({"code": code, "name": name})

        with patch.object(
            holdings_module, "read_estimate_cache_many", new=stale_cache
        ), patch.object(
            holdings_module, "estimate", new=boom_estimate
        ), patch.object(
            holdings_module, "_spawn_holding_estimate_refresh", new=fake_spawn
        ):
            result = asyncio.run(holdings_module._fetch_fund_estimates(["021363"]))

        self.assertEqual(estimate_calls, [])
        self.assertEqual(spawn_calls, [{"code": "021363", "name": "过期基金"}])
        self.assertEqual(result["021363"]["est_nav"], "2.22")
        self.assertEqual(result["021363"]["est_change_pct"], "-0.3")
        self.assertEqual(result["021363"]["est_time"], "2026-09-09T10:00:00+08:00")

    def test_fresh_cache_skips_refresh_and_estimate(self):
        spawn_calls = []
        estimate_calls = []

        def fresh_cache(codes):
            return {
                "020406": {
                    "est_nav": 3.33,
                    "est_change_pct": 1.5,
                    "est_time": "2026-09-10T10:05:00+08:00",
                    "updated_at": "2099-01-01T00:00:00+00:00",
                    "name": "新鲜基金",
                }
            }

        async def boom_estimate(*_args, **_kwargs):
            estimate_calls.append(True)
            raise AssertionError("fresh cache should not call estimate")

        def boom_spawn(*_args, **_kwargs):
            spawn_calls.append(True)
            raise AssertionError("fresh cache should not spawn refresh")

        with patch.object(
            holdings_module, "read_estimate_cache_many", new=fresh_cache
        ), patch.object(
            holdings_module, "estimate", new=boom_estimate
        ), patch.object(
            holdings_module, "_spawn_holding_estimate_refresh", new=boom_spawn
        ):
            result = asyncio.run(holdings_module._fetch_fund_estimates(["020406"]))

        self.assertEqual(estimate_calls, [])
        self.assertEqual(spawn_calls, [])
        self.assertEqual(result["020406"]["est_nav"], "3.33")
        self.assertEqual(result["020406"]["est_change_pct"], "1.5")
        self.assertEqual(result["020406"]["est_time"], "2026-09-10T10:05:00+08:00")

    def test_generate_false_returns_cache_without_refresh(self):
        spawn_calls = []
        estimate_calls = []

        def stale_cache(codes):
            return {
                "020406": {
                    "est_nav": 1.01,
                    "est_change_pct": 0.1,
                    "est_time": "2026-09-09T09:00:00+08:00",
                    "updated_at": "2020-01-01T00:00:00+00:00",
                }
            }

        async def boom_estimate(*_args, **_kwargs):
            estimate_calls.append(True)
            raise AssertionError("generate=False should not call estimate")

        def boom_spawn(*_args, **_kwargs):
            spawn_calls.append(True)
            raise AssertionError("generate=False should not spawn refresh")

        with patch.object(
            holdings_module, "read_estimate_cache_many", new=stale_cache
        ), patch.object(
            holdings_module, "estimate", new=boom_estimate
        ), patch.object(
            holdings_module, "_spawn_holding_estimate_refresh", new=boom_spawn
        ):
            result = asyncio.run(
                holdings_module._fetch_fund_estimates(["020406"], generate=False)
            )

        self.assertEqual(estimate_calls, [])
        self.assertEqual(spawn_calls, [])
        self.assertEqual(result["020406"]["est_nav"], "1.01")

    def test_spawn_refresh_dedups_same_code(self):
        spawned = []

        def fake_spawn(coro, *, name):
            spawned.append(name)
            coro.close()

        with patch.object(holdings_module, "spawn_background_task", new=fake_spawn):
            holdings_module._spawn_holding_estimate_refresh("020406", name="a")
            holdings_module._spawn_holding_estimate_refresh("020406", name="b")

        self.assertEqual(spawned, ["holding-estimate-refresh-020406"])
        self.assertIn("020406", holdings_module._ESTIMATE_REFRESH_INFLIGHT)


if __name__ == "__main__":
    unittest.main()
