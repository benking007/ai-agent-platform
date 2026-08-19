"""new_read 列兼容与回退门闩（不连生产 MySQL）。"""

from datetime import date, datetime

from core.db import _take_new_unless_cliff
from core.new_read import (
    _flash_item,
    _iso_date,
    _kline_item,
    _market_int,
    _sentiment_item,
    _xgb_symbol,
    prefer_new,
    try_new,
)


def test_take_new_unless_cliff_falls_back_on_sparse_new():
    old = list(range(100))
    new = list(range(10))
    assert _take_new_unless_cliff(new, old) == old
    assert _take_new_unless_cliff(list(range(50)), old) == list(range(50))
    assert _take_new_unless_cliff(None, old) == old


def test_prefer_new_skips_explicit_db_path():
    assert prefer_new(db_path="/tmp/x.db") is False


def test_try_new_skips_when_db_path_set():
    called = {"n": 0}

    def boom():
        called["n"] += 1
        raise RuntimeError("should not run")

    assert try_new("/tmp/x.db", boom) is None
    assert called["n"] == 0


def test_iso_date_normalizes_date_objects():
    assert _iso_date(date(2026, 8, 19)) == "2026-08-19"
    assert _iso_date(datetime(2026, 8, 19, 9, 30, 0)) == "2026-08-19"
    assert _iso_date("20260819") == "2026-08-19"
    assert _iso_date("2026-08-19") == "2026-08-19"


def test_flash_item_fills_missing_url_fields():
    item = _flash_item(
        {
            "id": 1,
            "source": "ths_flash",
            "seq": "90001",
            "title": "t",
            "summary": "s",
            "create_time": datetime(2026, 8, 19, 8, 0, 0),
            "stocks_json": "[]",
            "tags_json": "[]",
            "date": date(2026, 8, 19),
        }
    )
    assert item["date"] == "2026-08-19"
    assert item["title"] == "t"
    assert item["url"] is None
    assert item["appUrl"] is None
    assert item["shareUrl"] is None
    assert item["read_amount"] is None
    assert item["fields"] == []
    assert item["createTime"] is not None
    assert item["stocks"] == []


def test_xgb_symbol_maps_sh_to_ss():
    assert _xgb_symbol("601011.SH", "601011", "SH") == "601011.SS"
    assert _xgb_symbol("001277.SZ", "001277", "SZ") == "001277.SZ"


def test_market_int_maps_exchange():
    assert _market_int("SZ") == 0
    assert _market_int("SH") == 1
    assert _market_int("BJ") == 7


def test_sentiment_item_fills_legacy_fields():
    item = _sentiment_item(
        {
            "date": date(2026, 8, 19),
            "time": "15:32",
            "composite_score": 0.6,
            "level": "中性",
            "action": "观望",
            "direction": "中性",
            "factors_json": {},
            "advice_json": {"action": "观望"},
            "distribution_json": {},
        }
    )
    assert item["keywords"] == []
    assert item["market_summary"] == {}
    assert item["dynamic_tips"] == []
    assert item["report_filename"] is None
    assert item["is_mock"] == 0
    assert item["created_at"] == "2026-08-19T15:32:00"
    assert item["advice"]["action"] == "观望"


def test_kline_item_maps_legacy_fields():
    item = _kline_item(
        {
            "id": 9,
            "trade_date": date(2026, 8, 19),
            "ts_code": "600519.SH",
            "code": "600519",
            "name": "贵州茅台",
            "latest_close": 1400.0,
            "latest_pct_chg": 1.2,
            "consecutive_red_days": 3,
            "red_days_in_period": 18,
            "period_days": 30,
            "period_change_pct": 8.5,
            "volume": 100,
            "volume_ma5": 80,
            "volume_ratio": 1.25,
            "natural_red_days": 16,
            "limit_up_days": 1,
            "pseudo_red_days": 0,
            "weighted_red_score": 12.3,
            "created_at": datetime(2026, 8, 19, 16, 10, 0),
        }
    )
    assert item["date"] == "2026-08-19"
    assert item["ts_code"] == "600519.SH"
    assert item["code"] == "600519"
    assert item["consecutive_red_days"] == 3
    assert item["created_at"].startswith("2026-08-19")
