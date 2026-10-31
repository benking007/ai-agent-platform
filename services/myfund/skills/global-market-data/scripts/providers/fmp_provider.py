#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Financial Modeling Prep（FMP）数据源。免费注册 key（https://site.financialmodelingprep.com/developer/docs），
免费档约 250 requests/天；三表一次最多 5 期。无 key 时本 provider 不可用。"""

from .common import get_key, http_get_json, to_float

NAME = "fmp"
PRIORITY = 2
# FMP 2025-08-31 后迁移到 stable API（旧 /api/v3/ 已停用，返回 403 Legacy Endpoint）
BASE = "https://financialmodelingprep.com/stable"

STATEMENT_PATH = {"income": "income-statement", "balance": "balance-sheet-statement", "cash": "cash-flow-statement"}


def _key():
    return get_key("FMP_API_KEY", "fmp_key")


def _req(path, params):
    key = _key()
    if not key:
        raise RuntimeError("FMP 需要免费 API key：注册 https://site.financialmodelingprep.com/developer/docs 后执行 gmd.py config set fmp_key <key>（或设环境变量 FMP_API_KEY）")
    params = dict(params)
    params["apikey"] = key
    data = http_get_json(f"{BASE}/{path}", params=params, timeout=40)
    if isinstance(data, dict) and data.get("Error Message"):
        raise RuntimeError(f"FMP 错误: {data['Error Message']}")
    return data


def financials(symbol, statement="income", period="annual", limit=5):
    path = STATEMENT_PATH.get(str(statement).lower())
    if not path:
        raise RuntimeError(f"未知报表: {statement}（income/balance/cash）")
    # stable API：symbol 必须用 query 参数。免费档 limit 最大 5，超限 API 会报错。
    data = _req(path, {
        "symbol": symbol,
        "period": "quarter" if period == "quarterly" else "annual",
        "limit": str(int(limit or 5)),
    })
    if not isinstance(data, list) or not data:
        raise RuntimeError(f"FMP 无{statement}数据: {symbol}（免费档可能不支持，或检查 key 状态）")
    rows = []
    for r in data:
        row = {}
        for k, v in r.items():
            if isinstance(v, (dict, list)):
                continue
            if isinstance(v, str):
                v = to_float(v) if k not in ("date", "symbol", "cik", "filingDate", "acceptedDate", "link", "finalLink", "period", "reportedCurrency", "calendarYear") else v
            if v is not None:
                row[k] = v
        if "date" in row:
            row["fiscal_date"] = row.pop("date")
        rows.append(row)
    return rows, symbol


def overview(symbol):
    data = _req("profile", {"symbol": symbol})
    if not isinstance(data, list) or not data:
        raise RuntimeError(f"FMP 无概况: {symbol}")
    r = data[0]
    keys = ["companyName", "industry", "sector", "country", "exchange", "currency", "marketCap",
            "pe", "pb", "beta", "price", "eps", "lastAnnualDividend", "isEtf", "isActivelyTrading", "description"]
    return [{k: r.get(k) for k in keys}], symbol


def quote(symbol):
    data = _req("quote", {"symbol": symbol})
    if not isinstance(data, list) or not data:
        raise RuntimeError(f"FMP 无报价: {symbol}")
    r = data[0]
    return [{
        "symbol": r.get("symbol"),
        "datetime": r.get("date") or r.get("timestamp"),
        "price": to_float(r.get("price")),
        "change": to_float(r.get("change")),
        "change_percent": to_float(r.get("changePercentage")),
        "open": to_float(r.get("open")),
        "high": to_float(r.get("dayHigh")),
        "low": to_float(r.get("dayLow")),
        "volume": to_float(r.get("volume")),
        "previous_close": to_float(r.get("previousClose")),
        "market_cap": to_float(r.get("marketCap")),
        "currency": r.get("currency"),
    }], symbol


def earnings_calendar(frm=None, to=None, symbol=None, limit=30):
    """全市场盈利日历（未来期间 EPS/营收预期）；可带 symbol 只查单只"""
    params = {}
    if frm:
        params["from"] = frm
    if to:
        params["to"] = to
    if symbol:
        params["symbol"] = symbol
    if not frm and not to:
        import datetime
        params["from"] = datetime.date.today().isoformat()
    data = _req("earnings-calendar", params)
    if not isinstance(data, list) or not data:
        raise RuntimeError("FMP 盈利日历无数据（免费档可能仅近期窗口）")
    rows = []
    for r in data[: int(limit)]:
        rows.append({
            "symbol": r.get("symbol"),
            "date": r.get("date"),
            "eps_estimated": to_float(r.get("epsEstimated")),
            "eps_actual": to_float(r.get("epsActual")),
            "revenue_estimated": to_float(r.get("revenueEstimated")),
            "revenue_actual": to_float(r.get("revenueActual")),
            "last_updated": r.get("lastUpdated"),
        })
    return rows, f"{symbol or '全市场'}"


def executives(symbol):
    """公司高管（FMP key-executives）"""
    data = _req("key-executives", {"symbol": symbol})
    if not isinstance(data, list) or not data:
        raise RuntimeError(f"FMP 无高管数据: {symbol}")
    rows = [{"title": r.get("title"), "name": r.get("name"), "pay": to_float(r.get("pay")),
             "currency_pay": r.get("currencyPay"), "gender": r.get("gender"),
             "year_born": r.get("yearBorn"), "title_since": r.get("titleSince"),
             "active": r.get("active")} for r in data]
    return rows, symbol


def peers(symbol):
    """可比公司（FMP stock-peers）"""
    data = _req("stock-peers", {"symbol": symbol})
    if not isinstance(data, list) or not data:
        raise RuntimeError(f"FMP 无可比公司: {symbol}")
    rows = [{"symbol": r.get("symbol"), "company_name": r.get("companyName"),
             "price": to_float(r.get("price")), "market_cap": to_float(r.get("mktCap"))} for r in data]
    return rows, symbol


def estimates(symbol, period="annual", limit=10):
    """分析师一致预期（营收/EBITDA/EBIT/净利润/EPS 的低-高-均值区间）。
    免费档仅年度可用（period=quarterly 需付费）。"""
    if str(period).lower() == "quarterly":
        raise RuntimeError("FMP 免费档 analyst-estimates 仅年度可用（季度需付费档）；请用 period=annual")
    data = _req("analyst-estimates", {"symbol": symbol, "period": "annual", "limit": str(int(limit or 10))})
    if not isinstance(data, list) or not data:
        raise RuntimeError(f"FMP 无盈利预测数据: {symbol}")
    KEYS = ("revenueLow", "revenueHigh", "revenueAvg", "ebitdaLow", "ebitdaHigh", "ebitdaAvg",
            "ebitLow", "ebitHigh", "ebitAvg", "netIncomeLow", "netIncomeHigh", "netIncomeAvg",
            "epsLow", "epsHigh", "epsAvg", "numberOfAnalysts", "period")
    rows = []
    for r in data:
        row = {"fiscal_date": r.get("date"), "symbol": r.get("symbol")}
        for k in KEYS:
            v = r.get(k)
            if v is not None:
                row[k] = to_float(v) if isinstance(v, str) else v
        rows.append(row)
    rows.reverse()  # 按时间从旧到新
    return rows, symbol


def bars(symbol, interval="1d", start=None, end=None, limit=None):
    if str(interval).lower() not in ("1d", "day", "daily"):
        raise RuntimeError("FMP 仅提供日线（EOD）；分钟线请用 yfinance/Twelve Data")
    data = _req("historical-price-eod/full", {"symbol": symbol})
    # stable API 返回 list（无 adjClose 字段）
    if not isinstance(data, list) or not data:
        raise RuntimeError(f"FMP 无历史行情: {symbol}")
    rows = []
    for r in data:
        d = r.get("date", "")
        if start and d < start:
            continue
        if end and d > end:
            continue
        rows.append({
            "date": d,
            "open": to_float(r.get("open")),
            "high": to_float(r.get("high")),
            "low": to_float(r.get("low")),
            "close": to_float(r.get("close")),
            "adj_close": to_float(r.get("adjClose")) or to_float(r.get("close")),
            "volume": to_float(r.get("volume")),
        })
    if limit:
        rows = rows[: int(limit)]
    if not rows:
        raise RuntimeError(f"FMP 区间内无行情: {symbol}")
    return rows, symbol


def dividends(symbol, limit=20):
    data = _req("dividends", {"symbol": symbol})
    if not isinstance(data, list) or not data:
        raise RuntimeError(f"FMP 无分红: {symbol}")
    rows = []
    for r in data[: int(limit)]:
        amt = to_float(r.get("dividend"))
        if amt is None:
            amt = to_float(r.get("adjDividend"))
        rows.append({
            "date": r.get("date") or r.get("paymentDate"),
            "amount": amt,
            "ex_date": r.get("date"),
            "payment_date": r.get("paymentDate"),
        })
    if not rows:
        raise RuntimeError(f"FMP 无分红: {symbol}")
    return rows, symbol


def splits(symbol, limit=20):
    data = _req("splits", {"symbol": symbol})
    if not isinstance(data, list) or not data:
        raise RuntimeError(f"FMP 无拆股: {symbol}")
    rows = []
    for r in data[: int(limit)]:
        num = to_float(r.get("numerator"))
        den = to_float(r.get("denominator"))
        ratio = None
        if num is not None and den:
            ratio = num / den
        rows.append({"date": r.get("date"), "ratio": ratio, "split_type": r.get("splitType")})
    if not rows:
        raise RuntimeError(f"FMP 无拆股: {symbol}")
    return rows, symbol


def earnings_dates(symbol, limit=12):
    data = _req("earnings", {"symbol": symbol})
    if not isinstance(data, list) or not data:
        raise RuntimeError(f"FMP 无盈利日期: {symbol}")
    rows = []
    for r in data[: int(limit)]:
        est = to_float(r.get("epsEstimated"))
        act = to_float(r.get("epsActual"))
        surprise = None
        if est and act is not None:
            surprise = round((act - est) / abs(est) * 100, 4)
        rows.append({
            "date": r.get("date"),
            "eps_estimate": est,
            "reported_eps": act,
            "surprise_pct": surprise,
            "revenue_estimated": to_float(r.get("revenueEstimated")),
            "revenue_actual": to_float(r.get("revenueActual")),
        })
    return rows, symbol


def fund(symbol):
    """ETF/基金概况。免费档 etf/info 不可用，用 profile。无晨星评级。"""
    data = _req("profile", {"symbol": symbol})
    if not isinstance(data, list) or not data:
        raise RuntimeError(f"FMP 无基金/ETF 概况: {symbol}")
    r = data[0]
    if r.get("isEtf") is False and r.get("isFund") is False:
        raise RuntimeError(f"FMP profile 不是 ETF/基金: {symbol}")
    row = {
        "symbol": r.get("symbol") or symbol,
        "name": r.get("companyName"),
        "type": "ETF" if r.get("isEtf") else "Fund",
        "fund_family": None,
        "category": r.get("industry") or r.get("sector"),
        "total_assets": to_float(r.get("marketCap")),
        "expense_ratio": None,
        "net_expense_ratio": None,
        "turnover": None,
        "inception": r.get("ipoDate"),
        "ytd_return": None,
        "3y_return": None,
        "5y_return": None,
        "10y_return": None,
        "morningstar_rating": None,
        "morningstar_risk": None,
        "currency": r.get("currency"),
        "exchange": r.get("exchange"),
        "description": r.get("description"),
    }
    return [row], symbol


def search(query, limit=10):
    data = _req("search-symbol", {"query": query})
    if not isinstance(data, list) or not data:
        raise RuntimeError(f"FMP 无搜索结果: {query}")
    rows = []
    for r in data[: int(limit)]:
        rows.append({
            "symbol": r.get("symbol"),
            "name": r.get("name"),
            "exchange": r.get("exchangeShortName") or r.get("stockExchange"),
            "type": r.get("type"),
            "currency": r.get("currency"),
            "country": r.get("exchange"),
        })
    return rows, query


COMMODITY_SYMBOL = {
    "gold": "GCUSD", "silver": "SIUSD", "btc": "BTCUSD", "eth": "ETHUSD",
    "bitcoin": "BTCUSD", "ethereum": "ETHUSD", "brent": "BZUSD",
}


def commodity_symbol(alias):
    key = str(alias).strip().lower()
    if key in COMMODITY_SYMBOL:
        return COMMODITY_SYMBOL[key]
    raw = str(alias).strip().upper()
    if raw in ("GCUSD", "SIUSD", "BTCUSD", "ETHUSD", "BZUSD"):
        return raw
    raise RuntimeError(
        f"FMP 免费档商品仅 gold/silver/brent/btc/eth（GCUSD/SIUSD/BZUSD/BTCUSD/ETHUSD），不支持 {alias}"
    )
