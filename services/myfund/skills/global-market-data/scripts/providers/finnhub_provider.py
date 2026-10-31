#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Finnhub 免费档。需 key：https://finnhub.io/register

已封装（2026-09 实测可用）：公司新闻 / 大盘新闻、分析师推荐趋势、
IPO 日历、公司概况+估值指标、开盘状态/休市。
K 线、目标价、标准化三表、分红长序列、宏观日历为付费，不封装。
"""

from datetime import date, datetime, timedelta, timezone

from .common import get_key, http_get_json

NAME = "finnhub"
BASE = "https://finnhub.io/api/v1"
NEWS_CATEGORIES = ("general", "forex", "crypto", "merger")
COMPANY_NEWS_DAYS = 365


def _key():
    return get_key("FINNHUB_API_KEY", "finnhub_key")


def _token():
    key = _key()
    if not key:
        raise RuntimeError(
            "Finnhub 需要免费 API key：注册 https://finnhub.io/register 后执行 gmd.py config set finnhub_key <key>"
        )
    return key


def _get(path, params=None, timeout=40):
    p = dict(params or {})
    p["token"] = _token()
    return http_get_json(f"{BASE}{path}", params=p, timeout=timeout)


def _fmt_ts(ts):
    if not ts:
        return ""
    return datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _news_row(r):
    return {
        "title": r.get("headline"),
        "publisher": r.get("source"),
        "published_utc": _fmt_ts(r.get("datetime")),
        "url": r.get("url"),
        "summary": r.get("summary") or "",
        "category": r.get("category") or "",
        "related": r.get("related") or "",
    }


def company_news(symbol, limit=10):
    today = date.today()
    frm = (today - timedelta(days=COMPANY_NEWS_DAYS)).isoformat()
    data = _get("/company-news", {"symbol": symbol, "from": frm, "to": today.isoformat()})
    if not isinstance(data, list) or not data:
        raise RuntimeError(f"Finnhub 无公司新闻: {symbol}")
    return [_news_row(r) for r in data[: int(limit)]], symbol


def market_news(category="general", limit=10):
    cat = (category or "general").lower()
    if cat not in NEWS_CATEGORIES:
        raise RuntimeError(f"Finnhub 大盘新闻 category 仅支持: {', '.join(NEWS_CATEGORIES)}")
    data = _get("/news", {"category": cat})
    if not isinstance(data, list) or not data:
        raise RuntimeError(f"Finnhub 无大盘新闻: {cat}")
    return [_news_row(r) for r in data[: int(limit)]], cat


def news(symbol=None, limit=10, category=None):
    if symbol:
        return company_news(symbol, limit)
    return market_news(category or "general", limit)


def recommendations(symbol, limit=12):
    data = _get("/stock/recommendation", {"symbol": symbol})
    if not isinstance(data, list) or not data:
        raise RuntimeError(f"Finnhub 无分析师推荐: {symbol}")
    rows = []
    for r in data[: int(limit)]:
        rows.append({
            "symbol": r.get("symbol") or symbol,
            "period": r.get("period"),
            "strong_buy": r.get("strongBuy"),
            "buy": r.get("buy"),
            "hold": r.get("hold"),
            "sell": r.get("sell"),
            "strong_sell": r.get("strongSell"),
        })
    return rows, symbol


def ipo_calendar(frm=None, to=None, limit=30):
    today = date.today()
    start = frm or (today - timedelta(days=30)).isoformat()
    end = to or (today + timedelta(days=30)).isoformat()
    data = _get("/calendar/ipo", {"from": start, "to": end})
    items = (data or {}).get("ipoCalendar") if isinstance(data, dict) else data
    if not isinstance(items, list) or not items:
        raise RuntimeError(f"Finnhub IPO 日历无数据: {start} ~ {end}")
    rows = []
    for r in items[: int(limit)]:
        rows.append({
            "date": r.get("date"),
            "symbol": r.get("symbol"),
            "name": r.get("name"),
            "exchange": r.get("exchange"),
            "status": r.get("status"),
            "price": r.get("price"),
            "number_of_shares": r.get("numberOfShares"),
            "total_shares_value": r.get("totalSharesValue"),
        })
    return rows, f"{start}~{end}"


def overview(symbol):
    profile = _get("/stock/profile2", {"symbol": symbol})
    if not isinstance(profile, dict) or not profile.get("ticker"):
        raise RuntimeError(f"Finnhub 无公司概况: {symbol}")
    metric_wrap = _get("/stock/metric", {"symbol": symbol, "metric": "all"})
    m = (metric_wrap or {}).get("metric") or {}
    cap = profile.get("marketCapitalization")
    if cap is not None:
        cap = float(cap) * 1_000_000
    shares = profile.get("shareOutstanding")
    if shares is not None:
        shares = float(shares) * 1_000_000
    row = {
        "symbol": profile.get("ticker") or symbol,
        "name": profile.get("name"),
        "country": profile.get("country"),
        "currency": profile.get("currency"),
        "exchange": profile.get("exchange"),
        "industry": profile.get("finnhubIndustry"),
        "ipo": profile.get("ipo"),
        "weburl": profile.get("weburl"),
        "market_cap": cap,
        "shares_outstanding": shares,
        "pe_ttm": m.get("peTTM"),
        "forward_pe": m.get("forwardPE"),
        "pb": m.get("pb"),
        "ps_ttm": m.get("psTTM"),
        "beta": m.get("beta"),
        "eps_ttm": m.get("epsTTM"),
        "dividend_yield_ttm": m.get("currentDividendYieldTTM"),
        "roe_ttm": m.get("roeTTM"),
        "roa_ttm": m.get("roaTTM"),
        "net_margin_ttm": m.get("netProfitMarginTTM"),
        "week52_high": m.get("52WeekHigh"),
        "week52_low": m.get("52WeekLow"),
    }
    return [row], symbol


def market_status(exchange="US"):
    data = _get("/stock/market-status", {"exchange": exchange})
    if not isinstance(data, dict) or not data.get("exchange"):
        raise RuntimeError(f"Finnhub 无开盘状态: {exchange}")
    ts = data.get("t")
    return [{
        "exchange": data.get("exchange"),
        "timezone": data.get("timezone"),
        "is_open": data.get("isOpen"),
        "session": data.get("session"),
        "holiday": data.get("holiday"),
        "datetime_utc": _fmt_ts(ts) if ts else "",
    }], exchange


def market_holiday(exchange="US", limit=20):
    data = _get("/stock/market-holiday", {"exchange": exchange})
    items = (data or {}).get("data") if isinstance(data, dict) else data
    if not isinstance(items, list) or not items:
        raise RuntimeError(f"Finnhub 无休市日历: {exchange}")
    rows = []
    for r in items[: int(limit)]:
        rows.append({
            "exchange": exchange,
            "event": r.get("eventName"),
            "date": r.get("atDate"),
            "trading_hour": r.get("tradingHour") or "",
        })
    return rows, exchange
