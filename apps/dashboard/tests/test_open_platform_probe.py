"""Open-platform availability probe: params, statuses, and no key leakage."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from datetime import date
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

DASHBOARD_DIR = Path(__file__).resolve().parents[1]
if str(DASHBOARD_DIR) not in sys.path:
    sys.path.insert(0, str(DASHBOARD_DIR))
os.environ.setdefault(
    "DASHBOARD_TOKEN_FILE",
    "/tmp/dashboard-findata-proxy-test-token",
)

from api import open_platform_probe as probe  # noqa: E402

KEY = "probe-test-key"
CODE = "000001.SZ"
DAY = "2026-11-12"


def _stock_schema():
    return {
        "type": "object",
        "properties": {
            "stockCode": {"type": "string"},
            "beginDate": {"type": "string", "format": "date"},
            "endDate": {"type": "string", "format": "date"},
            "industryCode": {"type": "string"},
            "pageNum": {"type": "integer"},
            "pageSize": {"type": "integer"},
        },
        "required": ["stockCode", "beginDate", "endDate"],
    }


def _documents():
    openapi = {
        "paths": {
            "/api/compat/v1/health": {"get": {"operationId": "health", "summary": "健康"}},
            "/api/compat/v1/stock/daily": {
                "post": {
                    "operationId": "list_stock_daily",
                    "summary": "股票日行情",
                    "requestBody": {
                        "content": {"application/json": {"schema": {"$ref": "#/components/schemas/StockDaily"}}},
                    },
                },
            },
            "/api/compat/v1/fund/purchase-status": {
                "post": {
                    "operationId": "fund_purchase_status",
                    "summary": "基金申购状态",
                    "requestBody": {
                        "content": {"application/json": {"schema": {
                            "type": "object",
                            "properties": {"fundCode": {"type": "string"}},
                            "required": ["fundCode"],
                        }}},
                    },
                },
            },
            "/api/compat/v1/trade-calender/cn/is-trade-date": {
                "get": {
                    "operationId": "is_trade_date",
                    "summary": "是否为交易日",
                    "parameters": [{
                        "name": "tDate", "in": "query", "required": True,
                        "schema": {"type": "string", "format": "date"},
                    }],
                },
            },
            "/api/compat/v1/market/nodata": {
                "post": {
                    "operationId": "market_nodata",
                    "summary": "行情窗口",
                    "requestBody": {"content": {"application/json": {"schema": {
                        "type": "object",
                        "properties": {"stockCode": {"type": "string"}},
                        "required": ["stockCode"],
                    }}}},
                },
            },
            "/api/compat/v1/market/slow": {"get": {"operationId": "market_slow", "summary": "慢接口"}},
            "/api/compat/v1/market/boom": {"get": {"operationId": "market_boom", "summary": "上游异常"}},
            "/api/compat/v1/stock/mixed": {
                "post": {
                    "operationId": "stock_mixed",
                    "summary": "混合查询",
                    "requestBody": {"content": {"application/json": {"schema": {
                        "type": "object",
                        "properties": {
                            "stockCode": {"type": "string"},
                            "beginDate": {"type": "string", "format": "date"},
                            "endDate": {"type": "string", "format": "date"},
                            "pageNum": {"type": "integer"},
                            "pageSize": {"type": "integer"},
                        },
                        "required": ["stockCode"],
                    }}}},
                },
            },
        },
        "components": {"schemas": {"StockDaily": _stock_schema()}},
    }
    catalog = {"operations": [
        {
            "id": "api-010", "number": 10, "name": "股票日行情", "method": "POST",
            "path": "/api/compat/v1/stock/daily",
            "example": {
                "stockCode": "600519.SH", "beginDate": "2026-01-05", "endDate": "2026-01-09",
                "industryCode": "银行", "pageNum": 1, "pageSize": 20,
            },
            "queryFields": [],
        },
        {
            "id": "api-020", "number": 20, "name": "基金申购状态", "method": "POST",
            "path": "/api/compat/v1/fund/purchase-status",
            "example": {"fundCode": "110011"}, "queryFields": [],
        },
        {
            "id": "api-030", "number": 30, "name": "是否为交易日", "method": "GET",
            "path": "/api/compat/v1/trade-calender/cn/is-trade-date",
            "example": {"tDate": "2026-01-05"}, "queryFields": [],
        },
        {
            "id": "api-040", "number": 40, "name": "行情窗口", "method": "POST",
            "path": "/api/compat/v1/market/nodata",
            "example": {"stockCode": "600519.SH"}, "queryFields": [],
        },
        {
            "id": "api-050", "number": 50, "name": "慢接口", "method": "GET",
            "path": "/api/compat/v1/market/slow", "example": None, "queryFields": [],
        },
        {
            "id": "api-060", "number": 60, "name": "上游异常", "method": "GET",
            "path": "/api/compat/v1/market/boom", "example": None, "queryFields": [],
        },
        {
            "id": "api-070", "number": 70, "name": "混合查询", "method": "POST",
            "path": "/api/compat/v1/stock/mixed",
            "example": {
                "stockCode": "600519.SH", "beginDate": "2026-01-05", "endDate": "2026-01-09",
                "pageNum": 1, "pageSize": 20,
            },
            "queryFields": ["pageNum", "pageSize"],
        },
        {
            "id": "draft-1", "number": 999, "name": "未开放", "method": "GET",
            "path": "/api/compat/v1/draft/hidden", "example": {"stockCode": "600519.SH"},
        },
    ]}
    return openapi, catalog


def _reject(message, status=400, code=40001):
    return JSONResponse({"code": code, "message": message}, status_code=status)


def make_gateway(*, code, trade_date, slow_seconds, accept_any_key, expected_key=KEY):
    openapi, catalog = _documents()
    app = FastAPI()
    state = {"hits": [], "health": 0, "cur": 0, "max": 0}
    lock = asyncio.Lock()

    def allowed(request: Request) -> bool:
        supplied = request.headers.get("apikey") or ""
        if not supplied:
            return False
        if accept_any_key:
            return True
        return supplied == expected_key

    def record(request: Request, body):
        state["hits"].append({
            "method": request.method,
            "path": request.url.path,
            "body": body,
            "query": dict(request.query_params),
        })

    @app.get("/api/compat/v1/openapi.json")
    async def spec():
        return openapi

    @app.get("/catalog")
    async def listed():
        return catalog

    @app.get("/__hits")
    async def hits():
        return {"health": state["health"], "calls": state["hits"], "max": state["max"]}

    @app.get("/api/compat/v1/health")
    async def health():
        state["health"] += 1
        return {"code": 0, "data": {"status": "ok"}}

    @app.post("/api/compat/v1/stock/daily")
    async def stock(request: Request):
        if not allowed(request):
            return _reject("无效的 apiKey", 401, 40101)
        body = await request.json()
        record(request, body)
        if body.get("stockCode") != code or body.get("beginDate") != trade_date or body.get("endDate") != trade_date:
            return _reject("代码或日期未按示例覆盖")
        if body.get("industryCode") != "银行" or body.get("pageSize") != 20:
            return _reject("示例里的其他字段被改掉了")
        return {"code": 0, "message": "ok", "data": [{"close": 10.5}], "totalCount": 1}

    @app.post("/api/compat/v1/fund/purchase-status")
    async def purchase(request: Request):
        if not allowed(request):
            return _reject("无效的 apiKey", 401, 40101)
        body = await request.json()
        record(request, body)
        if set(body) != {"fundCode"} or body.get("fundCode") != code:
            return _reject("基金申购状态只接受基金代码")
        return {"code": 0, "message": "ok", "data": [], "totalCount": 0}

    @app.get("/api/compat/v1/trade-calender/cn/is-trade-date")
    async def calendar(request: Request):
        if not allowed(request):
            return _reject("无效的 apiKey", 401, 40101)
        record(request, None)
        if request.query_params.get("tDate") != trade_date:
            return _reject("交易日未覆盖")
        return {"code": 0, "message": "ok", "data": True}

    @app.post("/api/compat/v1/market/nodata")
    async def nodata(request: Request):
        if not allowed(request):
            return _reject("无效的 apiKey", 401, 40101)
        record(request, await request.json())
        return JSONResponse({"code": 50301, "message": "产品窗口未就绪", "data": {}}, status_code=503)

    @app.get("/api/compat/v1/market/slow")
    async def slow(request: Request):
        if not allowed(request):
            return _reject("无效的 apiKey", 401, 40101)
        if slow_seconds <= 0:
            record(request, None)
            return JSONResponse(
                {"code": 50302, "message": "数据服务响应超时，请稍后重试"},
                status_code=503,
            )
        async with lock:
            state["cur"] += 1
            state["max"] = max(state["max"], state["cur"])
        try:
            await asyncio.sleep(slow_seconds)
        finally:
            async with lock:
                state["cur"] -= 1
        record(request, None)
        return {"code": 0, "data": [1]}

    @app.get("/api/compat/v1/market/boom")
    async def boom(request: Request):
        if not allowed(request):
            return _reject("无效的 apiKey", 401, 40101)
        record(request, None)
        return JSONResponse({"code": 50001, "message": "上游失败"}, status_code=500)

    @app.post("/api/compat/v1/stock/mixed")
    async def mixed(request: Request):
        if not allowed(request):
            return _reject("无效的 apiKey", 401, 40101)
        body = await request.json()
        record(request, body)
        if "pageNum" in body or "pageSize" in body:
            return _reject("分页参数应放在查询串")
        if request.query_params.get("pageNum") != "1" or request.query_params.get("pageSize") != "20":
            return _reject("分页参数丢失")
        if body.get("stockCode") != code or body.get("beginDate") != trade_date:
            return _reject("混合请求的代码或日期未覆盖")
        return {"code": 0, "message": "ok", "data": [{"ok": 1}]}

    @app.post("/api/compat/v1/market/timeout-code")
    async def timeout_code():
        return JSONResponse({"code": 50302, "message": "数据服务响应超时，请稍后重试"}, status_code=503)

    return app, state


def demo_app():
    app, _state = make_gateway(
        code=CODE,
        trade_date=probe.default_trade_date(),
        slow_seconds=2.0,
        accept_any_key=True,
    )
    return app


def _clear_gateway_env(monkeypatch):
    monkeypatch.delenv("OPEN_PLATFORM_BASE_URL", raising=False)
    monkeypatch.delenv("COMPAT_PUBLIC_ORIGIN", raising=False)


def test_latest_weekday_skips_weekend_and_keeps_thursday():
    assert probe.latest_weekday(date(2026, 11, 12)) == date(2026, 11, 12)
    assert probe.latest_weekday(date(2026, 11, 14)) == date(2026, 11, 13)
    assert probe.latest_weekday(date(2026, 11, 15)) == date(2026, 11, 13)
    assert probe.latest_weekday(date(2026, 11, 16)) == date(2026, 11, 16)


def test_timeout_and_concurrency_stay_in_bounds(monkeypatch):
    monkeypatch.delenv("OPEN_PLATFORM_PROBE_TIMEOUT", raising=False)
    monkeypatch.delenv("OPEN_PLATFORM_PROBE_CONCURRENCY", raising=False)
    assert probe.probe_timeout_seconds() == 7.5
    assert probe.probe_timeout_seconds() < 8
    assert probe.probe_concurrency() == 6
    monkeypatch.setenv("OPEN_PLATFORM_PROBE_TIMEOUT", "9")
    monkeypatch.setenv("OPEN_PLATFORM_PROBE_CONCURRENCY", "100")
    assert probe.probe_timeout_seconds() == 7.5
    assert probe.probe_concurrency() == 8
    monkeypatch.setenv("OPEN_PLATFORM_PROBE_CONCURRENCY", "1")
    assert probe.probe_concurrency() == 4


def test_gateway_base_allowlist(monkeypatch):
    _clear_gateway_env(monkeypatch)
    assert probe.gateway_base() == "https://api.invstbot.com"
    monkeypatch.setenv("OPEN_PLATFORM_BASE_URL", "http://127.0.0.1:8765")
    assert probe.gateway_base() == "http://127.0.0.1:8765"
    monkeypatch.setenv("COMPAT_PUBLIC_ORIGIN", "https://api.invstbot.ai")
    monkeypatch.delenv("OPEN_PLATFORM_BASE_URL", raising=False)
    assert probe.gateway_base() == "https://api.invstbot.ai"
    for raw in (
        "http://api.invstbot.com",
        "https://api.invstbot.com/extra",
        "https://user:secret@api.invstbot.com",
        "https://evil.example",
        "http://10.1.2.3",
    ):
        monkeypatch.setenv("OPEN_PLATFORM_BASE_URL", raw)
        with pytest.raises(probe.ProbeError):
            probe.gateway_base()


def test_server_key_from_env_and_file_is_not_logged(tmp_path, monkeypatch, caplog):
    monkeypatch.delenv(probe._KEY_ENV, raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("export OPEN_PLATFORM_API_KEY='from-file-key'\n", encoding="utf-8")
    monkeypatch.setenv("FIN_DATA_ENV_FILE", str(env_file))
    caplog.set_level(logging.DEBUG)
    assert probe.server_api_key() == "from-file-key"
    monkeypatch.setenv(probe._KEY_ENV, "from-env-key")
    assert probe.server_api_key() == "from-env-key"
    assert "from-file-key" not in caplog.text
    assert "from-env-key" not in caplog.text


def test_log_filter_redacts_active_key():
    token = probe._active_keys.set(frozenset({KEY}))
    try:
        record = logging.LogRecord(
            "httpx", logging.DEBUG, __file__, 1, "headers %s", (f"apiKey: {KEY}",), None,
        )
        assert probe._KeyRedactFilter().filter(record) is True
        assert KEY not in record.getMessage()
        assert "******" in record.getMessage()
    finally:
        probe._active_keys.reset(token)


def test_param_overlay_uses_example_and_skips_unsupported_dates():
    openapi, catalog = _documents()
    ops = {item["path"]: item for item in probe.select_operations(openapi, catalog)}
    assert "/api/compat/v1/health" not in ops
    assert "/api/compat/v1/draft/hidden" not in ops

    fund = probe.build_call(ops["/api/compat/v1/fund/purchase-status"], CODE, DAY)
    assert fund["body"] == {"fundCode": CODE}
    assert "date" not in fund["body"] and "beginDate" not in fund["body"] and "tradeDate" not in fund["body"]

    stock = probe.build_call(ops["/api/compat/v1/stock/daily"], CODE, DAY)
    assert stock["body"]["stockCode"] == CODE
    assert stock["body"]["beginDate"] == DAY
    assert stock["body"]["endDate"] == DAY
    assert stock["body"]["industryCode"] == "银行"
    assert stock["body"]["pageSize"] == 20

    mixed = probe.build_call(ops["/api/compat/v1/stock/mixed"], CODE, DAY)
    assert mixed["query"]["pageNum"] == 1
    assert mixed["query"]["pageSize"] == 20
    assert "pageNum" not in mixed["body"]
    assert mixed["body"]["stockCode"] == CODE

    compact = probe.select_operations(
        {"paths": {"/api/compat/v1/market/compact": {"post": {
            "operationId": "compact",
            "requestBody": {"content": {"application/json": {"schema": {
                "type": "object",
                "properties": {"beginDate": {"type": "string"}, "stockCode": {"type": "string"}},
                "required": ["beginDate", "stockCode"],
            }}}},
        }}}},
        {"operations": [{
            "id": "api-cmp", "number": 1, "name": "紧凑日期", "method": "POST",
            "path": "/api/compat/v1/market/compact",
            "example": {"stockCode": "600519.SH", "beginDate": "20260105"},
        }]},
    )[0]
    built = probe.build_call(compact, CODE, DAY)
    assert built["body"]["beginDate"] == "20261112"

    optional = probe.select_operations(
        {"paths": {"/api/compat/v1/market/optional-date": {"post": {
            "operationId": "optional_date",
            "requestBody": {"content": {"application/json": {"schema": {
                "type": "object",
                "properties": {
                    "stockCode": {"type": "string"},
                    "tradeDate": {"type": "string", "format": "date"},
                },
                "required": ["stockCode"],
            }}}},
        }}}},
        {"operations": [{
            "id": "api-opt", "number": 1, "name": "可选日期", "method": "POST",
            "path": "/api/compat/v1/market/optional-date",
            "example": {"stockCode": "600519.SH"},
        }]},
    )[0]
    built = probe.build_call(optional, CODE, DAY)
    assert built["body"] == {"stockCode": CODE}
    assert "tradeDate" not in built["body"]


def test_status_rules():
    assert probe.classify_response(200, {"code": 0, "data": [{"a": 1}]})["status"] == "可用"
    assert probe.classify_response(200, {"code": 0, "data": True})["status"] == "可用"
    assert probe.classify_response(200, {"code": 0, "data": {"ready": True}})["status"] == "可用"
    empty = probe.classify_response(200, {"code": 0, "data": [], "totalCount": 0})
    assert empty["status"] == "空数据"
    assert empty["error"] == ""
    nodata = probe.classify_response(503, {"code": 50301, "message": "产品窗口未就绪"})
    assert nodata["status"] == "无数据"
    assert nodata["gatewayCode"] == 50301
    assert nodata["error"] == "产品窗口未就绪"
    timed = probe.classify_response(503, {"code": 50302, "message": "数据服务响应超时，请稍后重试"})
    assert timed["status"] == "超时"
    client_timeout = probe.classify_response(None, None, timed_out=True)
    assert client_timeout["status"] == "超时"
    assert client_timeout["httpStatus"] is None
    other = probe.classify_response(500, {"code": 50001, "message": "上游失败"})
    assert other["status"] == "其他"
    assert other["error"] == "上游失败"


def test_probe_run_classifies_every_fixture_and_hides_the_key(monkeypatch, caplog):
    _clear_gateway_env(monkeypatch)
    monkeypatch.setenv("OPEN_PLATFORM_BASE_URL", "http://127.0.0.1")
    app, state = make_gateway(code=CODE, trade_date=DAY, slow_seconds=0, accept_any_key=False)
    caplog.set_level(logging.DEBUG)
    logging.getLogger("httpx").setLevel(logging.DEBUG)

    async def _run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1", trust_env=False) as client:
            events = []
            async for event in probe.iter_probe_events(
                client,
                code=CODE,
                trade_date=DAY,
                api_key=KEY,
                concurrency=4,
                timeout=0.25,
            ):
                events.append(event)
            return events

    events = asyncio.run(_run())
    rows = {event["row"]["path"]: event["row"] for event in events if event["type"] == "row"}
    assert rows["/api/compat/v1/stock/daily"]["status"] == "可用"
    assert rows["/api/compat/v1/stock/daily"]["httpStatus"] == 200
    assert rows["/api/compat/v1/fund/purchase-status"]["status"] == "空数据"
    assert rows["/api/compat/v1/trade-calender/cn/is-trade-date"]["status"] == "可用"
    assert rows["/api/compat/v1/market/nodata"]["status"] == "无数据"
    assert rows["/api/compat/v1/market/nodata"]["gatewayCode"] == 50301
    assert rows["/api/compat/v1/market/slow"]["status"] == "超时"
    assert rows["/api/compat/v1/market/slow"]["httpStatus"] == 503
    assert rows["/api/compat/v1/market/slow"]["gatewayCode"] == 50302
    assert rows["/api/compat/v1/market/boom"]["status"] == "其他"
    assert rows["/api/compat/v1/market/boom"]["error"] == "上游失败"
    assert rows["/api/compat/v1/stock/mixed"]["status"] == "可用"
    assert state["health"] == 0
    assert all(hit["path"] != "/api/compat/v1/draft/hidden" for hit in state["hits"])
    fund_hit = next(hit for hit in state["hits"] if hit["path"].endswith("purchase-status"))
    assert set(fund_hit["body"]) == {"fundCode"}
    blob = json.dumps(events, ensure_ascii=False)
    assert KEY not in blob
    assert KEY not in caplog.text
    assert KEY not in json.dumps(state["hits"])
    done = [event for event in events if event["type"] == "done"][-1]
    assert done["counts"]["可用"] == 3
    assert done["counts"]["空数据"] == 1
    assert done["counts"]["无数据"] == 1
    assert done["counts"]["超时"] == 1
    assert done["counts"]["其他"] == 1


def test_hung_call_becomes_a_timeout_row(monkeypatch):
    """A real socket that never answers is a 超时 row, not a stuck probe."""
    import socket
    import threading
    import time
    import uvicorn

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    app, _state = make_gateway(code=CODE, trade_date=DAY, slow_seconds=3, accept_any_key=False)
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 3
    while not server.started and time.time() < deadline:
        time.sleep(0.02)
    monkeypatch.setenv("OPEN_PLATFORM_BASE_URL", f"http://127.0.0.1:{port}")
    monkeypatch.delenv("COMPAT_PUBLIC_ORIGIN", raising=False)

    async def _run():
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as client:
            events = []
            async for event in probe.iter_probe_events(
                client, code=CODE, trade_date=DAY, api_key=KEY, concurrency=4, timeout=0.4,
            ):
                events.append(event)
            return events

    try:
        started = time.time()
        events = asyncio.run(_run())
        elapsed = time.time() - started
    finally:
        server.should_exit = True
        thread.join(timeout=2)
    rows = {event["row"]["path"]: event["row"] for event in events if event["type"] == "row"}
    assert rows["/api/compat/v1/market/slow"]["status"] == "超时"
    assert rows["/api/compat/v1/market/slow"]["httpStatus"] is None
    assert rows["/api/compat/v1/stock/daily"]["status"] == "可用"
    assert elapsed < 2.5
    assert KEY not in json.dumps(events, ensure_ascii=False)


def test_concurrency_stays_at_or_below_the_limit(monkeypatch):
    _clear_gateway_env(monkeypatch)
    monkeypatch.setenv("OPEN_PLATFORM_BASE_URL", "http://127.0.0.1")
    app = FastAPI()
    state = {"cur": 0, "max": 0}
    lock = asyncio.Lock()
    paths = {}
    catalog_ops = []
    for index in range(8):
        path = f"/api/compat/v1/bench/{index}"
        paths[path] = {"post": {
            "operationId": f"bench_{index}",
            "summary": f"bench {index}",
            "requestBody": {"content": {"application/json": {"schema": {
                "type": "object",
                "properties": {"stockCode": {"type": "string"}},
                "required": ["stockCode"],
            }}}},
        }}
        catalog_ops.append({
            "id": f"api-b{index}", "number": index, "name": f"bench {index}",
            "method": "POST", "path": path, "example": {"stockCode": "600519.SH"},
        })

    @app.get("/api/compat/v1/openapi.json")
    async def spec():
        return {"paths": paths}

    @app.get("/catalog")
    async def listed():
        return {"operations": catalog_ops}

    @app.post("/api/compat/v1/bench/{index}")
    async def bench(index: str, request: Request):
        if request.headers.get("apikey") != KEY:
            return _reject("无效的 apiKey", 401, 40101)
        async with lock:
            state["cur"] += 1
            state["max"] = max(state["max"], state["cur"])
        try:
            await asyncio.sleep(0.2)
        finally:
            async with lock:
                state["cur"] -= 1
        return {"code": 0, "data": [index]}

    async def _run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1", trust_env=False) as client:
            async for _event in probe.iter_probe_events(
                client, code=CODE, trade_date=DAY, api_key=KEY, concurrency=4, timeout=2,
            ):
                pass

    asyncio.run(_run())
    assert 2 <= state["max"] <= 4


def _mini_client():
    app = FastAPI()
    app.include_router(probe.router)
    return TestClient(app)


def test_meta_reports_key_presence_without_the_value(monkeypatch, tmp_path):
    _clear_gateway_env(monkeypatch)
    monkeypatch.setenv("FIN_DATA_ENV_FILE", str(tmp_path / "missing.env"))
    monkeypatch.delenv(probe._KEY_ENV, raising=False)
    client = _mini_client()
    hidden = client.get("/api/open-platform/probe/meta")
    assert hidden.status_code == 200
    body = hidden.json()
    assert body["keyConfigured"] is False
    assert body["defaultCode"] == CODE
    assert body["gatewayHost"] == "api.invstbot.com"
    assert set(body) == {"keyConfigured", "defaultCode", "defaultDate", "gatewayHost", "gatewayError"}
    monkeypatch.setenv(probe._KEY_ENV, "server-side-key")
    shown = client.get("/api/open-platform/probe/meta")
    assert shown.json()["keyConfigured"] is True
    assert "server-side-key" not in shown.text


def test_post_scrubs_key_and_rejects_a_bad_form(monkeypatch, tmp_path):
    _clear_gateway_env(monkeypatch)
    monkeypatch.setenv("OPEN_PLATFORM_BASE_URL", "http://127.0.0.1")
    monkeypatch.setenv("FIN_DATA_ENV_FILE", str(tmp_path / "missing.env"))
    monkeypatch.delenv(probe._KEY_ENV, raising=False)
    seen = {}

    async def fake_iter(client, *, code, trade_date, api_key, redact_keys=None, concurrency=None, timeout=None):
        seen["api_key"] = api_key
        seen["code"] = code
        seen["date"] = trade_date
        yield {"type": "error", "message": "leaked " + api_key}

    monkeypatch.setattr(probe, "iter_probe_events", fake_iter)
    client = _mini_client()
    missing = client.post("/api/open-platform/probe", json={"code": CODE, "date": DAY})
    assert missing.status_code == 400
    assert missing.json()["error"] == "需要 API Key"
    assert "api_key" not in seen

    bad = client.post("/api/open-platform/probe", json={"code": "../x", "date": DAY, "apiKey": KEY})
    assert bad.status_code == 400
    assert KEY not in bad.text

    leaked = client.post(
        "/api/open-platform/probe",
        json={"code": CODE, "date": DAY, "apiKey": "client-side-key"},
    )
    assert leaked.status_code == 200
    assert seen["api_key"] == "client-side-key"
    assert seen["code"] == CODE
    assert "client-side-key" not in leaked.text
    assert "******" in leaked.text

    monkeypatch.setattr(probe, "server_api_key", lambda: "server-side-key")
    used = client.post(
        "/api/open-platform/probe",
        json={"code": CODE, "date": DAY, "apiKey": "client-side-key"},
    )
    assert seen["api_key"] == "server-side-key"
    assert "server-side-key" not in used.text
    assert "client-side-key" not in used.text


def test_dashboard_route_requires_auth(monkeypatch, tmp_path):
    _clear_gateway_env(monkeypatch)
    monkeypatch.setenv("FIN_DATA_ENV_FILE", str(tmp_path / "missing.env"))
    monkeypatch.delenv(probe._KEY_ENV, raising=False)
    import server

    client = TestClient(server.app)
    assert client.get("/api/open-platform/probe/meta").status_code == 401
    allowed = client.get(
        "/api/open-platform/probe/meta",
        headers={"X-Dashboard-Token": server.DASHBOARD_TOKEN},
    )
    assert allowed.status_code == 200
    assert allowed.json()["keyConfigured"] is False
    assert "apiKey" not in allowed.text


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        demo_app(),
        host="127.0.0.1",
        port=int(os.environ.get("PORT", "8765")),
        log_level="warning",
    )
