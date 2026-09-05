"""XTick retirement semantics at composite consumers."""

from __future__ import annotations

import asyncio
import importlib
from unittest.mock import AsyncMock


def test_hk_quote_5d_reads_only_local_daily(monkeypatch):
    hk_stock_dossier = importlib.import_module("composite_routes.hk_stock_dossier")

    fetch = AsyncMock(
        return_value={
            "source": "market_daily_kline",
            "data_as_of": "2026-09-04",
            "rows": [
                {
                    "trade_date": "2026-09-04",
                    "close": 610.0,
                    "pct_chg": 1.25,
                    "amount": 123.0,
                }
            ],
        }
    )
    monkeypatch.setattr(hk_stock_dossier, "fetch_json", fetch)

    payload = asyncio.run(hk_stock_dossier._fetch_quote_5d("00700.HK"))

    fetch.assert_awaited_once_with(
        "/api/v1/xtick/kline-local",
        {"symbol": "00700.HK", "period": "1d", "limit": 5},
    )
    assert payload["available"] is True
    assert payload["data_as_of"] == "2026-09-04"
    assert payload["_source"] == "market_daily_kline (本地近 5 日)"


def test_market_breadth_propagates_stale_metadata(monkeypatch):
    market_dossier = importlib.import_module("composite_routes.market_dossier")

    monkeypatch.setattr(
        market_dossier,
        "fetch_json",
        AsyncMock(
            return_value={
                "found": True,
                "trade_date": "2026-09-04",
                "up": 100,
                "down": 50,
                "fair": 10,
                "data_as_of": "2026-09-04",
                "stale": True,
                "collection_stopped_on": "2026-09-04",
                "note": "stopped",
            }
        ),
    )

    payload = asyncio.run(market_dossier._fetch_breadth())

    assert payload["available"] is True
    assert payload["stale"] is True
    assert payload["data_as_of"] == "2026-09-04"
    assert payload["collection_stopped_on"] == "2026-09-04"


def test_shareholders_propagates_stale_metadata(monkeypatch):
    stock_dossier = importlib.import_module("composite_routes.stock_dossier")

    monkeypatch.setattr(
        stock_dossier,
        "fetch_json",
        AsyncMock(
            return_value={
                "symbol": "600519",
                "shareholder_count": [{"report_date": "2026-06-30", "holder": 1}],
                "top_holder": [],
                "top_flow_holder": [],
                "share_capital": [],
                "data_as_of": "2026-08-20",
                "collection_stopped_on": "2026-09-04",
                "note": "stopped",
            }
        ),
    )

    payload = asyncio.run(stock_dossier._fetch_shareholders("600519"))

    assert payload["available"] is True
    assert payload["stale"] is True
    assert payload["data_as_of"] == "2026-08-20"
    assert payload["collection_stopped_on"] == "2026-09-04"
