"""Tushare 全量参考缺口路由：白名单、透传、缓存和降级测试。"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from routes.tushare_extended_routes import (
    EXTENDED_ENDPOINTS,
    REALTIME_TTL_S,
    STATIC_TTL_S,
    router,
)


@pytest.fixture
def client(monkeypatch):
    import clients.tushare_client_pool as pool

    monkeypatch.setenv("FIN_DATA_ADMIN_PASSWORD", "test-admin-password")
    captured: list[tuple[str, dict]] = []

    def fake_call(api_name, **kwargs):
        captured.append((api_name, kwargs))
        return [{"api": api_name, "trade_date": "20260902"}]

    monkeypatch.setattr(pool, "call", fake_call)
    app = FastAPI()
    app.include_router(router)
    return TestClient(app), captured


def test_registry_is_exactly_the_90_api_gap():
    names = [spec.api_name for spec in EXTENDED_ENDPOINTS]
    assert len(names) == 90
    assert len(set(names)) == 90
    assert "new_share" in names
    assert "rt_min_daily" in names
    assert "disclosure_date" not in names  # already has a dedicated route


def test_each_registry_item_has_an_explicit_openapi_path():
    app = FastAPI()
    app.include_router(router)
    paths = app.openapi()["paths"]
    assert len(paths) == 90
    for spec in EXTENDED_ENDPOINTS:
        assert spec.path in paths
        assert spec.method.lower() in paths[spec.path]


def test_get_query_parameters_are_passed_through(client):
    test_client, captured = client
    response = test_client.get(
        "/api/v1/tushare/raw/new_share",
        params={"start_date": "20260101", "end_date": "20260131"},
    )
    assert response.status_code == 200
    assert response.json()["source"] == "TS"
    assert captured == [
        (
            "new_share",
            {
                "ttl": STATIC_TTL_S,
                "start_date": "20260101",
                "end_date": "20260131",
            },
        )
    ]


def test_repeated_parameters_are_joined(client):
    test_client, captured = client
    response = test_client.get(
        "/api/v1/tushare/raw/rt_min",
        params=[("ts_code", "600000.SH"), ("ts_code", "000001.SZ")],
    )
    assert response.status_code == 200
    assert captured[-1] == (
        "rt_min",
        {"ttl": REALTIME_TTL_S, "ts_code": "600000.SH,000001.SZ"},
    )


def test_mutating_portfolio_api_is_post_only_and_accepts_json(client):
    test_client, captured = client
    assert test_client.get("/api/v1/tushare/raw/p_save").status_code == 405
    response = test_client.post(
        "/api/v1/tushare/raw/p_save?name=query-name",
        headers={"X-Admin-Password": "test-admin-password"},
        json={
            "name": "body-name",
            "ts_code": "600519.SH",
            "token": "must-not-leak",
            "ttl": 9999,
            "api_name": "other_api",
        },
    )
    assert response.status_code == 200
    assert captured[-1] == (
        "p_save",
        {"ttl": 0, "name": "query-name", "ts_code": "600519.SH"},
    )


def test_reserved_query_parameters_never_reach_upstream(client):
    test_client, captured = client
    response = test_client.get(
        "/api/v1/tushare/raw/rt_min",
        params={
            "ts_code": "600000.SH",
            "token": "must-not-leak",
            "ttl": "9999",
            "api_name": "other_api",
        },
    )
    assert response.status_code == 200
    assert captured[-1] == (
        "rt_min",
        {"ttl": REALTIME_TTL_S, "ts_code": "600000.SH"},
    )


def test_mutating_endpoints_require_admin_password(client):
    test_client, captured = client
    response = test_client.post(
        "/api/v1/tushare/raw/p_delete", json={"name": "portfolio"}
    )
    assert response.status_code == 401
    assert response.json()["detail"] == "管理密码错误"
    assert captured == []


def test_mutating_endpoints_are_marked_as_admin_writes_in_openapi():
    app = FastAPI()
    app.include_router(router)
    paths = app.openapi()["paths"]
    for api_name in ("p_save", "p_delete"):
        operation = paths[f"/api/v1/tushare/raw/{api_name}"]["post"]
        assert "写操作端点" in operation["description"]
        assert "X-Admin-Password" in {
            parameter["name"] for parameter in operation["parameters"]
        }


def test_pool_call_is_offloaded_with_asyncio_to_thread(client, monkeypatch):
    test_client, captured = client
    import routes.tushare_extended_routes as route_module

    offloaded: list[tuple[object, tuple, dict]] = []
    real_to_thread = route_module.asyncio.to_thread

    async def recording_to_thread(func, /, *args, **kwargs):
        offloaded.append((func, args, kwargs))
        return await real_to_thread(func, *args, **kwargs)

    monkeypatch.setattr(route_module.asyncio, "to_thread", recording_to_thread)
    response = test_client.get("/api/v1/tushare/raw/new_share?start_date=20260101")
    assert response.status_code == 200
    assert len(offloaded) == 1
    assert offloaded[0][1] == ("new_share",)
    assert captured[-1][0] == "new_share"


@pytest.mark.parametrize(
    ("exc", "status_code", "error"),
    [
        (TypeError("unexpected keyword"), 400, "invalid_tushare_parameters"),
        (ValueError("invalid date"), 400, "invalid_tushare_parameters"),
        (RuntimeError("connection lost"), 503, "tushare_upstream_error"),
    ],
)
def test_upstream_exceptions_are_structured(
    client, monkeypatch, exc, status_code, error
):
    test_client, _ = client
    import clients.tushare_client_pool as pool

    def fail(*_args, **_kwargs):
        raise exc

    monkeypatch.setattr(pool, "call", fail)
    response = test_client.get("/api/v1/tushare/raw/new_share")
    assert response.status_code == status_code
    assert response.json()["error"] == error
    assert response.json()["message"]


def test_sdk_only_pro_bar_has_explicit_degraded_response(client):
    test_client, captured = client
    response = test_client.get("/api/v1/tushare/raw/pro_bar")
    assert response.status_code == 501
    assert response.json()["availability"] == "sdk_only"
    assert response.json()["alternative"].endswith("/quote/factor-pro")
    assert captured == []


def test_permission_failure_is_normalized(client, monkeypatch):
    test_client, _ = client
    import clients.tushare_client_pool as pool

    def unavailable(*_args, **_kwargs):
        raise pool.TushareSkillUnavailable("permission denied")

    monkeypatch.setattr(pool, "call", unavailable)
    response = test_client.get("/api/v1/tushare/raw/factor_value")
    assert response.status_code == 503
    assert response.json() == {
        "error": "permission denied",
        "api": "factor_value",
        "source": "TS",
        "availability": "permission",
    }


def test_deprecated_api_keeps_historical_query_with_warning(client):
    test_client, captured = client
    response = test_client.get(
        "/api/v1/tushare/raw/stk_account_old",
        params={"start_date": "20100101", "end_date": "20151231"},
    )
    assert response.status_code == 200
    assert "停更" in response.json()["warning"]
    assert captured[-1][0] == "stk_account_old"


def test_p_get_requires_name_in_openapi():
    app = FastAPI()
    app.include_router(router)
    operation = app.openapi()["paths"]["/api/v1/tushare/raw/p_get"]["get"]
    params = {item["name"]: item for item in operation["parameters"]}
    assert params["name"]["required"] is True
    assert "name" in params["name"]["description"]
    assert "必填" in operation["description"]


def test_p_get_missing_name_returns_readable_400(client):
    test_client, captured = client
    response = test_client.get("/api/v1/tushare/raw/p_get")
    assert response.status_code == 400
    body = response.json()
    assert body["error"] == "invalid_tushare_parameters"
    assert "name" in body["message"]
    assert "tushare call failed" not in body["message"]
    assert captured == []


def test_p_get_empty_name_returns_readable_400(client):
    test_client, captured = client
    response = test_client.get("/api/v1/tushare/raw/p_get", params={"name": "  "})
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_tushare_parameters"
    assert captured == []


def test_p_get_with_name_still_passthrough(client):
    test_client, captured = client
    response = test_client.get("/api/v1/tushare/raw/p_get", params={"name": "core"})
    assert response.status_code == 200
    assert captured[-1] == ("p_get", {"name": "core"})
