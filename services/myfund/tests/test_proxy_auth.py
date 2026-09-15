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
from app.main import app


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
        with patch(
            "app.proxy._proxy_get", new_callable=AsyncMock, return_value={"items": []}
        ) as upstream:
            res = self.client.get(
                "/api/quote/batch?symbols=sh600519",
                headers=self.headers,
            )
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json(), {"items": []})
        upstream.assert_awaited_once()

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
            if path.endswith("/tushare/stock/basic"):
                return {"items": []}
            if (
                path.endswith("/tushare/etf/basic")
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
            if path.endswith("/tushare/stock/basic"):
                return {"items": []}
            if path.endswith("/tushare/etf/basic"):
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
