# -*- coding: utf-8 -*-
"""quotes：52 周资格（场内 ETF / 场外 .OF）与 ETF 日线兜底。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
_prev_db_path = os.environ.get("DB_PATH")
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_AGIM_ENABLED"] = "0"


def setUpModule():
    os.environ["DB_PATH"] = _db.name
    os.environ["MYFUND_AGIM_ENABLED"] = "0"


def tearDownModule():
    if _prev_db_path is None:
        os.environ.pop("DB_PATH", None)
    else:
        os.environ["DB_PATH"] = _prev_db_path


from app.quotes import (  # noqa: E402
    _etf_ts_codes,
    _extrema_hl,
    fetch_52w,
    is_52w_eligible,
    is_otc_fund,
)


class EligibilityTests(unittest.TestCase):
    def test_stock_hk_us_always_eligible(self):
        self.assertTrue(is_52w_eligible("stock", "CN", "600519"))
        self.assertTrue(is_52w_eligible("hk", "HK", "00700"))
        self.assertTrue(is_52w_eligible("us", "US", "AAPL"))

    def test_listed_etf_eligible(self):
        self.assertTrue(is_52w_eligible("fund", "CN", "588200"))
        self.assertTrue(is_52w_eligible("fund", None, "159915"))

    def test_otc_fund_not_eligible(self):
        self.assertFalse(is_52w_eligible("fund", None, "005827.OF"))
        self.assertFalse(is_52w_eligible("fund", None, "005827.of"))
        self.assertFalse(is_otc_fund("588200"))
        self.assertTrue(is_otc_fund("005827.OF"))

    def test_fund_without_symbol_not_eligible(self):
        self.assertFalse(is_52w_eligible("fund", None))
        self.assertFalse(is_52w_eligible("fund", None, ""))

    def test_etf_ts_codes_order(self):
        self.assertEqual(_etf_ts_codes("588200"), ["588200.SH", "588200.SZ"])
        self.assertEqual(_etf_ts_codes("159915"), ["159915.SZ", "159915.SH"])


class ExtremaTests(unittest.TestCase):
    def test_extrema_hl(self):
        rows = [
            {"high": 1.2, "low": 1.0},
            {"h": 1.5, "l": 0.9},
            {"high": None, "low": 1.1},
        ]
        self.assertEqual(_extrema_hl(rows), (1.5, 0.9))


class Fetch52wFundTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # 52w TTL 进程缓存会跨用例污染（前一个用例缓存同 symbol），每用例清空
        import app.quotes as quotes_mod

        quotes_mod._52W_CACHE.clear()

    async def test_etf_daily_fallback_when_local_daily_empty(self):
        async def fake_get(path, params, timeout=15):
            if path.endswith("/xtick/kline-local"):
                return {"rows": []}
            if path.endswith("/tushare/etf/daily"):
                self.assertEqual(params["ts_code"], "588200.SH")
                return {
                    "items": [
                        {"high": 1.3, "low": 1.1},
                        {"high": 1.8, "low": 1.0},
                    ]
                }
            raise AssertionError(path)

        with patch("app.quotes._proxy_get", new=AsyncMock(side_effect=fake_get)):
            hi, lo = await fetch_52w("588200", "fund")
        self.assertEqual((hi, lo), (1.8, 1.0))

    async def test_local_daily_rows_used_when_present(self):
        async def fake_get(path, params, timeout=15):
            if path.endswith("/xtick/kline-local"):
                return {"rows": [{"high": 2.0, "low": 1.5}]}
            raise AssertionError("etf/daily should not be called")

        with patch("app.quotes._proxy_get", new=AsyncMock(side_effect=fake_get)):
            hi, lo = await fetch_52w("588200", "fund")
        self.assertEqual((hi, lo), (2.0, 1.5))

    async def test_empty_52w_warns_and_is_not_cached(self):
        empty = AsyncMock(return_value=(None, None))
        with (
            patch("app.quotes._fetch_52w_uncached", new=empty),
            self.assertLogs("app.quotes", level="WARNING") as logs,
        ):
            self.assertEqual(await fetch_52w("588200", "fund"), (None, None))
            self.assertEqual(await fetch_52w("588200", "fund"), (None, None))
        self.assertEqual(empty.await_count, 2)
        self.assertTrue(any("skip cache" in line for line in logs.output))


if __name__ == "__main__":
    unittest.main()
