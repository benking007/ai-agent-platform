#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""yfinance（Yahoo 非官方，无 key）数据源：行情/财务/概况/新闻/商品/搜索
依赖 yfinance + pandas，缺失时本 provider 整体不可用（由上层路由降级）。"""

from .common import to_float

NAME = "yfinance"
PRIORITY = 1  # 数字越小越优先

# 系统代理失效时（如 127.0.0.1:7897 未运行）yfinance/curl_cffi 会全部连接失败，
# 必须在本模块 import yfinance 之前移除代理环境变量，走直连
import os as _os
for _k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
    _os.environ.pop(_k, None)

try:
    import yfinance as _yf
    import pandas as _pd

    AVAILABLE = True
except ImportError:
    _yf = None
    AVAILABLE = False

INTERVAL_MAP = {
    "1d": "1d", "1wk": "1wk", "1mo": "1mo",
    "1m": "1m", "2m": "2m", "5m": "5m", "15m": "15m", "30m": "30m", "60m": "60m", "1h": "1h",
    "day": "1d", "week": "1wk", "month": "1mo",
}

# 商品/常用资产别名 → yfinance 符号
SYMBOL_MAP = {
    "gold": "GC=F", "xauusd": "GC=F", "gld": "GC=F", "黄金": "GC=F",
    "silver": "SI=F", "xagusd": "SI=F", "slv": "SI=F", "白银": "SI=F",
    "crude": "CL=F", "oil": "CL=F", "wti": "CL=F", "brent": "BZ=F", "原油": "CL=F", "布伦特": "BZ=F",
    "copper": "HG=F", "铜": "HG=F", "aluminum": "ALI=F", "aluminium": "ALI=F", "铝": "ALI=F",
    "natgas": "NG=F", "天然气": "NG=F", "heatingoil": "HO=F", "ho": "HO=F", "取暖油": "HO=F",
    "gasoline": "RB=F", "rbob": "RB=F", "汽油": "RB=F",
    "wheat": "ZW=F", "srw": "ZW=F", "小麦": "ZW=F", "hrw": "KE=F", "硬红冬麦": "KE=F",
    "corn": "ZC=F", "玉米": "ZC=F", "soybean": "ZS=F", "soybeans": "ZS=F", "大豆": "ZS=F",
    "soyoil": "ZL=F", "豆油": "ZL=F", "soymeal": "ZM=F", "豆粕": "ZM=F",
    "cotton": "CT=F", "棉花": "CT=F", "sugar": "SB=F", "糖": "SB=F",
    "coffee": "KC=F", "咖啡": "KC=F", "cocoa": "CC=F", "可可": "CC=F",
    "cattle": "LE=F", "活牛": "LE=F", "hogs": "HE=F", "瘦肉猪": "HE=F",
    "platinum": "PL=F", "铂金": "PL=F", "palladium": "PA=F", "钯金": "PA=F",
    "btc": "BTC-USD", "bitcoin": "BTC-USD",
    "eth": "ETH-USD", "ethereum": "ETH-USD", "usd": "DX-Y.NYB", "dxy": "DX-Y.NYB", "美元指数": "DX-Y.NYB",
    "spx": "^GSPC", "nasdaq": "^IXIC", "dji": "^DJI", "vix": "^VIX",
    "标普500": "^GSPC", "纳指": "^IXIC", "道指": "^DJI", "恐慌指数": "^VIX",
    "zq": "ZQ=F", "fedfunds_fut": "ZQ=F", "ff_fut": "ZQ=F",
}


def resolve_symbol(symbol):
    return SYMBOL_MAP.get(str(symbol).lower(), symbol)


def _bars_df(symbol, interval, start=None, end=None, limit=None):
    t = _yf.Ticker(symbol)
    if start or end:
        h = t.history(start=start, end=end, interval=interval, auto_adjust=False)
    else:
        period = "max" if limit is None else _period_for_limit(interval, limit)
        h = t.history(period=period, interval=interval, auto_adjust=False)
    if h is None or h.empty:
        return None
    return h


def _period_for_limit(interval, limit):
    n = max(int(limit or 100), 5)
    if interval in ("1d",):
        return "max" if n > 1000 else ("10y" if n > 250 else "2y")
    if interval in ("1wk", "1mo"):
        return "max"
    return "60d"  # 分钟线 yfinance 限制最近 60 天


def bars(symbol, interval="1d", start=None, end=None, limit=None, adjusted=True):
    if not AVAILABLE:
        raise RuntimeError("yfinance 未安装（pip install yfinance pandas），无法使用该数据源")
    interval = INTERVAL_MAP.get(str(interval).lower(), "1d")
    sym = resolve_symbol(symbol)
    h = _bars_df(sym, interval, start, end, limit)
    if h is None or h.empty:
        raise RuntimeError(f"yfinance 无数据: {symbol}")
    rows = []
    close_col = "Adj Close" if (adjusted and "Adj Close" in h.columns) else "Close"
    for idx, r in h.iterrows():
        row = {
            "date": str(idx.date()) if hasattr(idx, "date") else str(idx),
            "open": to_float(r.get("Open")),
            "high": to_float(r.get("High")),
            "low": to_float(r.get("Low")),
            "close": to_float(r.get("Close")),
        }
        if adjusted and "Adj Close" in h.columns:
            row["adj_close"] = to_float(r.get("Adj Close"))
        row["volume"] = to_float(r.get("Volume"))
        rows.append(row)
    rows.reverse()
    if limit:
        rows = rows[: int(limit)]
    return rows, sym


def quote(symbol):
    if not AVAILABLE:
        raise RuntimeError("yfinance 未安装")
    sym = resolve_symbol(symbol)
    t = _yf.Ticker(sym)
    h = t.history(period="5d", auto_adjust=False)
    if h is None or h.empty:
        raise RuntimeError(f"yfinance 无报价: {symbol}")
    last = h.iloc[-1]
    prev = h.iloc[-2] if len(h) > 1 else last
    change = to_float(last["Close"]) - to_float(prev["Close"])
    pct = (change / to_float(prev["Close"]) * 100) if to_float(prev["Close"]) else None
    info = {}
    try:
        fi = t.fast_info
        info = {"market_cap": getattr(fi, "market_cap", None), "currency": getattr(fi, "currency", None)}
    except Exception:
        pass
    return [{
        "symbol": sym,
        "datetime": str(last.name.date()),
        "open": to_float(last.get("Open")),
        "high": to_float(last.get("High")),
        "low": to_float(last.get("Low")),
        "price": to_float(last.get("Close")),
        "previous_close": to_float(prev.get("Close")),
        "change": change,
        "change_percent": round(pct, 4) if pct is not None else None,
        "volume": to_float(last.get("Volume")),
        **info,
    }], sym


def financials(symbol, statement="income", period="annual", limit=None):
    if not AVAILABLE:
        raise RuntimeError("yfinance 未安装")
    sym = resolve_symbol(symbol)
    t = _yf.Ticker(sym)
    if statement == "income":
        df = t.income_stmt if period == "annual" else t.quarterly_income_stmt
    elif statement == "balance":
        df = t.balance_sheet if period == "annual" else t.quarterly_balance_sheet
    elif statement == "cash":
        df = t.cashflow if period == "annual" else t.quarterly_cashflow
    else:
        raise RuntimeError(f"未知报表: {statement}")
    if df is None or df.empty:
        raise RuntimeError(f"yfinance 无{statement}数据: {symbol}")
    rows = []
    for col in df.columns:
        row = {"fiscal_date": str(col.date()) if hasattr(col, "date") else str(col)}
        for idx in df.index:
            v = df.loc[idx, col]
            if isinstance(v, float) and v != v:  # NaN
                row[str(idx)] = None
            elif isinstance(v, (int, float)):
                row[str(idx)] = v
            elif v is None:
                row[str(idx)] = None
            else:
                row[str(idx)] = str(v)
        rows.append(row)
    if limit:
        rows = rows[: int(limit)]
    return rows, sym


def overview(symbol):
    if not AVAILABLE:
        raise RuntimeError("yfinance 未安装")
    sym = resolve_symbol(symbol)
    t = _yf.Ticker(sym)
    info = t.info
    if not info:
        raise RuntimeError(f"yfinance 无概况: {symbol}")
    keys = [
        "longName", "shortName", "sector", "industry", "marketCap", "currency",
        "trailingPE", "forwardPE", "priceToBook", "dividendYield", "trailingEps",
        "earningsGrowth", "revenueGrowth", "profitMargins", "returnOnEquity",
        "beta", "sharesOutstanding", "floatShares", "bookValue", "totalRevenue",
        "grossMargins", "operatingMargins", "targetMeanPrice", "recommendationKey",
        "fiftyTwoWeekHigh", "fiftyTwoWeekLow", "exchange", "website", "longBusinessSummary",
        # 基金/ETF 字段
        "fundFamily", "category", "totalAssets", "expenseRatio", "netExpenseRatio",
        "annualHoldingsTurnover", "fundInceptionDate", "ytdReturn", "threeYearAverageReturn",
        "fiveYearAverageReturn", "tenYearAverageReturn", "morningStarOverallRating",
        "morningStarRiskRating", "legalType", "managementInfo",
    ]
    row = {"symbol": sym}
    for k in keys:
        v = info.get(k)
        if isinstance(v, float) and k in ("dividendYield", "profitMargins", "returnOnEquity", "earningsGrowth", "revenueGrowth", "grossMargins", "operatingMargins"):
            v = round(v, 6)
        row[k] = v
    return [row], sym


def fund(symbol):
    """美国公募基金 / ETF 档案（规模、费率、回报、晨星评级、类别等）。yfinance info"""
    if not AVAILABLE:
        raise RuntimeError("yfinance 未安装")
    sym = resolve_symbol(symbol)
    info = _yf.Ticker(sym).info
    if not info:
        raise RuntimeError(f"yfinance 无基金数据: {symbol}（美股基金用代码如 VFINX/FUSEX；ETF 用 SPY/QQQ）")
    import datetime as _dt
    inc = info.get("fundInceptionDate")
    if inc:
        try:
            inc = _dt.datetime.fromtimestamp(int(inc)).strftime("%Y-%m-%d")
        except Exception:
            inc = str(inc)
    row = {
        "symbol": sym,
        "name": info.get("longName") or info.get("shortName"),
        "type": info.get("legalType") or ("Mutual Fund" if info.get("quoteType") == "MUTUALFUND" else info.get("quoteType")),
        "fund_family": info.get("fundFamily"),
        "category": info.get("category"),
        "total_assets": info.get("totalAssets"),
        "expense_ratio": info.get("expenseRatio"),
        "net_expense_ratio": info.get("netExpenseRatio"),
        "turnover": info.get("annualHoldingsTurnover"),
        "inception": inc,
        "ytd_return": info.get("ytdReturn"),
        "3y_return": info.get("threeYearAverageReturn"),
        "5y_return": info.get("fiveYearAverageReturn"),
        "10y_return": info.get("tenYearAverageReturn"),
        "morningstar_rating": info.get("morningStarOverallRating"),
        "morningstar_risk": info.get("morningStarRiskRating"),
        "currency": info.get("currency"),
        "exchange": info.get("exchange"),
    }
    return [row], sym


def news(symbol, limit=10):
    if not AVAILABLE:
        raise RuntimeError("yfinance 未安装")
    sym = resolve_symbol(symbol)
    t = _yf.Ticker(sym)
    items = t.news
    if not items:
        return [], sym
    rows = []
    for x in items[: int(limit)]:
        c = x.get("content", x)
        rows.append({
            "title": c.get("title", ""),
            "publisher": (c.get("publisher") or {}).get("name", "") if isinstance(c.get("publisher"), dict) else c.get("publisher", ""),
            "published_utc": c.get("pubDate", ""),
            "url": c.get("canonicalUrl", {}).get("url", "") if isinstance(c.get("canonicalUrl"), dict) else "",
            "summary": c.get("summary", ""),
        })
    return rows, sym


def search(query, limit=10):
    if not AVAILABLE:
        raise RuntimeError("yfinance 未安装")
    try:
        res = _yf.Search(query, max_results=int(limit))
        quotes = (res.quotes or []) if hasattr(res, "quotes") else []
    except Exception as e:
        raise RuntimeError(f"yfinance 搜索失败: {e}") from e
    rows = [{
        "symbol": q.get("symbol", ""),
        "name": q.get("shortname") or q.get("longname") or "",
        "exchange": q.get("exchange", ""),
        "type": q.get("quoteType", ""),
        "currency": q.get("currency", ""),
    } for q in quotes]
    if not rows:
        raise RuntimeError(f"yfinance 无搜索结果: {query}")
    return rows, query


def options(symbol, expiry=None, kind="calls", limit=30):
    """期权链（按到期日；不指定则用最近到期日）"""
    if not AVAILABLE:
        raise RuntimeError("yfinance 未安装")
    import datetime as _dt
    sym = resolve_symbol(symbol)
    t = _yf.Ticker(sym)
    exps = list(t.options)
    if not exps:
        raise RuntimeError(f"yfinance 无期权数据: {symbol}")
    if expiry:
        if expiry not in exps:
            want = _dt.date.fromisoformat(expiry)
            exps = [e for e in exps if _dt.date.fromisoformat(e) >= want]
            if not exps:
                raise RuntimeError(f"期权到期日 {expiry} 之后无可用合约（最近: {list(t.options)[:5]}）")
            expiry = exps[0]
    else:
        expiry = exps[0]
    oc = t.option_chain(expiry)
    df = oc.calls if kind == "calls" else oc.puts
    if df is None or df.empty:
        raise RuntimeError(f"yfinance 无 {kind} 数据: {symbol}@{expiry}")
    rows = []
    for _, r in df.iterrows():
        row = {"expiry": expiry, "kind": kind}
        for c in ("contractSymbol", "strike", "lastPrice", "bid", "ask", "change", "percentChange",
                  "volume", "openInterest", "impliedVolatility", "inTheMoney"):
            v = r.get(c)
            if isinstance(v, float) and v != v:
                row[c] = None
            else:
                row[c] = to_float(v) if c not in ("contractSymbol", "inTheMoney") else v
        rows.append(row)
    if limit:
        rows = rows[: int(limit)]
    return rows, f"{sym}@{expiry}"


def dividends(symbol, limit=20):
    if not AVAILABLE:
        raise RuntimeError("yfinance 未安装")
    sym = resolve_symbol(symbol)
    d = _yf.Ticker(sym).dividends
    if d is None or d.empty:
        raise RuntimeError(f"yfinance 无分红历史: {symbol}")
    rows = [{"date": str(idx.date()), "amount": to_float(v)} for idx, v in d.tail(int(limit)).items()]
    rows.reverse()
    return rows, sym


def splits(symbol, limit=20):
    if not AVAILABLE:
        raise RuntimeError("yfinance 未安装")
    sym = resolve_symbol(symbol)
    s = _yf.Ticker(sym).splits
    if s is None or s.empty:
        raise RuntimeError(f"yfinance 无拆股历史: {symbol}")
    rows = [{"date": str(idx.date()), "ratio": to_float(v)} for idx, v in s.tail(int(limit)).items()]
    rows.reverse()
    return rows, sym


def earnings_dates(symbol, limit=12):
    """盈利日历：各期 EPS 预期 vs 实际 vs 惊喜"""
    if not AVAILABLE:
        raise RuntimeError("yfinance 未安装")
    sym = resolve_symbol(symbol)
    ed = _yf.Ticker(sym).earnings_dates
    if ed is None or ed.empty:
        raise RuntimeError(f"yfinance 无盈利日期: {symbol}")
    rows = []
    for idx, r in ed.head(int(limit)).iterrows():
        row = {"date": str(idx.date()) if hasattr(idx, "date") else str(idx)}
        for k, out in (("EPS Estimate", "eps_estimate"), ("Reported EPS", "reported_eps"),
                       ("Surprise(%)", "surprise_pct")):
            v = r.get(k)
            if isinstance(v, float) and v != v:
                row[out] = None
            else:
                row[out] = to_float(v)
        rows.append(row)
    return rows, sym


def consensus(symbol, kind="estimate"):
    """Yahoo 一致预期（卖方研报里 FactSet/IBES 的公开近似，不是 FactSet 终端）。
    kind: estimate/revenue/trend/revisions/growth/targets/recommendations"""
    if not AVAILABLE:
        raise RuntimeError("yfinance 未安装")
    sym = resolve_symbol(symbol)
    t = _yf.Ticker(sym)
    kind = str(kind).lower()
    mapping = {
        "estimate": "earnings_estimate",
        "earnings": "earnings_estimate",
        "revenue": "revenue_estimate",
        "trend": "eps_trend",
        "revisions": "eps_revisions",
        "growth": "growth_estimates",
        "targets": "analyst_price_targets",
        "recommendations": "recommendations",
    }
    attr = mapping.get(kind)
    if not attr:
        raise RuntimeError(f"未知 consensus --kind {kind}。可用: {', '.join(mapping)}")
    data = getattr(t, attr)
    if data is None:
        raise RuntimeError(f"yfinance 无 {kind} 一致预期: {symbol}")
    if isinstance(data, dict):
        row = {"symbol": sym, "kind": kind}
        for k, v in data.items():
            row[str(k)] = to_float(v) if not isinstance(v, str) else v
        if len(row) <= 2:
            raise RuntimeError(f"yfinance 无 {kind} 一致预期: {symbol}")
        return [row], f"{sym}.{kind}"
    if hasattr(data, "empty") and data.empty:
        raise RuntimeError(f"yfinance 无 {kind} 一致预期: {symbol}")
    rows = []
    for idx, r in data.iterrows():
        row = {"symbol": sym, "kind": kind, "period": str(idx)}
        for c in data.columns:
            v = r.get(c)
            if isinstance(v, float) and v != v:
                row[str(c)] = None
            else:
                row[str(c)] = to_float(v) if not isinstance(v, str) else v
        rows.append(row)
    if not rows:
        raise RuntimeError(f"yfinance 无 {kind} 一致预期: {symbol}")
    return rows, f"{sym}.{kind}"


def holders(symbol):
    """机构持仓（按公司，yfinance 前 10 大机构）"""
    if not AVAILABLE:
        raise RuntimeError("yfinance 未安装")
    sym = resolve_symbol(symbol)
    ih = _yf.Ticker(sym).institutional_holders
    if ih is None or ih.empty:
        raise RuntimeError(f"yfinance 无机构持仓: {symbol}")
    rows = []
    for _, r in ih.iterrows():
        row = {"date_reported": str(r.get("Date Reported")) if r.get("Date Reported") is not None else None,
               "holder": r.get("Holder"),
               "shares": to_float(r.get("Shares")),
               "value": to_float(r.get("Value")),
               "pct_held": to_float(r.get("pctHeld")),
               "pct_change": to_float(r.get("pctChange"))}
        rows.append(row)
    return rows, sym
