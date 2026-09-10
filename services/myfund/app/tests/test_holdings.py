"""我的持仓 CRUD 单测。"""

from __future__ import annotations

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


from fastapi.testclient import TestClient

from app import holdings as holdings_module
from app.db import get_conn, init_db
from app.main import app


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

        with patch.object(
            holdings_module, "fetch_realtime_map", new=fake_fetch
        ), patch.object(
            holdings_module, "fetch_live_nav_snapshots", new=empty_fund_snaps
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
                }
            }

        with patch.object(
            holdings_module, "fetch_realtime_map", new=fake_fetch
        ), patch.object(
            holdings_module, "fetch_live_nav_snapshots", new=fake_fund_snaps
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
                "nav_date": "2026-09-09",
                "change_pct": "0.41",
                "quote_time": "2026-09-09",
                "source": "ifund",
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

        with patch.object(
            holdings_module, "fetch_realtime_map", new=fake_fetch
        ), patch.object(
            holdings_module, "fetch_live_nav_snapshots", new=fake_fund_snaps
        ):
            response = self.client.get("/api/holdings/quotes", headers=self.headers)

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()["items"]
        self.assertEqual(body["600519"]["price"], "1500")
        self.assertEqual(body["000001"]["price"], "1.1")
        self.assertEqual(body["000001"]["nav_date"], "2026-09-08")
        self.assertIsNone(body["000001"]["prev_close"])
        self.assertNotIn("BADFUND", body)

        async def boom_funds(codes):
            raise RuntimeError("ifund down")

        with patch.object(
            holdings_module, "fetch_realtime_map", new=fake_fetch
        ), patch.object(
            holdings_module, "fetch_live_nav_snapshots", new=boom_funds
        ):
            degraded = self.client.get("/api/holdings/quotes", headers=self.headers)
        self.assertEqual(degraded.status_code, 200, degraded.text)
        self.assertIn("600519", degraded.json()["items"])
        self.assertNotIn("000001", degraded.json()["items"])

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


if __name__ == "__main__":
    unittest.main()
