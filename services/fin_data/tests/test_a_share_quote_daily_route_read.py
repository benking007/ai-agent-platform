"""quote/daily 按接口读切换：默认 mirror，market 只在显式开关下，不完整则失败。"""

from __future__ import annotations

import os

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import data_mirror
import data_mirror._route_read as route_read
from data_mirror._route_read import (
    QUOTE_DAILY_ENV,
    MarketReadIncomplete,
    describe_route_reads,
    quote_daily_flag_mode,
    read_market_quote_daily,
    read_stock_quote_daily,
)


def _bar(day: str = "20260902", close: float = 1410) -> dict:
    return {
        "ts_code": "600519.SH",
        "trade_date": day,
        "open": 1400, "high": 1420, "low": 1390, "close": close,
        "pre_close": 1395, "change": 15, "pct_chg": 1.0753,
        "vol": 100, "amount": 141000,
    }


@pytest.fixture
def audits(monkeypatch):
    found: list[tuple] = []

    def _capture(*args, **kwargs):
        found.append((args, kwargs))

    monkeypatch.setattr(route_read, "_audit", _capture)
    return found


def _patch_queries(monkeypatch, mirror_rows, market_rows, calls: dict):
    def _mirror(*args, **kwargs):
        calls["mirror"] = (args, kwargs)
        return list(mirror_rows)

    def _market(*args, **kwargs):
        calls["market"] = (args, kwargs)
        return list(market_rows)

    monkeypatch.setattr(route_read, "query_mirror_rows", _mirror)
    monkeypatch.setattr(route_read, "query_canonical_rows", _market)


def _boom_fetch(*_args, **_kwargs):
    raise AssertionError("mirror get_or_fetch should not run")


def _boom_upsert(*_args, **_kwargs):
    raise AssertionError("market read must not upsert")


def test_flag_off_uses_mirror_and_ignores_global_canonical(monkeypatch, audits):
    monkeypatch.delenv(QUOTE_DAILY_ENV, raising=False)
    monkeypatch.setenv("FIN_DATA_READ_SOURCE", "canonical")
    calls: dict = {}

    def _fetch(*args, **kwargs):
        calls["fetch"] = (args, kwargs)
        return [_bar()]

    monkeypatch.setattr(route_read, "get_or_fetch_daily", _fetch)
    _patch_queries(monkeypatch, [_bar()], [_bar()], calls)

    routed = read_stock_quote_daily(
        ts_code="600519.SH",
        trade_date=None,
        start_date="20260902",
        end_date="20260902",
        limit=10,
        mirror_enabled=True,
    )
    assert routed.action == "ok"
    assert routed.payload["items"] == [_bar()]
    assert "_read_source" not in routed.payload
    assert calls["fetch"][0][0] == "a_daily"
    assert "market" not in calls
    assert os.environ["FIN_DATA_READ_SOURCE"] == "canonical"
    assert quote_daily_flag_mode() == "mirror"


@pytest.mark.parametrize("raw", ["mirror", "shadow", "off", ""])
def test_explicit_mirror_values_stay_on_get_or_fetch(monkeypatch, audits, raw):
    monkeypatch.setenv(QUOTE_DAILY_ENV, raw)
    monkeypatch.setattr(route_read, "get_or_fetch_daily", lambda *_a, **_k: [_bar()])
    monkeypatch.setattr(route_read, "query_canonical_rows", _boom_fetch)
    routed = read_stock_quote_daily(
        ts_code="600519.SH", trade_date=None,
        start_date="20260902", end_date="20260902", limit=5,
        mirror_enabled=True,
    )
    assert routed.action == "ok"
    assert routed.payload["_mirror"] == "a_daily"
    assert "_read_source" not in routed.payload


def test_flag_market_returns_projection_without_upsert(monkeypatch, audits):
    monkeypatch.setenv(QUOTE_DAILY_ENV, "market")
    monkeypatch.setenv("FIN_DATA_READ_SOURCE", "shadow")
    calls: dict = {}
    newer, older = _bar("20260903"), _bar("20260902")
    _patch_queries(monkeypatch, [newer, older], [newer, older], calls)
    monkeypatch.setattr(route_read, "get_or_fetch_daily", _boom_fetch)
    monkeypatch.setattr("data_mirror._cache._upsert_mirror_result", _boom_upsert)

    routed = read_stock_quote_daily(
        ts_code="600519.SH", trade_date=None,
        start_date="20260902", end_date="20260903", limit=1,
        mirror_enabled=True,
    )
    assert routed.action == "ok"
    assert routed.payload["_read_source"] == "market"
    assert routed.payload["count"] == 1
    assert routed.payload["items"] == [newer]
    assert calls["market"][1]["limit"] is None
    assert calls["mirror"][1]["limit"] is None
    assert os.environ["FIN_DATA_READ_SOURCE"] == "shadow"
    assert audits[0][0][0] == "PASS"


def test_flag_market_historical_missing_does_not_fail(monkeypatch, audits):
    monkeypatch.setenv(QUOTE_DAILY_ENV, "market")
    calls: dict = {}
    present = _bar("20260902")
    missing = _bar("20260901")
    _patch_queries(monkeypatch, [present, missing], [present], calls)
    monkeypatch.setattr(route_read, "get_or_fetch_daily", _boom_fetch)
    monkeypatch.setattr("data_mirror._cache._upsert_mirror_result", _boom_upsert)

    routed = read_stock_quote_daily(
        ts_code="600519.SH", trade_date=None,
        start_date="20260901", end_date="20260902", limit=10,
        mirror_enabled=True,
    )
    assert routed.action == "ok"
    assert routed.payload["_read_source"] == "market"
    assert routed.payload["items"] == [present]
    assert audits[0][0][0] == "PASS"
    metrics = audits[0][0][4]
    assert metrics["historical_missing"] == 1
    assert metrics["missing_in_canonical"] == 0
    assert metrics["day_ok"] is True


def test_flag_market_same_day_missing_still_fails(monkeypatch, audits):
    monkeypatch.setenv(QUOTE_DAILY_ENV, "market")
    calls: dict = {}
    latest = _bar("20260902")
    older = _bar("20260901")
    _patch_queries(monkeypatch, [latest, older], [older], calls)
    monkeypatch.setattr(route_read, "get_or_fetch_daily", _boom_fetch)
    monkeypatch.setattr("data_mirror._cache._upsert_mirror_result", _boom_upsert)

    routed = read_stock_quote_daily(
        ts_code="600519.SH", trade_date=None,
        start_date="20260901", end_date="20260902", limit=10,
        mirror_enabled=True,
    )
    assert routed.action == "fail"
    assert routed.status == 503
    assert routed.payload["error"] == "a_share_quote_daily_market_incomplete"
    assert routed.payload["reason"] == "missing_in_canonical"
    assert routed.payload["missing_in_canonical"] == 1
    assert routed.payload["session_date"] == "20260902"
    assert audits[0][0][0] == "INCOMPLETE"


def test_flag_market_fail_closed_on_value_diff(monkeypatch, audits):
    monkeypatch.setenv(QUOTE_DAILY_ENV, "market")
    calls: dict = {}
    _patch_queries(monkeypatch, [_bar(close=1410)], [_bar(close=999)], calls)
    monkeypatch.setattr(route_read, "get_or_fetch_daily", _boom_fetch)

    with pytest.raises(MarketReadIncomplete) as caught:
        read_market_quote_daily("600519.SH", "20260902", "20260902", 10)
    assert caught.value.reason == "value_diff"
    assert audits[0][0][0] == "INCOMPLETE"


def test_flag_market_empty_window_is_empty_not_upstream(monkeypatch, audits):
    monkeypatch.setenv(QUOTE_DAILY_ENV, "market")
    calls: dict = {}
    _patch_queries(monkeypatch, [], [], calls)
    monkeypatch.setattr(route_read, "get_or_fetch_daily", _boom_fetch)

    routed = read_stock_quote_daily(
        ts_code="600519.SH", trade_date=None,
        start_date="20260902", end_date="20260902", limit=10,
        mirror_enabled=True,
    )
    assert routed.action == "ok"
    assert routed.payload["count"] == 0
    assert routed.payload["items"] == []
    assert routed.payload["_read_source"] == "market"
    assert audits[0][0][0] == "EMPTY"


def test_invalid_flag_fail_closed_and_canonical_alias_is_rejected(monkeypatch, audits):
    monkeypatch.setenv(QUOTE_DAILY_ENV, "canonical")
    monkeypatch.setattr(route_read, "get_or_fetch_daily", _boom_fetch)
    monkeypatch.setattr(route_read, "query_canonical_rows", _boom_fetch)
    routed = read_stock_quote_daily(
        ts_code="600519.SH", trade_date=None,
        start_date="20260902", end_date="20260902", limit=10,
        mirror_enabled=True,
    )
    assert routed.action == "fail"
    assert routed.payload["error"] == "invalid_a_share_quote_daily_read_flag"
    assert routed.payload["read_source"] == "rejected"


def test_query_failure_fail_closed(monkeypatch, audits):
    monkeypatch.setenv(QUOTE_DAILY_ENV, "market")

    def _explode(*_args, **_kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(route_read, "query_canonical_rows", _explode)
    monkeypatch.setattr(route_read, "get_or_fetch_daily", _boom_fetch)
    routed = read_stock_quote_daily(
        ts_code="600519.SH", trade_date=None,
        start_date="20260902", end_date="20260902", limit=10,
        mirror_enabled=True,
    )
    assert routed.action == "fail"
    assert routed.payload["reason"] == "query_failed"
    assert audits[0][0][0] == "ERROR"


def test_red_k_flag_stays_unwired_even_when_set(monkeypatch):
    monkeypatch.delenv(QUOTE_DAILY_ENV, raising=False)
    monkeypatch.setenv("FIN_DATA_A_SHARE_DAILY_BASIC_READ", "market")
    monkeypatch.setenv("FIN_DATA_A_SHARE_ADJ_FACTOR_READ", "market")
    monkeypatch.setenv("FIN_DATA_A_SHARE_RED_K_FILL_READ", "market")
    described = describe_route_reads()
    assert described["stock_quote_daily"]["wired"] is True
    assert described["stock_quote_daily"]["mode"] == "mirror"
    assert described["stock_daily_basic"]["wired"] is True
    assert described["stock_daily_basic"]["mode"] == "market"
    assert described["stock_daily_basic"]["projection"] == "market_daily_basic"
    assert described["stock_quote_adj_factor"]["wired"] is True
    assert described["stock_quote_adj_factor"]["mode"] == "market"
    assert described["stock_quote_adj_factor"]["projection"] == "market_adj_factor"
    assert described["red_k_fill"]["wired"] is False
    assert described["red_k_fill"]["effect"] == "ignored"
    assert described["red_k_fill"]["raw"] == "market"
    assert "_fetch_mirror_daily" in described["red_k_fill"]["wire"]


def test_trade_date_and_multi_code_skip_the_flag(monkeypatch):
    monkeypatch.setenv(QUOTE_DAILY_ENV, "market")
    monkeypatch.setattr(route_read, "query_canonical_rows", _boom_fetch)
    assert read_stock_quote_daily(
        ts_code="600519.SH", trade_date="20260902",
        start_date=None, end_date=None, limit=10, mirror_enabled=True,
    ).action == "skip"
    assert read_stock_quote_daily(
        ts_code="600519.SH,000001.SZ", trade_date=None,
        start_date="20260902", end_date="20260902", limit=10, mirror_enabled=True,
    ).action == "skip"


def test_red_k_fill_still_uses_read_local_rows(monkeypatch):
    import sys

    crawl_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "crawl")
    if crawl_dir not in sys.path:
        sys.path.insert(0, crawl_dir)
    monkeypatch.setenv("FIN_DATA_A_SHARE_RED_K_FILL_READ", "market")
    seen: dict = {}

    def _rows(source, **kwargs):
        seen["source"] = source
        seen["path"] = kwargs.get("path")
        return []

    monkeypatch.setattr(data_mirror, "read_local_rows", _rows)
    from crawl_kline_stats import _fetch_mirror_daily

    assert _fetch_mirror_daily(None, ["20260902"]) == []
    assert seen == {"source": "a_daily", "path": "crawl.kline_stats.history"}


@pytest.fixture
def api_client(monkeypatch):
    import clients.tushare_client_pool as tcp

    captured: list[tuple[str, dict]] = []

    def fake_call(api_name, **kwargs):
        captured.append((api_name, dict(kwargs)))
        if api_name == "daily":
            return [_bar()]
        if api_name == "daily_basic":
            return [_bar()]
        if api_name == "adj_factor":
            return [{"ts_code": "600519.SH", "trade_date": "20260902", "adj_factor": 1.0}]
        raise AssertionError(f"unexpected api: {api_name}")

    monkeypatch.setattr(tcp, "call", fake_call)
    monkeypatch.setattr(data_mirror, "MIRROR_ENABLED", True)
    from routes import tushare_stock_aux_routes, tushare_stock_routes

    app = FastAPI()
    app.include_router(tushare_stock_routes.router)
    app.include_router(tushare_stock_aux_routes.router)
    return TestClient(app), captured


def test_http_flag_off_serves_mirror_rows(api_client, monkeypatch, audits):
    client, captured = api_client
    monkeypatch.delenv(QUOTE_DAILY_ENV, raising=False)

    def _fetch(*_args, **_kwargs):
        return [_bar()]

    monkeypatch.setattr(route_read, "get_or_fetch_daily", _fetch)
    monkeypatch.setattr(route_read, "query_canonical_rows", _boom_fetch)
    response = client.get(
        "/api/v1/tushare/stock/quote/daily",
        params={"ts_code": "600519.SH", "start_date": "20260902", "end_date": "20260902"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["items"][0]["close"] == 1410
    assert "_read_source" not in body
    assert captured == []


def test_http_flag_on_serves_market_rows(api_client, monkeypatch, audits):
    client, captured = api_client
    monkeypatch.setenv(QUOTE_DAILY_ENV, "market")
    calls: dict = {}
    _patch_queries(monkeypatch, [_bar()], [_bar()], calls)
    monkeypatch.setattr(route_read, "get_or_fetch_daily", _boom_fetch)
    monkeypatch.setattr("data_mirror._cache._upsert_mirror_result", _boom_upsert)
    response = client.get(
        "/api/v1/tushare/stock/quote/daily",
        params={"ts_code": "600519.SH", "start_date": "20260902", "end_date": "20260902"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["_read_source"] == "market"
    assert body["count"] == 1
    assert captured == []


def test_http_flag_on_incomplete_does_not_fall_through(api_client, monkeypatch, audits):
    client, captured = api_client
    monkeypatch.setenv(QUOTE_DAILY_ENV, "market")
    calls: dict = {}
    _patch_queries(monkeypatch, [_bar("20260902"), _bar("20260901")], [_bar("20260901")], calls)
    monkeypatch.setattr(route_read, "get_or_fetch_daily", _boom_fetch)
    monkeypatch.setattr("data_mirror._cache._upsert_mirror_result", _boom_upsert)
    response = client.get(
        "/api/v1/tushare/stock/quote/daily",
        params={"ts_code": "600519.SH", "start_date": "20260901", "end_date": "20260902"},
    )
    assert response.status_code == 503
    assert response.json()["error"] == "a_share_quote_daily_market_incomplete"
    assert response.json()["reason"] == "missing_in_canonical"
    assert captured == []


def test_http_historical_missing_stays_on_market(api_client, monkeypatch, audits):
    client, captured = api_client
    monkeypatch.setenv(QUOTE_DAILY_ENV, "market")
    calls: dict = {}
    _patch_queries(monkeypatch, [_bar("20260902"), _bar("20260901")], [_bar("20260902")], calls)
    monkeypatch.setattr(route_read, "get_or_fetch_daily", _boom_fetch)
    monkeypatch.setattr("data_mirror._cache._upsert_mirror_result", _boom_upsert)
    response = client.get(
        "/api/v1/tushare/stock/quote/daily",
        params={"ts_code": "600519.SH", "start_date": "20260901", "end_date": "20260902"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["_read_source"] == "market"
    assert body["items"][0]["trade_date"] == "20260902"
    assert captured == []


def test_http_trade_date_stays_upstream_when_flag_on(api_client, monkeypatch):
    client, captured = api_client
    monkeypatch.setenv(QUOTE_DAILY_ENV, "market")
    monkeypatch.setattr(route_read, "query_canonical_rows", _boom_fetch)
    response = client.get(
        "/api/v1/tushare/stock/quote/daily",
        params={"ts_code": "600519.SH", "trade_date": "20260902"},
    )
    assert response.status_code == 200
    assert captured[-1][0] == "daily"
    assert "_read_source" not in response.json()


def test_http_daily_basic_and_adj_default_to_market(api_client, monkeypatch, audits):
    client, captured = api_client
    monkeypatch.delenv("FIN_DATA_A_SHARE_DAILY_BASIC_READ", raising=False)
    monkeypatch.delenv("FIN_DATA_A_SHARE_ADJ_FACTOR_READ", raising=False)
    monkeypatch.setenv("FIN_DATA_READ_SOURCE", "canonical")
    seen: list[str] = []

    def _market(source, *_args, **_kwargs):
        seen.append(source)
        if source == "a_daily_basic":
            return [_bar()]
        if source == "adj_factor":
            return [{"ts_code": "600519.SH", "trade_date": "20260902", "adj_factor": 1.0}]
        raise AssertionError(source)

    monkeypatch.setattr(route_read, "get_or_fetch_daily", _boom_fetch)
    monkeypatch.setattr(route_read, "query_mirror_rows", lambda *_a, **_k: [])
    monkeypatch.setattr(route_read, "query_canonical_rows", _market)
    basic = client.get(
        "/api/v1/tushare/stock/daily-basic",
        params={"ts_code": "600519.SH", "start_date": "20260902", "end_date": "20260902"},
    )
    adj = client.get(
        "/api/v1/tushare/stock/quote/adj-factor",
        params={"ts_code": "600519.SH", "start_date": "20260902", "end_date": "20260902"},
    )
    assert basic.status_code == 200
    assert adj.status_code == 200
    assert basic.json()["_read_source"] == "market"
    assert adj.json()["_read_source"] == "market"
    assert seen == ["a_daily_basic", "adj_factor"]
    assert captured == []
