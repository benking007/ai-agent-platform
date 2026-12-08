"""proxy 行情代理端点的 JWT 鉴权。"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db_fd, _db_path = tempfile.mkstemp(suffix=".db")
os.close(_db_fd)
os.environ["DB_PATH"] = _db_path
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_PROPOSAL_ENABLED", "1")

from fastapi.testclient import TestClient

from app import proxy
from app.db import init_db
from app.findata_http import public_brand_path
from app.main import app


def _branded_http_suffix(path: str, suffix: str) -> bool:
    """Match default findata path or the dual-mount tushare alias."""
    return public_brand_path(path).endswith(f"/findata/{suffix}")


class ProxyLoopIsolationTest(unittest.TestCase):
    def setUp(self):
        self.clients = []

    def tearDown(self):
        proxy._reset_clients_for_tests()
        for client in self.clients:
            if not client.is_closed:
                asyncio.run(client.aclose())

    def test_two_asyncio_runs_do_not_share_fin_data_client(self):
        seen = self.clients

        async def grab():
            seen.append(proxy._client())

        asyncio.run(grab())
        asyncio.run(grab())

        self.assertEqual(len(seen), 2)
        self.assertIsNot(seen[0], seen[1])


class ProxyAuthApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        cls._sync_patch = patch("app.security_master.trigger_security_master_sync")
        cls._sync_patch.start()
        cls.addClassCleanup(cls._sync_patch.stop)
        res = cls.client.post(
            "/api/auth/register",
            json={"username": "proxy_tester", "password": "pass1234"},
        )
        if res.status_code >= 400:
            res = cls.client.post(
                "/api/auth/login",
                json={"username": "proxy_tester", "password": "pass1234"},
            )
        cls.headers = {"Authorization": f"Bearer {res.json()['token']}"}

    def test_quote_batch_requires_jwt(self):
        with patch("app.proxy._proxy_get", new_callable=AsyncMock) as upstream:
            res = self.client.get("/api/quote/batch?symbols=sh600519")
        self.assertEqual(res.status_code, 401, res.text)
        upstream.assert_not_awaited()

    def test_quote_batch_allows_authenticated_request(self):
        with (
            patch.dict(os.environ, {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch(
                "app.open_financedb.OpenFinanceDbClient.get_realtime",
                return_value={"dataset_id": "rt_k", "rows": []},
            ) as opened,
            patch(
                "app.proxy._proxy_get",
                new_callable=AsyncMock,
                return_value={"items": []},
            ) as upstream,
        ):
            res = self.client.get(
                "/api/quote/batch?symbols=sh600519",
                headers=self.headers,
            )
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(
            res.json(),
            {
                "rows": [],
                "items": [],
                "pending_finance_db": [],
                "source": "fin-data",
                "fin_data": None,
            },
        )
        opened.assert_called_once()
        upstream.assert_not_awaited()

    def test_kline_returns_explicit_unavailable_without_upstream(self):
        with patch("app.proxy._proxy_get", new_callable=AsyncMock) as upstream:
            res = self.client.get(
                "/api/kline?symbol=sh600519&period=5&limit=80",
                headers=self.headers,
            )
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertFalse(body["available"])
        self.assertTrue(body["degraded"])
        self.assertEqual(body["reason"], "intraday_kline_source_unavailable")
        self.assertEqual(body["data_as_of"], "2026-09-04")
        self.assertEqual(body["items"], [])
        upstream.assert_not_awaited()

    def test_search_six_digit_falls_back_to_etf(self):
        async def fake_get(path, params, timeout=5.0):
            if _branded_http_suffix(path, "stock/basic"):
                return {"items": []}
            if (
                _branded_http_suffix(path, "etf/basic")
                and params.get("ts_code") == "588200.SH"
            ):
                return {
                    "items": [
                        {
                            "ts_code": "588200.SH",
                            "csname": "嘉实上证科创板芯片ETF",
                            "exchange": "SH",
                        }
                    ]
                }
            return {"items": []}

        with patch(
            "app.proxy._proxy_get", new_callable=AsyncMock, side_effect=fake_get
        ):
            res = self.client.get("/api/search?q=588200", headers=self.headers)
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertEqual(body["source"], "tushare/etf/basic")
        self.assertEqual(body["items"][0]["symbol"], "588200")
        self.assertEqual(body["items"][0]["type"], "etf")
        self.assertIn("科创板芯片", body["items"][0]["name"])

    def test_search_name_includes_etf(self):
        async def fake_get(path, params, timeout=5.0):
            if _branded_http_suffix(path, "stock/basic"):
                return {"items": []}
            if _branded_http_suffix(path, "etf/basic"):
                return {
                    "items": [
                        {
                            "ts_code": "588200.SH",
                            "csname": "嘉实上证科创板芯片ETF",
                            "exchange": "SH",
                        }
                    ]
                }
            return {"items": []}

        with patch(
            "app.proxy._proxy_get", new_callable=AsyncMock, side_effect=fake_get
        ):
            res = self.client.get("/api/search?q=科创板芯片ETF", headers=self.headers)
        self.assertEqual(res.status_code, 200, res.text)
        symbols = [x["symbol"] for x in res.json()["items"]]
        self.assertIn("588200", symbols)
        etf = next(x for x in res.json()["items"] if x["symbol"] == "588200")
        self.assertEqual(etf["type"], "etf")

    def test_search_uses_instrument_master_before_tushare(self):
        calls = []

        async def fake_get(path, params, timeout=5.0):
            calls.append((path, dict(params)))
            if path.endswith("/instruments") and params.get("market") == "HK":
                return {
                    "source": "core_instruments",
                    "items": [
                        {
                            "code": "02800",
                            "symbol": "02800.HK",
                            "market": "HK",
                            "name": "盈富基金",
                            "instrument_type": "etf",
                            "governance_flag": "active",
                        }
                    ],
                }
            if path.endswith("/instruments") and params.get("market") == "A":
                return {
                    "source": "core_instruments",
                    "items": [
                        {
                            "code": "510300",
                            "symbol": "510300.SH",
                            "market": "SH",
                            "name": "沪深300ETF",
                            "instrument_type": "etf",
                            "governance_flag": "active",
                        }
                    ],
                }
            if path.endswith("/instruments") and params.get("code") == "AAPL":
                return {
                    "source": "core_instruments",
                    "items": [
                        {
                            "code": "AAPL",
                            "market": "US",
                            "name": "苹果",
                            "instrument_type": "equity",
                            "governance_flag": "unclassified",
                        }
                    ],
                }
            if path.endswith("/instruments") and params.get("name") == "恒生ETF":
                return {
                    "source": "core_instruments",
                    "items": [
                        {
                            "code": "03001",
                            "market": "HK",
                            "name": "恒生ETF",
                            "instrument_type": "equity",
                            "governance_flag": "active",
                        }
                    ],
                }
            raise AssertionError(path)

        with patch(
            "app.proxy._proxy_get", new_callable=AsyncMock, side_effect=fake_get
        ):
            hk = self.client.get("/api/search?q=02800", headers=self.headers)
            a_share = self.client.get("/api/search?q=510300", headers=self.headers)
            us = self.client.get("/api/search?q=AAPL", headers=self.headers)
            named = self.client.get("/api/search?q=恒生ETF", headers=self.headers)
        self.assertEqual(hk.status_code, 200, hk.text)
        hk_item = hk.json()["items"][0]
        self.assertEqual(hk.json()["source"], "core_instruments")
        self.assertEqual(hk_item["type"], "hk")
        self.assertEqual(hk_item["instrument_type"], "etf")
        self.assertEqual(hk_item["symbol"], "02800")
        a_item = a_share.json()["items"][0]
        self.assertEqual(a_share.json()["source"], "core_instruments")
        self.assertEqual(a_item["type"], "etf")
        self.assertEqual(a_item["instrument_type"], "etf")
        self.assertEqual(us.json()["items"][0]["type"], "us")
        self.assertEqual(us.json()["items"][0]["ts_code"], "AAPL")
        self.assertEqual(named.json()["items"][0]["type"], "hk")
        self.assertEqual(named.json()["items"][0]["instrument_type"], "equity")
        self.assertTrue(all(path.endswith("/instruments") for path, _params in calls))

    def test_proxy_get_injects_fin_data_token(self):
        captured = {}

        async def fake_get(url, params=None, timeout=None, headers=None):
            captured["headers"] = headers
            response = AsyncMock()
            response.status_code = 200
            response.json = lambda: {"ok": True}
            response.text = ""
            return response

        with (
            patch.dict(os.environ, {"FIN_DATA_TOKEN": "proxy-token"}),
            patch("app.proxy._client") as factory,
        ):
            client = AsyncMock()
            client.get = fake_get
            factory.return_value = client
            body = asyncio.run(proxy._proxy_get("/api/v1/instruments", {"limit": 1}))
        self.assertEqual(body, {"ok": True})
        self.assertEqual(captured["headers"], {"X-Fin-Data-Token": "proxy-token"})

    def test_search_otc_fund_code_excluded(self):
        async def fake_get(path, params, timeout=5.0):
            return {"items": []}

        with patch(
            "app.proxy._proxy_get", new_callable=AsyncMock, side_effect=fake_get
        ):
            res = self.client.get("/api/search?q=005827", headers=self.headers)
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["items"], [])


if __name__ == "__main__":
    unittest.main()
