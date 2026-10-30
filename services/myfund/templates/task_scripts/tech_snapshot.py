#!/usr/bin/env python3
"""Nine technical indicator groups; standard library only, no task/DB snapshot.

See docs/tech-snapshot.md for seeds, warm-up, boundary and volume conventions.
"""

from __future__ import annotations

import argparse
import copy
import json
import math
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from itertools import pairwise
from statistics import fmean, pstdev
from urllib.parse import urlencode
from urllib.request import urlopen
from zoneinfo import ZoneInfo

from _common import (
    add_common_args,
    emit,
    is_listed_fund,
    load_params,
    normalize_security,
)

FIELDS = [
    "last",
    "prev_close",
    "change_percent",
    "price_source",
    "ma5",
    "ma10",
    "ma20",
    "ma60",
    "ma_align",
    "price_vs_ma20",
    "ma5_cross_ma20",
    "vol",
    "vol_ma5",
    "vol_ratio_5d",
    "vol_state",
    "macd_dif",
    "macd_dea",
    "macd_hist",
    "macd_cross",
    "kdj_k",
    "kdj_d",
    "kdj_j",
    "kdj_cross",
    "rsi6",
    "rsi14",
    "boll_upper",
    "boll_mid",
    "boll_lower",
    "boll_pos",
    "boll_break",
    "turnover_rate",
    "volume_ratio",
    "pe_ttm",
    "pe",
    "pb",
    "total_mv",
    "name",
    "as_of",
    "adj",
]
BASIC_FIELDS = ["turnover_rate", "volume_ratio", "pe_ttm", "pe", "pb", "total_mv"]


def number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (ValueError, TypeError, OverflowError):
        return None


_QUOTE_PATHS = ("/api/v1/realtime/quotes", "/api/v1/web/quote")
_QUOTE_ATTEMPTS = 2
_QUOTE_BACKOFF_SECONDS = 0.2
_QUOTE_CACHE = {}


def _is_quote_path(path):
    text = str(path or "")
    return text in _QUOTE_PATHS or text.endswith("/realtime/quotes") or text.endswith(
        "/web/quote"
    )


def _quote_cache_key(path, params):
    items = tuple(
        sorted((str(key), str(value)) for key, value in dict(params or {}).items())
    )
    return (str(path or ""), items)


def fetch_json(path, params):
    base = (
        os.environ.get("MYFUND_FIN_DATA_BASE")
        or os.environ.get("FIN_DATA_BASE_URL")
        or "http://127.0.0.1:8000"
    )
    quote = _is_quote_path(path)
    attempts = _QUOTE_ATTEMPTS if quote else 1
    url = f"{base.rstrip('/')}{path}?{urlencode(params)}"
    for attempt in range(1, attempts + 1):
        try:
            with urlopen(url, timeout=8) as res:
                payload = json.load(res)
            if isinstance(payload, dict) and (
                payload.get("ok") is False or payload.get("success") is False
            ):
                payload = {}
            if payload:
                if quote:
                    _QUOTE_CACHE[_quote_cache_key(path, params)] = copy.deepcopy(payload)
                return payload
            break
        except (OSError, ValueError) as exc:
            # No URLs, credentials or response bodies on stdout/stderr.
            print(
                f"tech_snapshot: {path} unavailable ({type(exc).__name__})",
                file=sys.stderr,
            )
            if attempt < attempts:
                print(
                    f"tech_snapshot: {path} retry {attempt}/{attempts - 1}",
                    file=sys.stderr,
                )
                time.sleep(_QUOTE_BACKOFF_SECONDS)
                continue
            break
    if quote:
        cached = _QUOTE_CACHE.get(_quote_cache_key(path, params))
        if cached:
            print(
                f"tech_snapshot: {path} degraded to last good quote cache",
                file=sys.stderr,
            )
            return copy.deepcopy(cached)
    return {}


def rows(payload):
    if isinstance(payload, dict):
        payload = payload.get("items", payload.get("data", []))
    return (
        [row for row in payload if isinstance(row, dict)]
        if isinstance(payload, list)
        else []
    )


def day(row):
    return str(row.get("trade_date") or row.get("date") or "").replace("-", "")[:8]


def ordered(payload):
    # De-duplicate dates; never count one trading day twice toward a window.
    by_date = {
        day(row): row for row in rows(payload) if re.fullmatch(r"\d{8}", day(row))
    }
    return [by_date[key] for key in sorted(by_date)]


def codes(symbol, market=None):
    code, market = normalize_security(symbol, market)
    if market == "US":
        return code, code
    body, exchange = code.split(".")
    return code, str(int(body)) if market == "HK" else exchange.lower() + body


def iso_time(value, market):
    zone = ZoneInfo("America/New_York" if market == "US" else "Asia/Shanghai")
    try:
        text = str(value or "")
        if re.fullmatch(r"\d{8}", text) or re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            # Date-only is deliberately date-only: do not invent a quote time.
            return date.fromisoformat(text.replace("-", "")).isoformat()
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value, zone).isoformat()
        if re.fullmatch(r"\d{14}", text):
            stamp = datetime.strptime(text, "%Y%m%d%H%M%S").replace(tzinfo=zone)
        else:
            stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return (stamp if stamp.tzinfo else stamp.replace(tzinfo=zone)).isoformat()
    except (ValueError, OverflowError, OSError):
        return None


def tail_values(daily, key):
    values = []
    for row in reversed(daily):
        value = number(row.get(key))
        if value is None:
            break
        values.append(value)
    return values[::-1]


def adj_factor_map(factors):
    by_date = {}
    for row in factors:
        stamp = day(row)
        factor = number(row.get("adj_factor"))
        if stamp and factor is not None and factor > 0:
            by_date[stamp] = factor
    return by_date


def scale_last(last, last_day, by_date, latest_factor, basis_day):
    """Place an unadjusted last price onto the same qfq scale as daily bars.

    日线通常停在昨天：当日因子尚未入库时按「无新除权」保留现价（盘中常态）。
    当日因子已到且与基准日不同，则按因子比缩放到前复权尺度。
    """
    if last is None:
        return None
    if not last_day or last_day == basis_day:
        return last
    factor = by_date.get(last_day)
    if factor is None:
        return last
    if latest_factor is None or latest_factor <= 0:
        return None
    return last * factor / latest_factor


def qfq_daily(daily, factors):
    by_date = adj_factor_map(factors)
    missing = [day(row) for row in daily if day(row) not in by_date]
    if missing:
        raise ValueError(
            f"复权因子不完整，缺少 {len(missing)} 个交易日，已拒绝未复权口径"
        )
    latest = by_date[day(daily[-1])]
    adjusted = []
    for row in daily:
        scale = by_date[day(row)] / latest
        item = dict(row)
        for key in ("open", "high", "low", "close", "pre_close"):
            value = number(item.get(key))
            if value is not None:
                item[key] = value * scale
        adjusted.append(item)
    return adjusted, day(daily[-1]), by_date, latest


def mean(values, period):
    return fmean(values[-period:]) if len(values) >= period else None


def ema(values, period):
    result = []
    for value in values:
        result.append(
            value
            if not result
            else result[-1] + 2 / (period + 1) * (value - result[-1])
        )
    return result


def cross(previous_left, previous_right, left, right):
    if any(value is None for value in (previous_left, previous_right, left, right)):
        return None
    if previous_left <= previous_right and left > right:
        return "golden"
    if previous_left >= previous_right and left < right:
        return "dead"
    return "none"


def rsi(values, period):
    if len(values) <= period:
        return None
    diffs = [b - a for a, b in pairwise(values)]
    gain = fmean(max(v, 0) for v in diffs[:period])
    loss = fmean(max(-v, 0) for v in diffs[:period])
    for value in diffs[period:]:
        gain = (gain * (period - 1) + max(value, 0)) / period
        loss = (loss * (period - 1) + max(-value, 0)) / period
    return 100 * gain / (gain + loss) if gain + loss else 50.0


def indicators(daily, last):
    data = dict.fromkeys(FIELDS)
    closes = tail_values(daily, "close")
    for period in (5, 10, 20, 60):
        data[f"ma{period}"] = mean(closes, period)
    if data["ma20"] is not None:
        a, b, c = (data[f"ma{n}"] for n in (5, 10, 20))
        data["ma_align"] = "golden" if a > b > c else "bear" if a < b < c else "mixed"
        if last is not None:
            data["price_vs_ma20"] = "above" if last > c else "below"
        data["ma5_cross_ma20"] = cross(
            mean(closes[:-1], 5), mean(closes[:-1], 20), a, c
        )
        width = 2 * pstdev(closes[-20:])
        data.update(boll_mid=c, boll_upper=c + width, boll_lower=c - width)
        if last is not None:
            data["boll_pos"] = (
                "mid"
                if last == c
                else "upper"
                if last >= c + width
                else "lower"
                if last <= c - width
                else "inside"
            )
            data["boll_break"] = (
                "up" if last > c + width else "down" if last < c - width else "none"
            )

    volumes = tail_values(daily, "vol")
    data["vol"] = volumes[-1] if volumes else None
    data["vol_ma5"] = mean(volumes, 5)
    if data["vol_ma5"] and data["vol_ma5"] > 0:
        ratio = data["vol"] / data["vol_ma5"]
        data["vol_ratio_5d"] = ratio
        data["vol_state"] = (
            "heavy" if ratio >= 1.5 else "light" if ratio <= 0.7 else "normal"
        )

    if len(closes) >= 26:
        dif = [fast - slow for fast, slow in zip(ema(closes, 12), ema(closes, 26))]
        dea = ema(dif, 9)
        data["macd_dif"] = dif[-1]
        if len(closes) >= 34:
            data.update(macd_dea=dea[-1], macd_hist=2 * (dif[-1] - dea[-1]))
        if len(closes) >= 35:
            data["macd_cross"] = cross(dif[-2], dea[-2], dif[-1], dea[-1])

    ohlc = []
    for row in reversed(daily):
        h, low, c = (number(row.get(key)) for key in ("high", "low", "close"))
        if any(v is None for v in (h, low, c)) or not low <= c <= h:
            break
        ohlc.append((h, low, c))
    ohlc.reverse()
    k = d = 50.0
    kd = []
    for i in range(8, len(ohlc)):
        high = max(row[0] for row in ohlc[i - 8 : i + 1])
        low = min(row[1] for row in ohlc[i - 8 : i + 1])
        rsv = 100 * (ohlc[i][2] - low) / (high - low) if high > low else 50.0
        k = (2 * k + rsv) / 3
        d = (2 * d + k) / 3
        kd.append((k, d))
    if kd:
        data.update(kdj_k=k, kdj_d=d, kdj_j=3 * k - 2 * d)
    if len(kd) >= 2:
        data["kdj_cross"] = cross(*kd[-2], *kd[-1])
    for period in (6, 14):
        data[f"rsi{period}"] = rsi(closes, period)
    return data


def snapshot(symbol, market=None, days=120):
    if not isinstance(symbol, str) or not symbol.strip():
        raise ValueError("symbol is required")
    symbol, market = normalize_security(symbol, market)
    if isinstance(days, bool) or not isinstance(days, int) or days < 1:
        raise ValueError("days must be a positive integer")
    code, realtime_code = codes(symbol, market)
    segment = {"A": "stock", "HK": "hk", "US": "us"}[market]
    listed_fund = market == "A" and is_listed_fund(code, market)
    daily_path = (
        "/api/v1/findata/etf/daily"
        if listed_fund
        else f"/api/v1/findata/{segment}/quote/daily"
    )
    adj_path = (
        "/api/v1/findata/etf/adj"
        if listed_fund
        else f"/api/v1/findata/{segment}/quote/adj-factor"
    )
    with ThreadPoolExecutor(max_workers=4) as pool:
        daily_future = pool.submit(
            fetch_json,
            daily_path,
            {"ts_code": code, "limit": days},
        )
        adj_future = pool.submit(
            fetch_json,
            adj_path,
            {"ts_code": code, "limit": days},
        )
        quote_future = pool.submit(
            fetch_json,
            "/api/v1/realtime/quotes" if market == "A" else "/api/v1/web/quote",
            {"symbols": realtime_code}
            if market == "A"
            else {"symbol": realtime_code, "market": market},
        )
        basic_future = (
            pool.submit(
                fetch_json,
                "/api/v1/findata/stock/daily-basic",
                {"ts_code": code, "limit": 3},
            )
            if market == "A" and not listed_fund
            else None
        )
        daily = ordered(daily_future.result())[-days:]
        factors = ordered(adj_future.result())
        quote_payload = quote_future.result()
        basic_rows = ordered(basic_future.result()) if basic_future else []
    if not daily:
        raise ValueError("日线数据为空")
    daily, adj_basis, factor_by_date, latest_factor = qfq_daily(daily, factors)
    basic = basic_rows[-1] if basic_rows else {}
    if market == "A":
        quote_rows = rows(quote_payload)
        quote = quote_rows[0] if quote_rows else {}
    else:
        quote = quote_payload if isinstance(quote_payload, dict) else {}
    # Tushare A volume is already in hands; HK/US raw shares -> 100-share units.
    daily = [dict(row) for row in daily]
    if market != "A":
        for row in daily:
            volume = number(row.get("vol"))
            row["vol"] = volume / 100 if volume is not None else None
    latest = daily[-1] if daily else {}
    last = number(quote.get("last", quote.get("price")))
    quote_time = iso_time(quote.get("time") or quote.get("regular_market_time"), market)
    # An older cached quote must not replace a newer daily close.
    if last is not None and (
        last <= 0 or (quote_time and quote_time[:10].replace("-", "") < day(latest))
    ):
        last = None
    last = scale_last(
        last,
        (quote_time or "")[:10].replace("-", ""),
        factor_by_date,
        latest_factor,
        adj_basis,
    )
    source = "realtime" if last is not None else "daily"
    if source == "daily":
        last = number(latest.get("close"))
        previous = number(latest.get("pre_close"))
        if previous is None and len(daily) >= 2:
            previous = number(daily[-2].get("close"))
        pct = number(latest.get("pct_chg", latest.get("pct_change")))
        as_of = iso_time(day(latest), market)
    else:
        previous = number(quote.get("prev_close", quote.get("previous_close")))
        if previous is None:
            previous = number(
                latest.get("close")
                if quote_time and quote_time[:10].replace("-", "") > day(latest)
                else latest.get("pre_close")
            )
        pct = number(quote.get("change_percent", quote.get("change_pct")))
        as_of = quote_time
    if pct is None and last is not None and previous:
        pct = (last / previous - 1) * 100
    data = indicators(daily, last)
    data.update(
        last=last,
        prev_close=previous,
        change_percent=pct,
        price_source=source,
        name=quote.get("name")
        or quote.get("longname")
        or quote.get("shortname")
        or latest.get("name"),
        as_of=as_of,
        adj="qfq",
        adj_basis=adj_basis,
    )
    data.update({key: number(basic.get(key)) for key in BASIC_FIELDS})
    print(
        f"tech_snapshot: daily={day(latest) or 'missing'} daily-basic={day(basic) or 'unsupported/unavailable'}",
        file=sys.stderr,
    )
    return data


def main():
    parser = add_common_args(argparse.ArgumentParser(description=__doc__))
    args = parser.parse_args()
    params = load_params(args.param)
    try:
        data = snapshot(
            params.get("symbol"), params.get("market"), params.get("days", 120)
        )
        emit(True, data=data)
        return 0
    except (ValueError, TypeError) as exc:
        emit(False, error=str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
