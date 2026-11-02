"""iFund-first routing tests for the fund compatibility endpoints."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture
def harness(monkeypatch):
    import clients.tushare_client_pool as tcp
    from routes import tushare_fund_routes

    tushare_rows = {
        "fund_basic": [
            {
                "ts_code": "000001.OF",
                "name": "Tushare 华夏成长",
                "fund_type": "混合型",
            }
        ],
        "fund_portfolio": [
            {
                "ts_code": "000001.OF",
                "end_date": "20251231",
                "symbol": "600519",
                "name": "贵州茅台",
                "amount": 100.0,
            }
        ],
    }
    captured: list[tuple[str, dict]] = []

    def fake_call(api_name, **kwargs):
        captured.append((api_name, dict(kwargs)))
        return tushare_rows[api_name]

    ifund = type("FakeIfund", (), {})()
    ifund.get_fund_list = AsyncMock(
        return_value=[
            {
                "code": "000001",
                "name": "iFund 华夏成长",
                "fund_company": "华夏基金管理有限公司",
                "type": "混合型-灵活",
                "establish_date": "2001-12-18",
            }
        ]
    )
    ifund.get_fund_holdings = AsyncMock(
        return_value=[
            {
                "fund_code": "000001",
                "quarter": "2025Q4",
                "asset_code": "600519",
                "asset_name": "贵州茅台",
                "hold_amount": 123.4,
                "hold_ratio": 4.5,
                "hold_market_value": 678.9,
            }
        ]
    )

    monkeypatch.setattr(tushare_fund_routes, "_ifund_client", ifund)
    monkeypatch.setattr(tcp, "call", fake_call)
    if hasattr(tushare_fund_routes._fund_portfolio_cached, "cache_clear"):
        tushare_fund_routes._fund_portfolio_cached.cache_clear()

    app = FastAPI()
    app.include_router(tushare_fund_routes.router)
    return TestClient(app), ifund, captured


def test_basic_prefers_ifund_and_maps_fields(harness):
    client, ifund, captured = harness

    response = client.get(
        "/api/v1/tushare/fund/basic",
        params={"ts_code": "000001.OF", "limit": 5},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["meta"] == {"source": "ifund"}
    assert body["items"] == [
        {
            "ts_code": "000001.OF",
            "name": "iFund 华夏成长",
            "management": "华夏基金管理有限公司",
            "custodian": None,
            "fund_type": "混合型-灵活",
            "found_date": "20011218",
            "issue_date": None,
            "expire_date": None,
            "due_date": None,
            "list_date": None,
            "delist_date": None,
            "issue_amount": None,
            "market": None,
            "status": None,
            "invest_type": None,
            "type": "混合型-灵活",
            "benchmark": None,
            "purc_startdate": None,
            "redm_startdate": None,
        }
    ]
    ifund.get_fund_list.assert_awaited_once_with(ts_code="000001.OF", limit=5, page=1)
    assert captured == []


def test_basic_ifund_failure_falls_back_to_tushare(harness):
    client, ifund, captured = harness
    from clients.ifund_client import IfundError

    ifund.get_fund_list.side_effect = IfundError("iFund unavailable")

    response = client.get("/api/v1/tushare/fund/basic", params={"limit": 1})

    assert response.status_code == 200
    assert response.json()["meta"] == {"source": "tushare"}
    assert response.json()["items"][0]["name"] == "Tushare 华夏成长"
    assert captured[-1][0] == "fund_basic"


def test_basic_without_pat_falls_back_to_tushare(harness, monkeypatch):
    client, _ifund, captured = harness
    from clients.ifund_client import IfundClient

    monkeypatch.setattr(
        __import__("routes.tushare_fund_routes", fromlist=["_ifund_client"]),
        "_ifund_client",
        IfundClient(pat=""),
    )

    response = client.get("/api/v1/tushare/fund/basic", params={"limit": 1})

    assert response.status_code == 200
    assert response.json()["meta"] == {"source": "tushare"}
    assert captured[-1][0] == "fund_basic"


def test_portfolio_prefers_ifund_and_maps_holdings(harness):
    client, ifund, captured = harness

    response = client.get(
        "/api/v1/tushare/fund/portfolio",
        params={"ts_code": "000001.OF", "period": "20251231", "limit": 5},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["meta"] == {"source": "ifund"}
    assert body["items"] == [
        {
            "ts_code": "000001.OF",
            "ann_date": None,
            "end_date": "20251231",
            "period": "2025Q4",
            "symbol": "600519",
            "name": "贵州茅台",
            "mkv": 678.9,
            "amount": 123.4,
            "ratio": 4.5,
            "stk_mkv_ratio": 4.5,
            "stk_float_ratio": None,
        }
    ]
    ifund.get_fund_holdings.assert_awaited_once_with("000001.OF", period="20251231")
    assert captured == []


def test_portfolio_empty_ifund_uses_feeder_target_etf(harness, monkeypatch):
    client, ifund, captured = harness
    from routes import tushare_fund_routes

    ifund.get_fund_holdings.return_value = []
    monkeypatch.setattr(
        tushare_fund_routes,
        "_feeder_holdings",
        lambda *args, **kwargs: [{
            "ts_code": "000216.OF",
            "symbol": "518880",
            "name": "黄金ETF华安",
            "ratio": 92.53,
            "stk_mkv_ratio": 92.53,
            "end_date": "20260930",
            "period": "2026Q3",
            "holding_type": "fund",
        }],
    )

    response = client.get(
        "/api/v1/tushare/fund/portfolio",
        params={"ts_code": "000216.OF", "limit": 10},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["meta"] == {"source": "eastmoney"}
    assert body["items"][0]["symbol"] == "518880"
    assert body["items"][0]["ratio"] == 92.53
    assert captured == []


def test_portfolio_ifund_failure_falls_back_to_tushare(harness):
    client, ifund, captured = harness
    from clients.ifund_client import IfundError

    ifund.get_fund_holdings.side_effect = IfundError("iFund unavailable")

    response = client.get(
        "/api/v1/tushare/fund/portfolio",
        params={"ts_code": "000001.OF", "period": "20251231"},
    )

    assert response.status_code == 200
    assert response.json()["meta"] == {"source": "tushare"}
    assert captured[-1][0] == "fund_portfolio"


def test_portfolio_without_pat_falls_back_to_tushare(harness, monkeypatch):
    client, _ifund, captured = harness
    from clients.ifund_client import IfundClient

    monkeypatch.setattr(
        __import__("routes.tushare_fund_routes", fromlist=["_ifund_client"]),
        "_ifund_client",
        IfundClient(pat=""),
    )

    response = client.get(
        "/api/v1/tushare/fund/portfolio",
        params={"ts_code": "000001.OF", "period": "20251231"},
    )

    assert response.status_code == 200
    assert response.json()["meta"] == {"source": "tushare"}
    assert captured[-1][0] == "fund_portfolio"


@pytest.mark.parametrize("source", [None, "auto"])
def test_basic_auto_keeps_ifund_priority_with_filters(harness, source):
    client, ifund, captured = harness
    params = {"market": "E", "status": "L", "fields": "ts_code", "limit": 1}
    if source:
        params["source"] = source
    response = client.get("/api/v1/tushare/fund/basic", params=params)
    assert response.status_code == 200
    assert response.json()["meta"]["source"] == "ifund"
    assert response.json()["items"][0]["ts_code"] == "000001.OF"
    ifund.get_fund_list.assert_awaited_once()
    assert captured == []


def test_basic_explicit_tushare_bypasses_ifund_and_forwards_filters(harness):
    client, ifund, captured = harness
    response = client.get(
        "/api/v1/tushare/fund/basic",
        params={
            "source": "tushare",
            "ts_code": "501018.SH",
            "market": "E",
            "status": "L",
            "fields": "ts_code,name",
            "limit": 1,
        },
    )
    assert response.status_code == 200
    assert response.json()["meta"] == {"source": "tushare"}
    assert response.json()["count"] == 1
    assert captured == [
        (
            "fund_basic",
            {
                "ts_code": "501018.SH",
                "market": "E",
                "status": "L",
                "fields": "ts_code,name",
            },
        )
    ]
    ifund.get_fund_list.assert_not_awaited()


def test_basic_tushare_pagination_and_limit_cap(harness):
    client, ifund, captured = harness
    response = client.get(
        "/api/v1/tushare/fund/basic",
        params={
            "source": "tushare",
            "market": "E",
            "offset": 15000,
            "limit": 15000,
        },
    )
    assert response.status_code == 200
    assert captured == [
        ("fund_basic", {"market": "E", "offset": 15000, "limit": 15000})
    ]
    assert (
        client.get("/api/v1/tushare/fund/basic", params={"limit": 15001}).status_code
        == 422
    )
    ifund.get_fund_list.assert_not_awaited()


def test_basic_empty_ifund_falls_back_with_filters(harness):
    client, ifund, captured = harness
    ifund.get_fund_list.return_value = []
    response = client.get(
        "/api/v1/tushare/fund/basic",
        params={
            "market": "E",
            "status": "I",
            "fields": "ts_code,name",
        },
    )
    assert response.status_code == 200
    assert response.json()["meta"]["source"] == "tushare"
    assert captured == [
        ("fund_basic", {"market": "E", "status": "I", "fields": "ts_code,name"})
    ]


def test_basic_explicit_tushare_failure_does_not_use_ifund(harness, monkeypatch):
    client, ifund, _ = harness
    import clients.tushare_client_pool as tcp

    def unavailable(*args, **kwargs):
        raise tcp.TushareSkillUnavailable("offline")

    monkeypatch.setattr(tcp, "call", unavailable)
    response = client.get("/api/v1/tushare/fund/basic", params={"source": "tushare"})
    assert response.status_code == 503
    ifund.get_fund_list.assert_not_awaited()
