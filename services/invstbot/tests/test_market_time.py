# -*- coding: utf-8 -*-
"""全市场行情时区与日期时间回归单测（离线 SQLite，零线上 API 调用）。"""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

from app import fund_estimate, instrument_detail, quotes, watch_hours, watchlist
from app.automation_orchestrator_evidence import _parse_as_of
from app.db import (
    _ensure_quote_cache_as_of_column,
    quote_cache_has_as_of,
)
from app.market_time import (
    BEIJING_TZ,
    HONG_KONG_TZ,
    NEW_YORK_TZ,
    format_beijing_display,
    format_beijing_iso,
    is_within_window,
    market_timezone_name,
    market_today,
    normalize_quote_as_of,
    parse_market_ts,
    session_day,
)
from app.time_semantics import UTC
from app.main import _CN_TS_KEYS, _annotate_cn_ts


class MarketTimeCoreTests(unittest.TestCase):
    def test_market_timezone_mapping_locked_to_exchange(self):
        self.assertEqual(market_timezone_name("CN"), "Asia/Shanghai")
        self.assertEqual(market_timezone_name("A"), "Asia/Shanghai")
        self.assertEqual(market_timezone_name("HK"), "Asia/Hong_Kong")
        self.assertEqual(market_timezone_name("US"), "America/New_York")
        self.assertEqual(market_timezone_name("GLOBAL"), "America/New_York")
        self.assertEqual(market_timezone_name("FX"), "America/New_York")
        self.assertEqual(
            market_timezone_name("", asset_kind="metal", symbol="XAUUSD"),
            "America/New_York",
        )
        self.assertEqual(
            market_timezone_name("", asset_kind="metal", symbol="GC"),
            "America/New_York",
        )
        self.assertEqual(
            market_timezone_name("", asset_kind="metal", symbol="AUTD"),
            "Asia/Shanghai",
        )

    def test_open_financedb_zulu_samples_convert_to_beijing_rfc3339(self):
        # A 股 000426 实盘收盘：07:00:00.000000Z -> 北京 15:00:00+08:00
        self.assertEqual(
            normalize_quote_as_of("2026-12-09T07:00:00.000000Z", naive_tz=BEIJING_TZ),
            "2026-12-09T15:00:00+08:00",
        )
        # 港股 00700 收盘：08:08:00.000000Z -> 北京 16:08:00+08:00
        self.assertEqual(
            normalize_quote_as_of("2026-12-09T08:08:00.000000Z", naive_tz=BEIJING_TZ),
            "2026-12-09T16:08:00+08:00",
        )
        # 美股 AAPL 冬令时盘尾：20:59:59.000000Z -> 北京次日 04:59:59+08:00
        self.assertEqual(
            normalize_quote_as_of("2026-12-09T20:59:59.000000Z", naive_tz=BEIJING_TZ),
            "2026-12-10T04:59:59+08:00",
        )
        # 国际金 XAUUSD 纽约晚盘：02:30:00.000000Z -> 北京 10:30:00+08:00
        self.assertEqual(
            normalize_quote_as_of("2026-12-10T02:30:00.000000Z", naive_tz=BEIJING_TZ),
            "2026-12-10T10:30:00+08:00",
        )
        # 日线纯日期规范为 YYYY-MM-DD，不被错转成 08:00
        self.assertEqual(normalize_quote_as_of("20261209"), "2026-12-09")
        self.assertEqual(normalize_quote_as_of("2026-12-09"), "2026-12-09")

    def test_naive_timestamp_respects_explicit_contract_no_double_shift(self):
        # 无时区北京时间不得被当 UTC 再加 8 小时
        self.assertEqual(
            format_beijing_iso("2026-12-09 15:00:00", naive_tz=BEIJING_TZ),
            "2026-12-09T15:00:00+08:00",
        )
        self.assertEqual(
            format_beijing_iso("20261102113000", naive_tz=BEIJING_TZ),
            "2026-11-02T11:30:00+08:00",
        )
        # 明确指定 UTC 契约时按 UTC 转北京 +8h
        self.assertEqual(
            format_beijing_iso("2026-12-09 07:00:00", naive_tz=UTC),
            "2026-12-09T15:00:00+08:00",
        )
        # 纯日期调用 parse_market_ts 返回 None（与时间戳严格区分）
        self.assertIsNone(parse_market_ts("2026-12-09", naive_tz=BEIJING_TZ))
        self.assertIsNone(parse_market_ts("20261209", naive_tz=UTC))

    def test_session_day_for_us_global_fx_and_cn_hk(self):
        # 北京 2026-12-10 04:30 = UTC 2026-12-09 20:30 = 纽约 2026-12-09 15:30 (EST)
        stamp = "2026-12-09T20:30:00.000000Z"
        self.assertEqual(session_day(stamp, "US"), "2026-12-09")
        self.assertEqual(session_day(stamp, "GLOBAL"), "2026-12-09")
        self.assertEqual(session_day(stamp, "FX"), "2026-12-09")
        self.assertEqual(session_day(stamp, "CN"), "2026-12-10")
        self.assertEqual(session_day(stamp, "HK"), "2026-12-10")

        # 国际贵金属/外汇在纽约午夜前后按 America/New_York 日切
        # 冬令时 EST (UTC-5)：UTC 04:30 = NY 23:30 前一日；UTC 05:30 = NY 00:30 当日
        self.assertEqual(session_day("2026-12-10T04:30:00Z", "GLOBAL"), "2026-12-09")
        self.assertEqual(session_day("2026-12-10T05:30:00Z", "GLOBAL"), "2026-12-10")
        # 夏令时 EDT (UTC-4)：UTC 03:30 = NY 23:30 前一日；UTC 04:30 = NY 00:30 当日
        self.assertEqual(session_day("2026-07-10T03:30:00Z", "GLOBAL"), "2026-07-09")
        self.assertEqual(session_day("2026-07-10T04:30:00Z", "GLOBAL"), "2026-07-10")

    def test_market_today_across_utc_midnight_00_to_08_beijing(self):
        # UTC 2026-12-09 20:30 = 北京 2026-12-10 04:30 = 纽约 2026-12-09 15:30
        utc_instant = datetime(2026, 12, 9, 20, 30, tzinfo=UTC)
        self.assertEqual(market_today("CN", now=utc_instant), date(2026, 12, 10))
        self.assertEqual(market_today("HK", now=utc_instant), date(2026, 12, 10))
        self.assertEqual(market_today("US", now=utc_instant), date(2026, 12, 9))
        self.assertEqual(market_today("GLOBAL", now=utc_instant), date(2026, 12, 9))

    def test_is_within_window_rejects_future_clock_skew(self):
        now = datetime(2026, 12, 10, 5, 0, 0, tzinfo=UTC)
        # 正常 60s 内
        self.assertTrue(is_within_window("2026-12-10T04:59:00Z", 180, now=now))
        # 容忍 10s 轻微超前
        self.assertTrue(is_within_window("2026-12-10T05:00:10Z", 180, now=now))
        # 拒绝超前 120s 的异常未来时间戳（防止负时差误判盘中鲜活）
        self.assertFalse(is_within_window("2026-12-10T05:02:00Z", 180, now=now))
        # 拒绝过期
        self.assertFalse(is_within_window("2026-12-10T04:50:00Z", 180, now=now))

    def test_format_beijing_display_and_cn_json_boundary(self):
        self.assertEqual(
            format_beijing_display("2026-12-10T05:23:39.500823Z", include_tz_label=True),
            "2026-12-10 13:23:39 北京时间",
        )
        # 通知页脚展示绝不裸显 .000000Z 或截掉 Z 少 8 小时
        display = format_beijing_display("2026-12-10T05:23:39.500823Z", naive_tz=BEIJING_TZ)
        self.assertEqual(display, "2026-12-10 13:23:39")
        self.assertNotIn("000000Z", display)
        # CNJSONResponse 仅处理 _CN_TS_KEYS 审计字段，行情时间 as_of/est_time/quote_time 走显式协议
        self.assertNotIn("as_of", _CN_TS_KEYS)
        self.assertNotIn("quote_time", _CN_TS_KEYS)
        self.assertNotIn("est_time", _CN_TS_KEYS)
        payload = _annotate_cn_ts(
            {
                "updated_at": "2026-12-10T05:23:39Z",
                "as_of": "2026-12-10T13:23:39+08:00",
            }
        )
        self.assertEqual(payload["as_of"], "2026-12-10T13:23:39+08:00")
        self.assertIn("+08:00", payload["updated_at"])


class WatchHoursDstTests(unittest.TestCase):
    """验证美股夏令时/冬令时切换日与国际贵金属时段均基于 America/New_York 实时判定。"""

    def _run_session(self, market: str, bj_iso: str) -> tuple[bool, str]:
        bj_dt = datetime.fromisoformat(bj_iso).replace(tzinfo=BEIJING_TZ)
        with (
            patch("app.watch_hours.datetime") as clock,
            patch("app.watch_hours.is_trading_day", return_value=True),
        ):
            clock.now.side_effect = lambda tz=None: bj_dt.astimezone(tz) if tz else bj_dt
            return watch_hours.watch_session({"market": market})

    def test_us_summer_dst_hours(self):
        # 2026-03-08 切夏令时 EDT (UTC-4)，2026-03-09 周一开盘=北京 21:30，收盘=次日北京 04:00
        self.assertFalse(self._run_session("US", "2026-03-09T21:29:00")[0])
        self.assertTrue(self._run_session("US", "2026-03-09T21:30:00")[0])
        self.assertTrue(self._run_session("US", "2026-03-10T03:59:00")[0])
        self.assertFalse(self._run_session("US", "2026-03-10T04:01:00")[0])

    def test_us_winter_est_hours(self):
        # 2026-11-01 切冬令时 EST (UTC-5)，2026-11-02 周一开盘=北京 22:30，收盘=次日北京 05:00
        self.assertFalse(self._run_session("US", "2026-11-02T21:35:00")[0])
        self.assertFalse(self._run_session("US", "2026-11-02T22:29:00")[0])
        self.assertTrue(self._run_session("US", "2026-11-02T22:30:00")[0])
        self.assertTrue(self._run_session("US", "2026-11-03T04:59:00")[0])
        self.assertFalse(self._run_session("US", "2026-11-03T05:01:00")[0])

    def test_global_precious_ny_weekly_window(self):
        # 冬令时：周日 NY 17:30 = 北京周一 06:30（未开），周日 NY 18:05 = 北京周一 07:05（开市）
        self.assertFalse(self._run_session("GLOBAL", "2026-11-02T06:30:00")[0])
        self.assertTrue(self._run_session("GLOBAL", "2026-11-02T07:05:00")[0])
        # 周五 NY 18:05 = 北京周六 07:05（已收）
        self.assertFalse(self._run_session("GLOBAL", "2026-11-07T07:05:00")[0])


class InstrumentDetailMarketTimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_instrument_history_uses_market_today_across_utc_midnight(self):
        # UTC 2026-12-09 20:30 -> 北京 2026-12-10（CN）, 纽约 2026-12-09（US）
        utc_instant = datetime(2026, 12, 9, 20, 30, tzinfo=UTC)
        seen_cn = {}
        seen_us = {}

        async def fake_read(path, params=None, **kwargs):
            if "/us/" in path:
                seen_us.update(params or {})
                if "adj-factor" in path:
                    return {
                        "rows": [
                            {"trade_date": "20261208", "cum_adjfactor": "1"},
                            {"trade_date": "20261209", "cum_adjfactor": "1"},
                        ]
                    }, None
                return {
                    "rows": [
                        {"trade_date": "20261208", "close": "200", "open": "199", "high": "201", "low": "198"},
                        {"trade_date": "20261209", "close": "205", "open": "201", "high": "206", "low": "200"},
                    ]
                }, None
            seen_cn.update(params or {})
            return {
                "rows": [
                    {"trade_date": "20261209", "close": "21.53", "open": "21.8", "high": "22.0", "low": "21.2"},
                    {"trade_date": "20261210", "close": "22.10", "open": "21.6", "high": "22.2", "low": "21.5"},
                ]
            }, None

        with (
            patch("app.market_time.utc_now", return_value=utc_instant),
            patch.object(instrument_detail, "read", new=fake_read),
            patch.object(instrument_detail, "instrument_quote", new=AsyncMock(return_value={})),
            patch("app.quotes.load_us_k_quotes", return_value={}),
        ):
            cn_res = await instrument_detail.instrument_history(
                instrument_detail.identity("000426", "stock", "CN", "XSHE"), "1m"
            )
            us_res = await instrument_detail.instrument_history(
                instrument_detail.identity("AAPL", "us", "US", ""), "1m"
            )

        self.assertEqual(seen_cn["end_date"], "20261210")
        self.assertEqual(cn_res["points"][-1]["date"], "2026-12-10")
        self.assertEqual(seen_us["end_date"], "20261209")
        self.assertEqual(us_res["points"][-1]["date"], "2026-12-09")

    def test_merge_live_candle_global_metal_and_us_session_day(self):
        base = [
            {"date": "2026-12-08", "value": 2650, "open": 2640, "high": 2660, "low": 2635, "close": 2650},
        ]
        # 北京 2026-12-10 04:30 (UTC 2026-12-09 20:30) = 纽约 2026-12-09 15:30
        live_quote = {
            "available": True,
            "price": 2680,
            "open": 2655,
            "high": 2688,
            "low": 2650,
            "as_of": "2026-12-10T04:30:00+08:00",
        }
        merged, live_as_of = instrument_detail.merge_live_candle(
            base, live_quote, "GLOBAL", "2026-11-01"
        )
        self.assertEqual(merged[-1]["date"], "2026-12-09")
        self.assertTrue(merged[-1]["live"])
        self.assertEqual(live_as_of, "2026-12-10T04:30:00+08:00")

    def test_quote_row_prefers_zulu_source_time_over_naive_precious_update_time(self):
        asset = instrument_detail.identity("XAUUSD", "metal", "GLOBAL", "")
        q = instrument_detail.quote_row(
            {
                "current_price": "2680.5",
                "last_close": "2650.0",
                "source_time": "2026-12-09T20:30:00.000000Z",
                "date": "2026-12-10",
                "update_time": "04:30:00",
            },
            asset,
            "open_financedb:rt_precious",
        )
        self.assertEqual(q["as_of"], "2026-12-10T04:30:00+08:00")
        self.assertEqual(q["market_timezone"], "America/New_York")


class FundEstimateAndEvidenceTimeTests(unittest.TestCase):
    def test_fund_estimate_naive_beijing_time_does_not_bypass_1500_close_guard(self):
        # 14:30 无时区北京时间不得被当 UTC 加 8h 成 22:30 而跳过 15:00 收盘防护
        est = {
            "est_date": "2026-12-09",
            "est_time": "2026-12-09 14:30:00",
            "est_change_pct": 1.2,
            "strategy": "equity",
        }
        with patch("app.fund_estimate.get_conn") as mock_conn:
            written = fund_estimate.maybe_write_estimate_error(
                "000001", est, actual_pct=1.0, actual_date="2026-12-09"
            )
            self.assertFalse(written)
            mock_conn.assert_not_called()

    def test_fund_estimate_qdii_overseas_ttl_uses_ny_session(self):
        # 冬令时：北京 23:00 = NY 10:00（美股盘中，A 股已休市）
        bj_ny_open = datetime(2026, 12, 9, 23, 0, tzinfo=BEIJING_TZ)
        # 普通 A 股基金走非交易时段长 TTL，QDII/黄金走海外盘中短 TTL
        cn_ttl = fund_estimate.est_stale_seconds(now=bj_ny_open, strategy="equity")
        qdii_ttl = fund_estimate.est_stale_seconds(now=bj_ny_open, strategy="qdii")
        gold_ttl = fund_estimate.est_stale_seconds(now=bj_ny_open, strategy="gold")
        self.assertGreater(cn_ttl, qdii_ttl)
        self.assertEqual(qdii_ttl, gold_ttl)
        self.assertEqual(qdii_ttl, 90)

    def test_evidence_parse_as_of_treats_naive_hms_as_beijing_not_future(self):
        # 当前时间 北京 15:05 (UTC 07:05)，证据带无时区 "2026-12-09 15:00:00"
        parsed = _parse_as_of("2026-12-09 15:00:00")
        self.assertIsNotNone(parsed)
        now_utc = datetime(2026, 12, 9, 7, 5, 0, tzinfo=UTC)
        self.assertLessEqual(parsed, now_utc)
        # 开放库 UTC .000000Z 解析为准确 UTC
        parsed_z = _parse_as_of("2026-12-09T07:00:00.000000Z")
        self.assertEqual(parsed_z, datetime(2026, 12, 9, 7, 0, 0, tzinfo=UTC))


class QuoteCacheAsOfMigrationTests(unittest.TestCase):
    def test_sqlite_legacy_quote_cache_migrates_and_preserves_as_of(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "legacy.db"
            conn = sqlite3.connect(str(db_path))
            conn.row_factory = sqlite3.Row
            # 模拟存量老库（quote_cache 无 as_of 列）
            conn.execute(
                """
                CREATE TABLE watchlist_item (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    group_id INTEGER NOT NULL,
                    symbol TEXT NOT NULL,
                    name TEXT,
                    type TEXT NOT NULL,
                    market TEXT,
                    exchange TEXT
                )
                """
            )
            conn.execute(
                "INSERT INTO watchlist_item (id, user_id, group_id, symbol, name, type, market, exchange) "
                "VALUES (1, 10, 1, 'sh600519', '贵州茅台', 'stock', 'CN', 'XSHG')"
            )
            conn.execute(
                """
                CREATE TABLE quote_cache (
                    symbol TEXT PRIMARY KEY,
                    item_id INTEGER,
                    name TEXT,
                    price TEXT,
                    change TEXT,
                    change_pct TEXT,
                    market_cap REAL,
                    day_high TEXT,
                    day_low TEXT,
                    high_52w TEXT,
                    low_52w TEXT,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.commit()
            self.assertFalse(quote_cache_has_as_of(conn))

            # 存量无 as_of 列时读写降级不报错
            quotes.upsert_quote_row(
                conn,
                {
                    "symbol": "sh600519",
                    "price": "1500.00",
                    "as_of": "2026-12-09T07:00:00.000000Z",
                    "updated_at": "2026-12-09T07:00:05Z",
                },
            )
            rows = watchlist._read_quote_rows(conn, 10, 1, [])
            self.assertEqual(len(rows), 1)
            self.assertIsNone(rows[0]["as_of"])

            # 幂等迁移补列后，as_of 持久化且休市刷新（as_of=None）保留原成交时间
            _ensure_quote_cache_as_of_column(conn)
            self.assertTrue(quote_cache_has_as_of(conn))
            # 再次执行幂等不报错
            _ensure_quote_cache_as_of_column(conn)

            quotes.upsert_quote_row(
                conn,
                {
                    "symbol": "sh600519",
                    "price": "1500.00",
                    "as_of": "2026-12-09T07:00:00.000000Z",
                    "updated_at": "2026-12-09T07:00:05Z",
                },
            )
            # 休市刷新仅更新 updated_at，as_of 为 None 时保留 15:00:00+08:00
            quotes.upsert_quote_row(
                conn,
                {
                    "symbol": "sh600519",
                    "price": "1500.00",
                    "as_of": None,
                    "updated_at": "2026-12-09T14:00:00Z",
                },
            )
            rows2 = watchlist._read_quote_rows(conn, 10, 1, [])
            self.assertEqual(rows2[0]["as_of"], "2026-12-09T15:00:00+08:00")
            self.assertEqual(rows2[0]["updated_at"], "2026-12-09T14:00:00Z")

            payload = watchlist._quotes_payload(rows2)
            self.assertEqual(payload["items"][0]["as_of"], "2026-12-09T15:00:00+08:00")
            self.assertEqual(payload["items"][0]["updated_at"], "2026-12-09T14:00:00Z")
            # MySQL 严格模式 DOUBLE 列写入端必须把空串/NaN/Inf 收成 None，保留 Decimal 原字符串
            self.assertIsNone(quotes._as_stored("nan"))
            self.assertIsNone(quotes._as_stored("inf"))
            self.assertIsNone(quotes._as_stored("-Infinity"))
            self.assertIsNone(quotes._as_stored("   "))
            self.assertEqual(quotes._as_stored("21.53"), "21.53")
            conn.close()


if __name__ == "__main__":
    unittest.main()
