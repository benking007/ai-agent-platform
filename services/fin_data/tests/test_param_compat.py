"""请求参数兼容中间件：值归一 / 名归一 / 豁免 / 审计 / 失败放行。"""

from __future__ import annotations

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from app.param_compat import (
    PARAM_COMPAT_HEADER,
    apply_query_compat,
    build_openapi_index,
    classify_param,
    install_param_compat,
    normalize_code_value,
    normalize_date_value,
    normalize_enum_value,
    rewrite_query_string,
)


def _echo_app() -> FastAPI:
    app = FastAPI()

    @app.get("/api/v1/composite/gold-factors")
    def gold_factors(
        factor: str | None = Query(None, description="因子 key，如 gold_etf_entry"),
        date: str | None = Query(None, description="交易日 YYYYMMDD"),
    ):
        if factor and factor not in {"gold_crowding", "gold_gsr"}:
            return JSONResponse({"error": "bad_factor"}, status_code=400)
        return {"factor": factor, "date": date}

    @app.get("/api/v1/composite/commodity-dossier")
    def commodity_dossier(
        type: str = Query("gold", description="贵金属品种"),
        preset: str = Query("basic", description="预设组合"),
    ):
        if preset not in {"basic", "minimal"}:
            return JSONResponse({"error": "bad_preset"}, status_code=400)
        return {"type": type, "preset": preset}

    @app.get("/api/v1/aspd/quote/realtime")
    def quote_realtime(
        codes: str | None = Query(None, description="逗号分隔的 6 位代码，1-50 只"),
        symbols: str | None = Query(
            None, description="codes 的兼容别名，支持 sh/sz 前缀"
        ),
        ts_code: str | None = Query(
            None, description="codes 的兼容别名，支持 000001.SZ"
        ),
    ):
        raw = next(
            (v for v in (codes, symbols, ts_code) if isinstance(v, str) and v.strip()),
            None,
        )
        if not raw:
            return JSONResponse(
                {"error": "bad_codes", "detail": "codes 为空"},
                status_code=400,
            )
        return {"codes": codes, "symbols": symbols, "ts_code": ts_code, "raw": raw}

    @app.get("/api/v1/tushare/fund/portfolio")
    def fund_portfolio(
        request: Request,
        ts_code: str | None = Query(None, description="基金代码"),
        symbol: str | None = Query(None, description="股票代码"),
        period: str | None = Query(None, description="季度末日 e.g. 20251231"),
    ):
        return {
            "ts_code": ts_code,
            "symbol": symbol,
            "period": period,
            "query": dict(request.query_params),
        }

    @app.get("/api/v1/tushare/flow/hsgt/hold")
    def hsgt_hold(
        request: Request,
        ts_code: str | None = Query(None, description="A股或港股TS代码"),
        code: str | None = Query(None, description="交易所代码"),
    ):
        return {
            "ts_code": ts_code,
            "code": code,
            "query": dict(request.query_params),
        }

    @app.get("/api/v1/composite/stock-signals")
    def stock_signals(
        request: Request,
        code: str = Query("", description="6 位代码（自动猜后缀）"),
        ts_code: str = Query("", description="完整代码（如 600519.SH）"),
    ):
        return {
            "code": code,
            "ts_code": ts_code,
            "query": dict(request.query_params),
        }

    @app.get("/echo")
    def echo(request: Request, limit: int = Query(10, description="条数")):
        return {"query": dict(request.query_params), "limit": limit}

    install_param_compat(app)
    return app


def _client() -> TestClient:
    return TestClient(_echo_app())


# ---- (a) 枚举值大小写 / 连字符 / 全角 ------------------------------------


def test_normalize_enum_case_hyphen_fullwidth():
    assert normalize_enum_value("GOLD_CROWDING") == "gold_crowding"
    assert normalize_enum_value("gold-crowding") == "gold_crowding"
    assert normalize_enum_value(" gold crowding ") == "gold_crowding"
    assert normalize_enum_value("ＧＯＬＤ－ＣＲＯＷＤＩＮＧ") == "gold_crowding"
    assert normalize_enum_value("BASIC") == "basic"


def test_enum_query_case_hyphen_fullwidth_pass_validation():
    c = _client()
    upper = c.get(
        "/api/v1/composite/gold-factors",
        params={"factor": "GOLD_CROWDING"},
    )
    hyphen = c.get(
        "/api/v1/composite/gold-factors",
        params={"factor": "gold-crowding"},
    )
    fullwidth = c.get(
        "/api/v1/composite/gold-factors",
        params={"factor": "ｇｏｌｄ－ｃｒｏｗｄｉｎｇ"},
    )
    preset = c.get(
        "/api/v1/composite/commodity-dossier",
        params={"type": "gold", "preset": "BASIC"},
    )
    assert upper.status_code == 200
    assert upper.json()["factor"] == "gold_crowding"
    assert "factor=lower" in upper.headers[PARAM_COMPAT_HEADER]
    assert hyphen.status_code == 200
    assert hyphen.json()["factor"] == "gold_crowding"
    assert fullwidth.status_code == 200
    assert fullwidth.json()["factor"] == "gold_crowding"
    assert preset.status_code == 200
    assert preset.json()["preset"] == "basic"
    assert "preset=lower" in preset.headers[PARAM_COMPAT_HEADER]


# ---- (b) 代码类后缀大小写，6 位数字不被破坏 --------------------------------


def test_normalize_code_suffix_keeps_digits_and_prefix():
    assert normalize_code_value("688981") == "688981"
    assert normalize_code_value("688981.sz") == "688981.SZ"
    assert normalize_code_value("000001.sh,600519.bj") == "000001.SH,600519.BJ"
    assert normalize_code_value("00700.hk") == "00700.HK"
    assert normalize_code_value("sh688981") == "sh688981"
    assert normalize_code_value("AAPL") == "AAPL"
    assert classify_param("codes") == "code"
    assert classify_param("limit") == "other"


def test_code_suffix_normalized_on_request():
    c = _client()
    r = c.get("/api/v1/aspd/quote/realtime", params={"codes": "688981.sz"})
    assert r.status_code == 200
    assert r.json()["codes"] == "688981.SZ"
    assert r.json()["raw"] == "688981.SZ"
    assert "codes=suffix" in r.headers[PARAM_COMPAT_HEADER]


# ---- (c) 日期 2026-09-11 / 2026/09/11 → 20260911 --------------------------


def test_normalize_date_obvious_forms_only():
    assert normalize_date_value("2026-09-11") == "20260911"
    assert normalize_date_value("2026/09/11") == "20260911"
    assert normalize_date_value(" 2026-09-11 ") == "20260911"
    assert normalize_date_value("20260911") == "20260911"
    assert normalize_date_value("2026-9-11") == "2026-9-11"
    assert normalize_date_value("yesterday") == "yesterday"


def test_date_query_compacted():
    c = _client()
    r = c.get(
        "/api/v1/composite/gold-factors",
        params={"factor": "gold_crowding", "date": "2026-09-11"},
    )
    assert r.status_code == 200
    assert r.json()["date"] == "20260911"
    assert "date=ymd" in r.headers[PARAM_COMPAT_HEADER]


# ---- (d) code → codes 改写生效 -------------------------------------------


def test_code_rewritten_to_codes_on_aspd_quote():
    c = _client()
    r = c.get("/api/v1/aspd/quote/realtime", params={"code": "688981"})
    assert r.status_code == 200
    body = r.json()
    assert body["codes"] == "688981"
    assert body["raw"] == "688981"
    assert "code->codes" in r.headers[PARAM_COMPAT_HEADER]


# ---- (e) 豁免端点不被合并 ------------------------------------------------


def test_fund_portfolio_keeps_code_and_ts_code_apart():
    c = _client()
    r = c.get(
        "/api/v1/tushare/fund/portfolio",
        params={
            "ts_code": "000001.OF",
            "code": "600519",
            "symbol": "600519",
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["ts_code"] == "000001.OF"
    assert body["symbol"] == "600519"
    assert body["query"]["ts_code"] == "000001.OF"
    assert body["query"]["code"] == "600519"
    assert body["query"]["symbol"] == "600519"
    header = r.headers.get(PARAM_COMPAT_HEADER, "")
    assert "code->" not in header


def test_hsgt_hold_and_stock_signals_do_not_merge_code_family():
    c = _client()
    hold = c.get(
        "/api/v1/tushare/flow/hsgt/hold",
        params={"ts_code": "000001.SZ", "code": "SH"},
    )
    assert hold.status_code == 200
    assert hold.json()["ts_code"] == "000001.SZ"
    assert hold.json()["code"] == "SH"
    assert "code->" not in hold.headers.get(PARAM_COMPAT_HEADER, "")

    signals = c.get(
        "/api/v1/composite/stock-signals",
        params={"code": "600519", "ts_code": "600519.SH"},
    )
    assert signals.status_code == 200
    assert signals.json()["code"] == "600519"
    assert signals.json()["ts_code"] == "600519.SH"
    assert "code->" not in signals.headers.get(PARAM_COMPAT_HEADER, "")


# ---- (f) 无改写时不加头 --------------------------------------------------


def test_no_compat_header_when_nothing_rewritten():
    c = _client()
    r = c.get("/echo", params={"limit": 10})
    assert r.status_code == 200
    assert r.json()["limit"] == 10
    assert PARAM_COMPAT_HEADER not in r.headers


# ---- (g) 中间件异常时请求仍能完成 ----------------------------------------


def test_middleware_exception_passthrough(monkeypatch):
    from app import param_compat

    def boom(*_args, **_kwargs):
        raise RuntimeError("compat-boom")

    monkeypatch.setattr(param_compat, "rewrite_scope_query", boom)
    c = _client()
    r = c.get("/echo", params={"limit": 7})
    assert r.status_code == 200
    assert r.json()["limit"] == 7
    assert PARAM_COMPAT_HEADER not in r.headers


# ---- 真实路由：GOLD_CROWDING / BASIC / code=688981 / fund 不混 -------------


def test_real_gold_factors_accepts_crowding_aliases(monkeypatch):
    from core import gold_factor_db as gdb
    from gold_factors.factor_core import FACTOR_KEYS

    rows = [
        {
            "date": "2026-09-10",
            "factor_key": "gold_crowding",
            "value": 1.0,
            "percentile": 50.0,
            "state": "正常",
            "note": "ok",
        }
    ]
    monkeypatch.setattr(gdb, "latest_date", lambda: "2026-09-10")
    monkeypatch.setattr(
        gdb,
        "fetch_rows",
        lambda as_of=None, factor_key=None, conn=None: [
            row for row in rows if factor_key is None or row["factor_key"] == factor_key
        ],
    )
    from composite_routes.gold_factors import router

    app = FastAPI()
    app.include_router(router, prefix="/api/v1/composite")
    install_param_compat(app)
    c = TestClient(app)

    for raw in ("GOLD_CROWDING", "gold-crowding"):
        r = c.get("/api/v1/composite/gold-factors", params={"factor": raw})
        assert r.status_code == 200, r.text
        assert r.json()["items"][0]["key"] == "gold_crowding"
        assert "factor=lower" in r.headers[PARAM_COMPAT_HEADER]
        assert r.json()["items"][0]["key"] in FACTOR_KEYS


def test_real_commodity_dossier_accepts_basic_upper(monkeypatch):
    import importlib

    async def fake_gather(plan, timeout=8.0):
        return {name: {"stub": True} for name in plan}, {"ok": True}

    commodity_mod = importlib.import_module("composite_routes.commodity_dossier")
    monkeypatch.setattr(commodity_mod, "gather_fields", fake_gather)
    from composite_routes.commodity_dossier import router

    app = FastAPI()
    app.include_router(router, prefix="/api/v1/composite")
    install_param_compat(app)
    c = TestClient(app)
    r = c.get(
        "/api/v1/composite/commodity-dossier",
        params={"type": "gold", "preset": "BASIC"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["preset"] == "basic"
    assert "preset=lower" in r.headers[PARAM_COMPAT_HEADER]


def test_real_aspd_quote_accepts_code_alias(monkeypatch):
    monkeypatch.setattr(
        "aspd_routes.mootdx.mootdx_quotes_realtime",
        lambda codes: [{"code": item, "price": 1.0} for item in codes],
    )
    from aspd_routes.mootdx import router

    app = FastAPI()
    app.include_router(router, prefix="/api/v1/aspd")
    install_param_compat(app)
    c = TestClient(app)
    r = c.get("/api/v1/aspd/quote/realtime", params={"code": "688981"})
    assert r.status_code == 200, r.text
    assert r.json()["records"][0]["code"] == "688981"
    assert "code->codes" in r.headers[PARAM_COMPAT_HEADER]


def test_real_fund_portfolio_does_not_merge_code_into_ts_code(monkeypatch):
    captured: list[tuple[str, dict]] = []

    def fake_call(api_name, **kwargs):
        captured.append((api_name, dict(kwargs)))
        return [
            {
                "ts_code": kwargs.get("ts_code"),
                "symbol": kwargs.get("symbol"),
            }
        ]

    import clients.tushare_client_pool as tcp
    from clients.ifund_client import IfundError
    from routes import tushare_fund_routes

    monkeypatch.setattr(tcp, "call", fake_call)

    async def boom(*_args, **_kwargs):
        raise IfundError("skip ifund")

    monkeypatch.setattr(
        tushare_fund_routes._ifund_client,
        "get_fund_holdings",
        boom,
    )

    app = FastAPI()
    app.include_router(tushare_fund_routes.router)
    install_param_compat(app)
    c = TestClient(app)

    mixed = c.get(
        "/api/v1/tushare/fund/portfolio",
        params={
            "ts_code": "000001.OF",
            "code": "600519",
            "symbol": "600519",
        },
    )
    assert mixed.status_code == 200, mixed.text
    assert captured[-1][0] == "fund_portfolio"
    assert captured[-1][1]["ts_code"] == "000001.OF"
    assert captured[-1][1]["symbol"] == "600519"
    assert "code->" not in mixed.headers.get(PARAM_COMPAT_HEADER, "")

    only_code = c.get(
        "/api/v1/tushare/fund/portfolio",
        params={"code": "600519"},
    )
    assert only_code.status_code == 400


def test_fuzzy_unique_camelcase_rewritten():
    app = FastAPI()

    @app.get("/api/v1/demo/daily")
    def daily(
        request: Request,
        trade_date: str | None = Query(None, description="交易日"),
        limit: int = Query(10),
    ):
        return {
            "trade_date": trade_date,
            "query": dict(request.query_params),
        }

    install_param_compat(app)
    r = TestClient(app).get("/api/v1/demo/daily", params={"tradeDate": "2026-09-11"})
    assert r.status_code == 200
    assert r.json()["trade_date"] == "20260911"
    header = r.headers[PARAM_COMPAT_HEADER]
    assert "tradeDate->trade_date" in header
    assert "trade_date=ymd" in header


def test_ambiguous_fuzzy_is_left_alone():
    spec_index = None
    pairs, notes = apply_query_compat(
        "/x",
        "get",
        [("startd", "1")],
        spec_index,
    )
    assert pairs == [("startd", "1")]
    assert notes == []


def test_openapi_index_marks_exempt_paths():
    app = _echo_app()
    index = build_openapi_index(app)
    spec = index.lookup("/api/v1/tushare/fund/portfolio", "GET")
    assert spec is not None
    assert spec.exempt is True
    quote = index.lookup("/api/v1/aspd/quote/realtime", "GET")
    assert quote is not None
    assert quote.exempt is False
    assert "codes" in quote.names


def test_rewrite_query_string_empty_is_noop():
    new_qs, notes = rewrite_query_string("/echo", "GET", b"", None)
    assert new_qs is None
    assert notes == []


def test_audit_log_emitted(caplog):
    import logging

    with caplog.at_level(logging.INFO, logger="fin-data.param_compat"):
        r = _client().get(
            "/api/v1/composite/gold-factors",
            params={"factor": "GOLD_CROWDING"},
        )
    assert r.status_code == 200
    assert any('"event": "param_compat"' in rec.message for rec in caplog.records)
