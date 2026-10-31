#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Twelve Data 数据源（免费注册 https://twelvedata.com/pricing，800 credits/天）
行情 / 技术指标(100+) / 代码搜索 / 财务。key 缺省用 demo（仅美股基础功能）。"""

from .common import get_key, http_get_json, to_float

NAME = "twelve_data"
PRIORITY = 2
BASE = "https://api.twelvedata.com"

# 常用技术指标端点名（服务器端计算）
INDICATORS = [
    "sma", "ema", "wma", "dema", "tema", "trima", "trix", "vwma", "hma",
    "rsi", "macd", "stoch", "stochrsi", "willr", "adx", "adxr", "mom", "cci",
    "bbands", "atr", "natr", "obv", "roc", "rocr", "aroon", "aroonosc",
    "mfi", "ppo", "slowk", "slowd", "fastk", "fastd", "midprice", "midpoint",
    "sar", "sarext", "avgprice", "medprice", "typprice", "wclprice", "zlema",
    "ht_dcperiod", "ht_dcphase", "ht_phasor", "ht_sine", "ht_trendmode", "cmf",
    "t3", "ultosc", "cci20", "mama", "cdl_pattern",
]

INTERVAL_MAP = {"1d": "1day", "1wk": "1week", "1mo": "1month", "1h": "1h", "1m": "1min", "5m": "5min",
                "15m": "15min", "30m": "30min", "60m": "1h", "day": "1day", "week": "1week", "month": "1month"}


def _key():
    return get_key("TWELVEDATA_API_KEY", "twelve_data_key") or "demo"


def bars(symbol, interval="1d", start=None, end=None, limit=100):
    params = {
        "symbol": symbol, "interval": INTERVAL_MAP.get(str(interval).lower(), "1day"),
        "apikey": _key(), "outputsize": str(int(limit or 100)),
    }
    if start:
        params["start_date"] = start
    if end:
        params["end_date"] = end
    data = http_get_json(f"{BASE}/time_series", params=params)
    if data.get("status") != "ok" or not data.get("values"):
        raise RuntimeError(f"Twelve Data 行情失败: {data.get('message') or data}")
    rows = [{
        "date": v["datetime"],
        "open": to_float(v.get("open")),
        "high": to_float(v.get("high")),
        "low": to_float(v.get("low")),
        "close": to_float(v.get("close")),
        "volume": to_float(v.get("volume")),
    } for v in data["values"]]
    return rows, symbol


def quote(symbol):
    data = http_get_json(f"{BASE}/quote", params={"symbol": symbol, "apikey": _key()})
    if data.get("status") == "error" or data.get("close") is None:
        raise RuntimeError(f"Twelve Data 报价失败: {data.get('message') or data}")
    ftw = data.get("fifty_two_week") if isinstance(data.get("fifty_two_week"), dict) else {}
    return [{
        "symbol": data.get("symbol"),
        "name": data.get("name"),
        "exchange": data.get("exchange"),
        "datetime": data.get("datetime"),
        "open": to_float(data.get("open")),
        "high": to_float(data.get("high")),
        "low": to_float(data.get("low")),
        "price": to_float(data.get("close")),
        "previous_close": to_float(data.get("previous_close")),
        "change": to_float(data.get("change")),
        "change_percent": to_float(data.get("percent_change")),
        "volume": to_float(data.get("volume")),
        "average_volume": to_float(data.get("average_volume")),
        "fifty_two_week_high": to_float(ftw.get("high")),
        "fifty_two_week_low": to_float(ftw.get("low")),
        "currency": data.get("currency"),
    }], symbol


def indicators(symbol, ind_type, interval="1d", period=14, outputsize=30, extra=None):
    if str(ind_type).lower() not in INDICATORS:
        raise RuntimeError(f"Twelve Data 不支持的指标: {ind_type}（支持: {', '.join(INDICATORS)}）")
    params = {
        "symbol": symbol, "interval": INTERVAL_MAP.get(str(interval).lower(), "1day"),
        "time_period": str(period), "apikey": _key(), "outputsize": str(int(outputsize)),
    }
    # 部分基于 close 的指标需要 series_type；不要传 type 参数（TD 端点不接受）
    if ind_type.lower() in ("macd", "bbands", "stoch", "stochrsi", "trix", "ppo", "t3", "ultosc", "mama"):
        params["series_type"] = "close"
    data = http_get_json(f"{BASE}/{ind_type.lower()}", params=params)
    if data.get("status") != "ok" or not data.get("values"):
        raise RuntimeError(f"Twelve Data 指标失败: {data.get('message') or data}")
    values = data.get("values", [])
    rows = []
    for v in values:
        row = {"date": v.get("datetime")}
        for k in v:
            if k != "datetime":
                row[k] = to_float(v[k]) if v[k] is not None else None
        rows.append(row)
    return rows, symbol


def fundamentals(symbol):
    """Twelve Data 财务（/statistics 等）：需 Grow/Pro 付费档，免费档不可用"""
    try:
        data = http_get_json(f"{BASE}/statistics", params={"symbol": symbol, "apikey": _key()}, timeout=30)
    except RuntimeError as e:
        if "403" in str(e) or "404" in str(e):
            raise RuntimeError("Twelve Data 财务(/statistics)需 Pro 付费档（$99/月）；免费档财务请用 financials 命令的 yfinance/FMP 通道") from e
        raise
    if data.get("status") != "ok":
        raise RuntimeError(f"Twelve Data 财务失败: {data.get('message') or data}")
    stats = data.get("statistics", {}) or {}
    out = {"symbol": symbol}
    # valuations_metrics / financials / stock_statistics 三类指标快照
    for grp in ("valuations_metrics", "financials", "stock_statistics", "stock_price_summary"):
        for k, v in (stats.get(grp, {}) or {}).items():
            out[f"{grp.replace('valuations_metrics', 'valuation').replace('stock_statistics', 'stock').replace('stock_price_summary', 'price')}.{k}"] = v
    return [out], symbol


def search(query, limit=10):
    data = http_get_json(f"{BASE}/symbol_search", params={"symbol": query, "apikey": _key()})
    items = data.get("data", [])
    if not items:
        raise RuntimeError(f"Twelve Data 无搜索结果: {query}")
    rows = [{
        "symbol": x.get("symbol"),
        "name": x.get("instrument_name"),
        "exchange": x.get("exchange"),
        "type": x.get("instrument_type"),
        "country": x.get("country"),
        "currency": x.get("currency"),
    } for x in items[: int(limit)]]
    return rows, query


def fx(pair, outputsize=1):
    """汇率现价（如 USD/CNY、EUR/USD；1 credit）"""
    data = http_get_json(f"{BASE}/exchange_rate", params={"symbol": pair, "apikey": _key()})
    if not data or data.get("rate") is None:
        raise RuntimeError(f"Twelve Data 汇率失败: {data.get('message') or data}")
    return [{"pair": data.get("symbol"), "rate": to_float(data.get("rate")),
             "timestamp": data.get("timestamp")}], pair


def earliest(symbol):
    """数据起始日（免费端点）"""
    data = http_get_json(f"{BASE}/earliest_timestamp",
                         params={"symbol": symbol, "interval": "1day", "apikey": _key()})
    if not data or data.get("datetime") is None:
        raise RuntimeError(f"Twelve Data 起始日失败: {data.get('message') or data}")
    return [{"symbol": symbol, "earliest_date": data.get("datetime"), "unix_time": data.get("unix_time")}], symbol
