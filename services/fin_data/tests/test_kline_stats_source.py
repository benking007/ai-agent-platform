# -*- coding: utf-8 -*-
"""红K计算数据源合并：完整增量日覆盖 mirror，稀疏日不覆盖。"""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
sys.path.insert(0, os.path.join(_ROOT, "crawl"))

from crawl_kline_stats import merge_daily_rows  # noqa: E402


def test_merge_prefers_full_primary_day():
    primary = [
        {"ts_code": "301607.SZ", "trade_date": "20260819", "close": 43.08, "pct_chg": -7.71},
        {"ts_code": "000001.SZ", "trade_date": "20260819", "close": 10.0, "pct_chg": 1.0},
        {"ts_code": "600519.SH", "trade_date": "20260819", "close": 1400.0, "pct_chg": 0.5},
    ]
    fill = [
        {"ts_code": "301607.SZ", "trade_date": "20260819", "close": 46.68, "pct_chg": 2.89},
        {"ts_code": "301607.SZ", "trade_date": "20260818", "close": 46.68, "pct_chg": 2.89},
    ]
    merged, meta = merge_daily_rows(primary, fill, full_day_min=3)
    by_key = {
        (r["ts_code"], r["trade_date"]): r["close"]
        for r in merged
    }
    assert by_key[("301607.SZ", "20260819")] == 43.08
    assert by_key[("301607.SZ", "20260818")] == 46.68
    assert "20260819" in meta["full_dates"]
    assert meta["merged"] == 4


def test_merge_sparse_primary_does_not_override_mirror():
    primary = [
        {"ts_code": "600519.SH", "trade_date": "20260818", "close": 1.0, "pct_chg": 0.0},
    ]
    fill = [
        {"ts_code": "600519.SH", "trade_date": "20260818", "close": 1400.0, "pct_chg": 0.5},
        {"ts_code": "301607.SZ", "trade_date": "20260818", "close": 46.68, "pct_chg": 2.89},
    ]
    merged, meta = merge_daily_rows(primary, fill, full_day_min=3000)
    by_key = {(r["ts_code"], r["trade_date"]): r["close"] for r in merged}
    assert by_key[("600519.SH", "20260818")] == 1400.0
    assert by_key[("301607.SZ", "20260818")] == 46.68
    assert meta["full_dates"] == []
    assert meta["primary_sparse_fill"] == 0


def test_merge_sparse_primary_fills_missing_symbol():
    primary = [
        {"ts_code": "000001.SZ", "trade_date": "20260818", "close": 11.0, "pct_chg": 0.1},
    ]
    fill = [
        {"ts_code": "301607.SZ", "trade_date": "20260818", "close": 46.68, "pct_chg": 2.89},
    ]
    merged, _meta = merge_daily_rows(primary, fill, full_day_min=3000)
    by_key = {(r["ts_code"], r["trade_date"]): r["close"] for r in merged}
    assert by_key[("000001.SZ", "20260818")] == 11.0
    assert by_key[("301607.SZ", "20260818")] == 46.68
