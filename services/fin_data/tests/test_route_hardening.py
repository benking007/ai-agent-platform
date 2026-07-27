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
    import web_quote_routes

    c = _client_for(web_quote_routes.router)
    r = c.get("/api/v1/web/quote", params={"symbol": "AAPL", "source": "bad"})
    assert r.status_code == 400
    assert r.json()["error"] == "bad_source"


def test_gold_spread_rejects_bad_trade_date():
    from composite_routes.gold_spread import router

    c = _client_for(router)
    r = c.get("/gold-spread", params={"trade_date": "2026-07-27"})
    assert r.status_code == 400
    assert r.json()["error"] == "bad_trade_date"


def test_kline_top_rejects_bad_order_by_before_db_lookup():
    import kline_routes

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
