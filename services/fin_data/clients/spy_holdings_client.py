"""SPY holdings client used as a free S&P 500 constituent proxy."""

from __future__ import annotations

import asyncio
import copy
import io
import math
import re
import time
from datetime import date, datetime, timezone
from html import unescape
from typing import Any
from urllib.parse import urljoin

import httpx

from clients.yahoo_finance_client import fetch_quote

SPY_PRODUCT_PAGE_URL = "https://www.ssga.com/us/en/intermediary/etfs/spdr-sp-500-etf-trust-spy"
SPY_HOLDINGS_URL = (
    "https://www.ssga.com/us/en/intermediary/library-content/product-fund-docs/etfs/us/"
    "performance-data/holdings-daily-us-en-spy.xlsx"
)
SPY_HOLDINGS_FALLBACK_URL = "https://www.ssga.com/library-content/products/fund-data/etfs/us/holdings-daily-us-en-spy.xlsx"

SPY_HOLDINGS_TTL_SEC = 24 * 60 * 60
SPY_MA200_TTL_SEC = 6 * 60 * 60

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,text/html,*/*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": SPY_PRODUCT_PAGE_URL,
}

_HOLDINGS_CACHE: tuple[float, dict[str, Any]] | None = None
_MA200_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


def _generated_at() -> str:
    # 对外 generated_at：UTC 时间戳（美股持仓源按 UTC 日）
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _clone(payload: dict[str, Any]) -> dict[str, Any]:
    return copy.deepcopy(payload)


def _as_float(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, str):
        value = value.strip().replace(",", "").replace("%", "")
        if not value or value in {"-", "--", "N/A"}:
            return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(out):
        return None
    return out


def _as_int(value: Any) -> int | None:
    number = _as_float(value)
    if number is None:
        return None
    return int(round(number))


def _round(value: float | None, digits: int = 6) -> float | None:
    if value is None or not math.isfinite(value):
        return None
    return round(float(value), digits)


def _normalise_header(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value or "").strip().lower())


def _parse_date(value: Any) -> str | None:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value or "").strip()
    if not text:
        return None
    text = re.sub(r"^as\s+of\s+", "", text, flags=re.I).strip()
    for fmt in ("%d-%b-%Y", "%d %b %Y", "%d %B %Y", "%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return text[:10] if re.match(r"\d{4}-\d{2}-\d{2}", text) else None


def _is_equity_ticker(ticker: str) -> bool:
    value = (ticker or "").strip().upper()
    if not value or value in {"-", "USD", "CASH", "CASH_USD"}:
        return False
    if not re.match(r"^[A-Z][A-Z0-9./-]{0,12}$", value):
        return False
    return any(ch.isalpha() for ch in value)


def _is_non_cash_holding(name: str, ticker: str) -> bool:
    ticker_value = (ticker or "").strip().upper()
    name_value = (name or "").strip().upper()
    if not ticker_value or ticker_value in {"-", "USD", "CASH", "CASH_USD"}:
        return False
    if "US DOLLAR" in name_value or name_value == "CASH":
        return False
    return True


def _yahoo_symbol(ticker: str) -> str:
    return ticker.strip().upper().replace(".", "-")


def _discover_holding_urls(product_html: str) -> list[str]:
    urls: list[str] = []
    for match in re.finditer(r'href=["\']([^"\']*holdings-daily-us-en-spy\.xlsx[^"\']*)["\']', product_html, re.I):
        url = urljoin("https://www.ssga.com", unescape(match.group(1)))
        if url not in urls:
            urls.append(url)
    return urls


async def _download_bytes(url: str, *, timeout: float) -> bytes:
    async with httpx.AsyncClient(headers=_HEADERS, follow_redirects=True, timeout=timeout) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        return resp.content


async def _candidate_urls(timeout: float) -> list[str]:
    urls = [SPY_HOLDINGS_FALLBACK_URL, SPY_HOLDINGS_URL]
    try:
        html = (await _download_bytes(SPY_PRODUCT_PAGE_URL, timeout=timeout)).decode("utf-8", errors="ignore")
        for discovered in _discover_holding_urls(html):
            if discovered not in urls:
                urls.insert(0, discovered)
    except Exception:
        pass
    return urls


def _parse_spy_holdings_xlsx(content: bytes, *, source_url: str) -> dict[str, Any]:
    try:
        import openpyxl
    except ImportError as exc:
        raise RuntimeError("openpyxl is required to parse SPY holdings xlsx") from exc

    workbook = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    sheet = workbook.active

    holdings_date = None
    header_idx = None
    header_map: dict[str, int] = {}
    rows = list(sheet.iter_rows(values_only=True))

    for row in rows[:12]:
        for cell in row:
            parsed = _parse_date(cell)
            if parsed:
                holdings_date = parsed
                break
        if holdings_date:
            break

    for idx, row in enumerate(rows):
        names = [_normalise_header(cell) for cell in row]
        if "ticker" in names and ("weight" in names or "weightpct" in names):
            header_idx = idx
            header_map = {name: col_idx for col_idx, name in enumerate(names) if name}
            break

    if header_idx is None:
        raise ValueError("SPY holdings header row not found")

    def col(*names: str) -> int | None:
        for name in names:
            idx = header_map.get(_normalise_header(name))
            if idx is not None:
                return idx
        return None

    name_col = col("Name")
    ticker_col = col("Ticker")
    weight_col = col("Weight")
    shares_col = col("Shares Held", "Shares")
    price_col = col("Price", "Market Price", "Local Price")

    if name_col is None or ticker_col is None or weight_col is None:
        raise ValueError("SPY holdings missing Name/Ticker/Weight columns")

    stocks: list[dict[str, Any]] = []
    for row in rows[header_idx + 1 :]:
        ticker = str(row[ticker_col] or "").strip().upper() if ticker_col < len(row) else ""
        name = str(row[name_col] or "").strip() if name_col < len(row) else ""
        if not _is_non_cash_holding(name, ticker):
            continue
        weight = _as_float(row[weight_col] if weight_col < len(row) else None)
        if weight is None:
            continue
        shares = _as_int(row[shares_col] if shares_col is not None and shares_col < len(row) else None)
        price = _as_float(row[price_col] if price_col is not None and price_col < len(row) else None)
        stocks.append(
            {
                "ticker": ticker,
                "name": name,
                "weight": _round(weight, 6),
                "shares": shares,
                "price": _round(price, 4),
            }
        )

    stocks.sort(key=lambda item: item.get("weight") or 0.0, reverse=True)
    return {
        "success": True,
        "date": holdings_date,
        "total_holdings": len(stocks),
        "stocks": stocks,
        "source": "spy_etf",
        "source_url": source_url,
        "generated_at": _generated_at(),
    }


async def fetch_spy_holdings() -> dict[str, Any]:
    """Return latest SPY ETF holdings from State Street's daily xlsx file."""
    global _HOLDINGS_CACHE

    now = time.time()
    if _HOLDINGS_CACHE and now - _HOLDINGS_CACHE[0] < SPY_HOLDINGS_TTL_SEC:
        payload = _clone(_HOLDINGS_CACHE[1])
        payload["_cached"] = True
        payload["_cache_age_s"] = round(now - _HOLDINGS_CACHE[0], 2)
        return payload

    errors: list[str] = []
    for url in await _candidate_urls(timeout=10.0):
        try:
            content = await _download_bytes(url, timeout=20.0)
            if not content.startswith(b"PK"):
                errors.append(f"{url}: not_xlsx")
                continue
            payload = _parse_spy_holdings_xlsx(content, source_url=url)
            _HOLDINGS_CACHE = (time.time(), _clone(payload))
            payload["_cached"] = False
            payload["_cache_age_s"] = 0.0
            return payload
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{url}: {type(exc).__name__}: {str(exc)[:160]}")

    if _HOLDINGS_CACHE:
        payload = _clone(_HOLDINGS_CACHE[1])
        payload["_cached"] = True
        payload["_stale"] = True
        payload["_note"] = "upstream failed; returning stale SPY holdings cache"
        return payload

    return {
        "success": False,
        "source": "spy_etf",
        "error": "spy_holdings_unavailable",
        "detail": errors,
        "generated_at": _generated_at(),
    }


def spy_components_to_width(spy_holdings: dict[str, Any], ma200_data: dict[str, dict[str, Any]]) -> float:
    """Calculate the share of SPY components trading above their 200-DMA."""
    stocks = spy_holdings.get("stocks") if isinstance(spy_holdings, dict) else None
    if not isinstance(stocks, list):
        return 0.0

    available = []
    for stock in stocks:
        if not isinstance(stock, dict):
            continue
        ticker = str(stock.get("ticker") or "").upper()
        row = ma200_data.get(ticker) if isinstance(ma200_data, dict) else None
        if not isinstance(row, dict):
            continue
        current_price = _as_float(row.get("current_price"))
        ma200 = _as_float(row.get("ma200"))
        if current_price is not None and ma200 is not None and ma200 > 0:
            available.append(current_price > ma200)

    if available:
        return sum(1 for item in available if item) / len(available)

    total = len([stock for stock in stocks if isinstance(stock, dict) and stock.get("ticker")])
    return min(1.0, max(0.0, total / 500.0)) if total else 0.0


async def _fetch_one_yahoo_ma200(
    ticker: str,
    *,
    timeout: float,
    max_attempts: int = 1,
    respect_throttle: bool = False,
    retry_429: bool = False,
) -> dict[str, Any] | None:
    now = time.time()
    cached = _MA200_CACHE.get(ticker)
    if cached and now - cached[0] < SPY_MA200_TTL_SEC:
        return _clone(cached[1])

    # One attempt, no 429 backoff. The caller's timeout is the whole budget for
    # this symbol; fetch_quote must not stack retries past it.
    payload = await fetch_quote(
        _yahoo_symbol(ticker),
        range="1y",
        interval="1d",
        market="US",
        timeout=timeout,
        max_attempts=max_attempts,
        respect_throttle=respect_throttle,
        retry_429=retry_429,
    )
    if not payload.get("success"):
        return None
    history = payload.get("history")
    if not isinstance(history, list):
        return None
    closes = [_as_float(row.get("close")) for row in history if isinstance(row, dict)]
    closes = [value for value in closes if value is not None and value > 0]
    if len(closes) < 200:
        return None
    current_price = _as_float(payload.get("price")) or closes[-1]
    ma200 = sum(closes[-200:]) / 200.0
    result = {
        "ticker": ticker,
        "current_price": _round(current_price, 4),
        "ma200": _round(ma200, 4),
        "latest_close_date": str(history[-1].get("date") or "")[:10] if isinstance(history[-1], dict) else None,
        "source": "yahoo_finance",
    }
    _MA200_CACHE[ticker] = (time.time(), _clone(result))
    return result


async def fetch_spy_ma200_data(
    spy_holdings: dict[str, Any],
    *,
    limit: int = 50,
    concurrency: int = 8,
    timeout: float = 8.0,
    budget_sec: float | None = None,
    max_attempts: int = 1,
    respect_throttle: bool = False,
    retry_429: bool = False,
    progress: bool = False,
    stats: dict[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Fetch MA200 data for the highest-weight holdings via Yahoo Finance.

    `timeout` is the per-symbol cap and is enforced with asyncio.wait_for.
    `budget_sec` is the wall-clock cap for the whole batch. Past the budget,
    remaining symbols are skipped and whatever has already succeeded is returned.
    """
    stocks = spy_holdings.get("stocks") if isinstance(spy_holdings, dict) else []
    if not isinstance(stocks, list):
        return {}

    tickers = []
    for stock in stocks:
        if not isinstance(stock, dict):
            continue
        ticker = str(stock.get("ticker") or "").strip().upper()
        if _is_equity_ticker(ticker):
            tickers.append(ticker)
        if len(tickers) >= limit:
            break

    started = time.monotonic()
    deadline = None if budget_sec is None else started + max(0.0, float(budget_sec))
    stats_out: dict[str, Any] = {
        "requested": len(tickers),
        "fetched": 0,
        "miss": 0,
        "timeout": 0,
        "skipped": 0,
        "budget_exhausted": False,
    }
    results: dict[str, dict[str, Any]] = {}
    lock = asyncio.Lock()
    done = {"n": 0}
    queue: asyncio.Queue[str] = asyncio.Queue()
    for ticker in tickers:
        queue.put_nowait(ticker)

    async def _note(ticker: str, status: str, elapsed: float) -> None:
        async with lock:
            done["n"] += 1
            n = done["n"]
            if status == "ok":
                stats_out["fetched"] += 1
            elif status == "timeout":
                stats_out["timeout"] += 1
            elif status == "skipped":
                stats_out["skipped"] += 1
                stats_out["budget_exhausted"] = True
            else:
                stats_out["miss"] += 1
        if progress and status != "skipped":
            left = "inf" if deadline is None else f"{max(0.0, deadline - time.monotonic()):.1f}"
            print(
                f"[us-breadth] yahoo {n}/{len(tickers)} {ticker} {status} "
                f"elapsed={elapsed:.1f}s budget_left={left}s",
                flush=True,
            )

    async def worker() -> None:
        while True:
            if deadline is not None and time.monotonic() >= deadline:
                return
            try:
                ticker = queue.get_nowait()
            except asyncio.QueueEmpty:
                return
            left = None if deadline is None else deadline - time.monotonic()
            if left is not None and left < 0.4:
                await _note(ticker, "skipped", 0.0)
                continue
            per_timeout = float(timeout) if left is None else min(float(timeout), left)
            t0 = time.monotonic()
            row = None
            status = "miss"
            try:
                row = await asyncio.wait_for(
                    _fetch_one_yahoo_ma200(
                        ticker,
                        timeout=per_timeout,
                        max_attempts=max_attempts,
                        respect_throttle=respect_throttle,
                        retry_429=retry_429,
                    ),
                    timeout=per_timeout + 0.25,
                )
                status = "ok" if row else "miss"
            except (asyncio.TimeoutError, TimeoutError):
                status = "timeout"
                row = None
            except Exception:
                status = "miss"
                row = None
            if row is not None:
                async with lock:
                    results[ticker] = row
            await _note(ticker, status, time.monotonic() - t0)

    worker_count = max(1, min(int(concurrency or 1), len(tickers) or 1))
    if tickers:
        await asyncio.gather(*(worker() for _ in range(worker_count)))
    while True:
        try:
            queue.get_nowait()
        except asyncio.QueueEmpty:
            break
        stats_out["skipped"] += 1
        stats_out["budget_exhausted"] = True
    if stats is not None:
        stats.update(stats_out)
    if progress:
        print(
            "[us-breadth] yahoo done "
            f"fetched={stats_out['fetched']} timeout={stats_out['timeout']} "
            f"miss={stats_out['miss']} skipped={stats_out['skipped']} "
            f"budget_exhausted={stats_out['budget_exhausted']}",
            flush=True,
        )
    return results


__all__ = [
    "SPY_HOLDINGS_URL",
    "fetch_spy_holdings",
    "fetch_spy_ma200_data",
    "spy_components_to_width",
]
