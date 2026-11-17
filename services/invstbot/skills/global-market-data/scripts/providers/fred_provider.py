#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FRED（圣路易斯联储）数据源。需免费 key（https://fred.stlouisfed.org/docs/api/api_key.html）。
宏观走 series()；指数/VIX/即期汇率/EIA 能源现货日收盘走 market_bars / market_quote。
无 key 时直接报错并给出注册指引。"""

from .common import get_key, http_get_json, to_float

NAME = "fred"
PRIORITY = 1
BASE = "https://api.stlouisfed.org/fred"
DAILY_INTERVALS = {"1d", "day", "daily", "d"}

# 常用宏观序列
SERIES_ALIAS = {
    "gdp": "GDP", "gdp_now": "GDPNOW",
    "cpi": "CPIAUCSL", "core_cpi": "CPILFESL", "ppi": "PPIACO",
    "unrate": "UNRATE", "nonfarm": "PAYEMS", "jolts": "JTSJOL",
    "fedfunds": "FEDFUNDS", "sofr": "SOFR", "dgs1m": "DGS1MO", "dgs3m": "DGS3MO",
    "dgs10": "DGS10", "dgs30": "DGS30", "t10y2y": "T10Y2Y", "t10y3m": "T10Y3M",
    "dfii10": "DFII10", "tips10": "DFII10", "t10yie": "T10YIE",
    "bcom": "BCOM", "wti": "DCOILWTICO", "brent": "DCOILBRENTEU",
    "usd": "DTWEXBGS", "m2": "M2SL", "house": "CSUSHPINSA",
    "零售": "RSXFS", "industrial": "INDPRO", "pmi": "NAPM", "ism": "NAPM", "非农": "PAYEMS",
    "umich": "UMCSENT", "michigan": "UMCSENT",
    "pce": "PCEPI", "core_pce": "PCEPILFE",
    "claims": "ICSA", "initial_claims": "ICSA",
    "target": "DFEDTARU", "dfedtaru": "DFEDTARU", "dfedtarl": "DFEDTARL",
}

# FRED 日度行情（收盘；无 OHLC/成交量）。标普/道指因授权约保留 10 年。
MARKET_SERIES = {
    "SP500": "标普500",
    "NASDAQCOM": "纳斯达克综合",
    "NASDAQ100": "纳斯达克100",
    "DJIA": "道琼斯工业",
    "DJTA": "道琼斯运输",
    "VIXCLS": "CBOE VIX",
    "VXNCLS": "CBOE 纳指100波动率",
    "NIKKEI225": "日经225",
    "DTWEXBGS": "广义美元指数",
    "DTWEXEMEGS": "新兴市场美元指数",
    "DEXUSEU": "美元/欧元",
    "DEXUSUK": "美元/英镑",
    "DEXUSAL": "美元/澳元",
    "DEXCHUS": "人民币/美元",
    "DEXJPUS": "日元/美元",
    "DEXCAUS": "加元/美元",
    "DEXMXUS": "墨西哥比索/美元",
    "DEXKOUS": "韩元/美元",
    "DEXINUS": "印度卢比/美元",
    "DEXSZUS": "瑞士法郎/美元",
    "DCOILWTICO": "WTI 原油现货",
    "DCOILBRENTEU": "Brent 原油现货",
    "DHHNGSP": "亨利港天然气现货",
    "DHOILNYH": "纽约港取暖油现货",
    "DGASUSGULF": "美湾汽油现货",
}

MARKET_ALIASES = {
    "spx": "SP500", "gspc": "SP500", "sp500": "SP500",
    "标普": "SP500", "标普500": "SP500", "标普五百": "SP500",
    "ixic": "NASDAQCOM", "nasdaq": "NASDAQCOM", "nasdaqcom": "NASDAQCOM",
    "纳指": "NASDAQCOM", "纳斯达克": "NASDAQCOM", "纳斯达克综合": "NASDAQCOM",
    "ndx": "NASDAQ100", "nasdaq100": "NASDAQ100", "nas100": "NASDAQ100",
    "纳斯达克100": "NASDAQ100", "纳指100": "NASDAQ100",
    "dji": "DJIA", "djia": "DJIA", "道指": "DJIA", "道琼斯": "DJIA", "道琼斯工业": "DJIA",
    "djt": "DJTA", "djta": "DJTA", "道琼斯运输": "DJTA",
    "vix": "VIXCLS", "vixcls": "VIXCLS", "恐慌指数": "VIXCLS",
    "vxn": "VXNCLS", "vxncls": "VXNCLS",
    "n225": "NIKKEI225", "nikkei": "NIKKEI225", "nikkei225": "NIKKEI225",
    "日经": "NIKKEI225", "日经225": "NIKKEI225",
    "dtwexbgs": "DTWEXBGS", "broaddollar": "DTWEXBGS",
    "广义美元": "DTWEXBGS", "广义美元指数": "DTWEXBGS",
    "dtwexemegs": "DTWEXEMEGS", "新兴市场美元": "DTWEXEMEGS",
    "eurusd": "DEXUSEU", "eur": "DEXUSEU",
    "gbpusd": "DEXUSUK", "gbp": "DEXUSUK",
    "audusd": "DEXUSAL", "aud": "DEXUSAL",
    "usdcny": "DEXCHUS", "cny": "DEXCHUS", "人民币": "DEXCHUS",
    "usdjpy": "DEXJPUS", "jpy": "DEXJPUS", "日元": "DEXJPUS",
    "usdcad": "DEXCAUS", "cad": "DEXCAUS",
    "usdmxn": "DEXMXUS", "mxn": "DEXMXUS",
    "usdkpw": "DEXKOUS", "usdkrw": "DEXKOUS", "krw": "DEXKOUS",
    "usdinr": "DEXINUS", "inr": "DEXINUS",
    "usdchf": "DEXSZUS", "chf": "DEXSZUS",
    "wti现货": "DCOILWTICO", "wtispot": "DCOILWTICO", "原油现货": "DCOILWTICO",
    "brent现货": "DCOILBRENTEU", "brentspot": "DCOILBRENTEU",
    "天然气现货": "DHHNGSP", "henryhub": "DHHNGSP",
}


def _key():
    return get_key("FRED_API_KEY", "fred_key")


def _norm_symbol(symbol):
    s = str(symbol).strip()
    s = s.replace("^", "").replace("=X", "").replace("=x", "")
    s = s.replace(" ", "").replace("_", "").replace("-", "")
    return s.lower()


def resolve_id(name):
    raw = str(name).strip()
    key = _norm_symbol(raw)
    if key in MARKET_ALIASES:
        return MARKET_ALIASES[key]
    low = raw.lower()
    if low in SERIES_ALIAS:
        return SERIES_ALIAS[low]
    if key in SERIES_ALIAS:
        return SERIES_ALIAS[key]
    up = raw.upper()
    if up in MARKET_SERIES:
        return up
    return SERIES_ALIAS.get(key, up)


def resolve_market(symbol):
    """仅匹配指数/汇价/能源现货行情别名，不走宏观别名（避免 bars wti 变成现货）。"""
    raw = str(symbol).strip()
    key = _norm_symbol(raw)
    if key in MARKET_ALIASES:
        return MARKET_ALIASES[key]
    up = raw.upper()
    if up in MARKET_SERIES:
        return up
    return None


def is_market_symbol(symbol):
    return resolve_market(symbol) is not None


def _key_or_die():
    key = _key()
    if not key:
        raise RuntimeError(
            "FRED 需要免费 API key：注册 https://fred.stlouisfed.org/docs/api/api_key.html "
            "后执行 gmd.py config set fred_key <key>（或设环境变量 FRED_API_KEY）"
        )
    return key


def series(series_id, start=None, end=None, limit=100, units=None):
    key = _key_or_die()
    sid = resolve_id(series_id)
    n = int(limit) if limit else 100
    params = {
        "series_id": sid, "api_key": key, "file_type": "json",
        "sort_order": "desc", "limit": str(n),
    }
    if start:
        params["observation_start"] = start
    if end:
        params["observation_end"] = end
    if units:
        params["units"] = units
    data = http_get_json(f"{BASE}/series/observations", params=params, timeout=30)
    err = data.get("error_message") or data.get("error")
    if err:
        raise RuntimeError(f"FRED 错误: {err}")
    obs = data.get("observations", [])
    if not obs:
        raise RuntimeError(f"FRED 无数据: {sid}")
    rows = [{
        "date": o.get("date"),
        "value": to_float(o.get("value")),
    } for o in obs]
    return rows, sid


def commodity_bars(series_id, start=None, end=None, limit=60):
    """FRED 商品现货序列。必须传官方 series_id（如 DCOILWTICO），不是期货。"""
    sid = str(series_id).strip()
    rows, meta = series(sid, start=start, end=end, limit=limit or 60)
    out = [{
        "date": r.get("date"),
        "open": None, "high": None, "low": None,
        "close": r.get("value"), "adj_close": r.get("value"), "volume": None,
    } for r in rows]
    return out, meta


def _ohlc_rows(obs):
    out = []
    for r in obs:
        px = r.get("value")
        if px is None:
            continue
        out.append({
            "date": r.get("date"),
            "open": None, "high": None, "low": None,
            "close": px, "adj_close": px, "volume": None,
        })
    return out


def market_bars(symbol, interval="1d", start=None, end=None, limit=None, adjusted=True):
    if str(interval).lower() not in DAILY_INTERVALS:
        raise RuntimeError("FRED 指数/汇价/现货仅日收盘，没有分钟线或周月线")
    sid = resolve_market(symbol)
    if not sid:
        raise RuntimeError(f"不是 FRED 行情序列: {symbol}")
    n = int(limit) if limit else (100000 if (start or end) else 2500)
    fetch_n = min(n * 2, 100000) if limit else n
    obs, meta = series(sid, start=start, end=end, limit=fetch_n)
    rows = _ohlc_rows(obs)
    if limit:
        rows = rows[: int(limit)]
    if not rows:
        raise RuntimeError(f"FRED 区间内无有效收盘: {sid}")
    return rows, f"{sid} {MARKET_SERIES[sid]}"


def market_quote(symbol):
    sid = resolve_market(symbol)
    if not sid:
        raise RuntimeError(f"不是 FRED 行情序列: {symbol}")
    obs, meta = series(sid, limit=15)
    rows = _ohlc_rows(obs)
    if not rows:
        raise RuntimeError(f"FRED 无报价: {sid}")
    last = rows[0]
    prev = rows[1] if len(rows) > 1 else last
    change = last["close"] - prev["close"]
    pct = (change / prev["close"] * 100) if prev["close"] else None
    return [{
        "symbol": sid,
        "datetime": last["date"],
        "open": None, "high": None, "low": None,
        "price": last["close"],
        "previous_close": prev["close"],
        "change": change,
        "change_percent": round(pct, 4) if pct is not None else None,
        "volume": None,
        "currency": "USD",
        "name": MARKET_SERIES[sid],
    }], f"{sid} {MARKET_SERIES[sid]}"


def series_info(series_id):
    key = _key_or_die()
    sid = resolve_id(series_id)
    data = http_get_json(f"{BASE}/series", params={"series_id": sid, "api_key": key, "file_type": "json"}, timeout=30)
    s = data.get("seriess", [{}])[0]
    if not s.get("id"):
        raise RuntimeError(f"FRED 未找到序列: {sid}")
    return [s], sid


def market_catalog():
    return [{"series": k, "name": v} for k, v in MARKET_SERIES.items()]
