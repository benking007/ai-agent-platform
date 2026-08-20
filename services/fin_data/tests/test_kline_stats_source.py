# -*- coding: utf-8 -*-
"""红K计算数据源合并：完整增量日覆盖 mirror，稀疏日不覆盖。"""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
sys.path.insert(0, os.path.join(_ROOT, "crawl"))

from crawl_kline_stats import (  # noqa: E402
    _beijing_today_key,
    _em_to_ts_code,
    _resolve_stats_trade_date,
    _rows_from_em_diff,
    _rows_from_tencent_items,
    _tencent_item_is_tday,
    _tencent_symbol,
    merge_daily_rows,
)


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


def test_resolve_stats_trade_date_is_beijing_today():
    assert _resolve_stats_trade_date("2026-08-19") == "20260819"
    assert _resolve_stats_trade_date("20260820") == "20260820"
    key = _resolve_stats_trade_date(None)
    assert key == _beijing_today_key()
    assert len(key) == 8 and key.isdigit()


def test_em_to_ts_code_and_tencent_symbol():
    assert _em_to_ts_code("600519", 1) == "600519.SH"
    assert _em_to_ts_code("000001", 0) == "000001.SZ"
    assert _em_to_ts_code("920992", 0) == "920992.BJ"
    assert _tencent_symbol("600519", "SH") == "sh600519"
    assert _tencent_symbol("000001.SZ", "SZ") == "sz000001"
    assert _tencent_symbol("920992", "BJ") == "bj920992"


def test_em_diff_builds_tday_kline_and_skips_invalid():
    rows = _rows_from_em_diff(
        [
            {
                "f12": "600519", "f13": 1, "f14": "贵州茅台",
                "f2": 1291.5, "f3": -1.25, "f5": 25332,
                "f15": 1306.88, "f16": 1291.0, "f17": 1299.8, "f18": 1307.88,
            },
            {
                "f12": "000001", "f13": 0, "f14": "平安银行",
                "f2": 11.4, "f3": 1.15, "f5": 100,
                "f15": 11.4, "f16": 11.19, "f17": 11.2, "f18": 11.27,
            },
            {
                "f12": "920992", "f13": 0, "f14": "中科美菱",
                "f2": 11.6, "f3": 1.84, "f5": 8812,
                "f15": 11.78, "f16": 11.4, "f17": 11.4, "f18": 11.39,
            },
            {
                "f12": "600000", "f13": 1, "f14": "停牌",
                "f2": "-", "f3": "-", "f5": "-",
                "f15": "-", "f16": "-", "f17": "-",
            },
        ],
        "20260820",
    )
    by = {r["ts_code"]: r for r in rows}
    assert set(by) == {"600519.SH", "000001.SZ", "920992.BJ"}
    assert by["600519.SH"]["trade_date"] == "20260820"
    assert by["600519.SH"]["close"] == 1291.5
    assert by["600519.SH"]["open"] == 1299.8
    assert by["920992.BJ"]["volume"] == 8812
    assert all(r["trade_date"] == "20260820" for r in rows)


def test_tencent_items_keep_only_valid_bars():
    rows = _rows_from_tencent_items(
        [
            {
                "symbol": "sh600519", "code": "600519", "name": "贵州茅台",
                "last": 1291.5, "open": 1299.8, "high": 1306.88,
                "change_percent": -1.25, "volume": 25332,
                "time": "2026-08-20T15:30:00+08:00",
            },
            {
                "symbol": "sz000001", "code": "000001", "name": "空",
                "last": 0, "open": 0, "high": 0, "change_percent": 0, "volume": 0,
            },
        ],
        "20260820",
    )
    assert len(rows) == 1
    assert rows[0]["ts_code"] == "600519.SH"
    assert rows[0]["trade_date"] == "20260820"


def test_tencent_item_is_tday():
    assert _tencent_item_is_tday(
        {"time": "2026-08-20T15:30:00+08:00"}, "20260820"
    )
    assert not _tencent_item_is_tday(
        {"time": "2026-08-19T15:00:00+08:00"}, "20260820"
    )


def test_snapshot_full_day_overlays_t_minus_one_same_symbol():
    """T 日快照必须覆盖同标的旧值，且不得把 T-1 行改成 T。"""
    primary = [
        {
            "ts_code": "600519.SH", "trade_date": "20260820",
            "open": 1299.8, "close": 1291.5, "pct_chg": -1.25,
        },
    ]
    fill = [
        {
            "ts_code": "600519.SH", "trade_date": "20260819",
            "open": 1300.0, "close": 1307.88, "pct_chg": 0.5,
        },
        {
            "ts_code": "600519.SH", "trade_date": "20260820",
            "open": 1.0, "close": 1.0, "pct_chg": 0.0,
        },
    ]
    merged, meta = merge_daily_rows(primary, fill, full_day_min=1)
    by = {(r["ts_code"], r["trade_date"]): r["close"] for r in merged}
    assert by[("600519.SH", "20260820")] == 1291.5
    assert by[("600519.SH", "20260819")] == 1307.88
    assert "20260820" in meta["full_dates"]
