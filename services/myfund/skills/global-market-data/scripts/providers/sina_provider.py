#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""新浪外盘 COMEX 日K、上金所 Au99.99。黄金/白银期货只走这里，不回退 Yahoo。"""

from __future__ import annotations

import json
import re

from .common import http_get_text, to_float

NAME = "sina"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) gmd-skill research"
KLINE = (
    "https://stock2.finance.sina.com.cn/futures/api/jsonp.php/"
    "var%20_x=/GlobalFuturesService.getGlobalFuturesDailyKLine"
)
SGE_HQ = "https://www.sge.com.cn/graph/Dailyhq"
DAILY = {"1d", "d", "day", "daily"}


def _hdr(referer):
    return {"User-Agent": UA, "Referer": referer, "Accept": "*/*"}


def _need_daily(interval):
    iv = str(interval or "1d").lower()
    if iv not in DAILY:
        raise RuntimeError("新浪外盘 / 上金所只提供日K，--interval 用 1d")


def _slice(rows, start, end, limit):
    if start:
        rows = [r for r in rows if (r.get("date") or "") >= start]
    if end:
        rows = [r for r in rows if (r.get("date") or "") <= end]
    rows.sort(key=lambda r: r.get("date") or "", reverse=True)
    if limit:
        rows = rows[: int(limit)]
    if not rows:
        raise RuntimeError("新浪/上金所无符合区间的日K")
    return rows


def _parse_jsonp(text):
    m = re.search(r"\(\s*(\[.*\])\s*\)\s*;?\s*$", text, re.S)
    if not m:
        raise RuntimeError("新浪日K JSONP 无法解析")
    try:
        data = json.loads(m.group(1))
    except json.JSONDecodeError as e:
        raise RuntimeError(f"新浪日K JSON 无效: {e}") from e
    if not isinstance(data, list) or not data:
        raise RuntimeError("新浪日K 为空")
    return data


def futures_bars(symbol, interval="1d", start=None, end=None, limit=None):
    _need_daily(interval)
    code = str(symbol).strip().upper()
    if not code:
        raise RuntimeError("新浪外盘期货代码为空")
    url = f"{KLINE}?symbol={code}"
    text = http_get_text(url, headers=_hdr("https://finance.sina.com.cn"))
    rows = []
    for rec in _parse_jsonp(text):
        d = str(rec.get("date") or "").strip()
        close = to_float(rec.get("close"))
        if not d or close is None:
            continue
        rows.append(
            {
                "date": d,
                "open": to_float(rec.get("open")),
                "high": to_float(rec.get("high")),
                "low": to_float(rec.get("low")),
                "close": close,
                "adj_close": close,
                "volume": to_float(rec.get("volume")),
            }
        )
    return _slice(rows, start, end, limit), code


def sge_bars(instid="Au99.99", interval="1d", start=None, end=None, limit=None):
    _need_daily(interval)
    code = str(instid).strip() or "Au99.99"
    url = f"{SGE_HQ}?instid={code}"
    text = http_get_text(url, headers=_hdr("https://www.sge.com.cn/"))
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"上金所 Dailyhq JSON 无效: {e}") from e
    series = payload.get("time") or []
    if not series:
        raise RuntimeError(f"上金所无日K: {code}")
    rows = []
    for rec in series:
        if not rec or len(rec) < 5:
            continue
        d = str(rec[0]).strip()
        close = to_float(rec[2])
        if not d or close is None:
            continue
        rows.append(
            {
                "date": d,
                "open": to_float(rec[1]),
                "high": to_float(rec[4]),
                "low": to_float(rec[3]),
                "close": close,
                "adj_close": close,
                "volume": None,
            }
        )
    return _slice(rows, start, end, limit), code
