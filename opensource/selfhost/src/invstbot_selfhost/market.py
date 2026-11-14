"""Market data sources. The self-hosted stack ships only fictional mock data.

``MarketData`` is the seam for real data: implement it, or serve the same
HTTP contract as :mod:`invstbot_selfhost.mock_findata` and point
``INVSTBOT_FINDATA_URL`` at it.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import math
import random
from dataclasses import dataclass
from typing import Any, Protocol

MOCK_NOTICE = "Mock data for demonstration only. Not real market data."


class UnknownSymbol(LookupError):
    pass


class MarketData(Protocol):
    async def search(self, query: str, limit: int = 10) -> list[dict[str, Any]]: ...

    async def quote(self, symbol: str) -> dict[str, Any]: ...

    async def history(self, symbol: str, days: int = 30) -> list[dict[str, Any]]: ...


@dataclass(frozen=True)
class Instrument:
    symbol: str
    name: str
    kind: str
    currency: str
    base_price: float
    volatility: float


# Fictional instruments. Names and tickers are invented on purpose.
UNIVERSE: tuple[Instrument, ...] = (
    Instrument("ACME.US", "Acme Robotics", "stock", "USD", 182.0, 0.021),
    Instrument("NOVA.US", "Nova Semiconductor", "stock", "USD", 96.5, 0.028),
    Instrument("HUAX.SH", "华夏示例科技", "stock", "CNY", 23.4, 0.024),
    Instrument("JINL.SZ", "金岭示例消费", "stock", "CNY", 61.2, 0.017),
    Instrument("GOLD.ETF", "黄金示例 ETF", "etf", "CNY", 5.32, 0.009),
    Instrument("BOND10.CN", "十年期国债示例指数", "index", "CNY", 101.8, 0.002),
    Instrument("CSI.DEMO", "示例宽基指数", "index", "CNY", 3890.0, 0.011),
    Instrument("FUND01.OF", "示例均衡混合基金", "fund", "CNY", 1.468, 0.008),
)
_BY_SYMBOL = {item.symbol: item for item in UNIVERSE}


def normalize_symbol(symbol: str) -> str:
    return str(symbol or "").strip().upper()


def _series(item: Instrument, end: dt.date, days: int) -> list[tuple[dt.date, float]]:
    """Deterministic random walk: same symbol and date always give the same price."""

    seed = int(hashlib.sha256(item.symbol.encode()).hexdigest()[:12], 16)
    epoch = dt.date(2024, 1, 1)
    total = (end - epoch).days + 1
    rng = random.Random(seed)
    price = item.base_price
    points: list[tuple[dt.date, float]] = []
    for offset in range(total):
        drift = 0.0002 + 0.002 * math.sin(offset / 37.0)
        price = max(price * (1 + drift + rng.gauss(0, item.volatility)), item.base_price * 0.2)
        day = epoch + dt.timedelta(days=offset)
        if offset >= total - days:
            points.append((day, round(price, 3 if price < 10 else 2)))
    return points


class MockMarketData:
    def __init__(self, today: dt.date | None = None) -> None:
        self._today = today

    def _date(self) -> dt.date:
        return self._today or dt.date.today()

    def _get(self, symbol: str) -> Instrument:
        item = _BY_SYMBOL.get(normalize_symbol(symbol))
        if item is None:
            raise UnknownSymbol(f"unknown symbol: {symbol}")
        return item

    async def search(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        needle = str(query or "").strip().lower()
        matches = [
            item for item in UNIVERSE
            if not needle or needle in item.symbol.lower() or needle in item.name.lower()
        ]
        return [
            {"symbol": i.symbol, "name": i.name, "kind": i.kind, "currency": i.currency, "source": "mock"}
            for i in matches[: max(1, min(limit, 50))]
        ]

    async def quote(self, symbol: str) -> dict[str, Any]:
        item = self._get(symbol)
        (_, prev), (day, last) = _series(item, self._date(), 2)
        return {
            "symbol": item.symbol,
            "name": item.name,
            "currency": item.currency,
            "price": last,
            "prev_close": prev,
            "change_pct": round((last / prev - 1) * 100, 2),
            "as_of": day.isoformat(),
            "source": "mock",
            "notice": MOCK_NOTICE,
        }

    async def history(self, symbol: str, days: int = 30) -> list[dict[str, Any]]:
        item = self._get(symbol)
        days = max(2, min(int(days), 250))
        return [{"date": d.isoformat(), "close": c} for d, c in _series(item, self._date(), days)]


class HttpMarketData:
    """Client for any service that implements the mock-findata HTTP contract."""

    def __init__(self, base_url: str, *, client: Any = None, timeout_sec: float = 10.0) -> None:
        import httpx

        self._base = base_url.rstrip("/")
        self._client = client or httpx.AsyncClient(timeout=timeout_sec)

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        response = await self._client.get(f"{self._base}{path}", params=params)
        if response.status_code == 404:
            raise UnknownSymbol(response.json().get("detail") or "unknown symbol")
        response.raise_for_status()
        return response.json()

    async def search(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        return (await self._get("/v1/instruments", {"q": query, "limit": limit}))["items"]

    async def quote(self, symbol: str) -> dict[str, Any]:
        return await self._get(f"/v1/quotes/{normalize_symbol(symbol)}")

    async def history(self, symbol: str, days: int = 30) -> list[dict[str, Any]]:
        return (await self._get(f"/v1/history/{normalize_symbol(symbol)}", {"days": days}))["items"]
