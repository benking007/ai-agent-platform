"""Gateway contracts, durable accounting, and real HTTP portal endpoints."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import base64
import hashlib
import json
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from compat.config import Settings
from compat.errors import APIError
from compat.main import create_app
from compat.registry import OPERATIONS
from compat.store import Store, digest


@pytest.fixture
def environment(tmp_path):
    settings = Settings(database=str(tmp_path / "platform.db"), findata_token="internal-findata",
                        ifund_pat="internal-pat", client_secret="s" * 40, requests_per_minute=1000)
    seen, failures = [], {}

    def respond(request):
        seen.append(request)
        path = request.url.path
        if path in failures:
            return httpx.Response(failures[path], json={"error": "product_window_incomplete", "private": "upstream-token"})
        if path == "/api/auth/token/exchange":
            assert request.headers["Authorization"] == "Bearer internal-pat"
            return httpx.Response(200, json={"access_token": "internal-jwt"})
        if path == "/api/auth/data-platform/exchange":
            return httpx.Response(200, json={"issuer": settings.sso_origin, "sub": "1", "username": "tester", "display_name": "测试", "email": "test@example.com"})
        if path.endswith("/stock/basic-info"):
            assert request.headers["X-Fin-Data-Token"] == "internal-findata"
            row = {"symbol": "000001.SZ", "code": "000001", "market": "SZ", "exchange": "SZSE", "name": "平安银行", "list_date": "19910403", "secret": "do-not-project"}
        elif path.endswith("/calendar"):
            assert request.url.params["market"] == "SH"
            row = {"market": "SH", "trade_date": "2026-01-05", "is_trade_day": 1}
        elif path.endswith("/fund/nav"):
            assert request.headers["Authorization"] == "Bearer internal-jwt"
            row = {"fund_code": "110011", "trade_date": "2026-01-05", "nav": 1.2, "acc_nav": 3.5, "adj_nav": 5.1, "adj_src": "tushare"}
        else:
            return httpx.Response(200, json={"items": [], "total": 0, "page": 1, "page_size": 100, "source": "ifund"})
        return httpx.Response(200, json={"items": [row], "total": 1, "page": 1, "page_size": 100, "source": "ifund" if "/fund/" in path else "core_trade_calendar" if path.endswith("/calendar") else "core_instruments"})

    http = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    app = create_app(settings, http_client=http)
    with TestClient(app) as client:
        token = app.state.store.create_session({"issuer": settings.sso_origin, "sub": "1", "username": "tester", "email": "test@example.com"})
        client.cookies.set("compat_session", token)
        csrf = {"X-CSRF-Token": client.get("/console-api/session").json()["csrf_token"]}
        yield settings, app, client, csrf, seen, failures


def create_key(client, csrf):
    result = client.post("/console-api/keys", json={"name": "测试 Key"}, headers=csrf)
    assert result.status_code == 200, result.text
    return result.json()


def test_stock_calendar_nav_and_one_time_key(environment):
    _, app, client, csrf, seen, _ = environment
    created = create_key(client, csrf)
    headers = {"apiKey": created["api_key"]}
    result = client.post("/api/compat/v1/stock/basic-info", json={"stockCode": "000001.SZ"}, headers=headers)
    assert result.status_code == 200, result.text
    assert result.json()["data"][0]["stockName"] == "平安银行"
    assert result.json()["data"][0]["listDate"] == "1991-04-03"
    assert "secret" not in result.text
    result = client.get("/api/compat/v1/trade-calender/cn/is-trade-date?tDate=2026-01-05", headers=headers)
    assert result.status_code == 200, result.text
    assert result.json()["data"] is True
    result = client.post("/api/compat/v1/fund/nav/history", json={"fundCode": "110011"}, headers=headers)
    assert result.status_code == 200, result.text
    assert result.json()["data"] == [{"fundCode": "110011", "date": "2026-01-05", "nav": 1.2, "navAcc": 3.5}]
    assert created["api_key"] not in client.get("/console-api/keys").text
    with app.state.store.transaction() as conn:
        row = dict(conn.execute("SELECT * FROM api_keys").fetchone())
        assert row["secret_hash"] == digest(created["api_key"])
        assert created["api_key"] not in json.dumps(row)
    assert client.get("/console-api/usage").json()["used"] == 3
    assert all(created["api_key"] not in str(request.headers) for request in seen)


def test_csrf_and_cross_account_isolation(environment):
    settings, app, client, csrf, _, _ = environment
    assert client.post("/console-api/keys", json={"name": "x"}).status_code == 403
    assert client.post("/console-api/keys", json={"name": "x"}, headers={**csrf, "Origin": "https://attacker.example"}).status_code == 403
    created = create_key(client, csrf)
    token = app.state.store.create_session({"issuer": settings.sso_origin, "sub": "2"})
    client.cookies.set("compat_session", token)
    other_csrf = {"X-CSRF-Token": client.get("/console-api/session").json()["csrf_token"]}
    assert client.get("/console-api/keys").json()["items"] == []
    assert client.delete("/console-api/keys/" + created["key"]["id"], headers=other_csrf).status_code == 404
    assert client.post("/console-api/keys/" + created["key"]["id"] + "/rotate", json={}, headers=other_csrf).status_code == 404


def test_unknown_and_invalid_inputs_fail(environment):
    _, _, client, csrf, _, _ = environment
    path = "/api/compat/v1/stock/basic-info"
    assert client.post(path, json={"stockCode": "000001"}).json()["code"] == 40101
    assert client.post("/api/compat/v1/fund/not-an-operation", json={}).json()["code"] == 40401
    assert client.get(path).json()["code"] == 40501
    headers = {"apiKey": create_key(client, csrf)["api_key"]}
    assert client.post(path, json={"stockCode": "000001", "unknown": "x"}, headers=headers).status_code == 400
    assert client.post("/api/compat/v1/fund/nav/history", json={"fundCode": "110011", "beginDate": "2026-02-01", "endDate": "2026-01-01"}, headers=headers).status_code == 400
    assert client.get("/api/compat/v1/trade-calender/cn/is-trade-date?tDate=2026-01-01&tDate=2026-01-02", headers=headers).status_code == 400
    assert client.get("/console-api/usage").json()["used"] == 0


def test_failures_release_quota_and_preserve_quality(environment):
    _, _, client, csrf, _, failures = environment
    headers = {"apiKey": create_key(client, csrf)["api_key"]}
    failures["/api/open-data/v1/stock/basic-info"] = 503
    response = client.post("/api/compat/v1/stock/basic-info", json={"stockCode": "000001"}, headers=headers)
    assert response.status_code == 503 and response.json()["code"] == 50301
    assert "upstream-token" not in response.text
    usage = client.get("/console-api/usage").json()
    assert usage["used"] == usage["reserved"] == 0
    assert usage["days"][-1]["failed"] == 1


def test_rotation_shares_quota_and_revokes_immediately(environment):
    _, app, client, csrf, _, _ = environment
    first = create_key(client, csrf)
    principal = client.get("/console-api/session").json()["user"]["id"]
    with app.state.store.transaction() as conn:
        conn.execute("UPDATE principals SET daily_limit=1 WHERE id=?", (principal,))
    path = "/api/compat/v1/stock/basic-info"
    assert client.post(path, json={"stockCode": "000001"}, headers={"apiKey": first["api_key"]}).status_code == 200
    rotated = client.post("/console-api/keys/" + first["key"]["id"] + "/rotate", json={"grace_hours": 0}, headers=csrf).json()
    assert client.post(path, json={"stockCode": "000001"}, headers={"apiKey": first["api_key"]}).status_code == 401
    result = client.post(path, json={"stockCode": "000001"}, headers={"apiKey": rotated["api_key"]})
    assert result.status_code == 429 and result.json()["code"] == 42902
    assert client.delete("/console-api/keys/" + rotated["key"]["id"], headers=csrf).status_code == 200
    assert client.post(path, json={"stockCode": "000001"}, headers={"apiKey": rotated["api_key"]}).status_code == 401


def test_concurrent_admission_and_expiry(tmp_path):
    settings = Settings(database=str(tmp_path / "shared.db"), daily_limit=2, requests_per_minute=100)
    store = Store(settings)
    store.initialize()
    token = store.create_session({"issuer": "https://invstbot.com", "sub": "1"})
    principal = store.session(token)["user"]["id"]
    key = store.create_key(principal, "one")["api_key"]

    def attempt(_):
        try:
            return Store(settings).admit(key, "sample")
        except APIError as error:
            return error.code

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(attempt, range(8)))
    assert len([result for result in results if isinstance(result, str)]) == 2
    assert results.count(42902) == 6
    with store.transaction() as conn:
        conn.execute("UPDATE api_requests SET expires_at=?", (time.time() - 1,))
    reservation = store.admit(key, "sample")
    assert store.usage(principal)["reserved"] == 1
    store.finalize(reservation, 200)
    store.finalize(reservation, 200)
    assert store.usage(principal)["used"] == 1
    with pytest.raises(APIError) as error:
        Store(replace(settings, requests_per_minute=1)).admit(key, "sample")
    assert error.value.code == 42901


def test_login_pkce_and_one_time_browser_state(environment):
    settings, _, client, _, seen, _ = environment
    client.cookies.clear()
    response = client.get("/console-api/login?return_to=/console/keys", follow_redirects=False)
    assert response.status_code == 302
    query = parse_qs(urlsplit(response.headers["Location"]).query)
    assert query["redirect_uri"] == [settings.redirect_uri]
    assert query["code_challenge_method"] == ["S256"]
    assert client.get("/console-api/callback?code=test&state=wrong", follow_redirects=False).status_code == 400
    response = client.get("/console-api/callback", params={"code": "test", "state": query["state"][0]}, follow_redirects=False)
    assert response.status_code == 302 and response.headers["Location"] == "/console/keys"
    assert "HttpOnly" in response.headers["set-cookie"]
    assert client.get("/console-api/session").json()["user"]["username"] == "tester"
    exchange = next(request for request in seen if request.url.path.endswith("data-platform/exchange"))
    verifier = json.loads(exchange.content)["code_verifier"]
    assert base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode() == query["code_challenge"][0]
    assert exchange.headers["X-Data-Platform-Secret"] == settings.client_secret
    assert client.get("/console-api/callback", params={"code": "test", "state": query["state"][0]}).status_code == 400
    csrf = {"X-CSRF-Token": client.get("/console-api/session").json()["csrf_token"]}
    assert client.post("/console-api/logout", headers=csrf).status_code == 200
    assert client.get("/console-api/session").status_code == 401


def test_catalog_openapi_and_runtime_agree(environment):
    from compat.registry import reference
    _, _, client, _, _, _ = environment
    catalog = client.get("/catalog").json()
    assert catalog["imported_reference_operations"] == len(reference()["operations"]) == 318
    available = {(item["method"].lower(), item["path"]) for item in catalog["operations"] if item["status"] == "available"}
    schema = client.get("/openapi.json").json()
    actual = {(method, path) for path, methods in schema["paths"].items() for method in methods if method in {"get", "post"}}
    assert available == actual
    assert schema["components"]["securitySchemes"]["ApiKeyAuth"]["name"] == "apiKey"
    assert len(actual) == len(OPERATIONS)


def test_published_fields_are_reference_fields(environment):
    from compat.registry import reference
    _, _, client, _, _, _ = environment
    refs = {(item["method"], item["path"]): item for item in reference()["operations"]}
    for op in OPERATIONS:
        entry = refs[(op.method, op.path)]
        assert op.id == entry["operationId"]
        if op.row:
            data_schema = entry['responseSchema']['properties']['data']
            prefix = 'data[].' if data_schema.get('type') == 'array' else 'data.'
            fields = {item['path'][len(prefix):] for item in entry['responseFields'] if item['path'].startswith(prefix)}
            assert set(op.row.model_fields) <= fields
        detail = client.get("/catalog/" + entry["id"]).json()
        assert detail["referenceRequestSchema"] == entry["requestSchema"]
        op.request.model_validate(detail["example"])
    assert [row["id"] for row in client.get("/catalog").json()["operations"]] == [item["id"] for item in reference()["operations"]]


def test_units_batch_selectors_and_wrong_source_are_checked():
    from compat import contracts as c
    from compat.mapping import map_page, source_params
    stock = next(op for op in OPERATIONS if op.mapper == "price")
    request = c.StockWindowRequest(stockCode="000001", beginDate="2026-01-05", endDate="2026-01-09")
    body = {"items": [{"ts_code": "000001.SZ", "trade_date": "20260105", "close": 12, "vol": 2.5, "amount": 31}],
            "source": "market", "page": 1, "page_size": 100, "total": 1}
    row = map_page(stock, request, body)["data"][0]
    assert row["volume"] == 250 and row["amount"] == 31000
    with pytest.raises(APIError):
        map_page(stock, request, {**body, "source": "mirror"})
    holdings = next(op for op in OPERATIONS if op.mapper == "stock_holding")
    body = {"items": [{"fund_code": "110011", "asset_code": "600519", "hold_ratio": 1.2, "hold_amount": 3, "hold_market_value": 4}],
            "source": "ifund", "page": 1, "page_size": 100, "total": 1,
            "units": {"hold_amount": "10k_shares", "hold_market_value": "10k_CNY"}}
    row = map_page(holdings, c.SingleFundRequest(fundCode="110011"), body)["data"][0]
    assert row["holdingShares"] == 30000 and row["marketValue"] == 40000
    nav = next(op for op in OPERATIONS if op.id == "list_fund_nav_history")
    params = source_params(nav, c.WindowRequest(fundCodes=["110011", "000001"]))
    assert params["fund_codes"] == "110011,000001"
    with pytest.raises(ValueError):
        c.WindowRequest(fundCode="110011", fundCodes=["000001"])
    with pytest.raises(ValueError):
        c.WindowRequest(fundCodes=["000001", "000001"])


def test_manager_reference_return_ann_is_tenure_return():
    from compat import contracts as c
    from compat.mapping import map_page
    op = next(item for item in OPERATIONS if item.id == "list_fund_mgr_perf")
    result = map_page(op, c.FundSelector(fundCode="110011"), {
        "items": [{"fund_code": "110011", "managers": "经理甲/经理乙", "tenure_return": 25,
                   "tenure_days": 730, "is_current": 1, "end_date": None}],
        "source": "ifund", "page": 1, "page_size": 100, "total": 1})
    assert result["data"][0]["returnAnn"] == 25
    assert result["data"][0]["workingDays"] == "730"
    assert "totalCount" not in result


def test_ifund_expired_jwt_refreshes_once_without_forwarding_api_key(tmp_path):
    import asyncio
    from compat.upstream import Upstreams
    counts = {"exchange": 0, "query": 0}

    def respond(request):
        if request.url.path == "/api/auth/token/exchange":
            counts["exchange"] += 1
            return httpx.Response(200, json={"access_token": "jwt-" + str(counts["exchange"])})
        counts["query"] += 1
        if request.headers["Authorization"] == "Bearer jwt-1":
            return httpx.Response(401, json={"private": "secret"})
        return httpx.Response(200, json={"items": [], "total": 0})

    async def exercise():
        settings = Settings(database=str(tmp_path / "auth.db"), ifund_pat="server-pat")
        upstream = Upstreams(settings, httpx.AsyncClient(transport=httpx.MockTransport(respond)))
        try:
            response = await upstream.query("ifund", "/fund/nav", {"fund_code": "110011"})
            assert response["total"] == 0
        finally:
            await upstream.close()
    asyncio.run(exercise())
    assert counts == {"exchange": 2, "query": 2}


def test_cors_preflight_precedes_key_admission_and_rejects_unknown_origin(environment):
    settings, _, client, _, _, _ = environment
    headers = {"Origin": settings.sso_origin, "Access-Control-Request-Method": "POST",
               "Access-Control-Request-Headers": "apiKey,Content-Type"}
    response = client.options("/api/compat/v1/stock/basic-info", headers=headers)
    assert response.status_code == 200
    assert response.headers["Access-Control-Allow-Origin"] == settings.sso_origin
    assert "Access-Control-Allow-Credentials" not in response.headers
    denied = client.options("/api/compat/v1/stock/basic-info", headers={**headers, "Origin": "https://attacker.example"})
    assert denied.status_code == 400
    assert "Access-Control-Allow-Origin" not in denied.headers
    forbidden_header = client.options("/api/compat/v1/stock/basic-info", headers={**headers, "Access-Control-Request-Headers": "X-CSRF-Token"})
    assert forbidden_header.status_code == 400
    assert client.get("/console-api/usage").json()["used"] == 0
    # Even allowed origins still need an API key for the actual data request.
    actual = client.post("/api/compat/v1/stock/basic-info", json={"stockCode": "000001"}, headers={"Origin": settings.sso_origin})
    assert actual.status_code == 401
    assert actual.headers["Access-Control-Allow-Origin"] == settings.sso_origin


def test_cors_configuration_and_duplicate_reference_ids(tmp_path, monkeypatch):
    from collections import Counter
    from compat.registry import catalog_detail, reference
    with pytest.raises(ValueError):
        Settings(cors_origins=("*",))
    monkeypatch.setenv("COMPAT_CORS_ORIGINS", "https://api.example.com,https://invstbot.com")
    assert Settings.from_env().allowed_cors_origins == ("https://api.example.com", "https://invstbot.com")
    duplicates = {key for key, count in Counter(row["operationId"] for row in reference()["operations"]).items() if count > 1}
    assert duplicates
    for operation_id in duplicates:
        assert catalog_detail(operation_id) is None
        entries = [row for row in reference()["operations"] if row["operationId"] == operation_id]
        assert [catalog_detail(row["id"])["id"] for row in entries] == [row["id"] for row in entries]
