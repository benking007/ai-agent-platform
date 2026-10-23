"""daily-basic 与 A 股 adj-factor 按接口读切换。

不设置时读各自的 canonical 投影，响应带 _read_source=market。显式 mirror 才走
get_or_fetch。最新交易日不完整则 503，不回退上游。不读 FIN_DATA_READ_SOURCE。
红 K 补洞仍不接线。
"""

from __future__ import annotations

import os

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import data_mirror
import data_mirror._route_read as route_read
from data_mirror._route_read import (
    ADJ_FACTOR,
    DAILY_BASIC,
    describe_route_reads,
    read_stock_adj_factor,
    read_stock_daily_basic,
)


def _basic(day: str = "20260902", pe: float = 25.3) -> dict:
    return {
        "ts_code": "600519.SH",
        "trade_date": day,
        "close": 1410,
        "turnover_rate": 0.18,
        "pe": pe,
        "pb": 9.1,
        "total_mv": 1.7e8,
    }


def _adj(day: str = "20260902", factor: float = 1.25) -> dict:
    return {"ts_code": "600519.SH", "trade_date": day, "adj_factor": factor}


CASES = (
    pytest.param(
        DAILY_BASIC,
        read_stock_daily_basic,
        _basic,
        "/api/v1/tushare/stock/daily-basic",
        "a_share_daily_basic",
        {"pe": 25.3},
        id="daily_basic",
    ),
    pytest.param(
        ADJ_FACTOR,
        read_stock_adj_factor,
        _adj,
        "/api/v1/tushare/stock/quote/adj-factor",
        "a_share_adj_factor",
        {"adj_factor": 1.25},
        id="adj_factor",
    ),
)


def _call(reader, **overrides):
    payload = {
        "ts_code": "600519.SH",
        "trade_date": None,
        "start_date": "20260902",
        "end_date": "20260902",
        "limit": 10,
        "mirror_enabled": True,
    }
    if reader is read_stock_daily_basic:
        payload["fields"] = None
    payload.update(overrides)
    return reader(**payload)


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


@pytest.mark.parametrize("spec,reader,row,path,slug,marker", CASES)
def test_unset_defaults_to_market_and_ignores_global_canonical(
    monkeypatch, audits, spec, reader, row, path, slug, marker,
):
    monkeypatch.delenv(spec.env, raising=False)
    monkeypatch.setenv("FIN_DATA_READ_SOURCE", "canonical")
    calls: dict = {}
    _patch_queries(monkeypatch, [row()], [row()], calls)
    monkeypatch.setattr(route_read, "get_or_fetch_daily", _boom_fetch)

    routed = _call(reader)
    assert routed.action == "ok"
    assert routed.payload["items"] == [row()]
    assert routed.payload["_read_source"] == "market"
    assert calls["market"][0][0] == spec.source
    assert calls["market"][1]["limit"] is None
    assert "fetch" not in calls
    assert os.environ["FIN_DATA_READ_SOURCE"] == "canonical"
    assert route_read.route_flag_mode(spec.env) == "market"
    assert audits[0][0][0] == "PASS"


@pytest.mark.parametrize("spec,reader,row,path,slug,marker", CASES)
def test_explicit_mirror_canonical_failure_is_503(
    monkeypatch, spec, reader, row, path, slug, marker,
):
    from data_mirror._cache import AShareCanonicalWriteError

    monkeypatch.setenv(spec.env, "mirror")

    def _boom(*_args, **_kwargs):
        raise AShareCanonicalWriteError(spec.source, "failed", "upsert")

    monkeypatch.setattr(route_read, "get_or_fetch_daily", _boom)
    routed = _call(reader)
    assert routed.action == "fail"
    assert routed.status == 503
    assert routed.payload["read_source"] == "market"
    assert routed.payload["reason"] == "canonical_write_failed"
    assert routed.payload["error"] == f"{slug}_market_unavailable"


@pytest.mark.parametrize("raw", ["mirror", "shadow", "off", ""])
@pytest.mark.parametrize("spec,reader,row,path,slug,marker", CASES)
def test_explicit_mirror_values_stay_on_get_or_fetch(
    monkeypatch, audits, raw, spec, reader, row, path, slug, marker,
):
    monkeypatch.setenv(spec.env, raw)
    monkeypatch.setattr(route_read, "get_or_fetch_daily", lambda *_a, **_k: [row()])
    monkeypatch.setattr(route_read, "query_canonical_rows", _boom_fetch)
    routed = _call(reader, limit=5)
    assert routed.action == "ok"
    assert routed.payload["_mirror"] == spec.source
    assert "_read_source" not in routed.payload


@pytest.mark.parametrize("spec,reader,row,path,slug,marker", CASES)
def test_flag_market_returns_projection_without_upsert(
    monkeypatch, audits, spec, reader, row, path, slug, marker,
):
    monkeypatch.setenv(spec.env, "market")
    monkeypatch.setenv("FIN_DATA_READ_SOURCE", "shadow")
    calls: dict = {}
    newer, older = row("20260903"), row("20260902")
    _patch_queries(monkeypatch, [newer, older], [newer, older], calls)
    monkeypatch.setattr(route_read, "get_or_fetch_daily", _boom_fetch)
    monkeypatch.setattr("data_mirror._cache._upsert_mirror_result", _boom_upsert)

    routed = _call(
        reader, start_date="20260902", end_date="20260903", limit=1,
    )
    assert routed.action == "ok"
    assert routed.payload["_read_source"] == "market"
    assert routed.payload["count"] == 1
    assert routed.payload["items"] == [newer]
    assert calls["market"][0][0] == spec.source
    assert calls["market"][1]["limit"] is None
    assert calls["mirror"][1]["limit"] is None
    assert os.environ["FIN_DATA_READ_SOURCE"] == "shadow"
    assert audits[0][0][0] == "PASS"
    assert audits[0][1]["source"] == spec.source
    assert audits[0][1]["path"] == spec.path


@pytest.mark.parametrize("raw", [None, "market"])
@pytest.mark.parametrize("spec,reader,row,path,slug,marker", CASES)
def test_flag_market_same_day_missing_is_503(
    monkeypatch, audits, raw, spec, reader, row, path, slug, marker,
):
    if raw is None:
        monkeypatch.delenv(spec.env, raising=False)
    else:
        monkeypatch.setenv(spec.env, raw)
    calls: dict = {}
    latest, older = row("20260902"), row("20260901")
    _patch_queries(monkeypatch, [latest, older], [older], calls)
    monkeypatch.setattr(route_read, "get_or_fetch_daily", _boom_fetch)
    monkeypatch.setattr("data_mirror._cache._upsert_mirror_result", _boom_upsert)

    routed = _call(reader, start_date="20260901", end_date="20260902")
    assert routed.action == "fail"
    assert routed.status == 503
    assert routed.payload["error"] == f"{slug}_market_incomplete"
    assert routed.payload["reason"] == "missing_in_canonical"
    assert routed.payload["missing_in_canonical"] == 1
    assert routed.payload["session_date"] == "20260902"
    assert audits[0][0][0] == "INCOMPLETE"
    assert audits[0][1]["source"] == spec.source


@pytest.mark.parametrize("spec,reader,row,path,slug,marker", CASES)
def test_flag_market_value_diff_is_503(
    monkeypatch, audits, spec, reader, row, path, slug, marker,
):
    monkeypatch.setenv(spec.env, "market")
    calls: dict = {}
    _patch_queries(monkeypatch, [row("20260902", 25.3)], [row("20260902", 999)], calls)
    monkeypatch.setattr(route_read, "get_or_fetch_daily", _boom_fetch)

    routed = _call(reader)
    assert routed.action == "fail"
    assert routed.status == 503
    assert routed.payload["error"] == f"{slug}_market_incomplete"
    assert routed.payload["reason"] == "value_diff"
    assert audits[0][0][0] == "INCOMPLETE"


@pytest.mark.parametrize("spec,reader,row,path,slug,marker", CASES)
def test_flag_market_historical_missing_stays_ok(
    monkeypatch, audits, spec, reader, row, path, slug, marker,
):
    monkeypatch.setenv(spec.env, "market")
    calls: dict = {}
    present, missing = row("20260902"), row("20260901")
    _patch_queries(monkeypatch, [present, missing], [present], calls)
    monkeypatch.setattr(route_read, "get_or_fetch_daily", _boom_fetch)

    routed = _call(reader, start_date="20260901", end_date="20260902")
    assert routed.action == "ok"
    assert routed.payload["_read_source"] == "market"
    assert routed.payload["items"] == [present]
    assert audits[0][0][0] == "PASS"
    assert audits[0][0][4]["historical_missing"] == 1
    assert audits[0][0][4]["missing_in_canonical"] == 0


@pytest.mark.parametrize("spec,reader,row,path,slug,marker", CASES)
def test_invalid_flag_fail_closed(monkeypatch, spec, reader, row, path, slug, marker):
    monkeypatch.setenv(spec.env, "canonical")
    monkeypatch.setattr(route_read, "get_or_fetch_daily", _boom_fetch)
    monkeypatch.setattr(route_read, "query_canonical_rows", _boom_fetch)
    routed = _call(reader)
    assert routed.action == "fail"
    assert routed.status == 503
    assert routed.payload["error"] == f"invalid_a_share_{spec.error_slug}_read_flag"
    assert routed.payload["env"] == spec.env
    assert routed.payload["read_source"] == "rejected"


def test_daily_basic_fields_stay_upstream_even_when_market(monkeypatch):
    monkeypatch.setenv(DAILY_BASIC.env, "market")
    monkeypatch.setattr(route_read, "query_canonical_rows", _boom_fetch)
    monkeypatch.setattr(route_read, "get_or_fetch_daily", _boom_fetch)
    routed = _call(read_stock_daily_basic, fields="pe,pb")
    assert routed.action == "skip"


def test_describe_marks_both_wired_and_leaves_red_k(monkeypatch):
    monkeypatch.delenv(DAILY_BASIC.env, raising=False)
    monkeypatch.setenv(ADJ_FACTOR.env, "off")
    monkeypatch.setenv("FIN_DATA_A_SHARE_RED_K_FILL_READ", "market")
    described = describe_route_reads()
    assert described["stock_daily_basic"]["wired"] is True
    assert described["stock_daily_basic"]["mode"] == "market"
    assert described["stock_daily_basic"]["default_mode"] == "market"
    assert described["stock_daily_basic"]["projection"] == "market_daily_basic"
    assert described["stock_quote_adj_factor"]["wired"] is True
    assert described["stock_quote_adj_factor"]["mode"] == "mirror"
    assert described["stock_quote_adj_factor"]["raw"] == "off"
    assert described["red_k_fill"]["wired"] is False
    assert described["red_k_fill"]["effect"] == "ignored"


@pytest.fixture
def api_client(monkeypatch):
    import clients.tushare_client_pool as tcp

    captured: list[tuple[str, dict]] = []

    def fake_call(api_name, **kwargs):
        captured.append((api_name, dict(kwargs)))
        if api_name == "daily_basic":
            return [_basic()]
        if api_name == "adj_factor":
            return [_adj()]
        if api_name == "hk_adjfactor":
            return [{"ts_code": "00700.HK", "trade_date": "20260902", "adj_factor": 0.9}]
        if api_name == "us_adjfactor":
            return [{"ts_code": "AAPL", "trade_date": "20260902", "adj_factor": 0.8}]
        raise AssertionError(f"unexpected api: {api_name}")

    monkeypatch.setattr(tcp, "call", fake_call)
    monkeypatch.setattr(data_mirror, "MIRROR_ENABLED", True)
    from routes import tushare_hk_routes, tushare_stock_aux_routes, tushare_stock_routes, tushare_us_routes

    app = FastAPI()
    app.include_router(tushare_stock_routes.router)
    app.include_router(tushare_stock_aux_routes.router)
    app.include_router(tushare_hk_routes.router)
    app.include_router(tushare_us_routes.router)
    return TestClient(app), captured


@pytest.mark.parametrize("spec,reader,row,path,slug,marker", CASES)
def test_http_unset_serves_market_rows(
    api_client, monkeypatch, audits, spec, reader, row, path, slug, marker,
):
    client, captured = api_client
    monkeypatch.delenv(spec.env, raising=False)
    calls: dict = {}
    _patch_queries(monkeypatch, [row()], [row()], calls)
    monkeypatch.setattr(route_read, "get_or_fetch_daily", _boom_fetch)
    response = client.get(
        path,
        params={"ts_code": "600519.SH", "start_date": "20260902", "end_date": "20260902"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["items"][0][next(iter(marker))] == marker[next(iter(marker))]
    assert body["_read_source"] == "market"
    assert captured == []


@pytest.mark.parametrize("spec,reader,row,path,slug,marker", CASES)
def test_http_flag_market_serves_projection(
    api_client, monkeypatch, audits, spec, reader, row, path, slug, marker,
):
    client, captured = api_client
    monkeypatch.setenv(spec.env, "market")
    calls: dict = {}
    _patch_queries(monkeypatch, [row()], [row()], calls)
    monkeypatch.setattr(route_read, "get_or_fetch_daily", _boom_fetch)
    monkeypatch.setattr("data_mirror._cache._upsert_mirror_result", _boom_upsert)
    response = client.get(
        path,
        params={"ts_code": "600519.SH", "start_date": "20260902", "end_date": "20260902"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["_read_source"] == "market"
    assert body["count"] == 1
    assert captured == []


@pytest.mark.parametrize("spec,reader,row,path,slug,marker", CASES)
def test_http_flag_market_incomplete_does_not_fall_through(
    api_client, monkeypatch, audits, spec, reader, row, path, slug, marker,
):
    client, captured = api_client
    monkeypatch.setenv(spec.env, "market")
    calls: dict = {}
    _patch_queries(monkeypatch, [row("20260902"), row("20260901")], [row("20260901")], calls)
    monkeypatch.setattr(route_read, "get_or_fetch_daily", _boom_fetch)
    monkeypatch.setattr("data_mirror._cache._upsert_mirror_result", _boom_upsert)
    response = client.get(
        path,
        params={"ts_code": "600519.SH", "start_date": "20260901", "end_date": "20260902"},
    )
    assert response.status_code == 503
    assert response.json()["error"] == f"{slug}_market_incomplete"
    assert response.json()["reason"] == "missing_in_canonical"
    assert captured == []


@pytest.mark.parametrize("spec,reader,row,path,slug,marker", CASES)
def test_http_invalid_flag_is_503(
    api_client, monkeypatch, spec, reader, row, path, slug, marker,
):
    client, captured = api_client
    monkeypatch.setenv(spec.env, "canonical")
    monkeypatch.setattr(route_read, "get_or_fetch_daily", _boom_fetch)
    monkeypatch.setattr(route_read, "query_canonical_rows", _boom_fetch)
    response = client.get(
        path,
        params={"ts_code": "600519.SH", "start_date": "20260902", "end_date": "20260902"},
    )
    assert response.status_code == 503
    assert response.json()["error"] == f"invalid_a_share_{spec.error_slug}_read_flag"
    assert captured == []


def test_http_daily_basic_fields_stays_upstream_when_market(api_client, monkeypatch):
    client, captured = api_client
    monkeypatch.setenv(DAILY_BASIC.env, "market")
    monkeypatch.setattr(route_read, "query_canonical_rows", _boom_fetch)
    response = client.get(
        "/api/v1/tushare/stock/daily-basic",
        params={"ts_code": "600519.SH", "start_date": "20260902", "fields": "pe,pb"},
    )
    assert response.status_code == 200
    assert captured[-1][0] == "daily_basic"
    assert "_read_source" not in response.json()


def test_http_hk_us_adj_factor_ignore_a_share_flag(api_client, monkeypatch):
    client, captured = api_client
    monkeypatch.setenv(ADJ_FACTOR.env, "market")
    monkeypatch.setattr(route_read, "query_canonical_rows", _boom_fetch)
    hk = client.get(
        "/api/v1/tushare/hk/quote/adj-factor",
        params={"ts_code": "00700.HK", "start_date": "20260902", "end_date": "20260902"},
    )
    us = client.get(
        "/api/v1/tushare/us/quote/adj-factor",
        params={"ts_code": "AAPL", "start_date": "20260902", "end_date": "20260902"},
    )
    assert hk.status_code == 200
    assert us.status_code == 200
    assert [item[0] for item in captured] == ["hk_adjfactor", "us_adjfactor"]
    assert "_read_source" not in hk.json()
    assert "_read_source" not in us.json()
