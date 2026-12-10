# -*- coding: utf-8 -*-
"""tasksdk：字段映射 / 错误归一 / 超时 / 可选真实端点冒烟。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app.tasksdk import (
    DataError,
    FinDataClient,
    IfundClient,
    bond,
    calc,
    fund,
    gold,
    kline,
    quote,
)
from app.tasksdk.api import announcements, fundamentals, money_flow, news, research


class FakeClient:
    def __init__(self, routes: dict):
        self.routes = routes
        self.calls: list[tuple] = []

    def get(self, path, params=None, *, source=None):
        self.calls.append((path, params, source))
        if path not in self.routes:
            raise DataError(f"unexpected path {path}", source=path)
        val = self.routes[path]
        if isinstance(val, Exception):
            raise val
        if callable(val):
            return val(params)
        return val


def _probe(url: str, timeout: float = 2.0) -> bool:
    try:
        resp = httpx.get(url, timeout=timeout)
        return resp.status_code < 500
    except httpx.HTTPError:
        return False


FIN_DATA_UP = _probe("http://127.0.0.1:8000/api/v1/realtime/quotes?symbols=sh000001")
IFUND_UP = _probe("http://127.0.0.1:8003/api/health")


class QuoteMappingTests(unittest.TestCase):
    def test_quote_a_maps_realtime_fields(self):
        class FakeOpen:
            def __init__(self):
                self.calls = []

            def get_realtime(self, dataset_id, codes):
                self.calls.append((dataset_id, list(codes)))
                return {
                    "dataset_id": dataset_id,
                    "status": "complete",
                    "missing_codes": [],
                    "rows": [
                        {
                            "ts_code": "600519.SH",
                            "name": "贵州茅台",
                            "close": 1500.1,
                            "pre_close": 1490.0,
                            "source_time": "2026-08-27T02:00:00Z",
                            "stale": False,
                        }
                    ],
                }

        fake = FakeOpen()
        out = quote("600519", market="A", open_client=fake)
        self.assertEqual(out["symbol"], "sh600519")
        self.assertEqual(out["name"], "贵州茅台")
        self.assertEqual(out["last"], 1500.1)
        self.assertIs(out["last"], out["close"])
        self.assertEqual(out["last_from"], "close")
        self.assertEqual(out["prev_close"], 1490.0)
        self.assertIsNone(out["change"])
        self.assertIsNone(out["change_percent"])
        self.assertEqual(out["time"], "2026-08-27T10:00:00+08:00")
        self.assertEqual(out["source"], "open_financedb:rt_k")
        self.assertIn("源没有该字段", out["unavailable_fields"]["change"])
        self.assertEqual(fake.calls, [("rt_k", ["600519.SH"])])

    def test_quote_us_maps_web_quote(self):
        fake = FakeClient(
            {
                "/api/v1/web/quote": {
                    "success": True,
                    "symbol": "AAPL",
                    "name": "Apple Inc.",
                    "price": 230.5,
                    "previous_close": 228.0,
                    "change": 2.5,
                    "change_pct": 1.1,
                    "source": "yahoo",
                }
            }
        )
        out = quote("AAPL", market="US", client=fake)
        self.assertEqual(out["symbol"], "AAPL")
        self.assertEqual(out["last"], 230.5)
        self.assertEqual(out["prev_close"], 228.0)
        self.assertEqual(out["change_percent"], 1.1)
        self.assertEqual(out["source"], "yahoo")


class KlineMappingTests(unittest.TestCase):
    def test_kline_maps_tushare_daily(self):
        from app.open_financedb import DatasetRows

        class FakeOpen:
            def __init__(self):
                self.calls = []

            def get_rows(self, dataset_id, **kwargs):
                self.calls.append((dataset_id, kwargs))
                return DatasetRows(
                    dataset_id=dataset_id,
                    rows=[
                        {
                            "trade_date": "20260826",
                            "open": "10",
                            "high": "11",
                            "low": "9.5",
                            "close": "10.5",
                            "vol": "1000",
                        },
                        {
                            "trade_date": "20260825",
                            "open": "9",
                            "high": "10",
                            "low": "8.8",
                            "close": "9.9",
                            "vol": "800",
                        },
                    ],
                    fields=["close"],
                    next_cursor=None,
                    page_count=1,
                    raw={},
                )

        fake = FakeOpen()
        rows = kline("000001", market="A", days=2, open_client=fake)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["date"], "2026-08-25")
        self.assertEqual(rows[1]["close"], "10.5")
        self.assertIsInstance(rows[1]["close"], str)
        self.assertEqual(
            set(rows[0]), {"date", "open", "high", "low", "close", "volume"}
        )
        self.assertEqual(fake.calls[0][0], "daily")
        self.assertEqual(fake.calls[0][1]["code"], "000001.SZ")
        self.assertNotIn("ts_code", fake.calls[0][1])


class GoldBondFundTests(unittest.TestCase):
    def test_gold_maps_precious_metals(self):
        fake = FakeClient(
            {
                "/api/v1/realtime/precious-metals": {
                    "success": True,
                    "source": "黄金价格网",
                    "items": [
                        {
                            "product_key": "hf_XAU",
                            "name": "伦敦金",
                            "current_price": 2650.12,
                            "change_percent": 0.35,
                        }
                    ],
                }
            }
        )
        out = gold(client=fake)
        self.assertEqual(out["symbol"], "hf_XAU")
        self.assertEqual(out["name"], "伦敦金")
        self.assertEqual(out["last"], 2650.12)
        self.assertEqual(out["change_percent"], 0.35)
        self.assertEqual(out["source"], "黄金价格网")

    def test_bond_maps_overview_and_leaves_missing_none(self):
        fake = FakeClient(
            {
                "/api/v1/composite/bond-overview": {
                    "items": {
                        "cn_curve": [{"term": "10Y", "value": 1.82}],
                        "us_tycr": {"y10": 4.21, "y2": 3.9},
                    }
                }
            }
        )
        out = bond(client=fake)
        self.assertEqual(out["yield_cn_10y"], 1.82)
        self.assertEqual(out["yield_us_10y"], 4.21)
        self.assertEqual(out["yield_us_2y"], 3.9)
        self.assertIsNone(out["dr007"])
        self.assertTrue(out["source"])

    def test_fund_prefers_ifund(self):
        class FakeIfund:
            def detail(self, code):
                self.code = code
                return {
                    "code": code,
                    "name": "华夏成长",
                    "nav": 1.23,
                    "acc_nav": 3.45,
                    "nav_date": "2026-08-26",
                }

            def nav(self, code, limit=4):
                return {"items": [{"date": "2026-08-26", "nav": 3.45}]}

        out = fund(nav="000001", client=FakeClient({}), ifund=FakeIfund())
        self.assertEqual(out["code"], "000001")
        self.assertEqual(out["name"], "华夏成长")
        self.assertEqual(out["nav"], 1.23)
        self.assertEqual(out["acc_nav"], 3.45)
        self.assertEqual(out["date"], "2026-08-26")

    def test_fund_tushare_fallback(self):
        class FailIfund:
            def detail(self, code):
                raise DataError("http 401", source="/api/fund/000001")

            def nav(self, code, limit=4):
                raise DataError("http 401", source="/api/fund/000001/nav")

        class FakeOpen:
            def get_rows(self, dataset_id, **kwargs):
                from app.open_financedb import DatasetRows

                if dataset_id == "fund_nav":
                    rows = [
                        {
                            "ts_code": "000001.OF",
                            "nav_date": "20260826",
                            "unit_nav": "1.11",
                            "accum_nav": "3.33",
                        }
                    ]
                else:
                    rows = [{"ts_code": "000001.OF", "name": "华夏成长"}]
                return DatasetRows(
                    dataset_id=dataset_id,
                    rows=rows,
                    fields=[],
                    next_cursor=None,
                    page_count=1,
                    raw={"rows": rows},
                )

        out = fund(nav="000001", client=FakeClient({}), ifund=FailIfund(), open_client=FakeOpen())
        self.assertEqual(out["code"], "000001")
        self.assertEqual(out["name"], "华夏成长")
        self.assertEqual(out["nav"], "1.11")
        self.assertEqual(out["acc_nav"], "3.33")
        self.assertEqual(out["date"], "2026-08-26")
        self.assertIsInstance(out["nav"], str)


class AuxMappingTests(unittest.TestCase):
    def test_money_flow_news_announcements_research_fundamentals(self):
        fake = FakeClient(
            {
                "/api/v1/aspd/moneyflow/daily120": {
                    "code": "600519",
                    "unit": "元",
                    "records": [{"time": "20260826", "main_net": 1.0}],
                },
                "/api/v1/aspd/news/global": {
                    "count": 1,
                    "records": [{"title": "t", "summary": "s", "time": "10:00"}],
                },
                "/api/v1/aspd/announcements": {
                    "code": "600519",
                    "count": 1,
                    "records": [{"title": "年报"}],
                },
                "/api/v1/aspd/research/reports": {
                    "code": "600519",
                    "total": 1,
                    "records": [{"title": "买入"}],
                },
                "/api/v1/findata/fina/indicator": {
                    "items": [
                        {"ts_code": "600519.SH", "end_date": "20251231", "roe": 30.1}
                    ]
                },
            }
        )
        self.assertEqual(
            money_flow("600519", client=fake)["records"][0]["main_net"], 1.0
        )
        self.assertEqual(news(client=fake)["count"], 1)
        self.assertEqual(announcements("sh600519", client=fake)["symbol"], "600519")
        self.assertEqual(research("600519.SH", client=fake)["total"], 1)
        class FakeOpen:
            def get_rows(self, dataset_id, **kwargs):
                from app.open_financedb import DatasetRows

                self.code = kwargs.get("code")
                rows = [
                    {
                        "ts_code": "600519.SH",
                        "end_date": "20251231",
                        "roe": "30.1",
                        "roa": None,
                    }
                ]
                return DatasetRows(
                    dataset_id=dataset_id,
                    rows=rows,
                    fields=[],
                    next_cursor=None,
                    page_count=1,
                    raw={"rows": rows},
                )

        opened = FakeOpen()
        fundamental = fundamentals("600519", client=fake, open_client=opened)
        self.assertEqual(fundamental["roe"], "30.1")
        self.assertIsNone(fundamental["roa"])
        self.assertEqual(opened.code, "600519.SH")


class ErrorNormalizationTests(unittest.TestCase):
    def test_http_error_becomes_dataerror_with_source(self):
        http = FinDataClient(base_url="http://127.0.0.1:8000")

        def fake_get(url, params=None, timeout=None):
            return httpx.Response(
                502, json={"error": "upstream_boom"}, request=httpx.Request("GET", url)
            )

        with (
            patch("app.tasksdk.fin_data_client.httpx.get", side_effect=fake_get),
            self.assertRaises(DataError) as ctx,
        ):
            http.get("/api/v1/realtime/quotes", source="/api/v1/realtime/quotes")
        self.assertEqual(ctx.exception.source, "/api/v1/realtime/quotes")
        self.assertEqual(ctx.exception.status, 502)
        self.assertIn("upstream_boom", str(ctx.exception))

    def test_timeout_becomes_dataerror(self):
        http = FinDataClient(base_url="http://127.0.0.1:8000", timeout=8.0)

        def fake_get(url, params=None, timeout=None):
            raise httpx.ReadTimeout("read timed out", request=httpx.Request("GET", url))

        with (
            patch("app.tasksdk.fin_data_client.httpx.get", side_effect=fake_get),
            self.assertRaises(DataError) as ctx,
        ):
            http.get("/api/v1/realtime/quotes", source="/api/v1/realtime/quotes")
        self.assertEqual(ctx.exception.source, "/api/v1/realtime/quotes")
        self.assertIn("timeout", str(ctx.exception).lower())

    def test_ifund_without_token_health_ok_business_errors(self):
        ifund = IfundClient(base_url="http://127.0.0.1:8003", token="")

        def fake_request(
            method, url, params=None, json=None, headers=None, timeout=None
        ):
            if url.endswith("/api/health"):
                return httpx.Response(
                    200, json={"ok": True}, request=httpx.Request(method, url)
                )
            return httpx.Response(
                401,
                json={"detail": "missing token"},
                request=httpx.Request(method, url),
            )

        with patch("app.tasksdk.ifund_client.httpx.request", side_effect=fake_request):
            self.assertTrue(ifund.health().get("ok"))
            with self.assertRaises(DataError) as ctx:
                ifund.detail("000001")
            self.assertEqual(ctx.exception.status, 401)
            self.assertEqual(ctx.exception.source, "/api/fund/000001")


class CalcTests(unittest.TestCase):
    def test_ma_pct_change_volume_ratio(self):
        closes = [10, 12, 9, 15]
        self.assertEqual(calc.ma(closes, 2), [None, 11.0, 10.5, 12.0])
        self.assertEqual(calc.pct_change(closes, 1)[1], 0.2)
        self.assertIsNone(calc.pct_change(closes, 1)[0])
        self.assertAlmostEqual(
            calc.volume_ratio([10, 10, 10, 10, 10, 20], window=5), 2.0
        )
        self.assertIsNone(calc.volume_ratio([1, 2], window=5))


@unittest.skipUnless(FIN_DATA_UP, "fin-data :8000 unavailable")
class LiveFinDataSmokeTests(unittest.TestCase):
    def test_live_quote_sh000001(self):
        out = quote("sh000001", market="A")
        self.assertTrue(out["symbol"])
        self.assertIsNotNone(out["last"])
        self.assertTrue(out["source"])

    def test_live_gold(self):
        out = gold()
        self.assertEqual(out["symbol"], "hf_XAU")
        self.assertIsNotNone(out["last"])


@unittest.skipUnless(IFUND_UP, "ifund :8003 unavailable")
class LiveIfundSmokeTests(unittest.TestCase):
    def test_live_health_no_token(self):
        payload = IfundClient(token="").health()
        self.assertTrue(payload)


if __name__ == "__main__":
    unittest.main()
