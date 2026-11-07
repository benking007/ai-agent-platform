"""US equity compat pass-through to fin-data /api/v1/tushare/us/*."""
import httpx
import pytest
from fastapi.testclient import TestClient

from compat.config import Settings
from compat.main import create_app
from compat.registry import OPERATIONS


@pytest.fixture
def environment(tmp_path):
    settings = Settings(
        database=str(tmp_path / "platform.db"),
        findata_token="internal-findata",
        ifund_pat="internal-pat",
        client_secret="s" * 40,
        requests_per_minute=1000,
    )
    seen = []

    def respond(request):
        seen.append(request)
        path = request.url.path
        assert request.headers.get("X-Fin-Data-Token") == "internal-findata"
        if path == "/api/v1/tushare/us/basic":
            assert request.url.params.get("ts_code") == "AAPL"
            row = {"ts_code": "AAPL", "name": "苹果", "enname": "Apple", "classify": "NAS", "list_date": "19801212"}
            return httpx.Response(200, json={"count": 1, "items": [row]})
        if path == "/api/v1/tushare/us/trade-cal":
            assert request.url.params["start_date"] == "20260102"
            row = {"cal_date": "20260102", "is_open": 1, "pretrade_date": "20251231"}
            return httpx.Response(200, json={"count": 1, "items": [row]})
        if path == "/api/v1/tushare/us/quote/daily":
            assert request.url.params["ts_code"] == "AAPL"
            row = {"ts_code": "AAPL", "trade_date": "20260105", "open": 1, "high": 2, "low": 0.5, "close": 1.5, "pre_close": 1.2, "vol": 10, "amount": 100}
            return httpx.Response(200, json={"count": 1, "items": [row]})
        if path == "/api/v1/tushare/us/quote/daily-adj":
            row = {"ts_code": "AAPL", "trade_date": "20260105", "open": 1, "high": 2, "low": 0.5, "close": 1.5}
            return httpx.Response(200, json={"count": 1, "items": [row]})
        if path == "/api/v1/tushare/us/quote/adj-factor":
            row = {"ts_code": "AAPL", "trade_date": "20260105", "adj_factor": 1.1}
            return httpx.Response(200, json={"count": 1, "items": [row]})
        if path == "/api/v1/tushare/us/fina/income":
            row = {"ts_code": "AAPL", "end_date": "20241231", "ind_name": "营业总收入", "ind_value": 100}
            return httpx.Response(200, json={"count": 1, "items": [row]})
        if path.startswith("/api/open-data/v1"):
            pytest.fail(f"US ops must not hit open-data prefix: {path}")
        return httpx.Response(404, json={"error": "missing"})

    http = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    app = create_app(settings, http_client=http)
    with TestClient(app) as client:
        token = app.state.store.create_session(
            {"issuer": settings.sso_origin, "sub": "1", "username": "tester", "email": "test@example.com"}
        )
        client.cookies.set("compat_session", token)
        csrf = {"X-CSRF-Token": client.get("/console-api/session").json()["csrf_token"]}
        yield settings, app, client, csrf, seen


def _key(client, csrf):
    result = client.post("/console-api/keys", json={"name": "US Key"}, headers=csrf)
    assert result.status_code == 200, result.text
    return {"apiKey": result.json()["api_key"]}


def test_us_operations_registered():
    paths = {(op.method, op.path) for op in OPERATIONS}
    for path in (
        "/us-stock/basic-info",
        "/us-stock/trade-cal",
        "/us-stock/unadjusted-quotes",
        "/us-stock/adjusted-quotes",
        "/us-stock/adjustment-factors",
        "/us-stock/income",
    ):
        assert ("GET", path) in paths


def test_us_basic_routes_to_tushare_us(environment):
    _, _, client, csrf, seen = environment
    headers = _key(client, csrf)
    result = client.get("/api/compat/v1/us-stock/basic-info", params={"tsCode": "AAPL"}, headers=headers)
    assert result.status_code == 200, result.text
    body = result.json()
    assert body["code"] == 0
    assert body["data"][0]["tsCode"] == "AAPL"
    assert body["data"][0]["listDate"] == "1980-12-12"
    assert seen[-1].url.path == "/api/v1/tushare/us/basic"


def test_us_daily_and_income_routes(environment):
    _, _, client, csrf, seen = environment
    headers = _key(client, csrf)
    daily = client.get(
        "/api/compat/v1/us-stock/unadjusted-quotes",
        params={"tsCode": "AAPL", "beginDate": "2026-01-02", "endDate": "2026-01-09"},
        headers=headers,
    )
    assert daily.status_code == 200, daily.text
    assert daily.json()["data"][0]["tradeDate"] == "2026-01-05"
    assert seen[-1].url.path == "/api/v1/tushare/us/quote/daily"
    income = client.get("/api/compat/v1/us-stock/income", params={"tsCode": "AAPL"}, headers=headers)
    assert income.status_code == 200, income.text
    assert income.json()["data"][0]["indName"] == "营业总收入"
    assert seen[-1].url.path == "/api/v1/tushare/us/fina/income"


def test_us_catalog_portal_docs():
    from compat.catalog_source import reference_catalog
    from compat.registry import catalog, catalog_detail

    reference_catalog.cache_clear()
    summary = catalog()
    assert summary["categoryCounts"].get("美股") == 6

    us_ops = [
        op
        for op in summary["operations"]
        if (op.get("categoryPath") or [None])[0] == "美股" or op.get("category") == "美股"
    ]
    assert len(us_ops) == 6
    assert {op["status"] for op in us_ops} == {"available"}
    assert {op["id"] for op in us_ops} == {f"api-{n}" for n in range(301, 307)}

    basic = catalog_detail("api-301")
    assert basic is not None
    assert basic["parameters"], "portal needs query parameters for US basic-info"
    assert any(p["name"] == "tsCode" for p in basic["parameters"])
    paths = {field["path"] for field in basic["responseFields"]}
    assert "data[].tsCode" in paths
    assert "code" in paths
    assert basic["requestExamples"]
    assert basic["responseExamples"]
    assert basic["responseExamples"][0]["message"] == "ok"
    assert basic["categoryPath"] == ["美股", "基础数据"]

    quotes = catalog_detail("api-304")
    assert quotes is not None
    assert quotes["parameters"]
    assert {p["name"] for p in quotes["parameters"]} >= {"tsCode", "beginDate", "endDate"}
    assert any(f["path"] == "data[].tsCode" for f in quotes["responseFields"])
    assert quotes["categoryPath"] == ["美股", "美股行情"]
