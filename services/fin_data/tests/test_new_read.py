"""new_read 列兼容与回退门闩（不连生产 MySQL）。"""

import json
import time
from datetime import date, datetime

import pytest

from core import db as db_module
from core import new_read
from core.db import _take_new_unless_cliff
from core.db_connection import PoolExhaustedError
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


def test_try_new_propagates_pool_exhaustion(monkeypatch):
    monkeypatch.setattr(new_read, "prefer_new", lambda _db_path: True)

    def exhausted():
        raise PoolExhaustedError("pool exhausted")

    with pytest.raises(PoolExhaustedError, match="pool exhausted"):
        try_new(None, exhausted)


def test_flash_search_does_not_retry_old_table_after_pool_exhaustion(monkeypatch):
    monkeypatch.setattr(new_read, "prefer_new", lambda _db_path: True)

    def exhausted(*_args, **_kwargs):
        raise PoolExhaustedError("pool exhausted")

    fallback_called = False

    def forbidden_fallback(*_args, **_kwargs):
        nonlocal fallback_called
        fallback_called = True
        raise AssertionError("legacy table fallback must not run")

    monkeypatch.setattr(new_read, "search_news_flash", exhausted)
    monkeypatch.setattr(db_module, "_news_flash_connection", forbidden_fallback)

    with pytest.raises(PoolExhaustedError, match="pool exhausted"):
        db_module.search("黄金")
    assert fallback_called is False


def test_news_connection_uses_short_checkout_and_shared_budget(monkeypatch):
    captured = {}

    def fake_get_connection(**kwargs):
        captured.update(kwargs)
        return object()

    monkeypatch.setattr(new_read, "is_mysql", lambda: True)
    monkeypatch.setattr(new_read, "get_connection", fake_get_connection)

    new_read._conn(
        deadline=time.monotonic() + new_read.NEWS_FLASH_QUERY_TIMEOUT_SECONDS
    )

    assert 1 <= captured["checkout_timeout"] <= 2
    assert 1 <= captured["connect_timeout"] <= 2
    assert 1 <= captured["read_timeout"] <= 5


def test_source_and_legacy_flash_routes_map_pool_exhaustion_to_503(monkeypatch):
    from routes import api_routes, flash_routes

    def exhausted(*_args, **_kwargs):
        raise PoolExhaustedError("pool exhausted")

    monkeypatch.setattr(
        api_routes,
        "get_source_handlers",
        lambda _source_id: {"search": exhausted},
    )
    source_response = api_routes.api_source_search("ths_flash", q="黄金", limit=10)
    assert source_response.status_code == 503
    assert json.loads(source_response.body)["error"] == "database_unavailable"

    monkeypatch.setattr(flash_routes, "search", exhausted)
    legacy_response = flash_routes.api_search(q="黄金", limit=10)
    assert legacy_response.status_code == 503
    assert json.loads(legacy_response.body)["error"] == "database_unavailable"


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
