"""Authenticated, read-only instrument pages. No raw upstream errors or credentials leave here.

Quotes, daily history and disclosed research have independent latency/failure budgets.
A-share daily facts use the product window; public-fund NAV uses iFund HTTP only.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
from datetime import date, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query

from .asset_identity import AssetIdentity, resolve_asset_identity
from .auth import get_current_user
from .db import get_conn
from .proxy import _proxy_get
from .tasksdk.ifund_client import IfundClient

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
                _proxy_get(path, params or {}, timeout=timeout), timeout=timeout + 1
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
    price = (
        number(first(row, "unit_nav", "nav"))
        if nav
        else number(first(row, "last", "price", "current_price", "close"))
    )
    prev = number(first(row, "prev_close", "pre_close", "last_close"))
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
    if change is None and price is not None and prev is not None and prev > 0:
        change = (price / prev - 1) * 100
    stamp = first(
        row,
        "quote_time",
        "time",
        "updated_at",
        "datetime",
        "fetched_at",
        "_fetched_at",
        *(("nav_date", "date", "trade_date") if nav else ("date",)),
    )
    if row.get("update_time"):
        stamp = f"{row.get('date') or ''} {row['update_time']}".strip()
    return {
        "price": price,
        "change_pct": change,
        "prev_close": prev,
        "acc_nav": number(first(row, "accum_nav", "acc_nav")) if nav else None,
        "open": number(first(row, "open", "open_price")),
        "high": number(first(row, "high", "high_price")),
        "low": number(first(row, "low", "low_price")),
        "volume": number(row.get("volume")),
        "amount": number(row.get("amount")),
        "as_of": str(stamp) if stamp else None,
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
    elif asset.asset_kind == "metal":
        key = (
            "hf_XAU"
            if asset.market == "GLOBAL"
            else "gds_AUTD" if asset.normalized_code == "AUTD" else "AU9999"
        )
        path = (
            "/api/v1/realtime/sge"
            if key == "AU9999"
            else "/api/v1/realtime/precious-metals"
        )
        payload, error = await read(path, {"products": key}, timeout=8)
        row = next(
            (
                r
                for r in rows(payload)
                if str(
                    first(r, "product_key", "product", "symbol", "code") or ""
                ).upper()
                == key.upper()
            ),
            None,
        )
        if row is None and len(rows(payload)) == 1:
            row = rows(payload)[0]
        row = dict(row or {})
        # Implied previous-close is explicitly marked untrusted by the metal source.
        flags = row.get("field_flags") or {}
        close_flag = flags.get("last_close") or {}
        if close_flag and not (
            close_flag.get("trusted") is True
            and close_flag.get("status") in {"source_value", "jin.js_overlay"}
        ):
            row.pop("last_close", None)
        result = quote_row(row, asset, path)
    else:
        symbol = asset.output("realtime")
        payload, error = await read(
            "/api/v1/realtime/quotes", {"symbols": symbol}, timeout=8
        )
        data = rows(payload)
        row = dict(data[0] if data else {})
        if isinstance(payload, dict) and not first(
            row, "quote_time", "time", "updated_at", "datetime"
        ):
            fetched = payload.get("fetched_at")
            if fetched:
                row["_fetched_at"] = fetched
        result = quote_row(row, asset, "fin-data · quote")
    return {
        "instrument": subject(asset),
        "quote": result,
        "errors": [error] if error else [],
    }


def history_points(
    payload, *, value_keys=("close",), date_keys=("trade_date", "date", "nav_date")
):
    points = {}
    for row in rows(payload):
        day = iso_date(first(row, *date_keys))
        value = number(first(row, *value_keys))
        if day and value is not None and value > 0:
            points[day] = {"date": day, "value": value}
    return [points[k] for k in sorted(points)]


@router.get("/history")
async def instrument_history(
    asset: AssetIdentity = Depends(identity),
    range: Literal["1m", "3m", "6m", "1y", "3y"] = "1y",
):
    start = (date.today() - timedelta(days=RANGES[range])).isoformat()
    params = {
        "ts_code": asset.output("ts_code"),
        "start_date": start.replace("-", ""),
        "end_date": date.today().strftime("%Y%m%d"),
        "limit": 1500,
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
            path = "/api/v1/composite/gold-snapshot"
            windows = []
            cursor = date.fromisoformat(start)
            while cursor <= date.today():
                end = min(cursor + timedelta(days=365), date.today())
                windows.append(
                    {
                        "start_date": cursor.isoformat(),
                        "end_date": end.isoformat(),
                        "limit": 500,
                    }
                )
                cursor = end + timedelta(days=1)
            pieces = await asyncio.gather(*(read(path, p) for p in windows))
            payload = {"items": [r for p, _ in pieces for r in rows(p)]}
            errors.extend(e for _, e in pieces if e)
            error = None
            points = history_points(payload, value_keys=("xau_usd",))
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
        # This compatibility URL reads maintained market_daily_kline, not the
        # discontinued XTick feed. Its prices are explicitly unadjusted.
        path = "/api/v1/xtick/kline-local"
        payload, error = await read(
            path,
            {
                "symbol": asset.output("ts_code"),
                "period": "1d",
                "start_date": start,
                "end_date": date.today().isoformat(),
                "limit": 1000,
            },
            timeout=8,
        )
        points = [
            p
            for p in history_points(payload)
            if start <= p["date"] <= date.today().isoformat()
        ]
        source = path
        if error:
            errors.append(error)
        error = None
        if len(points) < 2:
            # Optional auxiliary source, never splice adjusted Yahoo points into
            # local unadjusted history or silently relabel their price basis.
            fallback, fallback_error = await read(
                "/api/v1/web/history",
                {
                    "symbol": asset.normalized_code,
                    "market": "HK",
                    "days": RANGES[range],
                },
            )
            fallback_points = [
                p
                for p in history_points(fallback)
                if start <= p["date"] <= date.today().isoformat()
            ]
            if len(fallback_points) > 1:
                payload, points = fallback, fallback_points
                basis, source = "adjusted", "yfinance · adjusted daily"
            if fallback_error:
                errors.append(fallback_error)
    elif asset.market == "US":
        # This endpoint explicitly uses auto_adjust=True. Never call raw daily 'adjusted'.
        path = "/api/v1/web/history"
        payload, error = await read(
            path,
            {
                "symbol": asset.normalized_code,
                "market": asset.market,
                "days": RANGES[range],
            },
        )
        points = history_points(payload)
        basis, source = "adjusted", "yfinance · adjusted daily"
    else:
        path = (
            "/api/v1/findata/etf/daily"
            if asset.asset_kind in {"etf", "fund"}
            else "/api/v1/findata/stock/quote/daily"
        )
        payload, error = await read(path, params)
        points = history_points(payload)
        source = path
    if error:
        errors.append(error)
    points = [p for p in points if p["date"] >= start]
    return {
        "instrument": subject(asset),
        "range": range,
        "points": points,
        "basis": basis,
        "source": source,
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
    source = "fin-data · Onepage" if onepage else "fin-data · financials"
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
        data = sorted(
            rows(raw.get(table)),
            key=lambda r: str(r.get("end_date") or ""),
            reverse=True,
        )[:3]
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


async def stock_detail(asset):
    is_cn = asset.market in {"SH", "SZ", "BJ", "CN"}
    path = (
        "/api/v1/composite/onepage"
        if is_cn
        else f"/api/v1/composite/{asset.market.lower()}-stock-dossier"
    )
    plans = [
        read(
            path,
            (
                {"code": asset.normalized_code}
                if is_cn or asset.market == "HK"
                else {"symbol": asset.normalized_code}
            ),
        )
    ]
    if not is_cn:
        plans += [
            read(
                "/api/v1/web/quote",
                {
                    "symbol": asset.normalized_code,
                    "market": asset.market,
                    "source": "yfinance",
                },
            )
        ]
        plans += [
            read(
                f"/api/v1/findata/{asset.market.lower()}/fina/{table}",
                {
                    "ts_code": asset.output("ts_code") or asset.normalized_code,
                    "limit": 3,
                },
            )
            for table in ("income", "balancesheet", "cashflow")
        ]
    master_market = asset.output("ts_code").split(".")[-1] if is_cn else asset.market
    plans.append(
        read(f"/api/v1/instruments/{master_market}/{asset.normalized_code}", timeout=6)
    )
    done = await asyncio.gather(*plans)
    errors = [e for _, e in done if e]
    onepage, dossier = (obj(done[0][0]), {}) if is_cn else ({}, obj(done[0][0]))
    web = obj(done[1][0]) if not is_cn else {}
    statements = dict(
        zip(("income", "balancesheet", "cashflow"), [p for p, _ in done[2:-1]])
    )
    master = obj(obj(done[-1][0]).get("item"))
    basic = obj(dossier.get("fundamentals"))
    info = subject(asset)
    info.update(
        {
            "name": master.get("name")
            or first(onepage, "name")
            or first(dossier, "name", "security_name")
            or basic.get("name")
            or web.get("longname"),
            "name_en": master.get("name_en"),
            "currency": master.get("currency") or info["currency"],
            "list_date": master.get("list_date"),
            "list_status": master.get("list_status"),
            "industry": (onepage.get("industry") or {}).get("label")
            or web.get("industry")
            or basic.get("ind_type"),
            "business_summary": web.get("business_summary"),
            "profile": onepage.get("profile") or {},
        }
    )
    metrics, profitability = stock_metrics(onepage, dossier, web)
    for m in metrics:
        if m["unit"] == "currency":
            m["currency"] = web.get("currency") or info["currency"]
    info["profitability"] = profitability
    nested_errors = (
        onepage.get("errors") or (dossier.get("_meta") or {}).get("failed_fields") or []
    )
    if nested_errors:
        errors.append(
            {
                "code": "partial",
                "source": "fin-data",
                "sections": list(nested_errors)[:30],
                "retryable": True,
            }
        )
    segments = rows((onepage.get("statements") or {}).get("mainbz"))
    # Keep segments in one disclosed reporting period.
    latest = max((str(r.get("end_date") or "") for r in segments), default="")
    segments = [
        {
            "name": r.get("bz_item"),
            "value": number(r.get("bz_sales")),
            "period": r.get("end_date"),
            "currency": r.get("curr_type") or "CNY",
        }
        for r in segments
        if str(r.get("end_date") or "") == latest
    ][:10]
    peers = [
        {
            "symbol": r.get("ts_code"),
            "name": r.get("name"),
            "pe": number(first(r, "pe_ttm", "pe")),
            "pb": number(r.get("pb")),
            "roe": number(r.get("roe")),
        }
        for r in rows(onepage.get("comparable"))[:5]
    ]
    return {
        "instrument": info,
        "metrics": metrics,
        "financials": financial_rows(
            onepage,
            statements,
            dossier,
            "CNY" if is_cn else basic.get("currency") or web.get("financial_currency"),
        ),
        "peers": peers,
        "peers_as_of": obj(onepage.get("comparable")).get("date"),
        "segments": segments,
        "events": events_from(onepage),
        "errors": errors,
        "stale": bool((onepage.get("cache") or {}).get("stale") or web.get("_stale")),
        "as_of": onepage.get("as_of") or basic.get("end_date"),
    }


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
            "fund_type": first(base, "fund_type", "type"),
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
        period = max(
            (str(first(r, "quarter", "period", "end_date") or "") for r in holding_rows),
            default="",
        )
        holdings = [
            {
                "name": first(r, "name", "asset_name"),
                "symbol": first(r, "asset_code", "symbol"),
                "weight": number(first(r, "hold_ratio", "stk_mkv_ratio", "ratio")),
                "period": first(r, "quarter", "period", "end_date"),
            }
            for r in holding_rows
            if str(first(r, "quarter", "period", "end_date") or "") == period
        ]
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
                "scale",
                "custodian_bank",
                "trade_date",
            )
        }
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
    master_market = ts_code.split(".")[-1] if "." in ts_code else "SH"
    done = await asyncio.gather(
        read("/api/v1/findata/etf/basic", {"ts_code": ts_code}),
        read(
            "/api/v1/findata/fund/portfolio",
            {"ts_code": ts_code, "limit": 30},
        ),
        read(f"/api/v1/instruments/{master_market}/{code}", timeout=6),
        read(f"/api/fund/{code}", ifund=True),
    )
    base = next(iter(rows(done[0][0])), {})
    holdings = rows(done[1][0])
    master = obj(obj(done[2][0]).get("item"))
    ifund_base, ifund_detail = ifund_detail_blob(obj(done[3][0]))
    period = max((str(r.get("end_date") or "") for r in holdings), default="")
    benchmark = first(base, "track_index", "index_name") or ifund_detail.get(
        "benchmark"
    )
    return {
        "instrument": {
            **subject(asset),
            "name": first(master, "name")
            or first(base, "name", "extname", "csname")
            or first(ifund_detail, "fund_name", "name")
            or ifund_base.get("name"),
            "fund_type": first(base, "fund_type") or "ETF",
        },
        "metrics": fund_metrics_from_detail(ifund_detail),
        "facts": {
            "fund_company": first(base, "mgr_name")
            or ifund_detail.get("fund_company"),
            "benchmark": benchmark,
            "custodian_bank": first(base, "custod_name")
            or ifund_detail.get("custodian_bank"),
            "management_fee": base.get("mgt_fee"),
            "list_date": first(base, "list_date") or master.get("list_date"),
            "trade_date": ifund_detail.get("trade_date"),
        },
        "holdings": [
            {
                "name": r.get("name") or r.get("symbol"),
                "symbol": r.get("symbol"),
                "weight": number(r.get("stk_mkv_ratio")),
                "period": r.get("end_date"),
            }
            for r in holdings
            if str(r.get("end_date") or "") == period
        ][:10],
        "errors": [e for _, e in done if e],
        "as_of": ifund_detail.get("trade_date"),
    }


async def gold_detail(asset):
    done = await asyncio.gather(
        read("/api/v1/composite/gold-context"),
        read("/api/v1/composite/gold-snapshot", {"limit": 2}),
    )
    context = obj(done[0][0])
    specs = [
        ("tips", "real_rate_tips_10y", "tips_10y_pct", "%"),
        ("dxy", "dxy", "value", ""),
        ("gold_silver", "gold_silver_ratio", "current_ratio", "x"),
        ("cot", "cftc_cot_gold", "noncomm_net", "contracts"),
    ]
    metrics = []
    for key, block, field, unit in specs:
        r = obj(context.get(block))
        metrics.append(
            metric(
                key,
                r.get(field),
                unit,
                as_of=r.get("as_of"),
                source="fin-data · gold context",
            )
        )
    snapshot = next(
        iter(
            sorted(
                rows(done[1][0]),
                key=lambda r: str(r.get("trade_date") or ""),
                reverse=True,
            )
        ),
        {},
    )
    metrics += [
        metric(
            "gld_tons",
            snapshot.get("gld_tons"),
            "tonnes",
            as_of=snapshot.get("trade_date"),
            source="fin-data · gold snapshot",
        ),
        metric(
            "gld_change",
            snapshot.get("gld_tons_chg"),
            "tonnes",
            as_of=snapshot.get("trade_date"),
            source="fin-data · gold snapshot",
        ),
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
        "errors": [e for _, e in done if e],
        "as_of": context.get("as_of"),
        "facts": {
            "quote_unit": "USD / troy oz" if asset.market == "GLOBAL" else "CNY / g",
            "grams_per_ounce": 31.1034768,
        },
    }


@router.get("/detail")
async def instrument_detail(asset: AssetIdentity = Depends(identity)):
    if asset.asset_kind == "metal":
        return await gold_detail(asset)
    if asset.asset_kind in {"fund", "etf"}:
        return await fund_detail(asset)
    return await stock_detail(asset)
