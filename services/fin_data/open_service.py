"""Dedicated read-only open-data service, independent of crawlers and legacy UI.

Run: uvicorn open_service:create_app --factory --host 0.0.0.0 --port 8002
All DDL and all provider access belong to separately deployed collection workers.
"""
from __future__ import annotations

import asyncio
import importlib
import os
import secrets

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

MODULES = (
    "open_data_routes", "open_search_routes", "open_etf_directory_routes", "open_calendar_routes", "open_financial_routes", "open_fundamental_routes",
    "open_product_routes", "open_economy_routes", "open_fund_market_routes", "open_text_product_routes",
    "open_market_product_routes", "open_cb_product_routes", "open_supplementary_routes", "open_readiness_routes",
    "open_remaining_macro_routes",
    "open_remaining_text_routes",
    "open_tail_routes",
    "open_research_product_routes",
    "open_market_disclosure_routes",
    "open_chain_native_routes",
    "open_market_consensus_routes",
    "open_market_aggregate_routes",
    "open_hk_margin_routes",
    "open_stock_signals_routes",
    "open_cls_market_routes",
    "tushare_us_routes",
    "tushare_hk_routes",
)


def create_app(*, token=None):
    token = token if token is not None else os.environ.get("FIN_DATA_TOKEN", "")
    if len(token) < 32:
        raise ValueError("FIN_DATA_TOKEN must contain at least 32 characters")
    app = FastAPI(title="fin-data private open-data source", docs_url=None, redoc_url=None, openapi_url=None)
    capacity = int(os.environ.get('FIN_DATA_OPEN_MAX_INFLIGHT', '4'))
    if not 1 <= capacity <= 16:
        raise ValueError('FIN_DATA_OPEN_MAX_INFLIGHT must be within 1..16')
    semaphore = asyncio.Semaphore(capacity)

    @app.middleware("http")
    async def security(request: Request, call_next):
        if not secrets.compare_digest(request.headers.get("X-Fin-Data-Token", ""), token):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        if request.method != "GET":
            return JSONResponse({"error": "read_only_service"}, status_code=405)
        if len(request.scope.get("query_string", b"")) > 64000:
            return JSONResponse({"error": "query_too_large"}, status_code=413)
        try:
            async with asyncio.timeout(30):
                async with semaphore:
                    response = await call_next(request)
        except TimeoutError:
            return JSONResponse({"error": "source_timeout"}, status_code=503)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.get("/health")
    def health():
        return {"service": "fin-data-open-data", "status": "ok"}

    for name in MODULES:
        app.include_router(importlib.import_module("routes." + name).router)
    return app
