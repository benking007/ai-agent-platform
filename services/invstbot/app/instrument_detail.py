"""Authenticated, read-only instrument pages. No raw upstream errors or credentials leave here.

Quotes, daily history and disclosed research have independent latency/failure budgets.
A-share daily facts use the product window; public-fund NAV uses iFund HTTP only.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query

from .asset_identity import AssetIdentity, resolve_asset_identity
from .auth import get_current_user
from .db import get_conn
from .market_time import (
    BEIJING_TZ,
    market_timezone_name,
    market_today,
    normalize_quote_as_of,
    session_day as market_session_day,
)
from .proxy import _proxy_get
from .tasksdk.ifund_client import IfundClient
from .time_semantics import UTC

router = APIRouter(
    prefix="/api/instruments",
    tags=["instrument-detail"],
    dependencies=[Depends(get_current_user)],
)
RANGES = {"1m": 31, "3m": 93, "6m": 186, "1y": 366, "3y": 1096}
_CN_VENUE_MARKETS = {"SH": ("CN", "XSHG"), "SZ": ("CN", "XSHE"), "BJ": ("CN", "BSE")}
_FUND_RETURN_METRIC_KEYS = (
    "return_1m",
    "return_3m",
    "return_6m",
    "return_1y",
    "return_3y",
    "return_ytd",
    "max_drawdown_1y",
    "sharpe_1y",
    "volatility_1y",
)


def number(value):
    if value is None or isinstance(value, bool) or value == "":
        return None
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def first(row, *keys):
    return next((row[k] for k in keys if row.get(k) is not None and row[k] != ""), None)


def obj(value):
    return (
        value
        if isinstance(value, dict)
        and not value.get("error")
        and value.get("available") is not False
        else {}
    )


def rows(payload):
    if isinstance(payload, list):
        return [r for r in payload if isinstance(r, dict)]
    if (
        not isinstance(payload, dict)
        or payload.get("error")
        or payload.get("success") is False
    ):
        return []
    for key in ("items", "points", "data", "rows", "holdings"):
        if isinstance(payload.get(key), list):
            return rows(payload[key])
        if isinstance(payload.get(key), dict):
            return rows(payload[key])
    return []


def iso_date(value):
    text = str(value or "").strip()
    if re.fullmatch(r"\d{8}", text):
        text = f"{text[:4]}-{text[4:6]}-{text[6:]}"
    try:
        return date.fromisoformat(text[:10]).isoformat()
    except ValueError:
        return None


def positive(value):
    result = number(value)
    return result if result is not None and result > 0 else None


def session_day(stamp, market):
    """Exchange session date locked strictly to the market's exchange timezone."""
    return market_session_day(stamp, market, naive_tz=BEIJING_TZ)


def history_points(
    payload, *, value_keys=("close",), date_keys=("trade_date", "date", "nav_date")
):
    points = {}
    for row in rows(payload):
        day = iso_date(first(row, *date_keys))
        close = positive(first(row, *value_keys))
        if not day or close is None:
            continue
        point = {"date": day, "value": close}
        open_ = positive(first(row, "open"))
        high = positive(first(row, "high"))
        low = positive(first(row, "low"))
        if open_ is not None or high is not None or low is not None:
            open_ = open_ if open_ is not None else close
            high = max(high if high is not None else close, open_, close)
            low = min(low if low is not None else close, open_, close)
            point.update({"open": open_, "high": high, "low": low, "close": close})
        points[day] = point
    return [points[key] for key in sorted(points)]


def candle_series(points):
    if len(points) < 2:
        return False
    rich = [
        point
        for point in points
        if positive(point.get("open"))
        and positive(point.get("high"))
        and positive(point.get("low"))
    ]
    return len(rich) >= max(2, int(len(points) * 0.8))


def merge_live_candle(points, quote, market, start):
    """Fold the realtime OHLC into the session bar. Daily mirrors omit the open session."""
    by_day = {}
    for point in points or []:
        if not isinstance(point, dict):
            continue
        point_day = iso_date(point.get("date"))
        if point_day:
            by_day[point_day] = {**point, "date": point_day}
    ordered = [by_day[key] for key in sorted(by_day)]
    last = positive((quote or {}).get("price"))
    if not quote or not quote.get("available") or last is None:
        return ordered, None
    day = session_day(quote.get("as_of"), market)
    if not day or day < start:
        return ordered, None
    open_ = positive(quote.get("open")) or last
    high = positive(quote.get("high")) or max(open_, last)
    low = positive(quote.get("low")) or min(open_, last)
    high = max(high, open_, last)
    low = min(low, open_, last)
    candle = {
        "date": day,
        "value": last,
        "open": open_,
        "high": high,
        "low": low,
        "close": last,
        "live": True,
    }
    if not ordered or day > ordered[-1]["date"]:
        return [*ordered, candle], quote.get("as_of")
    if ordered[-1]["date"] != day:
        return ordered, None
    previous = ordered[-1]
    previous_open = positive(previous.get("open")) or open_
    previous_high = positive(previous.get("high")) or last
    previous_low = positive(previous.get("low")) or last
    merged = {
        **previous,
        "value": last,
        "close": last,
        "open": previous_open,
        "high": max(previous_high, high, last),
        "low": min(previous_low, low, last),
        "live": True,
    }
    return [*ordered[:-1], merged], quote.get("as_of")


def identity(
    symbol: str = Query(..., min_length=1, max_length=32),
    type: Literal["stock", "hk", "us", "fund", "etf", "metal"] = "stock",
    market: str = Query("", max_length=12),
    exchange: str = Query("", max_length=12),
):
    symbol = symbol.strip().upper()
    if not re.fullmatch(r"[A-Z0-9.\-:]{1,32}", symbol):
        raise HTTPException(422, "invalid_instrument")
    # SGE identities are explicit; never reinterpret spot as futures or overseas gold.
    if type == "metal" and symbol in {"AU9999", "AU99.99", "AUTD"}:
        return AssetIdentity(
            "CN",
            "SGE",
            "metal",
            "spot",
            "AU9999" if symbol != "AUTD" else symbol,
            "sge-detail",
            "explicit",
        )
    kind = (
        "metal"
        if type == "metal"
        else "fund" if type == "fund" else "etf" if type == "etf" else "equity"
    )
    raw_market = market.strip().upper()
    exchange_hint = exchange.strip().upper() or None
    if type in {"hk", "us"}:
        market_hint = {"hk": "HK", "us": "US"}[type]
    elif raw_market in _CN_VENUE_MARKETS:
        market_hint, default_exchange = _CN_VENUE_MARKETS[raw_market]
        if not exchange_hint:
            exchange_hint = default_exchange
    else:
        market_hint = raw_market or None
    resolution = resolve_asset_identity(
        symbol,
        market=market_hint,
        exchange=exchange_hint,
        asset_kind=kind,
    )
    if not resolution.resolved:
        raise HTTPException(422, "ambiguous_or_unsupported_instrument")
    asset = resolution.identity
    if asset.asset_kind == "metal" and asset.normalized_code != "XAUUSD":
        raise HTTPException(422, "unsupported_metal")
    return asset


def subject(asset):
    fund = asset.asset_kind in {"fund", "etf"}
    return {
        **asset.as_dict(),
        "symbol": asset.normalized_code,
        "category": (
            "gold" if asset.asset_kind == "metal" else "fund" if fund else "stock"
        ),
        "currency": (
            "USD"
            if asset.market in {"US", "GLOBAL"}
            else "HKD" if asset.market == "HK" else "CNY"
        ),
        "market_timezone": market_timezone_name(
            asset.market, asset_kind=asset.asset_kind, symbol=asset.normalized_code
        ),
    }


async def read(path, params=None, *, ifund=False, timeout=18):
    try:
        if ifund:

            def get_fund():
                return IfundClient(timeout=8).get(path, params)

            payload = await asyncio.wait_for(
                asyncio.to_thread(get_fund), timeout=timeout
            )
        else:
            payload = await asyncio.wait_for(
                _proxy_get(
                    path, params or {}, timeout=timeout, allow_fin_data=False
                ),
                timeout=timeout + 1,
            )
        if not isinstance(payload, (dict, list)) or (
            isinstance(payload, dict)
            and (payload.get("error") or payload.get("success") is False)
        ):
            return {}, {
                "source": "iFund" if ifund else path,
                "code": "unavailable",
                "retryable": True,
            }
        return payload, None
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        # _proxy_get wraps 503 in 502; keep the original status without exposing its body.
        detail = getattr(exc, "detail", None)
        status = (
            detail.get("upstream_status")
            if isinstance(detail, dict)
            else getattr(exc, "status_code", None)
        )
        return {}, {
            "source": "iFund" if ifund else path,
            "code": "unavailable",
            "status": status,
            "retryable": status != 404,
        }


def metric(
    key, value, unit="", *, period=None, source="", as_of=None, currency=None, **extra
):
    value = number(value)
    return {
        "key": key,
        "value": value,
        "unit": unit,
        "period": period,
        "as_of": as_of,
        "source": source,
        "currency": currency,
        "available": value is not None,
        "missing_reason": None if value is not None else "not_disclosed",
        **extra,
    }


def quote_row(row, asset, source, *, nav=False):
    raw_price = (
        first(row, "unit_nav", "nav")
        if nav
        else first(row, "last", "price", "current_price", "close")
    )
    raw_prev = first(row, "prev_close", "pre_close", "last_close")
    price = number(raw_price)
    prev = number(raw_prev)
    change = number(
        first(
            row,
            "change_percent",
            "change_pct",
            "change_pct_of_day",
            "pct_change",
            "pct_chg",
        )
    )
    if change is None:
        price_dec = _as_decimal(raw_price)
        prev_dec = _as_decimal(raw_prev)
        if price_dec is not None and prev_dec is not None and prev_dec > 0:
            change = float((price_dec / prev_dec - Decimal(1)) * Decimal(100))
    as_of = None
    if nav:
        raw_nav = first(row, "nav_date", "date", "trade_date", "as_of", "updated_at")
        as_of = normalize_quote_as_of(raw_nav, naive_tz=UTC) if raw_nav else None
    else:
        # 带时区（如开放库 UTC .000000Z）按原时区解析转北京时间；
        # 仅当无时区后缀时，行情类时间按北京时间解释，服务端 updated_at/fetched_at 按 UTC 解释。
        market_stamp = first(
            row,
            "as_of",
            "source_time",
            "quote_time",
            "time",
            "datetime",
            "collected_at",
            "trade_time",
        )
        if market_stamp:
            as_of = normalize_quote_as_of(market_stamp, naive_tz=BEIJING_TZ)
        elif row.get("update_time"):
            as_of = normalize_quote_as_of(
                row.get("update_time"),
                naive_tz=BEIJING_TZ,
                date_hint=row.get("date"),
            )
        else:
            server_stamp = first(row, "updated_at", "fetched_at", "_fetched_at")
            if server_stamp:
                as_of = normalize_quote_as_of(server_stamp, naive_tz=UTC)
            else:
                raw_day = first(row, "date", "trade_date")
                as_of = normalize_quote_as_of(raw_day, naive_tz=BEIJING_TZ) if raw_day else None
    return {
        "price": price,
        "change_pct": change,
        "prev_close": prev,
        "acc_nav": number(first(row, "accum_nav", "acc_nav")) if nav else None,
        "open": number(first(row, "open", "open_price")),
        "high": number(first(row, "high", "high_price")),
        "low": number(first(row, "low", "low_price")),
        "volume": number(first(row, "volume", "vol")),
        "amount": number(row.get("amount")),
        "as_of": as_of,
        "market_timezone": market_timezone_name(
            asset.market, asset_kind=asset.asset_kind, symbol=asset.normalized_code
        ),
        "source": source,
        "name": first(row, "name", "longname"),
        "available": price is not None,
        "currency": subject(asset)["currency"],
        "unit": (
            "nav"
            if nav
            else (
                "USD/oz"
                if asset.market == "GLOBAL"
                else "CNY/g" if asset.asset_kind == "metal" else ""
            )
        ),
        "delay_minutes": 15 if asset.market == "HK" else None,
    }


def otc(asset):
    return asset.asset_kind == "fund" and asset.listing_type == "off_exchange"


def _us_history_is_index(asset) -> bool:
    from .quotes import is_us_index_symbol

    return is_us_index_symbol(asset.output("ts_code") or "") or is_us_index_symbol(
        asset.normalized_code or ""
    )


def _equity_quote_request(symbol: str) -> tuple[str, dict]:
    """能对上开放库的现价走对应旧路径，由代理改读开放库。外汇不读。"""
    from .open_cutover import _realtime_target, bse_old_ts_code, no_realtime_symbol
    from .open_financedb import OpenFinanceDbClient
    from .quotes import (
        _bse_n_code,
        _is_fx_quote_symbol,
        _is_us_quote_symbol,
        global_index_code,
        is_us_index_symbol,
    )

    text = (symbol or "").strip()
    if text and _is_fx_quote_symbol(text):
        return "", {}
    # B 股和国债逆回购不打实时。五档盘口和港股买一卖一留空，不为它们读 fin-data。
    if text and no_realtime_symbol(text):
        return "", {}
    old = bse_old_ts_code(text) if text else None
    if old:
        mapped = _bse_n_code(OpenFinanceDbClient(), old)
        if not mapped:
            return "", {}
        return "/api/v1/aspd/quote/realtime", {"symbols": mapped}
    named = global_index_code(text) if text else None
    if named:
        # 盘中由 rt_global_idx 处理。这里只给日线，NDX 不换成 IXIC。
        return "/api/v1/findata/index/quote/global", {"ts_code": named, "limit": 1}
    if text and _is_us_quote_symbol(text) and is_us_index_symbol(text):
        return "", {}
    if text and _is_us_quote_symbol(text):
        return "/api/v1/findata/us/quote/daily", {"ts_code": text[2:], "limit": 1}
    target = _realtime_target(text) if text else None
    paths = {
        "rt_hk_k": "/api/v1/findata/hk/quote/realtime",
        "rt_etf_k": "/api/v1/findata/etf/realtime",
        "rt_k": "/api/v1/aspd/quote/realtime",
        "rt_idx_k": "/api/v1/findata/index/quote/realtime",
    }
    if target and target[0] in paths:
        return paths[target[0]], {"symbols": target[1]}
    # 对不上开放实时表的代码留空。B 股、逆回购和板块指数也不打 fin-data 实时报价。
    return "", {}


def _decimal_text(value: Any) -> str | None:
    """JSON 数字字符串保持十进制，不经过 float。"""
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        if isinstance(value, float):
            if not math.isfinite(value):
                return None
            number = Decimal(str(value))
        else:
            number = Decimal(str(value).strip())
    except (InvalidOperation, TypeError, ValueError):
        return None
    if not number.is_finite():
        return None
    text = format(number, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _as_decimal(value: Any) -> Decimal | None:
    text = _decimal_text(value)
    if text is None:
        return None
    return Decimal(text)


def _scale_text(value: str | None, factor: Decimal, latest: Decimal) -> str | None:
    if value is None or latest == 0:
        return None
    return _decimal_text(Decimal(value) * factor / latest)


def _series_points(payload, value_keys=("close", "price", "value")):
    points = {}
    for row in rows(payload):
        day = iso_date(first(row, "trade_date", "date", "nav_date", "as_of"))
        if not day:
            continue
        value = None
        for key in value_keys:
            value = _decimal_text(row.get(key))
            if value is not None:
                break
        if value is None or Decimal(value) <= 0:
            continue
        points[day] = {
            "date": day,
            "value": value,
            "open": _decimal_text(row.get("open")),
            "high": _decimal_text(row.get("high")),
            "low": _decimal_text(row.get("low")),
        }
    return [points[day] for day in sorted(points)]


def _factor_map(payload, *, us: bool) -> dict[str, Decimal]:
    grouped: dict[str, set[str]] = {}
    for row in rows(payload):
        day = iso_date(first(row, "trade_date", "date"))
        factor = row.get("cum_adjfactor")
        if not day or factor in (None, ""):
            continue
        grouped.setdefault(day, set()).add(str(factor).strip())
    chosen: dict[str, Decimal] = {}
    for day, values in grouped.items():
        # 美股同一天出现多个不同因子时，这一天不画。
        if us and len(values) > 1:
            continue
        try:
            chosen[day] = Decimal(next(iter(values)))
        except InvalidOperation:
            continue
    return chosen


def _forward_adjust(points, factors: dict[str, Decimal]):
    """前复权价 = 价格 × 当天因子 ÷ 最新一天的因子。缺因子的日期不画。"""
    if not factors:
        return []
    latest = factors[max(factors)]
    if latest <= 0:
        return []
    adjusted = []
    for point in sorted(points, key=lambda item: str(item.get("date") or "")):
        factor = factors.get(point["date"])
        if factor is None or factor <= 0:
            continue
        adjusted.append(
            {
                "date": point["date"],
                "value": _scale_text(point.get("value"), factor, latest),
                "open": _scale_text(point.get("open"), factor, latest),
                "high": _scale_text(point.get("high"), factor, latest),
                "low": _scale_text(point.get("low"), factor, latest),
            }
        )
    return [point for point in adjusted if point.get("value")]


def _positive_share(sample: list[Decimal], current: Decimal | None) -> tuple[str | None, int]:
    kept = [item for item in sample if item > 0]
    if current is None or current <= 0 or not kept:
        return None, len(kept)
    rank = sum(1 for item in kept if item <= current)
    return _decimal_text(Decimal(rank) / Decimal(len(kept)) * Decimal(100)), len(kept)


def _risk_from_closes(closes: list[Decimal]) -> tuple[str | None, str | None]:
    """250 日波动率年化 252，最大回撤用前复权收盘。结果是百分数的十进制字符串。"""
    window = closes[-250:]
    if len(window) < 2:
        return None, None
    returns = []
    for prev, cur in zip(window, window[1:]):
        if prev == 0 or cur <= 0 or prev <= 0:
            continue
        returns.append((cur / prev).ln())
    vol = None
    if len(returns) >= 2:
        mean = sum(returns, Decimal(0)) / Decimal(len(returns))
        variance = sum((item - mean) ** 2 for item in returns) / Decimal(len(returns) - 1)
        vol = _decimal_text(variance.sqrt() * Decimal(252).sqrt() * Decimal(100))
    peak = window[0]
    drawdown = Decimal(0)
    for price in window:
        if price > peak:
            peak = price
        if peak > 0:
            drop = (peak - price) / peak * Decimal(100)
            if drop > drawdown:
                drawdown = drop
    return vol, _decimal_text(drawdown)


@router.get("/membership")
def instrument_membership(
    asset: AssetIdentity = Depends(identity), user: dict = Depends(get_current_user)
):
    # Existing watchlists are unique per account and symbol, not per selected group.
    with get_conn() as conn:
        row = conn.execute(
            "SELECT wi.id, wi.group_id, g.name AS group_name FROM watchlist_item wi "
            "LEFT JOIN watchlist_group g ON g.id=wi.group_id AND g.user_id=wi.user_id "
            "WHERE wi.user_id=? AND wi.symbol=? LIMIT 1",
            (user["id"], asset.normalized_code),
        ).fetchone()
    return {"item": dict(row) if row else None}


@router.get("/quote")
async def instrument_quote(asset: AssetIdentity = Depends(identity)):
    error = None
    if otc(asset):
        payload, error = await read(
            f"/api/fund/{asset.normalized_code}/nav", {"limit": 2}, ifund=True
        )
        history = sorted(
            rows(payload),
            key=lambda r: str(first(r, "nav_date", "date", "trade_date") or ""),
            reverse=True,
        )
        row = dict(history[0]) if history else {}
        row["prev_close"] = (
            first(history[1], "unit_nav", "nav") if len(history) > 1 else None
        )
        row["nav_date"] = first(row, "nav_date", "date", "trade_date")
        result = quote_row(row, asset, "iFund · NAV", nav=True)
    elif asset.asset_kind == "metal" and asset.normalized_code in {"XAUUSD", "AU9999", "AUTD"}:
        from .quotes import load_precious_quotes

        code = asset.normalized_code
        try:
            _raw, mapped = await asyncio.to_thread(load_precious_quotes, [code])
        except Exception:  # noqa: BLE001
            mapped = {}
        result = quote_row(
            mapped.get(code.lower()) or {},
            asset,
            "open_financedb:rt_precious",
        )
        error = None if result["available"] else {
            "source": "rt_precious",
            "code": "unavailable",
            "retryable": True,
        }
    elif asset.asset_kind == "metal":
        result = quote_row({}, asset, "skipped")
        error = {"source": "rt_precious", "code": "unavailable", "retryable": True}
    else:
        symbol = asset.output("realtime")
        from .open_cutover import _realtime_target
        from .quotes import load_watchlist_open_quotes

        sw = _realtime_target(symbol or "")
        if sw and sw[0] in {"rt_sw_k", "rt_cb_k"}:
            # 申万先读 rt_sw_k。404 或没有快照时 load 会退 sw_daily，不退 fin-data。
            # 可转债读 rt_cb_k，没有快照就留空。rt_idx_k 同样：404 退日线。
            _raw, mapped = load_watchlist_open_quotes([symbol])
            row = mapped.get((symbol or "").strip().lower(), {})
            return {
                "instrument": subject(asset),
                "quote": quote_row(
                    row,
                    asset,
                    row.get("quote_source") or f"open_financedb:{sw[0]}",
                ),
                "errors": [],
            }
        from .quotes import (
            _is_us_quote_symbol,
            global_index_code,
            is_us_index_symbol,
            load_global_index_quotes,
            load_us_k_quotes,
        )

        if global_index_code(symbol or ""):
            try:
                mapped = await asyncio.to_thread(load_global_index_quotes, [symbol])
            except Exception:  # noqa: BLE001
                mapped = {}
            row = mapped.get((symbol or "").strip().lower(), {})
            result = quote_row(
                row, asset, row.get("quote_source") or "open_financedb:rt_global_idx"
            )
            return {
                "instrument": subject(asset),
                "quote": result,
                "errors": [] if result["available"] else [{
                    "source": "rt_global_idx",
                    "code": "unavailable",
                    "retryable": True,
                }],
            }
        if symbol and _is_us_quote_symbol(symbol) and not is_us_index_symbol(symbol):
            try:
                mapped = await asyncio.to_thread(load_us_k_quotes, [symbol])
            except Exception:  # noqa: BLE001
                mapped = {}
            row = mapped.get(symbol.strip().lower())
            if row:
                result = quote_row(row, asset, row.get("quote_source") or "open_financedb:rt_us_k")
                return {
                    "instrument": subject(asset),
                    "quote": result,
                    "errors": [] if result["available"] else [{
                        "source": "rt_us_k",
                        "code": "unavailable",
                        "retryable": True,
                    }],
                }
        path, params = _equity_quote_request(symbol)
        if not path:
            result = quote_row({}, asset, "skipped")
        else:
            payload, error = await read(path, params, timeout=8)
            data = rows(payload)
            row = dict(data[0] if data else {})
            if isinstance(payload, dict) and not first(
                row,
                "quote_time",
                "source_time",
                "trade_time",
                "time",
                "updated_at",
                "datetime",
                "collected_at",
                "trade_date",
            ):
                fetched = payload.get("fetched_at")
                if fetched:
                    row["_fetched_at"] = fetched
            source = (
                "fin-data · quote"
                if path == "/api/v1/realtime/quotes"
                else f"open_financedb:{path.rsplit('/', 1)[-1]}"
            )
            result = quote_row(row, asset, source)
    return {
        "instrument": subject(asset),
        "quote": result,
        "errors": [error] if error else [],
    }


async def _read_open_rows(
    dataset_id: str,
    *,
    start: str | None = None,
    end: str | None = None,
    fields: str | None = None,
    code: str | None = None,
):
    """直接读开放库数据集。路由表里没有的表不能走旧路径，否则会落到 fin-data。"""
    from .open_financedb import OpenFinanceDbClient, OpenFinanceDbError

    def load():
        client = OpenFinanceDbClient()
        collected: list[dict] = []
        cursor = None
        restarts = 0
        while True:
            try:
                page = client.get_rows(
                    dataset_id,
                    code=code,
                    start=start,
                    end=end,
                    fields=fields,
                    cursor=cursor,
                    limit=1000,
                )
            except OpenFinanceDbError as exc:
                if exc.status == 409 and cursor and restarts < 3:
                    restarts += 1
                    cursor = None
                    collected = []
                    continue
                raise
            collected.extend(row for row in page.rows if isinstance(row, dict))
            if not page.next_cursor or not page.rows:
                break
            cursor = page.next_cursor
        return {"rows": collected, "dataset_id": dataset_id}

    try:
        return await asyncio.to_thread(load), None
    except OpenFinanceDbError as exc:
        return {"rows": []}, {
            "source": dataset_id,
            "message": exc.error_code or "open_financedb",
        }


async def _adjusted_daily(path: str, factor_path: str, params: dict, *, us: bool):
    """日线加复权因子。少于两个点、或因子缺失，都当暂无数据。不再读网页历史。"""
    payload, error = await read(path, params, timeout=8)
    factor_payload, factor_error = await read(factor_path, params, timeout=8)
    problems = [item for item in (error, factor_error) if item]
    if error or factor_error:
        return payload, problems, []
    points = _forward_adjust(
        _series_points(payload), _factor_map(factor_payload, us=us)
    )
    if len(points) < 2:
        return payload, problems, []
    return payload, problems, points


@router.get("/history")
async def instrument_history(
    asset: AssetIdentity = Depends(identity),
    range: Literal["1m", "3m", "6m", "1y", "3y"] = "1y",
):
    today = market_today(
        asset.market, asset_kind=asset.asset_kind, symbol=asset.normalized_code
    )
    start = (today - timedelta(days=RANGES[range])).isoformat()
    end_compact = today.strftime("%Y%m%d")
    params = {
        "ts_code": asset.output("ts_code"),
        "start_date": start.replace("-", ""),
        "end_date": end_compact,
        "limit": 1000,
    }
    basis = "unadjusted"
    errors = []
    if otc(asset):
        path = f"/api/fund/{asset.normalized_code}/nav"
        payload, error = await read(path, {"limit": 1500}, ifund=True)
        points = history_points(payload, value_keys=("unit_nav", "nav"))
        basis, source = "unit_nav", "iFund"
    elif asset.asset_kind == "metal":
        if asset.market == "GLOBAL":
            # 国际金三年图读 metal_indicator_daily，不带 code。不再读 gold-snapshot。
            path = "metal_indicator_daily"
            payload, error = await _read_open_rows(
                path,
                start=start.replace("-", ""),
                end=end_compact,
                fields="trade_date,xau_usd",
            )
            errors.extend([error] if error else [])
            error = None
            points = _series_points(payload, value_keys=("xau_usd",))
        else:
            path = "/api/v1/findata/spot/gold/daily"
            payload, error = await read(
                path,
                {
                    **params,
                    "ts_code": (
                        "Au(T+D)" if asset.normalized_code == "AUTD" else "Au99.99"
                    ),
                },
            )
            points = history_points(payload)
        source = path
    elif asset.market == "HK":
        from .quotes import global_index_code

        named = global_index_code(asset.output("ts_code") or "") or global_index_code(
            asset.normalized_code or ""
        )
        if named:
            # 港股指数日线读 index_global。盘中涨跌幅读 rt_global_idx，不再用 02800.HK。
            path = "/api/v1/findata/index/quote/global"
            payload, error = await read(path, {**params, "ts_code": named})
            points = _series_points(payload)
            source = path
            if len(points) < 2:
                points = []
        else:
            # 前复权价 = 价格 × 当天 cum_adjfactor ÷ 最新因子。不再读 /api/v1/web/history。
            path = "/api/v1/findata/hk/quote/daily"
            window = {
                "ts_code": asset.output("ts_code"),
                "start_date": start.replace("-", ""),
                "end_date": end_compact,
                "limit": 1000,
            }
            payload, problems, points = await _adjusted_daily(
                path,
                "/api/v1/findata/hk/quote/adj-factor",
                window,
                us=False,
            )
            errors.extend(problems)
            error = None
            basis = "qfq" if points else "unadjusted"
            source = path
    elif asset.market == "US" and _us_history_is_index(asset):
        from .quotes import GLOBAL_INDEX_CODES, global_index_code

        named = global_index_code(asset.output("ts_code") or "") or global_index_code(
            asset.normalized_code or ""
        )
        if named in GLOBAL_INDEX_CODES:
            # 日线仍读 index_global。NDX 没有日线就缺着，不换成 IXIC。
            path = "/api/v1/findata/index/quote/global"
            payload, error = await read(path, {**params, "ts_code": named})
            points = _series_points(payload)
            source = path
            if len(points) < 2:
                points = []
        else:
            path = "/api/v1/findata/index/quote/global"
            payload, error, points = {"rows": []}, None, []
            source = "skipped"
    elif asset.market == "US":
        path = "/api/v1/findata/us/quote/daily"
        ts_code = asset.output("ts_code") or asset.normalized_code
        payload, problems, points = await _adjusted_daily(
            path,
            "/api/v1/findata/us/quote/adj-factor",
            {
                "ts_code": ts_code,
                "start_date": start.replace("-", ""),
                "end_date": end_compact,
                "limit": 1000,
            },
            us=True,
        )
        errors.extend(problems)
        error = None
        basis = "qfq" if points else "unadjusted"
        source = path
    else:
        from .open_cutover import _realtime_target, is_repo_symbol

        code = asset.output("ts_code") or (
            f"{asset.normalized_code}.{asset.exchange}"
            if asset.exchange in {"SI", "CSI"} and asset.normalized_code
            else asset.normalized_code or ""
        )
        repo = is_repo_symbol(code)
        target = _realtime_target(code)
        target_ds = target[0] if target else None
        if repo:
            path = "/api/v1/findata/bond/repo"
        elif target_ds == "rt_cb_k":
            path = "/api/v1/findata/cb/daily"
        elif target_ds == "rt_sw_k" or asset.exchange == "SI":
            path = "/api/v1/findata/index/sector/sw"
            params = {**params, "ts_code": code}
        elif target_ds == "rt_idx_k" or asset.asset_kind == "index":
            path = "/api/v1/findata/index/quote/daily"
            if code and not params.get("ts_code"):
                params = {**params, "ts_code": code}
        elif asset.asset_kind in {"etf", "fund"}:
            path = "/api/v1/findata/etf/daily"
        else:
            path = "/api/v1/findata/stock/quote/daily"
        payload, error = await read(path, params)
        points = history_points(payload)
        source = path
    if error:
        errors.append(error)
    points = [p for p in points if start <= p["date"] <= today.isoformat()]
    if len(points) < 2:
        points = []
    live_as_of = None
    # 日线少于两个点就当暂无数据。美股当天那根只用 rt_us_k 的开高低收，没有快照就留空。
    if (
        asset.market == "US"
        and not otc(asset)
        and points
        and not _us_history_is_index(asset)
    ):
        from .quotes import load_us_k_quotes

        symbol = asset.output("realtime") or asset.normalized_code
        try:
            mapped = await asyncio.to_thread(load_us_k_quotes, [symbol])
        except Exception:  # noqa: BLE001
            mapped = {}
        row = mapped.get(str(symbol).strip().lower()) or {}
        if all(row.get(key) not in (None, "") for key in ("last", "open", "high", "low")):
            live_quote = quote_row(row, asset, row.get("quote_source") or "open_financedb:rt_us_k")
            points, live_as_of = merge_live_candle(points, live_quote, "US", start)
    elif asset.asset_kind != "metal" and not otc(asset) and points and asset.market != "US":
        try:
            live = await instrument_quote(asset)
        except Exception:
            live = {}
        points, live_as_of = merge_live_candle(
            points, (live or {}).get("quote"), asset.market, start
        )
    style = (
        "candle"
        if candle_series(points) and asset.asset_kind != "metal" and not otc(asset)
        else "line"
    )
    return {
        "instrument": subject(asset),
        "range": range,
        "points": points,
        "basis": basis,
        "style": style,
        "source": source,
        "live": bool(live_as_of),
        "live_as_of": live_as_of,
        "live_source": "open · realtime OHLC" if live_as_of else None,
        "read_source": (
            payload.get("_read_source") if isinstance(payload, dict) else None
        ),
        "as_of": points[-1]["date"] if points else None,
        "available": len(points) > 1,
        "errors": errors,
    }


def flatten_metrics(cards):
    groups = (
        cards.values()
        if isinstance(cards, dict)
        else cards if isinstance(cards, list) else []
    )
    return {
        r["key"]: r
        for group in groups
        if isinstance(group, dict)
        for r in group.get("metrics", [])
        if isinstance(r, dict) and r.get("key")
    }


def stock_metrics(onepage, dossier, web):
    snap, funda = obj(onepage.get("snapshot")), obj(onepage.get("fundamental"))
    basic = obj(dossier.get("fundamentals"))
    source = "open_financedb"
    period = onepage.get("report_period") or basic.get("end_date")
    if period == "unknown":
        period = None
    values = [
        ("pe", first(snap, "pe_ttm", "pe") if snap else first(web, "trailing_pe"), "x"),
        ("pb", first(snap, "pb") if snap else web.get("price_to_book"), "x"),
        ("roe", first(funda, "roe") if funda else first(basic, "roe_avg", "roe"), "%"),
        (
            "revenue_growth",
            (
                first(funda, "tr_yoy")
                if funda
                else first(basic, "operate_income_yoy", "revenue_yoy")
            ),
            "%",
        ),
        (
            "profit_growth",
            (
                first(funda, "netprofit_yoy")
                if funda
                else first(
                    basic,
                    "parent_holder_netprofit_yoy",
                    "holder_profit_yoy",
                    "netprofit_yoy",
                )
            ),
            "%",
        ),
        (
            "gross_margin",
            (
                first(funda, "grossprofit_margin")
                if funda
                else first(basic, "gross_profit_ratio", "gross_margin")
            ),
            "%",
        ),
        (
            "net_margin",
            (
                first(funda, "netprofit_margin")
                if funda
                else first(basic, "net_profit_ratio", "net_margin")
            ),
            "%",
        ),
        ("debt_ratio", funda.get("debt_to_assets"), "%"),
        ("dividend_yield", snap.get("dividend_yield"), "%"),
        (
            "market_cap",
            (
                number(snap.get("total_mv")) * 10000
                if number(snap.get("total_mv")) is not None
                else web.get("market_cap")
            ),
            "currency",
        ),
        ("beta", web.get("beta"), ""),
    ]
    out = {
        k: metric(
            k,
            v,
            u,
            period=(
                period
                if k not in {"pe", "pb", "market_cap", "beta", "dividend_yield"}
                else None
            ),
            as_of=(
                (snap.get("trade_date") if snap else web.get("_fetched_at"))
                if k in {"pe", "pb", "market_cap", "beta", "dividend_yield"}
                else period
            ),
            source=(
                "yfinance"
                if not snap and k in {"pe", "pb", "market_cap", "beta"}
                else source
            ),
        )
        for k, v, u in values
    }
    for key, raw in {
        "roe": "roe_ratio",
        "gross_margin": "gross_margin_ratio",
        "net_margin": "net_margin_ratio",
        "revenue_growth": "revenue_growth_ratio",
    }.items():
        if not out[key]["available"] and number(web.get(raw)) is not None:
            out[key] = metric(
                key,
                number(web[raw]) * 100,
                "%",
                source="yfinance",
                as_of=web.get("_fetched_at"),
                period_unknown=True,
            )
    # Currency consistency is required for enterprise/revenue and FCF/market-cap ratios.
    same_currency = web.get("currency") and web.get("currency") == web.get(
        "financial_currency"
    )
    if (
        same_currency
        and number(web.get("enterprise_value")) is not None
        and number(web.get("total_revenue")) is not None
        and number(web["total_revenue"]) > 0
    ):
        out["ev_sales"] = metric(
            "ev_sales",
            number(web["enterprise_value"]) / number(web["total_revenue"]),
            "x",
            source="yfinance",
            period_unknown=True,
            derived_method="enterprise value / reported total revenue",
        )
    if (
        same_currency
        and number(web.get("market_cap")) is not None
        and number(web["market_cap"]) > 0
        and number(web.get("free_cashflow")) is not None
    ):
        out["fcf_yield"] = metric(
            "fcf_yield",
            number(web["free_cashflow"]) / number(web["market_cap"]) * 100,
            "%",
            source="yfinance",
            period_unknown=True,
            derived_method="reported free cash flow / market capitalization",
        )
    if (
        not out["dividend_yield"]["available"]
        and number(web.get("annual_dividend_rate")) is not None
        and number(web.get("price")) is not None
        and number(web["price"]) > 0
    ):
        out["dividend_yield"] = metric(
            "dividend_yield",
            number(web["annual_dividend_rate"]) / number(web["price"]) * 100,
            "%",
            source="yfinance",
            period="TTM",
            derived_method="trailing annual dividend rate / price",
        )
    cards = flatten_metrics(onepage.get("cards"))
    # Only explicitly mapped, documented metrics; never inherit score/valuation recommendations.
    aliases = {
        "fcf_yield": "fcf_yield",
        "roic": "roic",
        "nim": "nim",
        "npl_ratio": "npl_ratio",
        "provision_coverage": "provision_coverage",
        "cet1": "cet1",
    }
    for key, upstream in aliases.items():
        r = cards.get(upstream) or {}
        # CET1 只在银行卡片给出该科目时透出，避免非银标的多一个空字段。
        if not r and (key in out or key == "cet1"):
            continue
        value = (
            r.get("value")
            if not (r.get("missing") or r.get("not_applicable") or r.get("undisclosed"))
            else None
        )
        out[key] = metric(
            key, value, "%", period=r.get("period") or period, source=source
        )
    forward = cards.get("forward_pe") or {}
    forecasts = (
        forward.get("forecast_forward_pe")
        or (forward.get("extra") or {}).get("forecast_forward_pe")
        or []
    )
    for row in forecasts:
        if (
            number(row.get("eps_avg")) is not None
            and number(row["eps_avg"]) > 0
            and row.get("year")
        ):
            price = number(snap.get("price"))
            value = price / number(row["eps_avg"]) if price is not None else None
            out[f"pe_{row['year']}"] = metric(
                "forward_pe",
                value,
                "x",
                period=f"{row['year']}E",
                source="fin-data · EPS forecast",
                coverage=number(row.get("n_institutions")),
                low_coverage=row.get("low_coverage"),
                derived_method="price / forecast EPS",
            )
    if not any(k.startswith("pe_") for k in out):
        out["forward_pe"] = metric(
            "forward_pe",
            web.get("forward_pe"),
            "x",
            source="yfinance",
            period=None,
            missing_reason=(
                None if number(web.get("forward_pe")) is not None else "not_disclosed"
            ),
            period_unknown=True,
        )
    income = rows((onepage.get("statements") or {}).get("income"))
    profit = (
        first(income[0], "n_income_attr_p", "n_income")
        if income
        else first(basic, "parent_holder_netprofit", "holder_profit")
    )
    eps = (
        first(web, "trailing_eps")
        if web.get("trailing_eps") is not None
        else basic.get("basic_eps")
    )
    loss = (
        number(profit) is not None
        and number(profit) < 0
        or number(eps) is not None
        and number(eps) < 0
    )
    if loss:
        out["pe"] = metric("pe", None, "x", source=source, missing_reason="loss_making")
    valuation, risk = obj(onepage.get("valuation")), obj(onepage.get("risk"))
    for key, value in {
        "pe_percentile": valuation.get("pe_percentile"),
        "pb_percentile": valuation.get("pb_percentile"),
        "turnover_rate": snap.get("turnover_rate"),
    }.items():
        if number(value) is not None:
            out[key] = metric(
                key,
                value,
                "%",
                as_of=snap.get("trade_date"),
                source="fin-data · daily valuation",
                sample_count=(
                    (valuation.get("sample_count") or {}).get(
                        "pe" if key == "pe_percentile" else "pb"
                    )
                    if key != "turnover_rate"
                    else None
                ),
            )
    for key, raw in {
        "volatility_250d": "volatility_250d_annualized",
        "max_drawdown_250d": "maximum_drawdown",
    }.items():
        if number(risk.get(raw)) is not None:
            out[key] = metric(
                key,
                number(risk[raw]) * 100,
                "%",
                as_of=snap.get("trade_date"),
                source="fin-data · adjusted daily risk",
                derived_method=(
                    "250 daily observations; annualized volatility uses 252 trading days"
                    if key == "volatility_250d"
                    else "250 daily observations; peak-to-trough drawdown"
                ),
            )
    ggt = obj(dossier.get("ggt"))
    if ggt.get("on_top10") is True and ggt.get("_unit") == "港币":
        out["southbound_top10_net"] = metric(
            "southbound_top10_net",
            ggt.get("total_net_amount"),
            "currency",
            currency="HKD",
            as_of=ggt.get("trade_date"),
            source="fin-data · HK Connect top 10",
        )
    return list(out.values()), (
        "loss"
        if loss
        else (
            "profitable"
            if number(profit) is not None and number(profit) > 0
            else "unknown"
        )
    )


def _statement_period(row):
    return iso_date(row.get("end_date")) or str(row.get("end_date") or "").strip()


def _prefer_statement(candidate, current):
    """One row per report period. Consolidated filings beat parent and single-quarter copies."""

    def rank(row):
        code = str(row.get("report_type") or "").strip()
        if code in {"1", "4", "5"}:
            family = 0
        elif code in {"", "None"}:
            family = 1
        elif code in {"2", "3"}:
            family = 2
        else:
            family = 3
        updated = 0 if str(row.get("update_flag") or "") in {"1", "Y"} else 1
        announced = str(row.get("ann_date") or row.get("f_ann_date") or "")
        return (family, updated, announced)

    left, right = rank(candidate), rank(current)
    if left[0] != right[0]:
        return left[0] < right[0]
    if left[2] != right[2]:
        return left[2] > right[2]
    return left[1] < right[1]


def _unique_statements(data):
    chosen = {}
    for row in data:
        period = _statement_period(row)
        if not period:
            continue
        current = chosen.get(period)
        if current is None or _prefer_statement(row, current):
            chosen[period] = row
    return sorted(chosen.values(), key=_statement_period, reverse=True)[:3]


def financial_rows(onepage, statements, dossier, currency):
    raw = (onepage.get("statements") or {}) if onepage else statements
    definitions = {
        "income": [
            ("revenue", ("total_revenue", "revenue", "operate_income")),
            (
                "net_profit",
                (
                    "n_income_attr_p",
                    "n_income",
                    "parent_holder_netprofit",
                    "holder_profit",
                ),
            ),
        ],
        "balancesheet": [
            ("total_assets", ("total_assets",)),
            ("total_liabilities", ("total_liab", "total_liabilities")),
            ("cash", ("money_cap", "cash_equivalents")),
        ],
        "cashflow": [
            ("operating_cashflow", ("n_cashflow_act", "net_cash_operate")),
            ("capex", ("c_pay_acq_const_fiolta",)),
        ],
    }
    result = []
    for table, fields in definitions.items():
        data = _unique_statements(rows(raw.get(table)))
        for key, keys in fields:
            values = [
                {
                    "period": r.get("end_date"),
                    "value": number(first(r, *keys)),
                    "currency": r.get("currency") or currency,
                }
                for r in data
            ]
            if any(v["value"] is not None for v in values):
                result.append(
                    {
                        "key": key,
                        "values": values,
                        "source": "fin-data · financial statements",
                        "unit": "currency",
                    }
                )
    if not result:
        row = obj(dossier.get("fundamentals"))
        for key, keys in definitions["income"]:
            if number(first(row, *keys)) is not None:
                result.append(
                    {
                        "key": key,
                        "values": [
                            {
                                "period": row.get("end_date"),
                                "value": number(first(row, *keys)),
                                "currency": row.get("currency") or currency,
                            }
                        ],
                        "source": "fin-data · financial indicators",
                        "unit": "currency",
                    }
                )
    return result


def events_from(onepage):
    result = []
    for row in rows(onepage.get("announcements"))[:12]:
        title = first(row, "title", "ann_title", "name")
        if title:
            url = str(first(row, "url", "ann_url", "link") or "")
            result.append(
                {
                    "title": str(title)[:500],
                    "date": first(row, "ann_date", "date", "publish_time"),
                    "url": url if url.startswith("https://") else None,
                    "source": "fin-data · announcements",
                }
            )
    return result


def _latest_row(payload):
    found = [row for row in rows(payload) if isinstance(row, dict)]
    if not found:
        return {}

    def key(row):
        raw = first(row, "trade_date", "end_date", "date", "report_date", "as_of", "nav_date")
        return iso_date(raw) or str(raw or "")

    return max(found, key=key)


def _put_metric(metrics, key, value, **extra):
    if value is None:
        return
    for item in metrics:
        if item.get("key") == key:
            item["value"] = value
            item["available"] = True
            item.update(extra)
            return
    metrics.append({"key": key, "value": value, "available": True, **extra})


async def _open_table_rows(
    dataset_id: str,
    *,
    code: str | None = None,
    limit: int = 20,
    min_rows: int = 1,
) -> tuple[list[dict], bool]:
    """读开放库一页。第二个值表示表空、历史太短或暂时读不到。

    为真时调用方留空，不再读 fin-data。``limit`` 不超过 1000。空表不当成故障。
    """
    from .open_financedb import OpenFinanceDbClient, OpenFinanceDbError

    cap = min(max(int(limit), 1), 1000)
    floor = min(max(int(min_rows), 1), cap)

    def load():
        client = OpenFinanceDbClient()
        probe = client.get_rows(dataset_id, limit=floor)
        got = [row for row in probe.rows if isinstance(row, dict)]
        if len(got) < floor:
            return [], True
        if not code:
            if cap == floor:
                return got, False
            page = client.get_rows(dataset_id, limit=cap)
            return [row for row in page.rows if isinstance(row, dict)], False
        page = client.get_rows(dataset_id, code=code, limit=cap)
        return [row for row in page.rows if isinstance(row, dict)], False

    try:
        return await asyncio.to_thread(load)
    except OpenFinanceDbError:
        return [], True


def _sw_industry(members: list[dict]) -> tuple[str, str, str]:
    current = [
        row
        for row in members
        if str(row.get("is_new") or "Y").upper() in {"Y", "1", "TRUE"}
    ]
    row = (current or members or [{}])[0]
    if row.get("l2_code"):
        return str(row.get("l2_code")), str(row.get("l2_name") or ""), "L2"
    if row.get("l1_code"):
        return str(row.get("l1_code")), str(row.get("l1_name") or ""), "L1"
    return "", "", ""


def _peer_samples(row: dict, ind_name: str, level: str) -> list[dict]:
    """用行业极值里点名的代码，不在客户端另造龙头名单。"""
    samples = []
    low = str(row.get("pe_min_code") or "").strip()
    high = str(row.get("pe_max_code") or "").strip()
    if low:
        samples.append(
            {
                "symbol": low,
                "name": None,
                "pe": _decimal_text(row.get("pe_min")),
                "pb": None,
                "roe": None,
            }
        )
    if high and high != low:
        samples.append(
            {
                "symbol": high,
                "name": None,
                "pe": _decimal_text(row.get("pe_max")),
                "pb": None,
                "roe": None,
            }
        )
    if not samples and any(
        _decimal_text(row.get(key)) for key in ("pe_median", "pb_median", "roe_median")
    ):
        samples.append(
            {
                "symbol": str(row.get("ind_code") or ""),
                "name": ind_name or row.get("ind_name"),
                "pe": _decimal_text(row.get("pe_median")),
                "pb": _decimal_text(row.get("pb_median")),
                "roe": _decimal_text(row.get("roe_median")),
            }
        )
    return samples


def _consensus_metrics(rows: list[dict], price: Decimal | None) -> list[dict]:
    """最新一个 calc_date 上，用价格除以 eps_avg。不汇总 report_rc。"""
    dated = [row for row in rows if str(row.get("calc_date") or "")]
    if not dated or price is None or price <= 0:
        return []
    latest = max(str(row.get("calc_date") or "") for row in dated)
    out = []
    seen = set()
    for row in dated:
        if str(row.get("calc_date") or "") != latest:
            continue
        year = str(row.get("year") or "").strip()
        eps = _as_decimal(row.get("eps_avg"))
        if not year or year in seen or eps is None or eps <= 0:
            continue
        seen.add(year)
        coverage = row.get("n_institutions")
        try:
            coverage_n = int(str(coverage))
        except (TypeError, ValueError):
            coverage_n = None
        out.append(
            metric(
                "forward_pe",
                _decimal_text(price / eps),
                "x",
                period=f"{year}E",
                source="open_financedb:eps_consensus",
                coverage=coverage_n,
            )
        )
        out[-1]["key"] = f"pe_{year}"
    return out


def _ggt_net(rows: list[dict]) -> tuple[Decimal | None, str | None]:
    """同一天两市各一行时，净额相同只计一次，不同则相加。金额单位元。"""
    if not rows:
        return None, None
    latest = max(str(row.get("trade_date") or "") for row in rows)
    day = [row for row in rows if str(row.get("trade_date") or "") == latest]
    present: list[Decimal] = []
    for row in day:
        amount = _as_decimal(row.get("net_amount"))
        if amount is not None:
            present.append(amount)
    if not present:
        return None, latest or None
    distinct: list[Decimal] = []
    for amount in present:
        if all(amount != other for other in distinct):
            distinct.append(amount)
    total = distinct[0] if len(distinct) == 1 else sum(distinct, Decimal(0))
    return total, latest or None


async def stock_detail(asset):
    """档案里已有开放表的块改读那些表。网页报价和 instruments 不再请求。"""
    is_cn = asset.market in {"SH", "SZ", "BJ", "CN"}
    ts_code = asset.output("ts_code") or asset.normalized_code
    window = {"ts_code": ts_code, "limit": 8}
    if is_cn:
        plans = {
            "basic": ("/api/v1/findata/stock/basic", {"ts_code": ts_code, "limit": 1}),
            "company": ("/api/v1/findata/stock/company", {"ts_code": ts_code, "limit": 1}),
            "member": ("/api/v1/findata/index/member/sw", {"ts_code": ts_code, "limit": 20}),
            "daily_basic": (
                "/api/v1/findata/stock/daily-basic",
                {"ts_code": ts_code, "limit": 1000, "fields": "trade_date,pe_ttm,pb,total_mv,dv_ttm,turnover_rate"},
            ),
            "daily": (
                "/api/v1/findata/stock/quote/daily",
                {"ts_code": ts_code, "limit": 1000, "fields": "trade_date,close"},
            ),
            "adj": (
                "/api/v1/findata/stock/quote/adj-factor",
                {"ts_code": ts_code, "limit": 1000, "fields": "trade_date,adj_factor"},
            ),
            "fina": ("/api/v1/findata/fina/indicator", {**window, "limit": 1}),
            "income": ("/api/v1/findata/fina/income", window),
            "balancesheet": ("/api/v1/findata/fina/balancesheet", window),
            "cashflow": ("/api/v1/findata/fina/cashflow", window),
            "mainbz": ("/api/v1/findata/fina/mainbz", {**window, "type": "P"}),
            "anns": ("/api/v1/findata/stock/anns", {**window, "limit": 12}),
        }
    elif asset.market == "HK":
        plans = {
            "basic": ("/api/v1/findata/hk/basic", {"ts_code": ts_code, "limit": 1}),
            "fina": ("/api/v1/findata/hk/fina/indicator", {**window, "limit": 1}),
            "daily_adj": ("/api/v1/findata/hk/quote/daily-adj", {**window, "limit": 1}),
            "income": ("/api/v1/findata/hk/fina/income", window),
            "balancesheet": ("/api/v1/findata/hk/fina/balancesheet", window),
            "cashflow": ("/api/v1/findata/hk/fina/cashflow", window),
        }
    else:
        plans = {
            "basic": ("/api/v1/findata/us/basic", {"ts_code": ts_code, "limit": 1}),
            "fina": ("/api/v1/findata/us/fina/indicator", {**window, "limit": 1}),
            "daily": ("/api/v1/findata/us/quote/daily", {**window, "limit": 1}),
            "daily_adj": ("/api/v1/findata/us/quote/daily-adj", {**window, "limit": 1}),
            "income": ("/api/v1/findata/us/fina/income", window),
            "balancesheet": ("/api/v1/findata/us/fina/balancesheet", window),
            "cashflow": ("/api/v1/findata/us/fina/cashflow", window),
        }
    keys = list(plans)
    done = await asyncio.gather(*(read(path, query) for path, query in plans.values()))
    loaded = {key: payload for key, (payload, _error) in zip(keys, done)}
    errors = [error for _payload, error in done if error]
    basic_row = _latest_row(loaded.get("basic")) or obj(obj(loaded.get("basic")).get("item"))
    fina_row = _latest_row(loaded.get("fina"))
    daily_basic = rows(loaded.get("daily_basic"))
    latest_basic = _latest_row(loaded.get("daily_basic"))
    daily_adj = _latest_row(loaded.get("daily_adj"))
    latest_daily = _latest_row(loaded.get("daily"))
    info = subject(asset)
    # 港美行业、公司简介、银行专项和研究画像留空，不再为它们打网页行情。
    industry = ""
    if is_cn:
        members = [
            row
            for row in rows(loaded.get("member"))
            if str(row.get("is_new") or "Y").upper() in {"Y", "1", "TRUE"}
        ]
        industry = str((members[0] if members else {}).get("l1_name") or "")
    company = _latest_row(loaded.get("company"))
    name = first(basic_row, "name", "csname") or ""
    info.update(
        {
            "name": name or None,
            "name_en": first(basic_row, "enname", "cname"),
            "currency": (
                "CNY"
                if is_cn
                else first(basic_row, "curr_type")
                or ("USD" if asset.market == "US" else info["currency"])
            ),
            "list_date": iso_date(basic_row.get("list_date")) or basic_row.get("list_date"),
            "list_status": basic_row.get("list_status"),
            "industry": industry or None,
            "business_summary": company.get("introduction") if is_cn else None,
            "profile": {"introduction": company.get("introduction")} if is_cn and company.get("introduction") else {},
        }
    )
    total_mv = latest_basic.get("total_mv") if is_cn else daily_adj.get("total_mv") or latest_daily.get("total_mv")
    mv_text = None
    mv = _as_decimal(total_mv)
    if mv is not None and is_cn:
        mv_text = _decimal_text(mv * Decimal(10000))
    elif mv is not None:
        mv_text = _decimal_text(mv)
    synthetic = {
        "snapshot": {
            "pe_ttm": latest_basic.get("pe_ttm") or latest_daily.get("pe_ttm") or fina_row.get("pe_ttm"),
            "pb": latest_basic.get("pb") or latest_daily.get("pb") or fina_row.get("pb"),
            "total_mv": total_mv,
            "dividend_yield": latest_basic.get("dv_ttm") or fina_row.get("dv_ttm"),
            "turnover_rate": latest_basic.get("turnover_rate"),
            "trade_date": latest_basic.get("trade_date") or latest_daily.get("trade_date"),
        },
        "fundamental": {
            "roe": fina_row.get("roe"),
            "tr_yoy": fina_row.get("tr_yoy") or fina_row.get("or_yoy"),
            "netprofit_yoy": fina_row.get("netprofit_yoy"),
            "grossprofit_margin": fina_row.get("grossprofit_margin"),
            "netprofit_margin": fina_row.get("netprofit_margin"),
            "debt_to_assets": fina_row.get("debt_to_assets"),
        },
        "statements": {
            "income": loaded.get("income"),
            "balancesheet": loaded.get("balancesheet"),
            "cashflow": loaded.get("cashflow"),
            "mainbz": loaded.get("mainbz"),
        },
        "announcements": loaded.get("anns"),
        "report_period": fina_row.get("end_date"),
    }
    # 一致预期读 eps_consensus，同业读 industry_peer_valuation，港股通前十读 ggt_top10。
    # 空表留空，不再读 onepage 或港股档案。不在客户端汇总 report_rc。
    consensus_rows: list[dict] = []
    consensus_empty = True
    peer_row = None
    peers_empty = True
    peer_level = ""
    peer_name = ""
    ggt_rows: list[dict] = []
    ggt_empty = True
    if is_cn:
        consensus_rows, consensus_empty = await _open_table_rows(
            "eps_consensus", code=ts_code, limit=100
        )
        ind_code, peer_name, peer_level = _sw_industry(rows(loaded.get("member")))
        if ind_code:
            peer_rows, peers_empty = await _open_table_rows(
                "industry_peer_valuation", code=ind_code, limit=8
            )
            peer_row = next(
                (
                    row
                    for row in peer_rows
                    if str(row.get("level") or "").upper() == peer_level
                ),
                peer_rows[0] if peer_rows else None,
            )
        else:
            _probe, peers_empty = await _open_table_rows(
                "industry_peer_valuation", limit=1
            )
    if asset.market == "HK":
        ggt_rows, ggt_empty = await _open_table_rows("ggt_top10", code=ts_code, limit=40)
        bare = ts_code[:-3] if ts_code.endswith(".HK") else ""
        if not ggt_rows and bare and not ggt_empty:
            extra, still_empty = await _open_table_rows("ggt_top10", code=bare, limit=40)
            ggt_rows = extra
            ggt_empty = still_empty
    comparable: dict = {}
    synthetic["comparable"] = comparable
    metrics, profitability = stock_metrics(synthetic, {}, {})
    if consensus_rows and not consensus_empty:
        price = _as_decimal((latest_daily or {}).get("close"))
        for item in _consensus_metrics(consensus_rows, price):
            metrics.append(item)
    if ggt_rows and not ggt_empty:
        net, as_of = _ggt_net(ggt_rows)
        if net is not None:
            metrics.append(
                metric(
                    "southbound_top10_net",
                    _decimal_text(net),
                    "currency",
                    currency="CNY",
                    as_of=as_of,
                    source="open_financedb:ggt_top10",
                )
            )
    if mv_text is not None:
        _put_metric(
            metrics,
            "market_cap",
            mv_text,
            unit="currency",
            source="open_financedb:daily_basic" if is_cn else "open_financedb:daily_adj",
        )
    if is_cn and daily_basic:
        pe_now = _as_decimal(latest_basic.get("pe_ttm"))
        pb_now = _as_decimal(latest_basic.get("pb"))
        pe_text, pe_n = _positive_share(
            [item for item in (_as_decimal(row.get("pe_ttm")) for row in daily_basic) if item is not None],
            pe_now,
        )
        pb_text, pb_n = _positive_share(
            [item for item in (_as_decimal(row.get("pb")) for row in daily_basic) if item is not None],
            pb_now,
        )
        _put_metric(
            metrics,
            "pe_percentile",
            pe_text,
            unit="%",
            sample_count=pe_n,
            source="open_financedb:daily_basic",
            derived_method="latest 1000 daily_basic rows with pe_ttm > 0",
        )
        _put_metric(
            metrics,
            "pb_percentile",
            pb_text,
            unit="%",
            sample_count=pb_n,
            source="open_financedb:daily_basic",
            derived_method="latest 1000 daily_basic rows with pb > 0",
        )
        factors = {
            iso_date(row.get("trade_date")): _as_decimal(row.get("adj_factor"))
            for row in rows(loaded.get("adj"))
        }
        factors = {day: factor for day, factor in factors.items() if day and factor is not None}
        closes = []
        if factors:
            latest_factor = factors[max(factors)]
            if latest_factor > 0:
                daily_by_day: dict[str, Decimal] = {}
                for row in rows(loaded.get("daily")):
                    day = iso_date(row.get("trade_date"))
                    close = _as_decimal(row.get("close"))
                    if day and close is not None and close > 0:
                        daily_by_day[day] = close
                for day in sorted(daily_by_day):
                    factor = factors.get(day)
                    if factor is None or factor <= 0:
                        continue
                    closes.append(daily_by_day[day] * factor / latest_factor)
        vol, drawdown = _risk_from_closes(closes)
        _put_metric(
            metrics,
            "volatility_250d",
            vol,
            unit="%",
            source="open_financedb:daily",
            derived_method="forward-adjusted close; 250 sessions; annualized with 252",
        )
        _put_metric(
            metrics,
            "max_drawdown_250d",
            drawdown,
            unit="%",
            source="open_financedb:daily",
            derived_method="forward-adjusted close; peak-to-trough",
        )
    for item in metrics:
        if item.get("unit") == "currency" and not item.get("currency"):
            item["currency"] = info["currency"]
    info["profitability"] = profitability
    statements = {
        "income": loaded.get("income"),
        "balancesheet": loaded.get("balancesheet"),
        "cashflow": loaded.get("cashflow"),
    }
    segments = rows(loaded.get("mainbz"))
    latest = max((str(row.get("end_date") or "") for row in segments), default="")
    segments = [
        {
            "name": row.get("bz_item"),
            "value": _decimal_text(row.get("bz_sales")),
            "period": row.get("end_date"),
            "currency": row.get("curr_type") or "CNY",
        }
        for row in segments
        if str(row.get("end_date") or "") == latest
    ][:10]
    industry_block = comparable.get("industry") if isinstance(comparable.get("industry"), dict) else {}
    if peer_row and not peers_empty:
        peers = _peer_samples(peer_row, peer_name, peer_level)
        peers_as_of = str(peer_row.get("trade_date") or "") or None
        peers_industry = peer_name or peer_row.get("ind_name") or None
        peers_level = peer_level or str(peer_row.get("level") or "") or None
    else:
        peers = [
            {
                "symbol": row.get("ts_code"),
                "name": row.get("name"),
                "pe": _decimal_text(first(row, "pe_ttm", "pe")),
                "pb": _decimal_text(row.get("pb")),
                "roe": _decimal_text(row.get("roe")),
            }
            for row in rows(comparable)[:5]
        ]
        peers_as_of = comparable.get("date")
        peers_industry = industry_block.get("name") or None
        peers_level = industry_block.get("level") or None
    events_source = {"announcements": loaded.get("anns")} if is_cn else {}
    return {
        "instrument": info,
        "metrics": metrics,
        "financials": financial_rows(synthetic, statements, {}, "CNY" if is_cn else info["currency"]),
        "peers": peers,
        "peers_as_of": peers_as_of,
        "peers_industry": peers_industry,
        "peers_level": peers_level,
        "peers_basis": "industry_valuation_extremes" if peers else None,
        "segments": segments,
        "events": events_from(events_source) if is_cn else [],
        "errors": errors,
        "stale": False,
        "as_of": synthetic["snapshot"].get("trade_date") or fina_row.get("end_date"),
    }


_FUND_TYPE_BUCKETS = {"non_stock", "stock"}
_INDEX_NAMES = {
    "000001.SH": "上证指数",
    "000016.SH": "上证50",
    "000300.SH": "沪深300",
    "000688.SH": "科创50",
    "000852.SH": "中证1000",
    "000905.SH": "中证500",
    "399001.SZ": "深证成指",
    "399006.SZ": "创业板指",
    "399673.SZ": "创业板50",
    "HSI": "恒生指数",
    "HSTECH": "恒生科技",
}


def present_fund_type(*values):
    texts = [str(value).strip() for value in values if value not in (None, "")]
    for text in texts:
        if text.lower() not in _FUND_TYPE_BUCKETS:
            return text
    return texts[0].lower() if texts else None


def present_benchmark(value):
    text = str(value or "").strip()
    if not text:
        return None
    name = _INDEX_NAMES.get(text.upper())
    if name and name not in text:
        return f"{name}（{text}）"
    return text


def present_scale(value):
    amount = number(value)
    if amount is None:
        return value
    text = f"{amount:.2f}".rstrip("0").rstrip(".")
    return f"{text} 亿元"


def holding_period(row):
    end = iso_date(first(row, "end_date"))
    if end:
        return end
    quarter = str(first(row, "quarter", "period") or "").strip().upper()
    match = re.fullmatch(r"(\d{4})Q([1-4])", quarter)
    if match:
        year, quarter_no = match.groups()
        month_day = {"1": "03-31", "2": "06-30", "3": "09-30", "4": "12-31"}[quarter_no]
        return f"{year}-{month_day}"
    return iso_date(first(row, "period")) or (quarter or None)


def fund_metrics_from_detail(detail, *, source="iFund"):
    detail = obj(detail)
    return [
        metric(
            key,
            detail.get(key),
            "%"
            if key.startswith(("return_", "max_drawdown", "volatility"))
            else "",
            source=source,
            period="1y" if key.endswith("1y") else None,
            as_of=detail.get("trade_date"),
        )
        for key in _FUND_RETURN_METRIC_KEYS
    ]


def ifund_detail_blob(payload):
    base = obj(payload.get("fund")) or obj(payload.get("data")) or obj(payload)
    detail = obj(base.get("detail")) or obj(base.get("details")) or base
    if isinstance(detail.get("detail_json"), str):
        try:
            detail = {**detail, **obj(json.loads(detail["detail_json"]))}
        except ValueError:
            pass
    return base, detail


async def fund_detail(asset):
    code = asset.normalized_code
    if otc(asset):
        done = await asyncio.gather(
            read(f"/api/fund/{code}", ifund=True),
            read(f"/api/fund/{code}/holdings", ifund=True),
        )
        payload = obj(done[0][0])
        base, detail = ifund_detail_blob(payload)
        info = {
            **subject(asset),
            "name": base.get("name") or first(detail, "name", "fund_name"),
            "fund_type": present_fund_type(
                first(base, "type"),
                first(detail, "type", "invest_type"),
                first(base, "fund_type"),
                first(detail, "fund_type"),
            ),
        }
        metrics = fund_metrics_from_detail(detail)
        holding_rows = rows(done[1][0])
        # iFund stock/bond sync is empty for feeders such as 000216. The fund
        # portfolio route then reads the disclosed target ETF / FOF sleeve.
        if not holding_rows:
            alt, alt_error = await read(
                "/api/v1/findata/fund/portfolio",
                {"ts_code": code, "limit": 30},
            )
            holding_rows = rows(alt)
            if alt_error:
                errors_extra = [alt_error]
            else:
                errors_extra = []
        else:
            errors_extra = []
        holdings = [
            {
                "name": first(r, "name", "asset_name"),
                "symbol": first(r, "asset_code", "symbol"),
                "weight": number(first(r, "hold_ratio", "stk_mkv_ratio", "ratio")),
                "period": holding_period(r),
            }
            for r in holding_rows
        ]
        period = max((str(r.get("period") or "") for r in holdings), default="")
        holdings = [r for r in holdings if str(r.get("period") or "") == period]
        holdings.sort(
            key=lambda r: r["weight"] if r["weight"] is not None else -1, reverse=True
        )
        facts = {
            k: detail.get(k)
            for k in (
                "fund_company",
                "fund_manager",
                "benchmark",
                "invest_strategy",
                "target",
                "custodian_bank",
                "trade_date",
            )
        }
        facts["benchmark"] = present_benchmark(facts.get("benchmark"))
        facts["scale"] = present_scale(detail.get("scale"))
        facts["target"] = first(detail, "target", "invest_target")
        return {
            "instrument": info,
            "metrics": metrics,
            "holdings": holdings[:10],
            "facts": facts,
            "errors": [e for _, e in done if e] + errors_extra,
            "as_of": detail.get("trade_date"),
        }
    # Listed ETF: exchange price and OTC NAV are never conflated.
    code = asset.normalized_code
    ts_code = asset.output("ts_code")
    done = await asyncio.gather(
        read("/api/v1/findata/etf/basic", {"ts_code": ts_code}),
        read(
            "/api/v1/findata/fund/portfolio",
            {"ts_code": ts_code, "limit": 30},
        ),
        read(f"/api/fund/{code}", ifund=True),
    )
    base = next(iter(rows(done[0][0])), {})
    holdings = rows(done[1][0])
    ifund_base, ifund_detail = ifund_detail_blob(obj(done[2][0]))
    benchmark = present_benchmark(
        first(base, "index_name", "track_index") or ifund_detail.get("benchmark")
    )
    holdings = [
        {
            "name": r.get("name") or r.get("symbol"),
            "symbol": r.get("symbol"),
            "weight": number(r.get("stk_mkv_ratio")),
            "period": holding_period(r),
        }
        for r in holdings
    ]
    period = max((str(r.get("period") or "") for r in holdings), default="")
    return {
        "instrument": {
            **subject(asset),
            "name": first(base, "name", "extname", "csname")
            or first(ifund_detail, "fund_name", "name")
            or ifund_base.get("name"),
            "fund_type": present_fund_type(first(base, "fund_type"), "ETF"),
        },
        "metrics": fund_metrics_from_detail(ifund_detail),
        "facts": {
            "fund_company": first(base, "mgr_name")
            or ifund_detail.get("fund_company"),
            "benchmark": benchmark,
            "custodian_bank": first(base, "custod_name")
            or ifund_detail.get("custodian_bank"),
            "management_fee": base.get("mgt_fee"),
            "list_date": iso_date(first(base, "list_date")) or first(base, "list_date"),
            "trade_date": ifund_detail.get("trade_date"),
        },
        "holdings": [r for r in holdings if str(r.get("period") or "") == period][:10],
        "errors": [e for _, e in done if e],
        "as_of": ifund_detail.get("trade_date"),
    }


def _open_metric(key, value, unit, *, as_of=None, source=""):
    text = _decimal_text(value)
    return {
        "key": key,
        "value": text,
        "unit": unit,
        "available": text is not None,
        "as_of": as_of,
        "source": source,
    }


async def gold_detail(asset):
    """黄金详情只读已上线的表。美元指数读 usd_index_daily，空表或不足两天就留空。"""
    from .quotes import load_precious_quotes

    tips_payload, tips_error = await read(
        "/api/v1/findata/rate/us-trycr",
        {"limit": 2, "fields": "date,y10"},
    )
    tips = _latest_row(tips_payload)
    try:
        _raw, precious = load_precious_quotes(["XAUUSD", "XAGUSD"])
    except Exception:
        precious = {}
    gold = precious.get("xauusd") or {}
    silver = precious.get("xagusd") or {}
    gold_px = _as_decimal(gold.get("last"))
    silver_px = _as_decimal(silver.get("last"))
    intraday_ratio = (
        _decimal_text(gold_px / silver_px)
        if gold_px is not None and silver_px not in (None, 0)
        else None
    )
    gsr_payload, gsr_error = await _read_open_rows(
        "metal_indicator_daily",
        fields="trade_date,gsr",
    )
    gsr = _latest_row(gsr_payload)
    cot_payload, cot_error = await read(
        "/v1/datasets/cftc_comex_gold/rows",
        {"limit": 1, "fields": "report_date,noncomm_net"},
    )
    cot = _latest_row(cot_payload)
    holding_payload, holding_error = await read(
        "/v1/datasets/issuer_bullion_holding/rows",
        {"code": "GLD", "limit": 1, "fields": "as_of,tons"},
    )
    holding = _latest_row(holding_payload)
    change_payload, change_error = await _read_open_rows(
        "bullion_holding_change",
        code="GLD",
        fields="as_of,change_tons,prev_as_of",
    )
    change = _latest_row(change_payload)
    dxy_rows, dxy_short = await _open_table_rows("usd_index_daily", limit=2, min_rows=2)
    dxy_usable = [row for row in dxy_rows if row.get("dxy") not in (None, "")]
    dxy_error = None
    dxy_source = "open_financedb:usd_index_daily"
    if len(dxy_usable) >= 2 and not dxy_short:
        dxy_row = max(dxy_usable, key=lambda row: str(row.get("trade_date") or ""))
    else:
        dxy_row = {}
    ratio = intraday_ratio or _decimal_text(gsr.get("gsr"))
    ratio_as_of = gold.get("time") if intraday_ratio else gsr.get("trade_date")
    ratio_source = (
        "open_financedb:rt_precious"
        if intraday_ratio
        else "open_financedb:metal_indicator_daily"
    )
    metrics = [
        _open_metric(
            "tips",
            tips.get("y10"),
            "%",
            as_of=tips.get("date"),
            source="open_financedb:us_trycr",
        ),
        metric(
            "dxy",
            dxy_row.get("dxy"),
            "",
            as_of=dxy_row.get("trade_date"),
            source=dxy_source,
        ),
        _open_metric(
            "gold_silver",
            ratio,
            "x",
            as_of=ratio_as_of,
            source=ratio_source,
        ),
        _open_metric(
            "cot",
            cot.get("noncomm_net") or cot.get("net_noncomm"),
            "contracts",
            as_of=cot.get("report_date"),
            source="open_financedb:cftc_comex_gold",
        ),
        _open_metric(
            "gld_tons",
            holding.get("tons"),
            "tonnes",
            as_of=holding.get("as_of"),
            source="open_financedb:issuer_bullion_holding",
        ),
        _open_metric(
            "gld_change",
            change.get("change_tons"),
            "tonnes",
            as_of=change.get("as_of"),
            source="open_financedb:bullion_holding_change",
        ),
    ]
    errors = [
        item
        for item in (tips_error, gsr_error, cot_error, holding_error, change_error, dxy_error)
        if item
    ]
    return {
        "instrument": {
            **subject(asset),
            "name": (
                "XAUUSD"
                if asset.market == "GLOBAL"
                else "Au(T+D)" if asset.normalized_code == "AUTD" else "Au99.99"
            ),
        },
        "metrics": metrics,
        "errors": errors,
        "as_of": tips.get("date") or gsr.get("trade_date"),
        "facts": {
            "quote_unit": "USD / troy oz" if asset.market == "GLOBAL" else "CNY / g",
            "grams_per_ounce": "31.1034768",
        },
    }


@router.get("/detail")
async def instrument_detail(asset: AssetIdentity = Depends(identity)):
    if asset.asset_kind == "metal":
        return await gold_detail(asset)
    if asset.asset_kind in {"fund", "etf"}:
        return await fund_detail(asset)
    return await stock_detail(asset)
