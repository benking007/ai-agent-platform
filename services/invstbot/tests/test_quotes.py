# -*- coding: utf-8 -*-
"""quotes：52 周资格（场内 ETF / 场外 .OF）与 ETF 日线兜底。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, Mock, patch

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


from app.findata_http import public_brand_path  # noqa: E402
from app.quotes import (  # noqa: E402
    _etf_ts_codes,
    _extrema_hl,
    _refresh_quotes_inner,
    clear_realtime_quote_memory,
    fetch_52w,
    fetch_realtime_map,
    is_52w_eligible,
    is_otc_fund,
    quote_fetch_degraded,
    to_quote_symbol,
)


def _branded_http_suffix(path: str, suffix: str) -> bool:
    """Match default findata path or the dual-mount tushare alias."""
    return public_brand_path(path).endswith(f"/findata/{suffix}")


class EligibilityTests(unittest.TestCase):
    def test_quote_symbol_compatibility_uses_identity_resolver(self):
        cases = {
            ("600519", "stock", None, None): "sh600519",
            ("000001", "stock", None, None): "sz000001",
            ("430047", "stock", None, None): "bj430047",
            ("00700", "hk", None, None): "hk00700",
            ("AAPL", "us", None, None): "usAAPL",
            ("588200", "fund", None, None): "sh588200",
            ("159915", "fund", None, None): "sz159915",
            ("005827.OF", "fund", None, None): "sz005827",
        }
        for args, expected in cases.items():
            with self.subTest(args=args):
                self.assertEqual(to_quote_symbol(*args), expected)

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
        self.assertTrue(is_otc_fund("005827"))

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

    async def test_fund_52w_uses_tushare_etf_daily(self):
        async def fake_get(path, params, timeout=15):
            if _branded_http_suffix(path, "etf/daily"):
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

    async def test_stock_52w_uses_tushare_stock_daily(self):
        def fake_daily(symbol, start, end, limit=250):
            self.assertEqual(symbol, "600519")
            self.assertNotIn("ts_code", symbol)
            return [
                {"high": "2.0", "low": "1.5"},
                {"high": "2.5", "low": "1.2"},
            ]

        with (
            patch("app.quotes._fetch_open_daily", new=fake_daily),
            patch("app.quotes._proxy_get", new=AsyncMock()) as proxied,
        ):
            hi, lo = await fetch_52w("600519", "stock")
        self.assertEqual((hi, lo), (2.5, 1.2))
        proxied.assert_not_awaited()

    async def test_hk_52w_uses_tushare_hk_daily(self):
        async def fake_get(path, params, timeout=15):
            if _branded_http_suffix(path, "hk/quote/daily"):
                self.assertEqual(params["ts_code"], "00700.HK")
                return {"items": [{"high": 300.0, "low": 250.0}]}
            raise AssertionError(path)

        with patch("app.quotes._proxy_get", new=AsyncMock(side_effect=fake_get)):
            hi, lo = await fetch_52w("00700", "hk")
        self.assertEqual((hi, lo), (300.0, 250.0))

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

    async def test_equivalent_symbols_share_normalized_cache_key(self):
        fetch = AsyncMock(return_value=(2.0, 1.0))
        with patch("app.quotes._fetch_52w_uncached", new=fetch):
            self.assertEqual(await fetch_52w("588200.SH", "fund"), (2.0, 1.0))
            self.assertEqual(await fetch_52w("588200", "fund"), (2.0, 1.0))
        fetch.assert_awaited_once_with("588200", "fund")


class RefreshTransactionBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_network_fetches_finish_before_upsert_transaction_starts(self):
        events = []
        transaction_active = False

        class RecordingConnection:
            def __enter__(self):
                nonlocal transaction_active
                self.assert_not_active()
                transaction_active = True
                events.append("transaction_enter")
                return self

            def __exit__(self, exc_type, exc, tb):
                nonlocal transaction_active
                transaction_active = False
                events.append("transaction_exit")

            @staticmethod
            def assert_not_active():
                if transaction_active:
                    raise AssertionError("transaction already active")

        async def fake_realtime(symbols):
            self.assertFalse(transaction_active)
            events.append("fetch_realtime")
            return {symbol: {"last": 10} for symbol in symbols}

        async def fake_52w(symbol, kind, *, rate_limit=False):
            self.assertFalse(transaction_active)
            events.append(f"fetch_52w:{symbol}")
            return 12.0, 8.0

        def fake_upsert(conn, row):
            self.assertTrue(transaction_active)
            events.append(f"upsert:{row['symbol']}")

        items = [
            {"id": 1, "symbol": "600000", "type": "stock", "market": "CN"},
            {"id": 2, "symbol": "000001", "type": "stock", "market": "CN"},
        ]
        with (
            patch("app.quotes.fetch_realtime_map", new=fake_realtime),
            patch("app.quotes.fetch_52w", new=fake_52w),
            patch("app.quotes.get_conn", return_value=RecordingConnection()),
            patch("app.quotes.upsert_quote_row", new=fake_upsert),
        ):
            stats = await _refresh_quotes_inner(
                items, with_52w=True, rate_limit_52w=True
            )

        self.assertEqual(stats, {"refreshed": 2, "failed": 0, "w52": 2})
        self.assertEqual(
            events,
            [
                "fetch_realtime",
                "fetch_52w:600000",
                "fetch_52w:000001",
                "transaction_enter",
                "upsert:600000",
                "upsert:000001",
                "transaction_exit",
            ],
        )


class _Upstream(Exception):
    def __init__(self, status_code, detail):
        super().__init__(repr(detail))
        self.status_code = status_code
        self.detail = detail


def _timeout():
    return _Upstream(504, {"error_code": "upstream_timeout", "retryable": True})


class RealtimeQuoteRetryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        clear_realtime_quote_memory()

    def _open_quote(self, symbol: str, last):
        key = symbol.lower()
        return {
            "items_by_symbol": {key: {"symbol": key, "last": last}},
            "partial": False,
            "failed_batches": [],
        }

    async def test_transient_timeout_retries_then_hard_fails_without_cache(self):
        opened = Mock(side_effect=_timeout())
        sleep = AsyncMock()
        with (
            patch("app.quotes._fetch_open_realtime", new=opened),
            patch("app.quotes.asyncio.sleep", new=sleep),
            self.assertLogs("app.quotes", level="WARNING") as logs,
        ):
            with self.assertRaises(_Upstream):
                await fetch_realtime_map(["sh600000"])
        self.assertEqual(opened.call_count, 2)
        sleep.assert_awaited()
        self.assertFalse(quote_fetch_degraded())
        self.assertTrue(any("hard-fail" in line for line in logs.output))

    async def test_non_retryable_client_error_is_single_attempt(self):
        opened = Mock(
            side_effect=_Upstream(400, {"retryable": False, "error_code": "bad_symbol"})
        )
        sleep = AsyncMock()
        with (
            patch("app.quotes._fetch_open_realtime", new=opened),
            patch("app.quotes.asyncio.sleep", new=sleep),
        ):
            with self.assertRaises(_Upstream):
                await fetch_realtime_map(["sh600000"])
        self.assertEqual(opened.call_count, 1)
        sleep.assert_not_awaited()

    async def test_retry_then_success_does_not_degrade(self):
        opened = Mock(
            side_effect=[
                _timeout(),
                self._open_quote("sh600000", 8),
            ]
        )
        with (
            patch("app.quotes._fetch_open_realtime", new=opened),
            patch("app.quotes.asyncio.sleep", new=AsyncMock()),
        ):
            got = await fetch_realtime_map(["SH600000"])
        self.assertEqual(got["sh600000"]["last"], 8)
        self.assertFalse(quote_fetch_degraded())
        self.assertEqual(opened.call_count, 2)

    async def test_exhausted_timeout_degrades_to_last_good_memory_cache(self):
        key = to_quote_symbol("600000", "stock", "CN")
        proxy = Mock(
            side_effect=[
                self._open_quote(key, 11),
                _timeout(),
                _timeout(),
            ]
        )
        upsert = MagicMock()
        with (
            patch("app.quotes._fetch_open_realtime", new=proxy),
            patch("app.quotes.asyncio.sleep", new=AsyncMock()),
            patch("app.quotes.upsert_quote_row", new=upsert),
            patch("app.quotes.fetch_52w", new=AsyncMock(side_effect=AssertionError("52w"))),
            self.assertLogs("app.quotes", level="WARNING") as logs,
        ):
            seeded = await fetch_realtime_map([key])
            self.assertEqual(seeded[key.lower()]["last"], 11)
            self.assertFalse(quote_fetch_degraded())
            stats = await _refresh_quotes_inner(
                [{"id": 1, "symbol": "600000", "type": "stock", "market": "CN"}],
                with_52w=True,
                rate_limit_52w=False,
            )
        self.assertEqual(stats["refreshed"], 0)
        self.assertEqual(stats["failed"], 0)
        self.assertEqual(stats["w52"], 0)
        self.assertEqual(stats["degraded"], 1)
        upsert.assert_not_called()
        self.assertEqual(proxy.call_count, 3)
        self.assertTrue(any("degraded to last good cache" in line for line in logs.output))
        self.assertTrue(any("skip quote_cache upsert" in line for line in logs.output))

    async def test_refresh_degrades_to_quote_cache_without_upsert(self):
        class _Rows:
            def __init__(self, rows):
                self._rows = rows

            def fetchall(self):
                return self._rows

        class _Conn:
            def __init__(self, rows):
                self._rows = rows
                self.sql: list[str] = []

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def execute(self, sql, params=()):
                self.sql.append(str(sql))
                upper = str(sql).upper()
                if "INSERT" in upper or "UPDATE" in upper:
                    raise AssertionError(sql)
                return _Rows(self._rows)

        conn = _Conn([{"symbol": "600000"}])
        proxy = Mock(side_effect=RuntimeError("upstream down"))
        with (
            patch("app.quotes._fetch_open_realtime", new=proxy),
            patch("app.quotes.get_conn", return_value=conn),
        ):
            stats = await _refresh_quotes_inner(
                [{"id": 1, "symbol": "600000", "type": "stock", "market": "CN"}],
                with_52w=False,
                rate_limit_52w=False,
            )
        self.assertEqual(
            stats, {"refreshed": 0, "failed": 0, "degraded": 1, "w52": 0}
        )
        self.assertEqual(proxy.call_count, 1)
        self.assertTrue(any("quote_cache" in sql for sql in conn.sql))

    async def test_refresh_hard_fails_when_no_cache_exists(self):
        class _Conn:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def execute(self, sql, params=()):
                class _Rows:
                    def fetchall(self):
                        return []

                return _Rows()

        proxy = Mock(side_effect=RuntimeError("upstream down"))
        with (
            patch("app.quotes._fetch_open_realtime", new=proxy),
            patch("app.quotes.get_conn", return_value=_Conn()),
        ):
            stats = await _refresh_quotes_inner(
                [{"id": 1, "symbol": "600000", "type": "stock", "market": "CN"}],
                with_52w=False,
                rate_limit_52w=False,
            )
        self.assertEqual(stats, {"refreshed": 0, "failed": 1, "w52": 0})
        self.assertNotIn("degraded", stats)


if __name__ == "__main__":
    unittest.main()
