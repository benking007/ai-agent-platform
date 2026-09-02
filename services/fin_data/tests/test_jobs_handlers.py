# -*- coding: utf-8 -*-
"""jobs.handlers 纯函数测试（不连 Tushare / 不写库）。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jobs.handlers import (
    incremental_window,
    market_bucket,
    parse_markets,
    parse_ts_codes,
    tushare_code,
)
from jobs.rate_limit import backoff_sleep, is_permanent, is_rate_limit, min_interval
from jobs.registry import list_registered, resolve_handler


def test_parse_ts_codes_mixed():
    got = parse_ts_codes({
        "ts_codes": "600519.SH,000001.SZ,300750.SZ,00700.HK,AAPL.US",
    })
    assert got == [
        "600519.SH", "000001.SZ", "300750.SZ", "00700.HK", "AAPL.US",
    ]


def test_parse_ts_codes_list_and_alias():
    assert parse_ts_codes({"symbols": ["700.HK", "AAPL"]}) == ["00700.HK", "AAPL.US"]
    assert parse_ts_codes({"ts_code": "000001.SZ"}) == ["000001.SZ"]
    assert parse_ts_codes({}) == []


def test_parse_markets_default_and_subset():
    assert parse_markets({}) == ["A"]
    assert parse_markets({"markets": "A,HK,US"}) == ["A", "HK", "US"]
    assert parse_markets({"ts_codes": "00700.HK,AAPL.US"}) == ["HK", "US"]
    assert parse_markets({"market": "cn"}) == ["A"]


def test_market_bucket_and_tushare_code():
    assert market_bucket("600519.SH") == "A"
    assert market_bucket("00700.HK") == "HK"
    assert market_bucket("AAPL.US") == "US"
    assert tushare_code("AAPL.US") == "AAPL"
    assert tushare_code("00700.HK") == "00700.HK"
    assert tushare_code("000001.SZ") == "000001.SZ"


def test_incremental_window_params_override():
    start, end = incremental_window(
        {"start_date": "20260817", "end_date": "20260818"},
        None,
    )
    assert start == "2026-08-17"
    assert end == "2026-08-18"


def test_rate_limit_helpers():
    assert min_interval("hk_daily") >= 1
    assert min_interval("daily") >= 0
    assert is_rate_limit(RuntimeError("抱歉，您每分钟最多访问该接口500次，频率超限"))
    assert is_permanent(RuntimeError("权限不足，无法访问该接口"))
    assert not is_permanent(RuntimeError("频率超限"))
    assert backoff_sleep(0) > 0
    assert backoff_sleep(8) <= 120.0


def test_tushare_financial_handler_is_registered():
    handler = resolve_handler(
        {"type": "backfill", "scope": "tushare_financial", "params": {}}
    )
    assert handler is not None
    assert handler.__name__ == "tushare_financial_backfill"
    assert "tushare_financial_backfill" in list_registered()["named"]
