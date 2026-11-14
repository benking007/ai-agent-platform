"""Standalone mock market-data service. Its routes are the data-source contract.

    GET /health
    GET /v1/instruments?q=&limit=   → {"items": [{symbol, name, kind, currency, source}]}
    GET /v1/quotes/{symbol}         → {symbol, name, currency, price, prev_close, change_pct, as_of, source}
    GET /v1/history/{symbol}?days=  → {"items": [{date, close}]}
"""
from __future__ import annotations

from fastapi import FastAPI, HTTPException, Query

from .market import MOCK_NOTICE, MockMarketData, UnknownSymbol


def create_mock_findata_app(source: MockMarketData | None = None) -> FastAPI:
    data = source or MockMarketData()
    app = FastAPI(title="InvstBot mock findata", version="1", description=MOCK_NOTICE)

    @app.get("/health")
    async def health() -> dict:
        return {"ok": True, "source": "mock"}

    @app.get("/v1/instruments")
    async def instruments(q: str = "", limit: int = Query(10, ge=1, le=50)) -> dict:
        return {"items": await data.search(q, limit)}

    @app.get("/v1/quotes/{symbol}")
    async def quote(symbol: str) -> dict:
        try:
            return await data.quote(symbol)
        except UnknownSymbol as exc:
            raise HTTPException(404, str(exc)) from None

    @app.get("/v1/history/{symbol}")
    async def history(symbol: str, days: int = Query(30, ge=2, le=250)) -> dict:
        try:
            return {"items": await data.history(symbol, days)}
        except UnknownSymbol as exc:
            raise HTTPException(404, str(exc)) from None

    return app


app = create_mock_findata_app()
