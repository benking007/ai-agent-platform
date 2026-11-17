"""档案展示优先主表名称和粗类。不连生产 fin-data。"""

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

from app.db import get_conn, init_db
from app.dossier_identity import apply_master_display, apply_search_display
from myfund_legacy.ext_analyze import AnalysisTarget, resolve_analysis_target, run_analysis
from myfund_legacy.main import app


class DisplayOverlayTests(unittest.TestCase):
    def test_master_hit_overrides_name_and_coarse_type(self):
        item = apply_master_display(
            {
                "name": "过期名称",
                "type": "stock",
                "asset_type": "EQUITY",
                "quote": {"name": "行情旧名", "price": 3},
            },
            {
                "name": "沪深300ETF",
                "instrument_type": "etf",
                "governance_flag": "active",
            },
        )
        self.assertEqual(item["name"], "沪深300ETF")
        self.assertEqual(item["instrument_type"], "etf")
        self.assertEqual(item["type"], "stock")
        self.assertEqual(item["quote"]["name"], "沪深300ETF")
        self.assertEqual(item["name_source"], "core_instruments")

    def test_master_miss_keeps_fallback(self):
        item = apply_master_display(
            {"name": "目录旧名", "type": "hk"},
            None,
        )
        self.assertEqual(item["name"], "目录旧名")
        self.assertNotIn("instrument_type", item)

    def test_empty_coarse_does_not_invent_type_from_fine_or_name(self):
        item = apply_search_display(
            {"name": "恒生ETF", "type": "hk", "asset_kind": "equity"},
            {
                "name": "恒生ETF",
                "instrument_type": "",
                "asset_type": "ETF",
                "governance_flag": "active",
            },
        )
        self.assertEqual(item["name"], "恒生ETF")
        self.assertNotIn("instrument_type", item)
        self.assertEqual(item["asset_kind"], "equity")
        self.assertEqual(item["type"], "hk")

    def test_quarantine_equity_is_not_labeled_as_normal_equity(self):
        item = apply_search_display(
            {"name": "旧", "type": "hk", "asset_kind": "equity"},
            {
                "name": "隔离样本",
                "instrument_type": "equity",
                "governance_flag": "quarantine",
            },
        )
        self.assertEqual(item["governance_label"], "quarantine")
        self.assertEqual(item["display_role"], "quarantine")
        self.assertEqual(item["asset_kind"], "")
        self.assertEqual(item["type"], "hk")

    def test_us_unclassified_does_not_become_quarantine_or_nasdaq(self):
        item = apply_search_display(
            {"symbol": "AAPL", "name": "旧苹果", "exchange": "", "type": "us"},
            {
                "name": "苹果",
                "instrument_type": "equity",
                "governance_flag": "unclassified",
                "exchange": None,
            },
        )
        self.assertEqual(item["name"], "苹果")
        self.assertEqual(item["instrument_type"], "equity")
        self.assertEqual(item["governance_flag"], "unclassified")
        self.assertEqual(item["exchange"], "")
        self.assertNotIn("governance_label", item)
        self.assertNotEqual(item.get("exchange"), "NASDAQ")


class AnalyzeMasterTests(unittest.TestCase):
    def test_symbol_prefers_master_name_and_etf(self):
        rows = [
            {
                "market": "HK",
                "code": "02800",
                "symbol": "02800.HK",
                "name": "盈富基金",
                "instrument_type": "etf",
                "governance_flag": "active",
                "exchange": "HKEX",
            }
        ]
        with patch(
            "myfund_legacy.ext_analyze._master_items_for_query", return_value=rows
        ):
            target = resolve_analysis_target("看看", symbol="02800")
        self.assertIsInstance(target, AnalysisTarget)
        self.assertEqual(target.symbol, "02800.HK")
        self.assertEqual(target.name, "盈富基金")
        self.assertEqual(target.asset_kind, "etf")
        self.assertNotEqual(target.asset_kind, "equity")

    def test_hang_seng_etf_name_stays_equity_when_master_says_equity(self):
        rows = [
            {
                "market": "HK",
                "code": "03001",
                "symbol": "03001.HK",
                "name": "恒生ETF",
                "instrument_type": "equity",
                "governance_flag": "active",
            }
        ]
        with patch(
            "myfund_legacy.ext_analyze._master_items_for_query", return_value=rows
        ):
            target = resolve_analysis_target("", symbol="03001")
        self.assertEqual(target.name, "恒生ETF")
        self.assertEqual(target.asset_kind, "equity")

    def test_master_miss_falls_back_to_catalog_name(self):
        conn = __import__("sqlite3").connect(":memory:")
        conn.row_factory = __import__("sqlite3").Row
        conn.execute(
            "CREATE TABLE security_catalog "
            "(code TEXT, name TEXT, type TEXT, market TEXT, exchange TEXT, kw TEXT)"
        )
        conn.execute(
            "INSERT INTO security_catalog VALUES (?, ?, ?, ?, ?, ?)",
            ("600519", "目录茅台", "stock", "CN", "XSHG", "茅台"),
        )
        with (
            patch("myfund_legacy.ext_analyze._master_items_for_query", return_value=None),
            patch("myfund_legacy.ext_analyze._entities_from_catalog", return_value=[]),
            patch("myfund_legacy.ext_analyze.get_conn", return_value=conn),
        ):
            target = resolve_analysis_target("帮我分析一下茅台")
        self.assertEqual(target.name, "目录茅台")
        self.assertEqual(target.symbol, "600519.SH")
        self.assertEqual(target.reason, "security_catalog")

    def test_quarantine_is_not_analyzed_as_equity(self):
        rows = [
            {
                "market": "HK",
                "code": "09999",
                "symbol": "09999.HK",
                "name": "隔离样本",
                "instrument_type": "equity",
                "governance_flag": "quarantine",
            }
        ]
        with patch(
            "myfund_legacy.ext_analyze._master_items_for_query", return_value=rows
        ):
            result = run_analysis("分析", symbol="09999")
        self.assertIn("隔离", result["answer"])
        self.assertEqual(result["symbol"], "09999.HK")
        self.assertNotIn("普通股票", result["answer"].split("不按", 1)[0])

    def test_index_is_not_equity(self):
        rows = [
            {
                "market": "HK",
                "code": "HSI",
                "symbol": "HSI.HK",
                "name": "恒生指数",
                "instrument_type": "index",
                "governance_flag": "active",
            }
        ]
        with patch(
            "myfund_legacy.ext_analyze._master_items_for_query", return_value=rows
        ):
            target = resolve_analysis_target("", symbol="HSI")
        self.assertEqual(target.asset_kind, "index")
        self.assertNotEqual(target.asset_kind, "equity")


class ProxyDossierTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        cls._sync_patch = patch("app.security_master.trigger_security_master_sync")
        cls._sync_patch.start()
        cls.addClassCleanup(cls._sync_patch.stop)
        res = cls.client.post(
            "/api/auth/register",
            json={"username": "dossier_tester", "password": "pass1234"},
        )
        if res.status_code >= 400:
            res = cls.client.post(
                "/api/auth/login",
                json={"username": "dossier_tester", "password": "pass1234"},
            )
        cls.headers = {"Authorization": f"Bearer {res.json()['token']}"}

    def test_local_search_overlays_master_name_and_type(self):
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO security_master "
                "(symbol, ts_code, name, market, asset_type, source, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("02800", "02800.HK", "过期盈富", "HK", "hk", "catalog", 1),
            )
            conn.commit()
        self.addCleanup(self._delete_master, "02800.HK")

        async def fake_get(path, params, timeout=5.0):
            self.assertTrue(path.endswith("/instruments"))
            self.assertEqual(params.get("market"), "HK")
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
                        "exchange": "HKEX",
                    }
                ],
            }

        with patch("app.proxy._proxy_get", new=AsyncMock(side_effect=fake_get)):
            response = self.client.get("/api/search?q=02800", headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["source"], "local")
        item = body["items"][0]
        self.assertEqual(item["name"], "盈富基金")
        self.assertEqual(item["type"], "hk")
        self.assertEqual(item["instrument_type"], "etf")
        self.assertNotEqual(item.get("exchange"), "NASDAQ")

    def test_dossier_fallback_uses_master_when_composite_misses(self):
        async def fake_get(url, params=None, timeout=None, headers=None):
            response = AsyncMock()
            if "stock-dossier" in str(url):
                response.status_code = 503
                response.json = lambda: {"detail": "down"}
                response.text = "down"
                return response
            response.status_code = 200
            response.json = lambda: {"name": "行情旧名", "last": 1, "items": [{"name": "行情旧名", "last": 1}]}
            response.text = ""
            return response

        master = {
            "source": "core_instruments",
            "items": [
                {
                    "code": "600519",
                    "symbol": "600519.SH",
                    "market": "SH",
                    "name": "贵州茅台",
                    "instrument_type": "equity",
                    "governance_flag": "active",
                }
            ],
        }

        async def fake_proxy(path, params, timeout=5.0):
            if path.endswith("/instruments"):
                return master
            return {"items": [{"name": "行情旧名", "last": 1}]}

        with (
            patch("app.proxy._client") as factory,
            patch("app.proxy._proxy_get", new=AsyncMock(side_effect=fake_proxy)),
        ):
            client = AsyncMock()
            client.get = fake_get
            factory.return_value = client
            response = self.client.get(
                "/api/dossier/stock/600519", headers=self.headers
            )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["name"], "贵州茅台")
        self.assertEqual(body["instrument_type"], "equity")
        self.assertEqual(body["quote"]["name"], "贵州茅台")
        self.assertEqual(body["quote"]["last"], 1)
        self.assertEqual(body["quote"]["items"][0]["name"], "贵州茅台")

    @staticmethod
    def _delete_master(ts_code: str) -> None:
        with get_conn() as conn:
            conn.execute("DELETE FROM security_master WHERE ts_code=?", (ts_code,))
            conn.commit()


if __name__ == "__main__":
    unittest.main()
