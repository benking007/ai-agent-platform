"""Route hardening regression tests for validation-only paths."""

from __future__ import annotations

import asyncio

from fastapi import FastAPI
from fastapi.testclient import TestClient


def _client_for(router):
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def test_a_share_ts_code_guess_supports_bj():
    from composite_routes.stock_dossier import _qq_symbol, _ts_code
    from composite_routes.stock_signals_dossier import _ts_code as _signals_ts_code

    assert _ts_code("600519") == "600519.SH"
    assert _ts_code("000001") == "000001.SZ"
    assert _ts_code("920670") == "920670.BJ"
    assert _qq_symbol("920670") == "bj920670"
    assert _signals_ts_code("430047") == "430047.BJ"


def test_web_quote_rejects_unknown_source():
    from routes import web_quote_routes

    c = _client_for(web_quote_routes.router)
    r = c.get("/api/v1/web/quote", params={"symbol": "AAPL", "source": "bad"})
    assert r.status_code == 400
    assert r.json()["error"] == "bad_source"


def test_yahoo_finance_client_parses_index_meta():
    from clients.yahoo_finance_client import normalize_yahoo_symbol, parse_yahoo_meta

    assert normalize_yahoo_symbol(".INX") == "^GSPC"
    assert normalize_yahoo_symbol(".NDX") == "^NDX"
    assert normalize_yahoo_symbol(".VIX") == "^VIX"
    assert normalize_yahoo_symbol("AAPL") == "AAPL"

    out = parse_yahoo_meta(
        {
            "symbol": "^NDX",
            "regularMarketPrice": None,
            "previousClose": 28039.22,
            "regularMarketChange": -276.08,
            "regularMarketChangePercent": -0.98,
            "regularMarketDayHigh": 28029.34,
            "regularMarketDayLow": 27608.12,
            "fiftyTwoWeekHigh": 29505.39,
            "fiftyTwoWeekLow": 22284.12,
            "currency": "USD",
        },
        [],
        {},
    )
    assert out["source"] == "yahoo_finance"
    assert out["price"] == 28039.22
    assert out["previous_close"] == 28039.22
    assert out["prev_close"] == 28039.22
    assert out["change_pct"] == -0.98
    assert out["week52_high"] == 29505.39


def test_yahoo_fetch_quote_range_param_does_not_shadow_retry(monkeypatch):
    from clients import yahoo_finance_client

    class FakeResponse:
        status_code = 200

        def json(self):
            return {
                "chart": {
                    "result": [
                        {
                            "meta": {
                                "symbol": "^GSPC",
                                "regularMarketPrice": 7428.78,
                                "chartPreviousClose": 7413.18,
                                "currency": "USD",
                            },
                            "timestamp": [1785245400],
                            "indicators": {
                                "quote": [
                                    {
                                        "open": [7395.55],
                                        "high": [7452.09],
                                        "low": [7382.95],
                                        "close": [7428.78],
                                        "volume": [5590890000],
                                    }
                                ]
                            },
                        }
                    ],
                    "error": None,
                }
            }

    class FakeClient:
        def __init__(self, *_args, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get(self, *_args, **_kwargs):
            return FakeResponse()

    # fetch_quote 现走 curl_cffi + yahoo_cdn 缓存；关掉后才能落到被 mock 的 httpx。
    monkeypatch.setattr(yahoo_finance_client, "_curl_requests", None)
    monkeypatch.setattr(yahoo_finance_client, "_cache_get", lambda *_a, **_k: None)
    monkeypatch.setattr(yahoo_finance_client, "_cache_put", lambda *_a, **_k: None)
    monkeypatch.setattr(yahoo_finance_client.httpx, "AsyncClient", FakeClient)
    out = asyncio.run(yahoo_finance_client.fetch_quote(".INX", range="1d"))
    assert out["success"] is True
    assert out["source"] == "yahoo_finance"
    assert out["price"] == 7428.78


def test_yahoo_finance_client_parses_history_rows():
    from clients.yahoo_finance_client import parse_yahoo_history

    rows = parse_yahoo_history(
        {"gmtoffset": 0},
        [1704067200, 1704153600],
        {
            "open": [100.0, 101.0],
            "high": [102.0, 103.0],
            "low": [99.0, 100.0],
            "close": [101.5, 102.5],
            "volume": [1000, 1200],
        },
        "1d",
    )
    assert rows == [
        {"date": "2024-01-01", "open": 100.0, "high": 102.0, "low": 99.0, "close": 101.5, "volume": 1000},
        {"date": "2024-01-02", "open": 101.0, "high": 103.0, "low": 100.0, "close": 102.5, "volume": 1200},
    ]


def test_spy_holdings_parser_reads_ssga_xlsx_shape():
    from io import BytesIO

    import openpyxl

    from clients.spy_holdings_client import _parse_spy_holdings_xlsx, spy_components_to_width

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Fund Name:", "State Street SPDR S&P 500 ETF Trust"])
    ws.append(["Ticker Symbol:", "SPY"])
    ws.append(["Holdings:", "As of 28-Jul-2026"])
    ws.append([])
    ws.append(["Name", "Ticker", "Identifier", "SEDOL", "Weight", "Sector", "Shares Held", "Local Currency"])
    ws.append(["APPLE INC", "AAPL", "037833100", "2046251", 7.81, "-", 1000, "USD"])
    ws.append(["US DOLLAR", "-", "-", "-", 0.2, "-", None, "USD"])
    ws.append(["BERKSHIRE HATHAWAY INC CL B", "BRK.B", "084670702", "2073390", 1.47, "-", 2000, "USD"])
    buf = BytesIO()
    wb.save(buf)

    out = _parse_spy_holdings_xlsx(buf.getvalue(), source_url="memory://spy.xlsx")
    assert out["date"] == "2026-07-28"
    assert out["total_holdings"] == 2
    assert [row["ticker"] for row in out["stocks"]] == ["AAPL", "BRK.B"]

    width = spy_components_to_width(
        out,
        {
            "AAPL": {"current_price": 200, "ma200": 180},
            "BRK.B": {"current_price": 300, "ma200": 320},
        },
    )
    assert width == 0.5


def test_cboe_pcr_html_parser_and_score_direction():
    from clients.cboe_pcr_client import _parse_cboe_daily_html, pcr_to_temperature_score

    html = """
    <input placeholder="yyyy/mm/dd" value="28 July 2026" />
    <table><thead><tr><th>Ratios</th><th>Value</th></tr></thead>
    <tbody><tr><td>TOTAL PUT/CALL RATIO</td><td>0.96</td></tr></tbody></table>
    <table><thead><tr><th colspan="4">SUM OF ALL PRODUCTS</th></tr>
    <tr><th>Name</th><th>Call</th><th>Put</th><th>Total</th></tr></thead>
    <tbody><tr><td>VOLUME</td><td>6,122,932</td><td>5,903,793</td><td>12,026,725</td></tr></tbody></table>
    """
    out = _parse_cboe_daily_html(html)
    assert out["date"] == "2026-07-28"
    assert out["pcr_ratio"] == 0.96
    assert out["total_call_volume"] == 6122932
    assert out["total_put_volume"] == 5903793

    history = [{"pcr_ratio": 0.7}, {"pcr_ratio": 0.8}, {"pcr_ratio": 1.0}, {"pcr_ratio": 1.2}] * 5
    assert pcr_to_temperature_score(1.2, history) < pcr_to_temperature_score(0.7, history)


def test_us_temperature_snapshot_matches_prd_v1_factors(monkeypatch):
    from datetime import date, timedelta

    import composite_routes.us_temperature as us_temperature

    def make_history(days: int, base: float, step: float, end: date = date(2026, 7, 29)) -> list[dict]:
        start = end - timedelta(days=days - 1)
        rows = []
        for i in range(days):
            close = base + step * i
            rows.append(
                {
                    "date": (start + timedelta(days=i)).isoformat(),
                    "open": close - 1,
                    "high": close + 2,
                    "low": close - 2,
                    "close": close,
                    "volume": 1000 + i,
                }
            )
        return rows

    index_history = make_history(2600, 2000.0, 1.0)
    vix_history = make_history(1300, 28.0, -0.01)

    async def fake_fetch(symbol, *, range_value, interval="1d", ttl_sec=60, timeout=8.0):
        if symbol == "^GSPC" and range_value == "1d":
            return {
                "success": True,
                "price": 4620.0,
                "previous_close": 4610.0,
                "week52_high": 4700.0,
                "week52_low": 3900.0,
            }
        if symbol == "^GSPC" and range_value == "10y":
            return {"success": True, "history": index_history}
        if symbol == "^VIX" and range_value == "1d":
            return {
                "success": True,
                "price": 17.5,
                "previous_close": 18.0,
                "week52_high": 35.0,
                "week52_low": 12.0,
            }
        if symbol == "^VIX" and range_value == "5y":
            return {"success": True, "history": vix_history}
        return {"success": False, "error": "unexpected"}

    async def fake_credit_spreads(*, limit=1260, ttl_sec=60, timeout=8.0):
        return {
            "success": True,
            "source": "fred",
            "series": {
                "hy_oas": {
                    "success": True,
                    "series_id": "BAMLH0A0HYM2",
                    "source": "fred_api",
                    "observations": [
                        {"date": "2026-07-26", "value": 4.0},
                        {"date": "2026-07-27", "value": 3.5},
                        {"date": "2026-07-28", "value": 3.0},
                    ],
                },
                "ig_oas": {
                    "success": True,
                    "series_id": "BAMLC0A0CM",
                    "source": "fred_api",
                    "observations": [
                        {"date": "2026-07-26", "value": 1.2},
                        {"date": "2026-07-27", "value": 1.0},
                        {"date": "2026-07-28", "value": 0.8},
                    ],
                },
            },
            "successful_series": ["hy_oas", "ig_oas"],
            "errors": {},
        }

    async def fake_spy_breadth(*, limit=50, ttl_sec=60):
        return {
            "success": True,
            "date": "2026-07-28",
            "breadth": 0.66,
            "above_200dma_pct": 66.0,
            "above_count": 33,
            "sample_count": 50,
            "universe_count": 504,
            "source": "spy_etf+yahoo_finance:top_weight_ma200",
            "quality": "A-",
            "method": "test",
        }

    async def fake_pcr(*, ttl_sec=60):
        return {
            "success": True,
            "date": "2026-07-29",
            "total_put_volume": 200,
            "total_call_volume": 250,
            "pcr_ratio": 0.8,
            "pcr_5d_ema": 0.85,
            "temperature_score": 72.0,
            "source": "cboe_daily",
            "quality": "A-",
            "history_sample_count": 5,
            "score_method": "band_fallback_short_history",
        }

    async def fake_vix_fred(*, limit=1260, ttl_sec=60, timeout=8.0):
        return {"success": False, "error": "test_force_yahoo_vix"}

    async def fake_safe_asset(*, limit=1260, ttl_sec=60, timeout=8.0):
        return {"success": False, "error": "test_skip_safe_asset"}

    async def fake_danjuan(*_args, **_kwargs):
        return {"success": False, "error": "test_skip_danjuan"}

    async def fake_breadth_read_through(index_key, *, limit, ttl_sec=60):
        return await fake_spy_breadth(limit=limit, ttl_sec=ttl_sec)

    monkeypatch.setattr(us_temperature, "_fetch_yahoo_cached", fake_fetch)
    monkeypatch.setattr(us_temperature, "_fetch_credit_spreads_cached", fake_credit_spreads)
    monkeypatch.setattr(us_temperature, "_fetch_spy_breadth_factor_cached", fake_spy_breadth)
    monkeypatch.setattr(us_temperature, "_fetch_pcr_cached", fake_pcr)
    monkeypatch.setattr(us_temperature, "_fetch_vix_fred_cached", fake_vix_fred)
    monkeypatch.setattr(us_temperature, "_fetch_safe_asset_fred_cached", fake_safe_asset)
    monkeypatch.setattr(us_temperature, "_get_danjuan_index_valuation", fake_danjuan)
    monkeypatch.setattr(us_temperature, "_get_breadth_factor_read_through", fake_breadth_read_through)
    monkeypatch.setattr(us_temperature, "_read_temperature_snapshot", lambda *_a, **_k: None)
    monkeypatch.setattr(us_temperature, "_write_temperature_snapshot", lambda *_a, **_k: None)
    monkeypatch.setattr(us_temperature, "_FACTOR_CACHE", {})
    monkeypatch.setattr(us_temperature, "_HISTORY_CACHE", {})
    monkeypatch.setattr(us_temperature, "_SNAPSHOT_CACHE", {})
    monkeypatch.setattr(us_temperature, "_CREDIT_SPREAD_CACHE", {})
    monkeypatch.setattr(us_temperature, "_SPY_BREADTH_CACHE", {})
    monkeypatch.setattr(us_temperature, "_PCR_CACHE", {})
    monkeypatch.setattr(us_temperature, "_DB_SNAPSHOT_HOT_CACHE", {})
    monkeypatch.setattr(us_temperature, "_SAFE_ASSET_FRED_CACHE", {})

    c = _client_for(us_temperature.router)
    r = c.get("/api/v1/composite/us-temperature/snapshot", params={"index": "SPX"})
    assert r.status_code == 200
    body = r.json()
    assert body["index"] == "SPX"
    assert 0 <= body["temperature"] <= 100
    assert body["method_version"] == "1.0.0"
    # 估值已从 dev_sample 换成 EPS/MacroMicro 路径，最低因子质量是 B+。
    assert body["qualityGrade"] == "B+"
    assert body["quality_grade"] == "B+"
    assert body["isStale"] is False
    assert body["is_stale"] is False
    assert "dataQuality" not in body
    assert "data_quality" not in body
    assert body["validated_at"] is None
    assert body["validatedAt"] is None
    for source_root, as_of in {
        "yahoo_finance": "2026-07-29",
        "fred_api": "2026-07-28",
        "spy_etf": "2026-07-28",
        "cboe_daily": "2026-07-29",
    }.items():
        assert body["sourceAsOfMap"].get(source_root) == as_of
    assert "tushare" not in body["source"]
    assert "dev_sample" not in body["source"]
    assert body["zone"]["label"] in {"极冷", "偏冷", "中性", "偏热", "过热"}
    assert set(body["factors"]) == {
        "valuation",
        "trend",
        "breadth",
        "market_breadth",
        "volatility",
        "drawdown",
    }
    assert {k: body["factors"][k]["weight"] for k in ("valuation", "trend", "breadth", "volatility", "drawdown")} == {
        "valuation": 0.60,
        "trend": 0.15,
        "breadth": 0.10,
        "volatility": 0.10,
        "drawdown": 0.05,
    }
    expected = round(
        body["factors"]["valuation"]["score"] * 0.60
        + body["factors"]["trend"]["score"] * 0.15
        + body["factors"]["breadth"]["score"] * 0.10
        + body["factors"]["volatility"]["score"] * 0.10
        + body["factors"]["drawdown"]["score"] * 0.05,
        1,
    )
    assert body["temperature"] == expected
    assert body["vix"]["band"]["label"] == "中性"
    assert body["factors"]["breadth"]["raw"]["source"] == "spy_etf+yahoo_finance:top_weight_ma200"
    assert body["factors"]["breadth"]["quality"] == "A-"
    assert body["factors"]["valuation"]["quality"] == "B+"
    assert body["factors"]["valuation"]["sourceAsOf"]
    assert body["factors"]["trend"]["sourceAsOf"] == "2026-07-29"
    assert body["factors"]["breadth"]["sourceAsOf"] == "2026-07-28"
    assert body["factors"]["volatility"]["sourceAsOf"] == "2026-07-29"
    assert body["factors"]["drawdown"]["source"] == "yahoo_finance:SPX_10y_max_drawdown"
    assert body["factors"]["drawdown"]["sourceAsOf"] == "2026-07-29"
    assert "sentiment" in body
    assert len(body["sentiment"]["components"]) == 6
    options = next(item for item in body["sentiment"]["components"] if item["key"] == "options_sentiment")
    assert options["source"] == "cboe_daily"
    assert options["quality"] == "A-"
    credit = next(item for item in body["sentiment"]["components"] if item["key"] == "credit_risk")
    assert credit["source"] == "fred_api:hy_oas+ig_oas"
    assert credit["sourceAsOf"] == "2026-07-28"
    assert credit["is_fallback"] is False


def test_us_temperature_credit_risk_uses_fred_oas_percentiles():
    import composite_routes.us_temperature as us_temperature

    component = us_temperature._factor_credit_risk(
        {
            "success": True,
            "series": {
                "hy_oas": {
                    "series_id": "BAMLH0A0HYM2",
                    "source": "fred_graph_csv",
                    "observations": [
                        {"date": "2024-01-01", "value": 5.0},
                        {"date": "2024-01-02", "value": 4.0},
                        {"date": "2024-01-03", "value": 3.0},
                    ],
                },
                "ig_oas": {
                    "series_id": "BAMLC0A0CM",
                    "source": "fred_graph_csv",
                    "observations": [
                        {"date": "2024-01-01", "value": 1.6},
                        {"date": "2024-01-02", "value": 1.2},
                        {"date": "2024-01-03", "value": 0.8},
                    ],
                },
            },
        }
    )

    assert component["label"] == "信用风险"
    assert component["is_fallback"] is False
    assert component["score"] > 60
    assert component["details"]["hy_oas"]["latest_value"] == 3.0
    assert component["details"]["ig_oas"]["latest_value"] == 0.8


def test_us_temperature_prd_v1_boundaries():
    import composite_routes.us_temperature as us_temperature

    assert us_temperature._zone(20)["label"] == "偏冷"
    assert us_temperature._zone(40)["label"] == "中性"
    assert us_temperature._zone(60)["label"] == "偏热"
    assert us_temperature._zone(80)["label"] == "过热"
    assert us_temperature._zone(100)["label"] == "过热"

    assert us_temperature._vix_band(14.99)["label"] == "平静乐观"
    assert us_temperature._vix_band(15)["label"] == "中性"
    assert us_temperature._vix_band(20)["label"] == "开始紧张"
    assert us_temperature._vix_band(30)["label"] == "剧烈波动"
    assert us_temperature._vix_band(40)["label"] == "罕见恐慌"
    assert us_temperature._vix_band(60)["label"] == "极端冲击"


def test_web_quote_auto_uses_yahoo_primary_for_us_index(monkeypatch):
    from routes import web_quote_routes

    async def fake_yahoo(symbol, range="1d", interval="1d", timeout=8.0, market="auto"):
        return {
            "success": True,
            "symbol": "^NDX",
            "requested_symbol": symbol,
            "source": "yahoo_finance",
            "price": 27763.14,
            "change_pct": -0.98,
            "previous_close": 28039.22,
            "prev_close": 28039.22,
        }

    def fail_google(*_args, **_kwargs):
        raise AssertionError("Google should not be called for mapped US index symbols")

    monkeypatch.setattr(web_quote_routes, "_fetch_yahoo_v8", fake_yahoo)
    monkeypatch.setattr(web_quote_routes, "_fetch_google", fail_google)

    c = _client_for(web_quote_routes.router)
    r = c.get("/api/v1/web/quote", params={"symbol": ".NDX", "market": "US", "source": "auto"})
    assert r.status_code == 200
    body = r.json()
    assert body["source"] == "yahoo_finance"
    assert body["_strategy"] == "yahoo_primary"
    assert body["price"] == 27763.14


def test_gold_spread_rejects_bad_trade_date():
    from composite_routes.gold_spread import router

    c = _client_for(router)
    r = c.get("/gold-spread", params={"trade_date": "2026-07-27"})
    assert r.status_code == 400
    assert r.json()["error"] == "bad_trade_date"


def test_kline_top_rejects_bad_order_by_before_db_lookup():
    from routes import kline_routes

    c = _client_for(kline_routes.router)
    r = c.get("/api/v1/kline/top", params={"by": "unknown"})
    assert r.status_code == 400
    assert r.json()["error"] == "bad_order_by"


def test_us_backtest_rejects_bad_symbol_and_dates():
    from us_backtest.routes import router

    c = _client_for(router)
    r = c.get("/api/v1/us-backtest/regime", params={"symbol": "../AAPL"})
    assert r.status_code == 400

    r = c.get(
        "/api/v1/us-backtest/regime",
        params={"symbol": "AAPL", "start_date": "20260131", "end_date": "20260101"},
    )
    assert r.status_code == 400


def test_composite_fetch_json_dedup_failure_unblocks_waiters(monkeypatch):
    from composite_routes import _fetchers

    class FailingClient:
        async def get(self, *_args, **_kwargs):
            await asyncio.sleep(0.01)
            raise RuntimeError("upstream boom")

    async def _run():
        monkeypatch.setattr(_fetchers, "_client", FailingClient())
        monkeypatch.setattr(_fetchers, "_inflight", {})
        results = await asyncio.gather(
            _fetchers.fetch_json("/same", {"a": 1}),
            _fetchers.fetch_json("/same", {"a": 1}),
            return_exceptions=True,
        )
        assert all(isinstance(item, RuntimeError) for item in results)
        assert _fetchers._inflight == {}

    asyncio.run(_run())


def test_legacy_tushare_finance_indicator_proxies_new_route(monkeypatch):
    from routes import api_routes
    import data_mirror
    from routes import tushare_fina_routes

    monkeypatch.setattr(data_mirror, "MIRROR_ENABLED", False)
    monkeypatch.setattr(
        tushare_fina_routes,
        "_statement",
        lambda api_name, **kwargs: [
            {
                "ts_code": kwargs["ts_code"],
                "start_date": kwargs.get("start_date"),
                "end_date": kwargs.get("end_date"),
            }
        ],
    )

    c = _client_for(api_routes.router)
    r = c.get(
        "/api/v1/sources/tushare_finance/financial-indicator",
        params={
            "ts_code": "000001.SZ",
            "start_date": "20260101",
            "end_date": "20260131",
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["source_id"] == "tushare_finance"
    assert body["_proxy"] == "/api/v1/tushare/fina/indicator"
    assert body["count"] == 1
    assert body["items"][0]["ts_code"] == "000001.SZ"


def test_mirror_refresh_requires_admin_password(monkeypatch):
    from data_mirror import mirror_router

    monkeypatch.delenv("FIN_DATA_ADMIN_PASSWORD", raising=False)
    c = _client_for(mirror_router)
    r = c.post("/api/v1/mirror/refresh")
    assert r.status_code == 503


def test_flash_aliases_marked_deprecated_in_openapi():
    from routes import flash_routes

    app = FastAPI()
    app.include_router(flash_routes.router)
    schema = app.openapi()

    for path in [
        "/flash",
        "/flash/premarket",
        "/flash/search",
        "/flash/latest",
        "/flash/{flash_id}",
        "/flash/meta/dates",
        "/flash/meta/count",
    ]:
        assert schema["paths"][path]["get"]["deprecated"] is True


def test_realtime_quotes_openapi_documents_symbols_or_codes():
    from routes import realtime_routes

    app = FastAPI()
    app.include_router(realtime_routes.router)
    params = {
        item["name"]: item
        for item in app.openapi()["paths"]["/api/v1/realtime/quotes"]["get"][
            "parameters"
        ]
    }
    assert params["symbols"].get("required") is not True
    assert params["codes"].get("required") is not True
    assert "至少传一个" in params["symbols"]["description"]
    assert "至少传一个" in params["codes"]["description"]
    assert "二选一" in params["symbols"]["description"]


def test_low_usage_legacy_routes_marked_deprecated_in_openapi():
    from routes import api_routes
    from routes import decision_routes
    from routes import tushare_etf_routes

    app = FastAPI()
    app.include_router(api_routes.router)
    app.include_router(decision_routes.router)
    app.include_router(tushare_etf_routes.router)
    schema = app.openapi()

    for path in [
        "/api/v1/decision/run",
        "/api/v1/decision/score/{stock_code}",
        "/api/v1/decision/strategies",
        "/api/v1/sources/tushare_finance/stock-daily",
        "/api/v1/sources/tushare_finance/index-daily",
        "/api/v1/sources/tushare_finance/financial-indicator",
        "/api/v1/sources/tushare_finance/income",
        "/api/v1/tushare/etf/health",
        "/api/v1/tushare/etf/cache-stats",
    ]:
        assert schema["paths"][path]["get"]["deprecated"] is True
