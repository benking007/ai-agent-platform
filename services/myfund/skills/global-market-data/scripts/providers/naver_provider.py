#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Naver Finance 韩股行情/财报/指数。免 key，须 Referer: https://m.stock.naver.com/"""

from __future__ import annotations

import gzip
import json
import re
import time
import urllib.error
import urllib.request

from .common import TIMEOUT, _direct_opener, to_float

NAME = "naver"
M_API = "https://m.stock.naver.com/api"
CHART = "https://api.stock.naver.com/chart/domestic"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://m.stock.naver.com/",
}
DAILY = {"1d", "d", "day", "daily"}
INDEX_ALIASES = {
    "kospi": "KOSPI",
    "kosdaq": "KOSDAQ",
    "韩国综指": "KOSPI",
    "韩综指": "KOSPI",
    "韩国科斯达克": "KOSDAQ",
    "科斯达克": "KOSDAQ",
}
METRIC_ZH = {
    "매출액": "营业收入",
    "영업이익": "营业利润",
    "당기순이익": "净利润",
    "지배주주순이익": "归母净利润",
    "비지배주주순이익": "少数股东损益",
    "영업이익률": "营业利润率",
    "순이익률": "净利率",
    "ROE": "ROE",
    "부채비율": "资产负债率",
    "당좌비율": "速动比率",
    "유보율": "留存率",
    "EPS": "EPS",
    "PER": "PER",
    "BPS": "BPS",
    "PBR": "PBR",
    "주당배당금": "每股股利",
}
METRIC_UNIT = {
    "매출액": "억원",
    "영업이익": "억원",
    "당기순이익": "억원",
    "지배주주순이익": "억원",
    "비지배주주순이익": "억원",
    "영업이익률": "%",
    "순이익률": "%",
    "ROE": "%",
    "부채비율": "%",
    "당좌비율": "%",
    "유보율": "%",
    "EPS": "원",
    "PER": "倍",
    "BPS": "원",
    "PBR": "倍",
    "주당배당금": "원",
}


def parse_num(v):
    if v is None:
        return None
    s = str(v).strip()
    if not s or s in ("-", "N/A", "null", "None"):
        return None
    s = re.sub(r"[^\d.\-+]", "", s.replace(",", ""))
    if not s or s in (".", "-", "+"):
        return None
    return to_float(s)


def _get(url, timeout=TIMEOUT):
    req = urllib.request.Request(url, headers=HEADERS)
    try:
        with _direct_opener().open(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Naver HTTP {e.code} @ {url[:100]}") from e
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    return json.loads(raw.decode("utf-8", "ignore"))


def _mget(path):
    return _get(M_API + path)


def resolve(symbol):
    """返回 (code, index)。code 为 6 位韩股代码；index 为 KOSPI/KOSDAQ。"""
    s = str(symbol or "").strip()
    if not s:
        return None, None
    low = s.lower()
    if low in INDEX_ALIASES:
        return None, INDEX_ALIASES[low]
    if s.upper() in ("KOSPI", "KOSDAQ"):
        return None, s.upper()
    m = re.match(r"^(\d{1,6})\.(KS|KQ)$", s, re.I)
    if m:
        return m.group(1).zfill(6), None
    if re.fullmatch(r"\d{1,6}", s):
        return s.zfill(6), None
    return None, None


def is_kr_symbol(symbol):
    code, idx = resolve(symbol)
    return code is not None or idx is not None


def _need_daily(interval):
    iv = str(interval or "1d").lower()
    if iv not in DAILY:
        raise RuntimeError("Naver 韩股只提供日K（--interval 1d）；周K/月K 实测为空")


def _slice(rows, start, end, limit):
    if start:
        rows = [r for r in rows if (r.get("date") or "") >= start]
    if end:
        rows = [r for r in rows if (r.get("date") or "") <= end]
    rows.sort(key=lambda r: r.get("date") or "", reverse=True)
    if limit:
        rows = rows[: int(limit)]
    if not rows:
        raise RuntimeError("Naver 无符合区间的日K")
    return rows


def _fmt_date(ymd):
    s = str(ymd or "").strip()
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return s


def bars(symbol, interval="1d", start=None, end=None, limit=None, adjusted=True):
    _need_daily(interval)
    code, idx = resolve(symbol)
    sd = (start or "19900101").replace("-", "")
    ed = (end or "20991231").replace("-", "")
    if idx:
        url = f"{CHART}/index/{idx}/day?startDateTime={sd}&endDateTime={ed}"
        meta = idx
    elif code:
        url = f"{CHART}/item/{code}/day?startDateTime={sd}&endDateTime={ed}"
        meta = code
    else:
        raise RuntimeError(f"非韩股代码或指数: {symbol}")
    data = _get(url)
    series = data if isinstance(data, list) else data.get("priceInfos") or data.get("chartData") or []
    rows = []
    for rec in series:
        d = _fmt_date(rec.get("localDate"))
        close = parse_num(rec.get("closePrice"))
        if not d or close is None:
            continue
        rows.append(
            {
                "date": d,
                "open": parse_num(rec.get("openPrice")),
                "high": parse_num(rec.get("highPrice")),
                "low": parse_num(rec.get("lowPrice")),
                "close": close,
                "adj_close": close,
                "volume": parse_num(rec.get("accumulatedTradingVolume")),
                "foreign_retention_rate": parse_num(rec.get("foreignRetentionRate")),
            }
        )
    return _slice(rows, start, end, limit), meta


def quote(symbol):
    code, idx = resolve(symbol)
    if idx:
        d = _mget(f"/index/{idx}/basic")
        price = parse_num(d.get("closePrice"))
        if price is None:
            raise RuntimeError(f"Naver 指数无报价: {idx}")
        return [
            {
                "symbol": idx,
                "name": d.get("stockName") or idx,
                "datetime": d.get("localTradedAt"),
                "price": price,
                "change": parse_num(d.get("compareToPreviousClosePrice")),
                "change_percent": parse_num(d.get("fluctuationsRatio")),
                "open": None,
                "high": None,
                "low": None,
                "volume": parse_num(d.get("accumulatedTradingVolume")),
                "previous_close": None,
                "market_cap": None,
                "currency": "KRW",
                "exchange": idx,
                "market_status": d.get("marketStatus"),
            }
        ], idx
    if not code:
        raise RuntimeError(f"非韩股代码: {symbol}")
    d = _mget(f"/stock/{code}/basic")
    price = parse_num(d.get("closePrice"))
    if price is None:
        raise RuntimeError(f"Naver 无报价: {code}")
    return [
        {
            "symbol": code,
            "name": d.get("stockName"),
            "datetime": d.get("localTradedAt"),
            "price": price,
            "change": parse_num(d.get("compareToPreviousClosePrice")),
            "change_percent": parse_num(d.get("fluctuationsRatio")),
            "open": None,
            "high": None,
            "low": None,
            "volume": None,
            "previous_close": None,
            "market_cap": None,
            "currency": "KRW",
            "exchange": d.get("stockExchangeName"),
            "stock_end_type": d.get("stockEndType"),
            "market_status": d.get("marketStatus"),
            "trade_stop_type": (d.get("tradeStopType") or {}).get("text"),
        }
    ], code


def overview(symbol):
    code, idx = resolve(symbol)
    if idx:
        raise RuntimeError("韩股指数估值请用 bars/quote；overview 仅支持个股/ETF 代码")
    if not code:
        raise RuntimeError(f"非韩股代码: {symbol}")
    basic = _mget(f"/stock/{code}/basic")
    d = _mget(f"/stock/{code}/integration")
    metrics = {}
    for item in d.get("totalInfos") or []:
        key = item.get("key") or item.get("title")
        if key:
            metrics[key] = item.get("value")
    row = {
        "symbol": code,
        "name": basic.get("stockName") or d.get("stockName"),
        "exchange": basic.get("stockExchangeName"),
        "stock_end_type": basic.get("stockEndType"),
        "price": parse_num(basic.get("closePrice")),
        "change_percent": parse_num(basic.get("fluctuationsRatio")),
        "currency": "KRW",
        "market_cap_text": metrics.get("시총"),
        "foreign_retention_rate": parse_num(str(metrics.get("외인소진율", "")).replace("%", "")),
        "week52_high": parse_num(metrics.get("52주 최고")),
        "week52_low": parse_num(metrics.get("52주 최저")),
        "pe": parse_num(metrics.get("PER")),
        "eps": parse_num(metrics.get("EPS")),
        "forward_pe": parse_num(metrics.get("추정PER")),
        "forward_eps": parse_num(metrics.get("추정EPS")),
        "pb": parse_num(metrics.get("PBR")),
        "bps": parse_num(metrics.get("BPS")),
        "dividend_yield": parse_num(str(metrics.get("배당수익률", "")).replace("%", "")),
        "dividend_per_share": parse_num(metrics.get("주당배당금")),
        "industry_code": d.get("industryCode"),
    }
    mv_raw = basic.get("marketValueRaw") or d.get("marketValueRaw")
    if mv_raw is not None:
        row["market_cap_krw"] = parse_num(mv_raw)
    return [row], code


def financials(symbol, statement="income", period="annual", limit=None):
    """韩股 16 科目；statement 参数忽略。输出含 is_consensus 区分实际值与市场预期。"""
    code, idx = resolve(symbol)
    if idx or not code:
        raise RuntimeError(f"financials 仅支持韩股代码，非指数: {symbol}")
    p = "quarter" if str(period).lower() == "quarterly" else "annual"
    d = _mget(f"/stock/{code}/finance/{p}")
    fi = d.get("financeInfo") or {}
    cols = {t["key"]: (t.get("title"), t.get("isConsensus")) for t in fi.get("trTitleList") or []}
    rows = []
    for r in fi.get("rowList") or []:
        metric_ko = r.get("title")
        metric_zh = METRIC_ZH.get(metric_ko, metric_ko)
        unit = METRIC_UNIT.get(metric_ko, "")
        for k, (title, is_c) in cols.items():
            v = (r.get("columns") or {}).get(k, {}).get("value")
            val = parse_num(v)
            if val is None:
                continue
            rows.append(
                {
                    "symbol": code,
                    "period": title,
                    "period_key": k,
                    "is_consensus": is_c == "Y",
                    "metric_ko": metric_ko,
                    "metric_zh": metric_zh,
                    "value": val,
                    "unit": unit,
                }
            )
    rows.sort(key=lambda x: (x["period_key"], x["metric_ko"]), reverse=True)
    if limit:
        periods = sorted({x["period_key"] for x in rows}, reverse=True)[: int(limit)]
        ps = set(periods)
        rows = [x for x in rows if x["period_key"] in ps]
    if not rows:
        raise RuntimeError(f"Naver 无财报: {code} ({p})")
    return rows, f"{code}/{p}"


def market_list(market="KOSPI", end_type=None, limit=None):
    """全市场清单；pageSize 上限 100，须翻页。"""
    mkt = str(market or "KOSPI").upper()
    if mkt not in ("KOSPI", "KOSDAQ"):
        raise RuntimeError("market 仅支持 KOSPI / KOSDAQ")
    rows, page = [], 1
    while True:
        d = _mget(f"/stocks/marketValue/{mkt}?page={page}&pageSize=100")
        stocks = d.get("stocks") or []
        if not stocks:
            break
        rows.extend(stocks)
        page += 1
        time.sleep(0.2)
        if page > 60:
            break
    if end_type and end_type != "all":
        rows = [r for r in rows if r.get("stockEndType") == end_type]
    out = []
    for r in rows:
        out.append(
            {
                "item_code": r.get("itemCode"),
                "stock_name": r.get("stockName"),
                "market": mkt,
                "close_price": parse_num(r.get("closePrice")),
                "change": parse_num(r.get("compareToPreviousClosePrice")),
                "change_percent": parse_num(r.get("fluctuationsRatio")),
                "volume": parse_num(r.get("accumulatedTradingVolume")),
                "trading_value_million_krw": parse_num(r.get("accumulatedTradingValue")),
                "market_value_eok_krw": parse_num(r.get("marketValue")),
                "market_value_krw": parse_num(r.get("marketValueRaw")),
                "stock_end_type": r.get("stockEndType"),
                "market_status": r.get("marketStatus"),
            }
        )
    if limit:
        out = out[: int(limit)]
    if not out:
        raise RuntimeError(f"Naver 无清单: {mkt}")
    return out, f"{mkt}/{end_type or 'all'}"
