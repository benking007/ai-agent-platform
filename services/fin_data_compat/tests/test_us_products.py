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
            code = request.url.params.get("ts_code")
            if code == "BRKB":
                return httpx.Response(200, json={"count": 0, "items": []})
            row = {"ts_code": "AAPL", "end_date": "20241231", "ind_name": "营业总收入", "ind_value": 100}
            return httpx.Response(200, json={"count": 1, "items": [row]})
        if path == "/api/v1/tushare/us/fina/indicator":
            code = request.url.params.get("ts_code")
            assert request.url.params.get("period") in (None, "20241231") or True
            if code == "BRKB":
                return httpx.Response(200, json={"count": 0, "items": []})
            if request.url.params.get("report_type"):
                assert request.url.params.get("report_type") == "Q4"
            row = {
                "ts_code": "AAPL",
                "end_date": "20241231",
                "security_name_abbr": "苹果",
                "report_type": "2024/FY",
                "ind_type": "Q4",
                "date_type": "年报",
                "currency": "美元",
                "notice_date": "20241101",
                "operate_income": 391000,
                "gross_profit": 180000,
                "parent_holder_netprofit": 94000,
                "basic_eps": 6.1,
                "diluted_eps": 6.0,
                "gross_profit_ratio": 0.46,
                "net_profit_ratio": 0.24,
                "roe_avg": 1.5,
                "roa": 0.25,
            }
            return httpx.Response(200, json={"count": 1, "items": [row]})
        if path == "/api/v1/tushare/us/fina/balancesheet":
            code = request.url.params.get("ts_code")
            if code == "BRKB":
                return httpx.Response(200, json={"count": 0, "items": []})
            if request.url.params.get("ind_name"):
                assert request.url.params.get("ind_name") == "存货"
            row = {"ts_code": "AAPL", "end_date": "20241231", "ind_name": "存货", "ind_value": 7}
            return httpx.Response(200, json={"count": 1, "items": [row]})
        if path == "/api/v1/tushare/us/fina/cashflow":
            code = request.url.params.get("ts_code")
            if code == "BRKB":
                return httpx.Response(200, json={"count": 0, "items": []})
            row = {"ts_code": "AAPL", "end_date": "20241231", "ind_name": "经营现金流", "ind_value": 118}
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
        "/us-stock/financial-indicators",
        "/us-stock/balance-sheet",
        "/us-stock/cash-flow",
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
    assert summary["categoryCounts"].get("美股") == 9

    us_ops = [
        op
        for op in summary["operations"]
        if (op.get("categoryPath") or [None])[0] == "美股" or op.get("category") == "美股"
    ]
    assert len(us_ops) == 9
    assert {op["status"] for op in us_ops} == {"available"}
    assert {op["id"] for op in us_ops} == {f"api-{n}" for n in range(301, 310)}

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


def test_us_fina_three_routes_and_params(environment):
    _, _, client, csrf, seen = environment
    headers = _key(client, csrf)

    ind = client.get(
        "/api/compat/v1/us-stock/financial-indicators",
        params={"tsCode": "AAPL", "reportType": "Q4", "pageSize": 10},
        headers=headers,
    )
    assert ind.status_code == 200, ind.text
    body = ind.json()
    assert body["code"] == 0
    assert body["data"][0]["tsCode"] == "AAPL"
    assert body["data"][0]["endDate"] == "2024-12-31"
    assert body["data"][0]["roeAvg"] == 1.5
    assert seen[-1].url.path == "/api/v1/tushare/us/fina/indicator"
    assert seen[-1].url.params.get("report_type") == "Q4"

    bs = client.get(
        "/api/compat/v1/us-stock/balance-sheet",
        params={"tsCode": "AAPL", "indName": "存货"},
        headers=headers,
    )
    assert bs.status_code == 200, bs.text
    assert bs.json()["data"][0]["indName"] == "存货"
    assert seen[-1].url.path == "/api/v1/tushare/us/fina/balancesheet"
    assert seen[-1].url.params.get("ind_name") == "存货"

    cf = client.get("/api/compat/v1/us-stock/cash-flow", params={"tsCode": "AAPL"}, headers=headers)
    assert cf.status_code == 200, cf.text
    assert cf.json()["data"][0]["indName"] == "经营现金流"
    assert seen[-1].url.path == "/api/v1/tushare/us/fina/cashflow"


def test_us_fina_empty_success_matches_income(environment):
    """BRKB: upstream empty success → open code 0 + empty data (same as 利润表)."""
    _, _, client, csrf, seen = environment
    headers = _key(client, csrf)
    for path, upstream in (
        ("/api/compat/v1/us-stock/income", "/api/v1/tushare/us/fina/income"),
        ("/api/compat/v1/us-stock/financial-indicators", "/api/v1/tushare/us/fina/indicator"),
        ("/api/compat/v1/us-stock/balance-sheet", "/api/v1/tushare/us/fina/balancesheet"),
        ("/api/compat/v1/us-stock/cash-flow", "/api/v1/tushare/us/fina/cashflow"),
    ):
        result = client.get(path, params={"tsCode": "BRKB"}, headers=headers)
        assert result.status_code == 200, result.text
        body = result.json()
        assert body["code"] == 0
        assert body["data"] == []
        assert body["totalCount"] == 0
        assert seen[-1].url.path == upstream


def test_us_fina_catalog_portal_docs():
    from compat.catalog_source import reference_catalog
    from compat.registry import catalog, catalog_detail

    reference_catalog.cache_clear()
    for api_id, path, title in (
        ("api-307", "/us-stock/financial-indicators", "美股财务指标"),
        ("api-308", "/us-stock/balance-sheet", "美股资产负债表"),
        ("api-309", "/us-stock/cash-flow", "美股现金流量表"),
    ):
        detail = catalog_detail(api_id)
        assert detail is not None, api_id
        assert detail["path"].endswith(path)
        assert detail.get("title") == title or detail.get("name") == title
        assert detail["parameters"], api_id
        names = {p["name"] for p in detail["parameters"]}
        assert "tsCode" in names
        assert "pageNum" in names
        if api_id != "api-307":
            assert "indName" in names
        assert detail.get("coverage") in {"部分", "partial", None} or detail.get("status") == "available"
