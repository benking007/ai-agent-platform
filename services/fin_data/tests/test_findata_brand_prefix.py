"""findata 品牌前缀：与 tushare 双挂同一 handler。"""

from __future__ import annotations

from fastapi import APIRouter, FastAPI, Query
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app.tushare_brand import (
    FINDATA_API_PREFIX,
    TUSHARE_API_PREFIX,
    branded_path_aliases,
    include_tushare_router,
)


def _iter_api_routes(app: FastAPI):
    """Flatten FastAPI 0.162 ``_IncludedRouter`` wrappers and older flat tables."""
    for route in app.routes:
        if isinstance(route, APIRoute):
            yield route
        nested = getattr(route, "original_router", None)
        if nested is None:
            continue
        for inner in nested.routes:
            if isinstance(inner, APIRoute):
                yield inner


def _http_paths(app: FastAPI) -> set[str]:
    return {route.path for route in _iter_api_routes(app)}


def _endpoint_by_path(app: FastAPI, path: str):
    for route in _iter_api_routes(app):
        if route.path == path:
            return route.endpoint
    raise AssertionError(f"missing route {path}")


def _sample_tushare_router() -> APIRouter:
    router = APIRouter(prefix="/api/v1/tushare/stock", tags=["tushare-stock"])

    @router.get("/quote/daily")
    def quote_daily(ts_code: str = Query(default="600519.SH")):
        return {"ok": True, "ts_code": ts_code, "via": "shared"}

    @router.get("/health")
    def health():
        return {"ok": True, "stock_count": 3}

    return router


def test_branded_path_aliases_round_trip():
    tushare, findata = branded_path_aliases("/api/v1/tushare/stock/quote/daily")
    assert tushare == "/api/v1/tushare/stock/quote/daily"
    assert findata == "/api/v1/findata/stock/quote/daily"
    assert branded_path_aliases(findata) == (tushare, findata)
    assert branded_path_aliases("/api/v1/composite/x") == ("/api/v1/composite/x",)


def test_quote_daily_registered_on_both_prefixes():
    app = FastAPI()
    include_tushare_router(app, _sample_tushare_router())
    paths = _http_paths(app)
    tushare = "/api/v1/tushare/stock/quote/daily"
    findata = "/api/v1/findata/stock/quote/daily"
    assert tushare in paths
    assert findata in paths
    assert _endpoint_by_path(app, tushare) is _endpoint_by_path(app, findata)


def test_representative_routes_same_response_both_prefixes():
    app = FastAPI()
    include_tushare_router(app, _sample_tushare_router())
    client = TestClient(app)
    params = {"ts_code": "000001.SZ"}
    quote_tushare = client.get("/api/v1/tushare/stock/quote/daily", params=params)
    quote_findata = client.get("/api/v1/findata/stock/quote/daily", params=params)
    assert quote_tushare.status_code == 200
    assert quote_findata.status_code == 200
    assert quote_tushare.json() == quote_findata.json()

    health_tushare = client.get("/api/v1/tushare/stock/health")
    health_findata = client.get("/api/v1/findata/stock/health")
    assert health_tushare.status_code == 200
    assert health_findata.status_code == 200
    assert health_tushare.json() == health_findata.json() == {"ok": True, "stock_count": 3}


def test_openapi_lists_both_prefixes():
    app = FastAPI()
    include_tushare_router(app, _sample_tushare_router())
    paths = app.openapi()["paths"]
    assert "/api/v1/tushare/stock/quote/daily" in paths
    assert "/api/v1/findata/stock/quote/daily" in paths
    assert "/api/v1/tushare/stock/health" in paths
    assert "/api/v1/findata/stock/health" in paths


def test_etf_health_same_response_both_prefixes(monkeypatch):
    import clients.tushare_client_pool as tcp

    monkeypatch.setattr(tcp, "health", lambda: {"ok": True, "stock_count": 5512})
    from routes.tushare_etf_routes import router

    app = FastAPI()
    include_tushare_router(app, router)
    client = TestClient(app)
    tushare = client.get("/api/v1/tushare/etf/health")
    findata = client.get("/api/v1/findata/etf/health")
    assert tushare.status_code == 200
    assert findata.status_code == 200
    assert tushare.json() == findata.json() == {"ok": True, "stock_count": 5512}


def test_real_tushare_routers_dual_mount():
    from routes.tushare_etf_routes import router as etf_router
    from routes.tushare_stock_routes import router as stock_router

    app = FastAPI()
    include_tushare_router(app, stock_router)
    include_tushare_router(app, etf_router)
    paths = _http_paths(app)
    representatives = (
        "/stock/quote/daily",
        "/stock/basic",
        "/etf/health",
        "/etf/basic",
    )
    for suffix in representatives:
        tushare = f"{TUSHARE_API_PREFIX}{suffix}"
        findata = f"{FINDATA_API_PREFIX}{suffix}"
        assert tushare in paths, tushare
        assert findata in paths, findata
        assert _endpoint_by_path(app, tushare) is _endpoint_by_path(app, findata)


def test_param_compat_exempts_findata_twins():
    from app.param_compat import EXEMPT_PATHS

    assert "/api/v1/tushare/fund/portfolio" in EXEMPT_PATHS
    assert "/api/v1/findata/fund/portfolio" in EXEMPT_PATHS
    assert "/api/v1/tushare/flow/hsgt/hold" in EXEMPT_PATHS
    assert "/api/v1/findata/flow/hsgt/hold" in EXEMPT_PATHS
