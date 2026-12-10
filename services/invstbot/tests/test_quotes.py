# -*- coding: utf-8 -*-
"""quotes：52 周资格（场内 ETF / 场外 .OF）与 ETF 日线兜底。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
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
    _change_text,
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


class _Page:
    def __init__(self, rows):
        self.rows = rows


class Fetch52wFundTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # 52w TTL 进程缓存会跨用例污染（前一个用例缓存同 symbol），每用例清空
        import app.quotes as quotes_mod

        quotes_mod._52W_CACHE.clear()

    async def test_fund_52w_reads_fund_daily_strings(self):
        seen = []

        def fake_rows(self, dataset_id, *, code=None, start=None, end=None, limit=None, **kwargs):
            seen.append((dataset_id, code, limit))
            return _Page(
                [
                    {"high": "1.3", "low": "1.1", "trade_date": "20260101"},
                    {"high": "1.8", "low": "1.0", "trade_date": "20260102"},
                ]
            )

        with (
            patch.dict(os.environ, {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch("app.quotes.OpenFinanceDbClient.get_rows", new=fake_rows),
            patch("app.proxy._proxy_get", new=AsyncMock()) as proxied,
        ):
            hi, lo = await fetch_52w("588200", "fund")
        self.assertEqual(seen[0][0], "fund_daily")
        self.assertEqual(seen[0][1], "588200.SH")
        self.assertEqual((hi, lo), ("1.8", "1.0"))
        self.assertIsInstance(hi, str)
        self.assertIsInstance(lo, str)
        proxied.assert_not_awaited()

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
            patch("app.proxy._proxy_get", new=AsyncMock()) as proxied,
        ):
            hi, lo = await fetch_52w("600519", "stock")
        self.assertEqual((hi, lo), ("2.5", "1.2"))
        proxied.assert_not_awaited()

    async def test_hk_52w_reads_hk_daily_strings(self):
        seen = []

        def fake_rows(self, dataset_id, *, code=None, start=None, end=None, limit=None, **kwargs):
            seen.append((dataset_id, code))
            return _Page([{"high": "300.5", "low": "250.25", "trade_date": "20261208"}])

        with (
            patch.dict(os.environ, {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch("app.quotes.OpenFinanceDbClient.get_rows", new=fake_rows),
            patch("app.proxy._proxy_get", new=AsyncMock()) as proxied,
        ):
            hi, lo = await fetch_52w("00700", "hk")
        self.assertEqual(seen, [("hk_daily", "00700.HK")])
        self.assertEqual((hi, lo), ("300.5", "250.25"))
        proxied.assert_not_awaited()

    async def test_us_52w_reads_us_daily_not_web_history(self):
        seen = []

        def fake_rows(self, dataset_id, *, code=None, start=None, end=None, limit=None, **kwargs):
            seen.append((dataset_id, code, limit))
            return _Page(
                [
                    {"high": "190.10", "low": "180.00", "trade_date": "20261207"},
                    {"high": "191.00", "low": "179.50", "trade_date": "20261208"},
                ]
            )

        with (
            patch.dict(os.environ, {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch("app.quotes.OpenFinanceDbClient.get_rows", new=fake_rows),
            patch("app.proxy._proxy_get", new=AsyncMock()) as proxied,
        ):
            hi, lo = await fetch_52w("AAPL", "us")
        self.assertEqual(seen, [("us_daily", "AAPL", 250)])
        self.assertEqual((hi, lo), ("191.00", "179.50"))
        proxied.assert_not_awaited()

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


class OpenWatchlistQuoteTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        clear_realtime_quote_memory()

    async def test_hk_and_etf_realtime_keep_decimal_strings(self):
        calls = []

        def fake_rt(self, dataset_id, codes):
            calls.append((dataset_id, list(codes)))
            if dataset_id == "rt_hk_k":
                return {
                    "rows": [
                        {
                            "ts_code": "00700.HK",
                            "close": "320.50",
                            "pre_close": "300.00",
                            "high": "321.00",
                            "low": "319.00",
                            "stale": False,
                        }
                    ]
                }
            return {
                "rows": [
                    {
                        "ts_code": "588200.SH",
                        "close": "1.20",
                        "pre_close": "1.00",
                        "high": "1.21",
                        "low": "1.19",
                        "stale": False,
                    }
                ]
            }

        with (
            patch.dict(os.environ, {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch("app.quotes.OpenFinanceDbClient.get_realtime", new=fake_rt),
            patch("app.quotes.OpenFinanceDbClient.get_rows", new=Mock(side_effect=AssertionError("daily"))),
            patch("app.proxy._proxy_get", new=AsyncMock()) as proxied,
        ):
            got = await fetch_realtime_map(["hk00700", "sh588200"])
        self.assertEqual(got["hk00700"]["last"], "320.50")
        self.assertEqual(got["hk00700"]["change_percent"], _change_text("320.50", "300.00"))
        self.assertIsInstance(got["hk00700"]["last"], str)
        self.assertIsInstance(got["hk00700"]["change_percent"], str)
        self.assertEqual(got["sh588200"]["quote_source"], "open_financedb:rt_etf_k")
        self.assertEqual(got["sh588200"]["last"], "1.20")
        self.assertIn(("rt_hk_k", ["00700.HK"]), calls)
        self.assertIn(("rt_etf_k", ["588200.SH"]), calls)
        proxied.assert_not_awaited()

    async def test_stale_hk_quote_falls_back_to_hk_daily_string(self):
        def fake_rt(self, dataset_id, codes):
            return {
                "rows": [
                    {
                        "ts_code": "00700.HK",
                        "close": "1",
                        "pre_close": "1",
                        "stale": True,
                    }
                ],
                "missing_codes": [],
            }

        seen = []

        def fake_rows(self, dataset_id, *, code=None, start=None, end=None, limit=None, **kwargs):
            seen.append((dataset_id, code, limit))
            return _Page(
                [
                    {
                        "close": "320",
                        "pre_close": "300",
                        "pct_chg": "6.666",
                        "high": "321",
                        "low": "299",
                        "trade_date": "20261208",
                    }
                ]
            )

        with (
            patch.dict(os.environ, {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch("app.quotes.OpenFinanceDbClient.get_realtime", new=fake_rt),
            patch("app.quotes.OpenFinanceDbClient.get_rows", new=fake_rows),
        ):
            got = await fetch_realtime_map(["hk00700"])
        self.assertEqual(seen, [("hk_daily", "00700.HK", 1)])
        self.assertEqual(got["hk00700"]["last"], "320")
        self.assertEqual(got["hk00700"]["change_percent"], "6.666")
        self.assertEqual(got["hk00700"]["quote_source"], "open_financedb:hk_daily")
        self.assertIsInstance(got["hk00700"]["change_percent"], str)

    async def test_us_last_reads_us_daily_and_fx_is_not_fetched(self):
        seen = []

        def fake_rows(self, dataset_id, *, code=None, start=None, end=None, limit=None, **kwargs):
            seen.append((dataset_id, code, limit))
            return _Page(
                [
                    {
                        "close": "190.10",
                        "pre_close": "188.00",
                        "pct_change": "1.117",
                        "high": "191.00",
                        "low": "189.00",
                        "trade_date": "20261208",
                    }
                ]
            )

        def fake_rt(self, dataset_id, codes):
            seen.append(("rt", dataset_id, list(codes)))
            return {"rows": [], "missing_codes": list(codes)}

        with (
            patch.dict(os.environ, {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch("app.quotes.OpenFinanceDbClient.get_rows", new=fake_rows),
            patch("app.quotes.OpenFinanceDbClient.get_realtime", new=fake_rt),
            patch("app.proxy._proxy_get", new=AsyncMock()) as proxied,
        ):
            got = await fetch_realtime_map(["usAAPL", "whUSDCNY", "EURUSD", "USDCNY"])
        self.assertIn(("rt", "rt_us_k", ["AAPL"]), seen)
        self.assertEqual(
            [item for item in seen if item[0] != "rt"],
            [("us_daily", "AAPL", 1)],
        )
        self.assertEqual(got["usaapl"]["last"], "190.10")
        self.assertEqual(got["usaapl"]["change_percent"], "1.117")
        self.assertEqual(got["usaapl"]["quote_source"], "open_financedb:us_daily")
        self.assertIsInstance(got["usaapl"]["last"], str)
        self.assertNotIn("whusdcny", got)
        self.assertNotIn("eurusd", got)
        self.assertNotIn("usdcny", got)
        proxied.assert_not_awaited()

    async def test_quote_batch_reads_us_daily_and_skips_fx(self):
        from app.proxy import quote_batch

        def fake_rows(self, dataset_id, *, code=None, start=None, end=None, limit=None, **kwargs):
            return _Page(
                [
                    {
                        "ts_code": "AAPL",
                        "close": "190.10",
                        "pre_close": "188.00",
                        "pct_change": "1.117",
                        "trade_date": "20261208",
                    }
                ]
            )

        def fake_rt(self, dataset_id, codes):
            return {"rows": [], "missing_codes": list(codes)}

        with (
            patch.dict(os.environ, {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch("app.quotes.OpenFinanceDbClient.get_rows", new=fake_rows),
            patch("app.quotes.OpenFinanceDbClient.get_realtime", new=fake_rt),
            patch("app.proxy._fin_data_get", new=AsyncMock()) as fin,
        ):
            payload = await quote_batch(symbols="usAAPL,whUSDCNY,EURUSD")
        self.assertEqual(payload["pending_finance_db"], [])
        self.assertEqual(payload["fin_data"], None)
        self.assertEqual([item["symbol"] for item in payload["items"]], ["usAAPL"])
        self.assertEqual(payload["items"][0]["last"], "190.10")
        self.assertEqual(payload["items"][0]["quote_source"], "open_financedb:us_daily")
        self.assertEqual(payload["source"], "open:realtime")
        fin.assert_not_awaited()

    async def test_shenzhen_000_reads_rt_k_and_shanghai_000_reads_rt_idx_k(self):
        from app.proxy import quote_batch

        calls = []

        def fake_rt(self, dataset_id, codes):
            calls.append((dataset_id, list(codes)))
            code = list(codes)[0]
            return {
                "rows": [
                    {
                        "ts_code": code,
                        "close": "10.25",
                        "pre_close": "10.00",
                        "stale": False,
                    }
                ],
                "missing_codes": [],
            }

        with (
            patch.dict(os.environ, {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch("app.quotes.OpenFinanceDbClient.get_realtime", new=fake_rt),
            patch("app.quotes.OpenFinanceDbClient.get_rows", new=Mock(side_effect=AssertionError("rows"))),
            patch("app.proxy._fin_data_get", new=AsyncMock()) as fin,
        ):
            payload = await quote_batch(symbols="sz000001,sh000001,000001.SZ,000001.SH")
        self.assertEqual(
            calls,
            [("rt_k", ["000001.SZ"]), ("rt_idx_k", ["000001.SH"])],
        )
        self.assertEqual({item["quote_source"] for item in payload["items"]}, {"open_financedb:rt_k", "open_financedb:rt_idx_k"})
        self.assertIsInstance(payload["items"][0]["last"], str)
        fin.assert_not_awaited()

    async def test_us_indexes_are_not_sent_to_us_daily(self):
        from app.quotes import classify_watchlist_symbols

        _realtime, us, _precious, indexes, pending = classify_watchlist_symbols(
            ["usNDX", "usSPX", "usDJI", "usIXIC", "usAAPL", "usRUT", "usVIX"]
        )
        self.assertEqual(us, ["usAAPL"])
        self.assertEqual(indexes, ["usNDX", "usSPX", "usDJI", "usIXIC"])
        self.assertEqual(pending, [])
        seen = []

        def fake_rows(self, dataset_id, *, code=None, start=None, end=None, limit=None, **kwargs):
            seen.append((dataset_id, code))
            return _Page([])

        def fake_rt(self, dataset_id, codes):
            seen.append(("rt", dataset_id, list(codes)))
            return {"rows": [], "missing_codes": list(codes)}

        with (
            patch.dict(os.environ, {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch("app.quotes.OpenFinanceDbClient.get_rows", new=fake_rows),
            patch("app.quotes.OpenFinanceDbClient.get_realtime", new=fake_rt),
            patch("app.proxy._proxy_get", new=AsyncMock(return_value={"items": []})) as proxied,
        ):
            await fetch_realtime_map(["usNDX", "usSPX", "usDJI", "usAAPL", "usRUT"])
            hi, lo = await fetch_52w("usNDX", "us")
        self.assertIn(("rt", "rt_global_idx", ["NDX", "SPX", "DJI"]), seen)
        self.assertIn(("us_daily", "AAPL"), seen)
        self.assertNotIn(("us_daily", "NDX"), seen)
        self.assertNotIn(("us_daily", "RUT"), seen)
        self.assertIsNone(hi)
        self.assertIsNone(lo)
        proxied.assert_not_awaited()

    async def test_etf_prefixes_bse_mapping_and_sw_fallback(self):
        from types import SimpleNamespace

        from app.open_financedb import OpenFinanceDbError
        from app.quotes import _BSE_MAP, classify_watchlist_symbols, load_watchlist_open_quotes
        import app.quotes as quotes

        realtime, _us, _precious, _indexes, pending = classify_watchlist_symbols(
            ["sh501018", "sh508000", "sz180101", "sh880001", "sh900901", "sz131810", "bj830001", "801010.SI"]
        )
        self.assertIn("sh501018", realtime)
        self.assertIn("bj830001", realtime)
        self.assertIn("801010.SI", realtime)
        self.assertNotIn("sh900901", realtime)
        self.assertNotIn("sz131810", realtime)
        self.assertIn("sh880001", pending)
        quotes._BSE_MAP = None
        calls = []

        def fake_rows(self, dataset_id, **kwargs):
            calls.append(("rows", dataset_id, kwargs.get("code"), kwargs.get("limit")))
            page = lambda rows: SimpleNamespace(rows=rows, next_cursor=None, fields=[])
            if dataset_id == "bse_mapping":
                return page([{"o_code": "830001.BJ", "n_code": "920001.BJ"}])
            if dataset_id == "sw_daily":
                return page([{"ts_code": "801010.SI", "trade_date": "20261209", "pct_change": "1.25", "close": "1000"}])
            if dataset_id == "fund_daily":
                return page([{"ts_code": kwargs.get("code"), "trade_date": "20261209", "pct_chg": "0.5", "close": "1.2"}])
            raise AssertionError(dataset_id)

        def fake_rt(self, dataset_id, codes):
            calls.append(("rt", dataset_id, list(codes)))
            if dataset_id == "rt_sw_k":
                raise OpenFinanceDbError("missing", status=404, error_code="not_found")
            if dataset_id == "rt_etf_k":
                missing = [code for code in codes if code == "508000.SH"]
                rows = [
                    {
                        "ts_code": code,
                        "close": "3.30",
                        "pre_close": "3.00",
                        "stale": False,
                    }
                    for code in codes
                    if code not in missing
                ]
                return {"rows": rows, "missing_codes": missing}
            return {
                "rows": [
                    {"ts_code": code, "close": "3.30", "pre_close": "3.00", "stale": False}
                    for code in codes
                ],
                "missing_codes": [],
            }

        with (
            patch.dict(os.environ, {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch("app.quotes.OpenFinanceDbClient.get_rows", new=fake_rows),
            patch("app.quotes.OpenFinanceDbClient.get_realtime", new=fake_rt),
        ):
            _raw, mapped = load_watchlist_open_quotes(
                ["sh501018", "sh508000", "bj830001", "801010.SI", "sh900901"]
            )
        quotes._BSE_MAP = None
        self.assertIn(("rt", "rt_k", ["920001.BJ"]), calls)
        self.assertNotIn(("rt", "rt_k", ["830001.BJ"]), calls)
        self.assertEqual(mapped["bj830001"]["quote_source"], "open_financedb:rt_k")
        self.assertEqual(mapped["801010.si"]["quote_source"], "open_financedb:sw_daily")
        self.assertEqual(mapped["801010.si"]["change_percent"], "1.25")
        self.assertEqual(mapped["sh508000"]["quote_source"], "open_financedb:fund_daily")
        self.assertNotIn("sh900901", mapped)
        self.assertTrue(all(call[3] is None or call[3] <= 1000 for call in calls if call[0] == "rows"))
        self.assertIsNone(_BSE_MAP)

    async def test_unmatched_realtime_symbols_stay_empty(self):
        from app.proxy import quote_batch

        with (
            patch.dict(os.environ, {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch("app.quotes.OpenFinanceDbClient.get_realtime", new=Mock(side_effect=AssertionError("rt"))),
            patch("app.proxy._fin_data_get", new=AsyncMock(side_effect=AssertionError("fin-data"))),
        ):
            got = await fetch_realtime_map(["sh880001", "sh900901", "sz131810"])
            payload = await quote_batch(symbols="sh880001,sh900901,sz131810")
        self.assertEqual(got, {})
        self.assertEqual(payload["items"], [])
        self.assertEqual(payload["pending_finance_db"], [])
        self.assertIsNone(payload["fin_data"])

    async def test_fund_estimate_hsi_ndx_spx_skip_fin_data(self):
        from types import SimpleNamespace

        from app.fund_estimate import FundDataClient, _REALTIME_QUOTES_CACHE

        _REALTIME_QUOTES_CACHE.clear()
        calls = []

        fresh = datetime.now(timezone.utc).isoformat()

        def fake_rt(self, dataset_id, codes):
            calls.append(("rt", dataset_id, list(codes)))
            if dataset_id != "rt_global_idx":
                raise AssertionError((dataset_id, list(codes)))
            rows = []
            missing = []
            for code in codes:
                if code == "SPX":
                    missing.append(code)
                    continue
                rows.append(
                    {
                        "ts_code": code,
                        "close": "20" if code == "HSI" else "100",
                        "pre_close": "19" if code == "HSI" else "99",
                        "collected_at": fresh,
                        "stale": False,
                    }
                )
            return {"rows": rows, "missing_codes": missing}

        def fake_rows(self, dataset_id, **kwargs):
            calls.append(("rows", dataset_id, kwargs.get("code"), kwargs.get("limit")))
            if dataset_id == "index_global" and kwargs.get("code") == "NDX":
                return SimpleNamespace(
                    rows=[{"trade_date": "20261209", "close": "20000", "pct_chg": "0.8"}],
                    next_cursor=None,
                    fields=[],
                )
            if dataset_id == "index_global":
                return SimpleNamespace(rows=[], next_cursor=None, fields=[])
            raise AssertionError((dataset_id, kwargs.get("code")))

        async def soft(url, params=None, **kwargs):
            calls.append(("fin", url, params))
            return {"items": []}

        client = FundDataClient.__new__(FundDataClient)
        client.fin_base = "http://fin.invalid"
        with (
            patch.dict(os.environ, {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch("app.quotes.OpenFinanceDbClient.get_realtime", new=fake_rt),
            patch("app.quotes.OpenFinanceDbClient.get_rows", new=fake_rows),
            patch("app.fund_estimate._soft_get", new=soft),
        ):
            out = await client.realtime_quotes(["hkHSI", "usNDX", "usSPX", "usDJI"])
        self.assertEqual(out["hkHSI"]["quote_source"], "open_financedb:rt_global_idx")
        self.assertNotIn("02800", str(calls))
        self.assertEqual(out["usDJI"]["quote_source"], "open_financedb:rt_global_idx")
        self.assertEqual(out["usNDX"]["quote_source"], "open_financedb:rt_global_idx")
        self.assertNotIn("usSPX", out)
        self.assertNotIn("IXIC", str(calls))
        self.assertTrue(all(call[0] != "fin" for call in calls))
        self.assertTrue(
            all(call[3] is None or call[3] <= 1000 for call in calls if call[0] == "rows")
        )
        _REALTIME_QUOTES_CACHE.clear()

    async def test_hk_index_older_than_20_minutes_uses_daily_and_alias_maps_to_canonical(self):
        from types import SimpleNamespace

        from app.quotes import load_global_index_quotes

        old = (datetime.now(timezone.utc) - timedelta(minutes=25)).isoformat()
        fresh = datetime.now(timezone.utc).isoformat()
        calls = []

        def fake_rt(self, dataset_id, codes):
            calls.append((dataset_id, list(codes)))
            rows = []
            for code in codes:
                rows.append(
                    {
                        "ts_code": code,
                        "close": "18000" if code == "HSI" else "40000",
                        "pre_close": "17900" if code == "HSI" else "39900",
                        "collected_at": old if code == "HSI" else fresh,
                        "stale": code == "DJI",
                    }
                )
            return {"rows": rows, "missing_codes": []}

        def fake_rows(self, dataset_id, **kwargs):
            limit = kwargs.get("limit") or 1
            if limit > 1000:
                raise AssertionError(limit)
            if dataset_id != "index_global" or kwargs.get("code") != "HSI":
                raise AssertionError((dataset_id, kwargs.get("code")))
            return SimpleNamespace(
                rows=[{"trade_date": "20261209", "close": "17000", "pct_chg": "0.2"}],
                next_cursor=None,
                fields=[],
            )

        with (
            patch.dict(os.environ, {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch("app.quotes.OpenFinanceDbClient.get_realtime", new=fake_rt),
            patch("app.quotes.OpenFinanceDbClient.get_rows", new=fake_rows),
        ):
            got = load_global_index_quotes(["hkHSI", "usDJIA", "usCOMP", "usINX"])
        self.assertEqual(calls, [("rt_global_idx", ["HSI", "DJI", "IXIC", "SPX"])])
        self.assertEqual(got["hkhsi"]["quote_source"], "open_financedb:index_global")
        self.assertEqual(got["usdjia"]["quote_source"], "open_financedb:rt_global_idx")
        self.assertEqual(got["uscomp"]["quote_source"], "open_financedb:rt_global_idx")
        self.assertEqual(got["uscomp"]["symbol"], "usCOMP")
        self.assertEqual(got["usinx"]["quote_source"], "open_financedb:rt_global_idx")

    async def test_us_k_snapshot_replaces_us_daily_and_missing_snapshot_does_not_call_fin_data(self):
        from app.quotes import load_us_quotes

        def fake_rt(self, dataset_id, codes):
            if dataset_id != "rt_us_k" or list(codes) != ["AAPL", "MSFT"]:
                raise AssertionError((dataset_id, list(codes)))
            return {
                "rows": [
                    {
                        "ts_code": "AAPL",
                        "close": "191.20",
                        "pre_close": "190.00",
                        "open": "190.50",
                        "high": "192.00",
                        "low": "190.10",
                        "stale": True,
                    }
                ],
                "missing_codes": ["MSFT"],
            }

        def fake_rows(self, dataset_id, **kwargs):
            if (dataset_id, kwargs.get("code")) != ("us_daily", "MSFT"):
                raise AssertionError((dataset_id, kwargs.get("code")))
            if (kwargs.get("limit") or 1) > 1000:
                raise AssertionError(kwargs.get("limit"))
            return _Page(
                [
                    {
                        "close": "400",
                        "pre_close": "390",
                        "pct_change": "2.5",
                        "trade_date": "20261208",
                    }
                ]
            )

        with (
            patch.dict(os.environ, {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch("app.quotes.OpenFinanceDbClient.get_realtime", new=fake_rt),
            patch("app.quotes.OpenFinanceDbClient.get_rows", new=fake_rows),
            patch("app.proxy._proxy_get", new=AsyncMock()) as proxied,
        ):
            got = load_us_quotes(["usAAPL", "usMSFT"])
        self.assertEqual(got["usaapl"]["quote_source"], "open_financedb:rt_us_k")
        self.assertEqual(got["usaapl"]["open"], "190.50")
        self.assertEqual(got["usmsft"]["quote_source"], "open_financedb:us_daily")
        proxied.assert_not_called()

    async def test_precious_reads_rt_precious_and_keeps_table_change_percent(self):
        calls = []

        def fake_rt(self, dataset_id, codes):
            calls.append((dataset_id, list(codes)))
            return {
                "rows": [
                    {
                        "ts_code": "XAUUSD",
                        "current_price": "2300.50",
                        "last_close": "2290.00",
                        "change": "10.50",
                        "change_percent": "0.46",
                        "high": "2310.00",
                        "low": "2288.00",
                        "stale": False,
                    },
                    {
                        "ts_code": "XAGUSD",
                        "current_price": "28.15",
                        "last_close": "27.90",
                        "change_percent": "0.896",
                        "stale": False,
                    },
                    {
                        "ts_code": "GC",
                        "current_price": "2312.1",
                        "last_close": "2300",
                        "change_percent": "0.526",
                        "stale": False,
                    },
                    {
                        "ts_code": "AU9999",
                        "current_price": "560.20",
                        "last_close": "555.00",
                        "change_percent": "0.937",
                        "stale": False,
                    },
                ],
                "missing_codes": [],
            }

        with (
            patch.dict(os.environ, {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch("app.quotes.OpenFinanceDbClient.get_realtime", new=fake_rt),
            patch("app.quotes.OpenFinanceDbClient.get_rows", new=Mock(side_effect=AssertionError("daily"))),
            patch("app.proxy._proxy_get", new=AsyncMock()) as proxied,
        ):
            got = await fetch_realtime_map(
                ["XAUUSD", "xagusd", "GC", "AU9999", "whUSDCNY", "EURUSD"]
            )
        self.assertEqual(calls, [("rt_precious", ["XAUUSD", "XAGUSD", "GC", "AU9999"])])
        self.assertEqual(got["xauusd"]["last"], "2300.50")
        self.assertEqual(got["xauusd"]["prev_close"], "2290.00")
        self.assertEqual(got["xauusd"]["change"], "10.50")
        self.assertEqual(got["xauusd"]["change_percent"], "0.46")
        self.assertIsInstance(got["xauusd"]["last"], str)
        self.assertIsInstance(got["xauusd"]["change_percent"], str)
        self.assertNotEqual(got["xauusd"]["change_percent"], _change_text("2300.50", "2290.00"))
        self.assertEqual(got["xauusd"]["quote_source"], "open_financedb:rt_precious")
        self.assertEqual(got["xagusd"]["last"], "28.15")
        self.assertEqual(got["gc"]["change_percent"], "0.526")
        self.assertEqual(got["au9999"]["last"], "560.20")
        self.assertNotIn("whusdcny", got)
        self.assertNotIn("eurusd", got)
        proxied.assert_not_awaited()

    async def test_stale_or_missing_precious_is_omitted_without_fin_data(self):
        def fake_rt(self, dataset_id, codes):
            return {
                "rows": [
                    {
                        "ts_code": "XAUUSD",
                        "current_price": "2300.50",
                        "last_close": "2290.00",
                        "change_percent": "0.46",
                        "stale": True,
                    },
                    {
                        "ts_code": "GC",
                        "current_price": "",
                        "last_close": "2300",
                        "change_percent": "0.526",
                        "stale": False,
                    },
                ],
                "missing_codes": ["XAGUSD", "AU9999"],
            }

        with (
            patch.dict(os.environ, {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch("app.quotes.OpenFinanceDbClient.get_realtime", new=fake_rt),
            patch("app.quotes.OpenFinanceDbClient.get_rows", new=Mock(side_effect=AssertionError("daily"))),
            patch("app.proxy._proxy_get", new=AsyncMock()) as proxied,
        ):
            got = await fetch_realtime_map(["XAUUSD", "XAGUSD", "GC", "AU9999"])
        self.assertEqual(got, {})
        proxied.assert_not_awaited()

    async def test_precious_realtime_unavailable_does_not_fall_back(self):
        from app.open_financedb import OpenFinanceDbError

        def fake_rt(self, dataset_id, codes):
            raise OpenFinanceDbError("down", status=503, error_code="realtime_unavailable")

        with (
            patch.dict(os.environ, {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch("app.quotes.OpenFinanceDbClient.get_realtime", new=fake_rt),
            patch("app.quotes.OpenFinanceDbClient.get_rows", new=Mock(side_effect=AssertionError("daily"))),
            patch("app.proxy._proxy_get", new=AsyncMock()) as proxied,
        ):
            got = await fetch_realtime_map(["XAUUSD"])
        self.assertEqual(got, {})
        proxied.assert_not_awaited()

    async def test_quote_batch_reads_precious_and_skips_fx(self):
        from app.proxy import quote_batch

        seen = []

        def fake_rt(self, dataset_id, codes):
            seen.append((dataset_id, list(codes)))
            return {
                "rows": [
                    {
                        "ts_code": "XAUUSD",
                        "current_price": "2300.50",
                        "last_close": "2290.00",
                        "change_percent": "0.46",
                        "stale": False,
                    }
                ],
                "missing_codes": [],
            }

        with (
            patch.dict(os.environ, {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch("app.quotes.OpenFinanceDbClient.get_realtime", new=fake_rt),
            patch("app.quotes.OpenFinanceDbClient.get_rows", new=Mock(side_effect=AssertionError("daily"))),
            patch("app.proxy._fin_data_get", new=AsyncMock()) as fin,
        ):
            payload = await quote_batch(symbols="XAUUSD,whUSDCNY,USDCNY")
        self.assertEqual(payload["pending_finance_db"], [])
        self.assertEqual(payload["fin_data"], None)
        self.assertEqual([item["symbol"] for item in payload["items"]], ["XAUUSD"])
        self.assertEqual(payload["items"][0]["last"], "2300.50")
        self.assertEqual(payload["items"][0]["change_percent"], "0.46")
        self.assertEqual(payload["items"][0]["quote_source"], "open_financedb:rt_precious")
        self.assertEqual(payload["source"], "open:realtime")
        self.assertEqual(payload["rows"][0]["ts_code"], "XAUUSD")
        self.assertEqual(seen, [("rt_precious", ["XAUUSD"])])
        fin.assert_not_awaited()

    async def test_a_share_000426_realtime_computes_decimal_change_pct_and_writes_quote_cache(self):
        from decimal import Decimal
        from app.quotes import _refresh_quotes_inner

        def fake_rt(self, dataset_id, codes):
            if dataset_id == "rt_k":
                by_code = {
                    "000426.SZ": {
                        "ts_code": "000426.SZ",
                        "name": "兴业银锡",
                        "close": "21.53",
                        "pre_close": "22.09",
                        "open": "21.89",
                        "high": "21.99",
                        "low": "21.28",
                        "source_time": "2026-12-09 15:00:00",
                        "stale": False,
                    },
                    "600519.SH": {
                        "ts_code": "600519.SH",
                        "name": "贵州茅台",
                        "close": "1530.00",
                        "pre_close": "1500.00",
                        "high": "1540.00",
                        "low": "1495.00",
                        "source_time": "2026-12-09 15:00:00",
                        "stale": False,
                    },
                    "300750.SZ": {
                        "ts_code": "300750.SZ",
                        "name": "宁德时代",
                        "close": "255.00",
                        "pre_close": "250.00",
                        "stale": False,
                    },
                    "688981.SH": {
                        "ts_code": "688981.SH",
                        "name": "中芯国际",
                        "close": "99.00",
                        "pre_close": "100.00",
                        "stale": False,
                    },
                    "920001.BJ": {
                        "ts_code": "920001.BJ",
                        "name": "北交示例",
                        "close": "11.00",
                        "pre_close": "10.00",
                        "stale": False,
                    },
                }
                return {
                    "rows": [by_code[c] for c in codes if c in by_code],
                    "missing_codes": [],
                }
            if dataset_id == "rt_hk_k":
                return {
                    "rows": [
                        {
                            "ts_code": "00100.HK",
                            "name": "MINIMAX-W",
                            "close": "177.00",
                            "pre_close": "170.00",
                            "source_time": "2026-12-09 16:00:00",
                            "stale": False,
                        }
                    ],
                    "missing_codes": [],
                }
            raise AssertionError(dataset_id)

        upserted: dict[str, dict] = {}

        class _DummyConn:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

        def capture_upsert(_conn, row):
            upserted[row["symbol"]] = dict(row)

        items = [
            {"id": 1, "symbol": "000426", "name": "兴业银锡", "type": "stock", "market": "CN"},
            {"id": 2, "symbol": "600519", "name": "贵州茅台", "type": "stock", "market": "CN"},
            {"id": 3, "symbol": "300750", "name": "宁德时代", "type": "stock", "market": "CN"},
            {"id": 4, "symbol": "688981", "name": "中芯国际", "type": "stock", "market": "CN"},
            {"id": 5, "symbol": "920001", "name": "北交示例", "type": "stock", "market": "CN", "exchange": "BJ"},
            {"id": 6, "symbol": "00100", "name": "MINIMAX-W", "type": "hk", "market": "HK"},
        ]

        with (
            patch.dict(os.environ, {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch("app.open_financedb.OpenFinanceDbClient.get_realtime", new=fake_rt),
            patch(
                "app.open_financedb.OpenFinanceDbClient.get_rows",
                new=Mock(side_effect=AssertionError("fresh rt_k should not query daily")),
            ),
            patch("app.proxy._proxy_get", new=AsyncMock()) as proxied,
            patch("app.quotes.get_conn", return_value=_DummyConn()),
            patch("app.quotes.upsert_quote_row", side_effect=capture_upsert),
        ):
            stats = await _refresh_quotes_inner(items, with_52w=False, rate_limit_52w=False)

        self.assertEqual(stats["refreshed"], 6)
        self.assertEqual(stats["failed"], 0)
        proxied.assert_not_awaited()

        row_000426 = upserted["000426"]
        self.assertEqual(row_000426["price"], "21.53")
        self.assertEqual(row_000426["change"], "-0.56")
        self.assertIsNotNone(row_000426["change_pct"])
        self.assertEqual(
            Decimal(row_000426["change_pct"]).quantize(Decimal("0.01")),
            Decimal("-2.54"),
        )
        self.assertEqual(upserted["600519"]["change_pct"], "2")
        self.assertEqual(upserted["600519"]["change"], "30")
        self.assertEqual(upserted["300750"]["change_pct"], "2")
        self.assertEqual(upserted["688981"]["change_pct"], "-1")
        self.assertEqual(upserted["920001"]["change_pct"], "10")
        self.assertEqual(
            Decimal(upserted["00100"]["change_pct"]).quantize(Decimal("0.01")),
            Decimal("4.12"),
        )

    async def test_a_share_stale_or_missing_rt_k_falls_back_to_daily_change_pct(self):
        from app.open_financedb import DatasetRows

        daily_calls: list[tuple[str, str | None, int]] = []
        rt_datasets: list[str] = []

        def fake_rt(_client, dataset_id, codes):
            rt_datasets.append(dataset_id)
            return {
                "rows": [
                    {
                        "ts_code": "000426.SZ",
                        "name": "兴业银锡",
                        "close": "21.53",
                        "pre_close": "22.09",
                        "stale": True,
                    },
                    {
                        "ts_code": "300750.SZ",
                        "name": "宁德时代",
                        "close": "255.00",
                        "pre_close": "250.00",
                        "stale": True,
                    },
                ],
                "missing_codes": ["600519.SH"],
            }

        def fake_rows(_client, dataset_id, *, code=None, start=None, end=None, cursor=None, limit=100):
            daily_calls.append((dataset_id, code, limit))
            if code == "000426.SZ":
                return DatasetRows(
                    dataset_id="daily",
                    rows=[
                        {
                            "ts_code": "000426.SZ",
                            "trade_date": "20261209",
                            "close": "21.53",
                            "pre_close": "22.09",
                            "pct_chg": "-2.5351",
                        }
                    ],
                    fields=(),
                    next_cursor=None,
                    page_count=1,
                    raw={},
                )
            if code == "600519.SH":
                return DatasetRows(
                    dataset_id="daily",
                    rows=[
                        {
                            "ts_code": "600519.SH",
                            "trade_date": "20261209",
                            "close": "1515.00",
                            "pre_close": "1500.00",
                            "pct_chg": None,
                        }
                    ],
                    fields=(),
                    next_cursor=None,
                    page_count=1,
                    raw={},
                )
            return DatasetRows(
                dataset_id="daily",
                rows=[],
                fields=(),
                next_cursor=None,
                page_count=0,
                raw={},
            )

        with (
            patch.dict(os.environ, {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch("app.open_financedb.OpenFinanceDbClient.get_realtime", new=fake_rt),
            patch("app.open_financedb.OpenFinanceDbClient.get_rows", new=fake_rows),
            patch("app.proxy._proxy_get", new=AsyncMock()) as proxied,
        ):
            got = await fetch_realtime_map(["sz000426", "sh600519", "sz300750"])

        proxied.assert_not_awaited()
        self.assertEqual(rt_datasets, ["rt_k"])
        self.assertTrue(all(ds == "daily" and lim <= 1000 for ds, _c, lim in daily_calls))
        self.assertEqual(got["sz000426"]["last"], "21.53")
        self.assertEqual(got["sz000426"]["change_percent"], "-2.5351")
        self.assertEqual(got["sz000426"]["change"], "-0.56")
        self.assertEqual(got["sz000426"]["quote_source"], "open_financedb:daily")
        self.assertEqual(got["sh600519"]["last"], "1515.00")
        self.assertEqual(got["sh600519"]["change_percent"], "1")
        self.assertEqual(got["sh600519"]["change"], "15")
        self.assertEqual(got["sz300750"]["last"], "255.00")
        self.assertEqual(got["sz300750"]["change_percent"], "2")

    async def test_all_watchlist_categories_return_change_pct(self):
        from datetime import datetime, timezone
        from app.open_financedb import DatasetRows
        from app.quotes import _row_from_quote
        import app.quotes as quotes

        fresh_ts = datetime.now(timezone.utc).isoformat()

        def fake_rt(_client, dataset_id, codes):
            if dataset_id == "rt_k":
                rows = []
                if "000426.SZ" in codes:
                    rows.append(
                        {"ts_code": "000426.SZ", "close": "21.53", "pre_close": "22.09", "stale": False}
                    )
                if "920047.BJ" in codes:
                    rows.append(
                        {"ts_code": "920047.BJ", "close": "10.50", "pre_close": "10.00", "stale": False}
                    )
                return {"rows": rows, "missing_codes": []}
            if dataset_id == "rt_etf_k":
                return {
                    "rows": [{"ts_code": "510300.SH", "close": "4.04", "pre_close": "4.00", "stale": False}],
                    "missing_codes": [],
                }
            if dataset_id == "rt_cb_k":
                return {"rows": [], "missing_codes": ["113001.SH"]}
            if dataset_id == "rt_hk_k":
                return {
                    "rows": [{"ts_code": "00100.HK", "close": "177.00", "pre_close": "170.00", "stale": False}],
                    "missing_codes": [],
                }
            if dataset_id == "rt_us_k":
                return {
                    "rows": [{"ts_code": "AAPL", "close": "204.00", "pre_close": "200.00", "stale": False}],
                    "missing_codes": [],
                }
            if dataset_id == "rt_precious":
                return {
                    "rows": [
                        {
                            "ts_code": "XAUUSD",
                            "current_price": "2626.00",
                            "last_close": "2600.00",
                            "change_percent": None,
                            "stale": False,
                        }
                    ],
                    "missing_codes": [],
                }
            if dataset_id == "rt_idx_k":
                return {
                    "rows": [{"ts_code": "000001.SH", "close": "3333.00", "pre_close": "3300.00", "stale": False}],
                    "missing_codes": [],
                }
            if dataset_id == "rt_sw_k":
                return {
                    "rows": [
                        {
                            "ts_code": "801010.SI",
                            "close": "2060.00",
                            "pre_close": "2000.00",
                            "trade_time": "2026-12-09 15:00:00",
                            "stale": False,
                        }
                    ],
                    "missing_codes": [],
                }
            if dataset_id == "rt_global_idx":
                return {
                    "rows": [
                        {
                            "ts_code": "HSI",
                            "close": "20200",
                            "pre_close": "20000",
                            "collected_at": fresh_ts,
                            "stale": False,
                        }
                    ],
                    "missing_codes": [],
                }
            raise AssertionError(dataset_id)

        def fake_rows(_client, dataset_id, *, code=None, start=None, end=None, cursor=None, limit=100):
            if dataset_id == "bse_mapping":
                return DatasetRows(
                    dataset_id="bse_mapping",
                    rows=[{"o_code": "430047.BJ", "n_code": "920047.BJ"}],
                    fields=(),
                    next_cursor=None,
                    page_count=1,
                    raw={},
                )
            if dataset_id == "cb_daily":
                return DatasetRows(
                    dataset_id="cb_daily",
                    rows=[
                        {
                            "ts_code": "113001.SH",
                            "trade_date": "20261209",
                            "close": "121.20",
                            "pre_close": "120.00",
                            "pct_chg": "1.00",
                        }
                    ],
                    fields=(),
                    next_cursor=None,
                    page_count=1,
                    raw={},
                )
            return DatasetRows(
                dataset_id=dataset_id,
                rows=[],
                fields=(),
                next_cursor=None,
                page_count=0,
                raw={},
            )

        symbols = [
            "sz000426",
            "bj430047",
            "sh510300",
            "sh113001",
            "hk00100",
            "usAAPL",
            "XAUUSD",
            "sh000001",
            "801010.SI",
            "hkHSI",
        ]
        quotes._BSE_MAP = None
        try:
            with (
                patch.dict(os.environ, {"FINANCEDB_API_KEY": "fixture-open-key"}),
                patch("app.open_financedb.OpenFinanceDbClient.get_realtime", new=fake_rt),
                patch("app.open_financedb.OpenFinanceDbClient.get_rows", new=fake_rows),
                patch("app.proxy._proxy_get", new=AsyncMock()) as proxied,
            ):
                got = await fetch_realtime_map(symbols)
        finally:
            quotes._BSE_MAP = None

        proxied.assert_not_awaited()
        for sym in symbols:
            key = sym.lower()
            self.assertIn(key, got, sym)
            row = _row_from_quote({"id": 1, "symbol": sym}, got[key], None, None)
            self.assertIsNotNone(row["price"], sym)
            self.assertIsNotNone(row["change_pct"], sym)
        self.assertEqual(got["xauusd"]["change_percent"], "1")
        self.assertEqual(got["sh113001"]["change_percent"], "1.00")
        self.assertEqual(got["bj430047"]["change_percent"], "5")
        self.assertEqual(got["801010.si"]["time"], "2026-12-09T15:00:00+08:00")
        self.assertEqual(got["hkhsi"]["change_percent"], "1")


if __name__ == "__main__":
    unittest.main()
