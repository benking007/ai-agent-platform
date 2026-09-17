#!/usr/bin/env python3
"""Read-only trend scanner; GET only, stdout is one JSON envelope.

Definitions: docs/trend-tracking-scan-design.md 1.1–1.5. The explicitly
requested, validated first-red-K rule takes precedence over the draft's
new-low alternative. Prices from stock-daily are unadjusted (reported).
Watchlist database reads only; no cache writes. Optional research cache shards are read
and missing date ranges fetched, following backtest_combo_filters.py.
"""

from __future__ import annotations

import argparse
import gzip
import json
import math
import os
import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from itertools import zip_longest
from pathlib import Path
from statistics import fmean
from threading import Lock
from urllib.parse import urlencode
from urllib.request import urlopen
from zoneinfo import ZoneInfo

from _common import add_common_args, emit, load_params

DAILY = "/api/v1/sources/tushare_finance/stock-daily"
BASIC = "/api/v1/tushare/stock/basic"
HK_DAILY = "/api/v1/tushare/hk/quote/daily"
HK_BASIC = "/api/v1/tushare/hk/basic"
HK_BASIC_PARAMS = {"list_status": "L", "limit": 15000}
# Add future markets here together with their code rules in infer_market.
MARKETS = {
    "cn": {"daily": DAILY, "basic": BASIC, "params": {"limit": 6000}, "close": (15, 0)},
    "hk": {
        "daily": HK_DAILY,
        "basic": HK_BASIC,
        "params": HK_BASIC_PARAMS,
        "close": (16, 10),
    },
}
CI = "/api/v1/tushare/index/member/ci"
LOCK = Lock()
NEXT_REQUEST = 0.0
COUNTS = [
    "medium_up",
    "medium_down",
    "medium_flat",
    "recent_strong",
    "recent_weak",
    "recent_unclear",
    "phase_ongoing",
    "phase_new_turn",
    "vol_price_strong",
    "vol_price_weak",
    "vol_price_neutral",
    "pat_first_redk",
    "pat_breakout20",
    "pat_breakdown_false",
    "pat_reversal_up",
    "pat_reversal_down",
    "pat_pullback_trend",
    "pat_oversold_fix",
    "pat_weak_volume",
    "combo_triple",
]
# Parameter value -> existing full-pool counter/tag and display name.
FILTERS = {
    "filter_medium": (
        "中期方向",
        {
            "up": ("medium_up", "上升"),
            "down": ("medium_down", "下降"),
            "flat": ("medium_flat", "震荡"),
        },
    ),
    "filter_recent": (
        "近期走势",
        {
            "strong": ("recent_strong", "偏强"),
            "weak": ("recent_weak", "偏弱"),
            "unclear": ("recent_unclear", "不明确"),
        },
    ),
    "filter_phase": (
        "变化过程",
        {
            "ongoing": ("phase_ongoing", "持续中"),
            "turn": ("phase_new_turn", "新转向"),
        },
    ),
    "filter_volprice": (
        "量价强弱",
        {
            "strong": ("vol_price_strong", "偏强待确认"),
            "weak": ("vol_price_weak", "偏弱"),
            "neutral": ("vol_price_neutral", "震荡观察"),
        },
    ),
    "filter_pattern": (
        "形态信号",
        {
            "first_redk": ("pat_first_redk", "下跌后首次红K"),
            "breakout20": ("pat_breakout20", "20日高点突破"),
            "breakdown_false": ("pat_breakdown_false", "假突破"),
            "reversal_up": ("pat_reversal_up", "向上反转"),
            "reversal_down": ("pat_reversal_down", "向下反转"),
            "pullback_trend": ("pat_pullback_trend", "趋势回踩"),
            "oversold_fix": ("pat_oversold_fix", "超卖修复"),
            "weak_volume": ("pat_weak_volume", "上涨量能不足"),
        },
    ),
}
DEFAULTS = {
    "market": "auto",
    "pool_type": "auto",
    "pool_codes": "",
    "index_code": "000300.SH",
    "industry_code": "",
    "top_by": "consecutive",
    "top_limit": 100,
    "min_market_cap_wan": 0,
    "min_list_days": 0,
    "window": 60,
    "limit": 30,
    "max_pool": 300,
    **dict.fromkeys(FILTERS, "any"),
}


def pace_request():
    global NEXT_REQUEST
    with LOCK:
        delay = NEXT_REQUEST - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        NEXT_REQUEST = time.monotonic() + 0.15


def fetch_json(path, params, timeout=10):
    base = (
        os.environ.get("MYFUND_FIN_DATA_BASE")
        or os.environ.get("FIN_DATA_BASE_URL")
        or "http://127.0.0.1:8000"
    ).rstrip("/")
    query = urlencode({k: v for k, v in params.items() if v not in (None, "")})
    for attempt in range(3):
        try:
            pace_request()
            with urlopen(f"{base}{path}?{query}", timeout=timeout) as response:
                payload = json.load(response)
            if (
                not isinstance(payload, dict)
                or payload.get("ok") is False
                or payload.get("error")
            ):
                raise ValueError("API returned an error envelope")
            if not isinstance(payload.get("items"), list):
                raise TypeError("API response has no items list")
            return payload
        except (OSError, ValueError, TypeError) as exc:
            if attempt == 2:
                raise RuntimeError(f"{path}: {exc}") from exc
            time.sleep(0.25 * 2**attempt)
    raise AssertionError("unreachable")


def infer_market(value):
    """Identify supported stock markets; do not silently route US/unknown codes."""
    text = str(value).strip().upper()
    if re.fullmatch(r"\d{5}(?:\.HK)?", text, flags=re.ASCII):
        return "hk"
    if re.fullmatch(r"\d{6}(?:\.(?:SH|SZ|BJ))?", text, flags=re.ASCII):
        return "cn"
    raise ValueError(f"unsupported/invalid stock code: {text}")


def stock_code(value, market="cn"):
    text = str(value).strip().upper()
    if market == "auto":
        market = infer_market(text)
    if market == "hk":
        match = re.fullmatch(r"(\d{5})(?:\.HK)?", text, flags=re.ASCII)
        if not match:
            raise ValueError(f"invalid HK code: {text}")
        return f"{match[1]}.HK"
    match = re.fullmatch(r"(\d{6})(?:\.(SH|SZ|BJ))?", text, flags=re.ASCII)
    if not match:
        raise ValueError(f"invalid A-share code: {text}")
    body, exchange = match.groups()
    inferred = (
        "SH" if body.startswith("6") else "SZ" if body.startswith(("0", "3")) else "BJ"
    )
    if not body.startswith(("0", "3", "4", "6", "8", "92")) or exchange not in (
        None,
        inferred,
    ):
        raise ValueError(f"invalid A-share exchange: {text}")
    return f"{body}.{exchange or inferred}"


def parse_codes(text, market="cn"):
    if not isinstance(text, str) or not text.strip():
        raise ValueError("pool_codes is required for list")
    return list(dict.fromkeys(stock_code(part, market) for part in text.split(",")))


def validate_params(raw):
    # user_id is injected by the runner, not an editable schema parameter.
    if not isinstance(raw, dict) or set(raw) - (set(DEFAULTS) | {"user_id"}):
        raise ValueError("unknown parameters")
    p = DEFAULTS | raw
    for key, (_, options) in FILTERS.items():
        if not isinstance(p[key], str):
            raise TypeError(f"{key} must be a string")
        if p[key] != "any" and p[key] not in options:
            raise ValueError(f"invalid {key}: {p[key]}")
    if not isinstance(p["market"], str):
        raise TypeError("market must be a string")
    p["market"] = p["market"].strip().lower()
    if p["market"] not in ("auto", "cn", "hk"):
        raise ValueError("market must be auto, cn or hk")
    for key in ("pool_type", "pool_codes", "index_code", "industry_code", "top_by"):
        if not isinstance(p[key], str):
            raise TypeError(
                f"{key} must be a string (use JSON for numeric-looking codes)"
            )
        p[key] = p[key].strip()
    if p["pool_type"] not in (
        "auto",
        "list",
        "top",
        "index",
        "industry",
        "leaders",
        "screen",
        "watchlist",
    ):
        raise ValueError("invalid pool_type")
    if p["market"] == "hk" and p["pool_type"] not in ("list", "screen", "watchlist"):
        raise ValueError(
            f"market=hk 暂不支持 pool_type={p['pool_type']}; "
            "supported pools: list, screen, watchlist"
        )
    if p["top_by"] not in ("consecutive", "red_days", "change"):
        raise ValueError("invalid top_by")
    for key, low, high in (
        ("top_limit", 1, 500),
        ("max_pool", 1, 500),
        ("window", 60, 500),
        ("limit", 1, 500),
        ("min_list_days", 0, 50000),
    ):
        if type(p[key]) is not int or not low <= p[key] <= high:
            raise ValueError(f"{key} must be an integer in [{low}, {high}]")
    mv = p["min_market_cap_wan"]
    if type(mv) not in (int, float) or not math.isfinite(mv) or mv < 0:
        raise ValueError("min_market_cap_wan must be finite and nonnegative")
    if not re.fullmatch(r"\d{6}\.(SH|SZ|CSI|CI)", p["index_code"], re.ASCII):
        raise ValueError("invalid index_code")
    if p["industry_code"] and not re.fullmatch(
        r"CI\d{6}\.CI", p["industry_code"], re.ASCII
    ):
        raise ValueError("invalid industry_code")
    if p["pool_type"] == "industry" and not p["industry_code"]:
        raise ValueError("industry_code is required")
    if p["pool_type"] == "list":
        parse_codes(p["pool_codes"], p["market"])
    return p


def _watchlist_codes(user_id, market="cn"):
    """Read this user's selected market and count excluded asset types/markets."""
    try:
        if isinstance(user_id, bool) or not isinstance(user_id, (int, str)):
            raise TypeError
        user_id = int(user_id)
        if user_id <= 0:
            raise ValueError
    except (TypeError, ValueError) as exc:
        raise ValueError("缺少 user_id，无法读取自选股") from exc

    from app.db import get_conn

    with get_conn() as conn:
        rows = conn.execute(
            "SELECT symbol, name, type, market FROM watchlist_item "
            "WHERE user_id = ? ORDER BY id ASC",
            (user_id,),
        ).fetchall()
    stocks = []
    for row in rows:
        item = dict(row)
        cn = item["type"] == "stock" and item["market"] in {"CN", "A"}
        hk = item["type"] == "hk" or item["market"] == "HK"
        selected = hk if market == "hk" else cn
        if market == "auto":
            selected = (cn or hk) and item["type"] not in {"fund", "etf", "us"}
        if selected:
            stocks.append(
                {
                    "ts_code": item["symbol"],
                    "name": item["name"],
                    "market": "cn" if cn else "hk",
                }
            )
    return stocks, len(rows) - len(stocks)


def resolve_pool(p):
    kind = p["pool_type"]
    market = p["market"]
    limitations = []
    if kind == "list":
        rows = [{"ts_code": code} for code in parse_codes(p["pool_codes"], market)]
        source = "params.pool_codes"
    elif kind == "watchlist":
        rows, excluded_count = _watchlist_codes(p.get("user_id"), market)
        source = "watchlist"
        limitations.append(
            f"watchlist_total={len(rows) + excluded_count}; "
            f"watchlist_excluded={excluded_count}; "
            + (
                f"watchlist_a_share_entries={sum(r['market'] == 'cn' for r in rows)}; "
                f"watchlist_hk_entries={sum(r['market'] == 'hk' for r in rows)}; "
                "纳入 A 股股票与港股自选条目；排除基金、美股及其他资产"
                if market == "auto"
                else f"watchlist_hk_entries={len(rows)}; "
                "仅保留 type=hk 或 market=HK 的自选条目"
                if market == "hk"
                else f"watchlist_a_share_entries={len(rows)}; "
                "仅保留 type=stock 且 market=CN/A 的自选条目"
            )
        )
    elif kind in ("auto", "top"):
        source = "/api/v1/kline/top"
        rows = fetch_json(source, {"by": p["top_by"], "limit": p["top_limit"]})["items"]
    elif kind == "index":
        source = "/api/v1/tushare/index/weight"
        try:
            rows = fetch_json(source, {"index_code": p["index_code"], "limit": 10000})[
                "items"
            ]
        except RuntimeError:
            rows = []
        if rows:
            latest = max(str(row.get("trade_date", "")) for row in rows)
            rows = [r for r in rows if str(r.get("trade_date", "")) == latest]
        else:
            industry = p["industry_code"] or "CI005001.CI"
            source = f"{CI}?l1_code={industry}"
            limitations.append(
                f"index weight unavailable; substituted CITIC industry {industry}, not {p['index_code']} constituents"
            )
            rows = fetch_json(CI, {"l1_code": industry, "limit": 1000})["items"]
    elif kind == "industry":
        source = f"{CI}?l1_code={p['industry_code']}"
        rows = fetch_json(CI, {"l1_code": p["industry_code"], "limit": 1000})["items"]
    elif kind == "leaders":
        source = "/api/v1/industry-leaders/leaders"
        rows = fetch_json(source, {"limit": 500})["items"]
    else:
        markets = ("cn", "hk") if market == "auto" else (market,)
        source = " + ".join(MARKETS[m]["basic"] for m in markets)
        batches = []
        for m in markets:
            params = MARKETS[m]["params"]
            batch = fetch_json(MARKETS[m]["basic"], params)["items"]
            batches.append(batch)
            if len(batch) >= params["limit"]:
                limitations.append(
                    f"{'hk/basic' if m == 'hk' else 'stock/basic'} reached "
                    f"{params['limit']}; universe may be truncated"
                )
        # Keep both markets represented when max_pool caps a large mixed screen.
        rows = [
            row for pair in zip_longest(*batches) for row in pair if row is not None
        ]
        if market == "auto":
            limitations.append(
                "auto screen alternates CN/HK entries before max_pool truncation"
            )
    cn_only = market == "auto" and kind in (
        "auto",
        "top",
        "index",
        "industry",
        "leaders",
    )
    stocks, excluded = {}, []
    for row in rows:
        # ci_index_member also has l1/l2/l3 codes: use only the stock identifier.
        raw_code = (
            row.get("con_code")
            or row.get("stock_code")
            or row.get("ts_code")
            or row.get("code")
        )
        try:
            code = stock_code(raw_code, "cn" if cn_only else market)
        except ValueError:
            excluded.append(str(raw_code))
            continue
        stocks.setdefault(
            code,
            {
                **row,
                "code": code,
                "market": infer_market(code),
                "name": row.get("name") or row.get("stock_name") or "",
            },
        )
    if excluded:
        limitations.append(
            f"excluded non-{'HK' if market == 'hk' else 'CN/HK' if market == 'auto' and not cn_only else 'A-share'}/invalid pool codes: {','.join(excluded)}"
        )
    if not stocks:
        if kind == "watchlist":
            label = (
                "A 股/港股股票"
                if market == "auto"
                else "港股"
                if market == "hk"
                else "A 股股票"
            )
            raise ValueError(f"自选池无可用 {label}；{'; '.join(limitations)}")
        raise ValueError(f"empty pool: {source}")
    if len(stocks) > p["max_pool"]:
        limitations.append(
            f"pool truncated before per-stock filtering: {len(stocks)} -> {p['max_pool']}"
        )
    if cn_only:
        limitations.append(f"pool_type={kind}：该池仅 A 股；market=auto 按 A 股执行")
    return list(stocks.values())[: p["max_pool"]], source, limitations


def normalize_bars(items, code, start, end):
    bars, seen = [], set()
    for item in items:
        if item.get("ts_code", code) != code:
            raise ValueError("unexpected stock code")
        day = date.fromisoformat(str(item.get("trade_date") or item.get("date")))
        if day in seen or not start <= day <= end:
            raise ValueError("duplicate/out-of-range daily bar")
        seen.add(day)
        bar = {k: float(item[k]) for k in ("open", "high", "low", "close", "vol")}
        if (
            not all(math.isfinite(v) for v in bar.values())
            or min(bar[k] for k in ("open", "high", "low", "close")) <= 0
            or bar["vol"] < 0
        ):
            raise ValueError("invalid OHLCV")
        if (
            not bar["low"]
            <= min(bar["open"], bar["close"])
            <= max(bar["open"], bar["close"])
            <= bar["high"]
        ):
            raise ValueError("inconsistent OHLC")
        bars.append({**bar, "date": day.isoformat()})
    return sorted(bars, key=lambda b: b["date"])


def load_bars(code, start, end, market="cn"):
    endpoint = MARKETS[market]["daily"]
    cache = Path(
        os.environ.get("MYFUND_TREND_CACHE_DIR")
        or Path(__file__).resolve().parents[2] / "scripts/research/out/kline_cache"
    )
    path = cache / f"{code}.json.gz"
    merged, ranges = {}, [(start, end)]
    if path.is_file():
        try:
            with gzip.open(path, "rt", encoding="utf-8") as handle:
                entry = json.load(handle)
            left, right = (
                date.fromisoformat(entry["start"]),
                date.fromisoformat(entry["end"]),
            )
            if (
                entry["version"] != 1
                or entry["endpoint"] != endpoint
                or entry["ts_code"] != code
                or entry["adjustment"] != "none"
                or left > right
            ):
                raise ValueError("incompatible cache")
            cached = normalize_bars(entry["bars"], code, left, right)
            merged = {
                b["date"]: b
                for b in cached
                if start.isoformat() <= b["date"] <= end.isoformat()
            }
            ranges = []
            if start < left:
                ranges.append((start, min(end, left - timedelta(days=1))))
            if end > right:
                ranges.append((max(start, right + timedelta(days=1)), end))
        except (OSError, ValueError, KeyError, TypeError):
            merged, ranges = {}, [(start, end)]
    for left, right in ranges:
        rows = fetch_json(
            endpoint,
            {
                "ts_code": code,
                "start_date": left.strftime("%Y%m%d"),
                "end_date": right.strftime("%Y%m%d"),
                **({"limit": (right - left).days + 1} if market == "hk" else {}),
            },
        )["items"]
        merged.update({b["date"]: b for b in normalize_bars(rows, code, left, right)})
    return sorted(merged.values(), key=lambda b: b["date"])


def combined_condition(bars, index):
    """Verbatim logic from backtest_first_redk (fixed lagged MA20)."""
    if index < 20:
        return False
    threshold = fmean(bar["close"] for bar in bars[index - 20 : index])
    below = sum(bar["close"] < threshold for bar in bars[index - 10 : index])
    return below >= 5 and bars[index]["close"] > bars[index]["open"]


def trend_values(bars, index):
    """Port of backtest_combo_filters: inclusive MAs, T/T-5 return."""

    def ma(window, lag=0):
        stop = index + 1 - lag
        return (
            fmean(b["close"] for b in bars[stop - window : stop])
            if stop >= window
            else None
        )

    ma5, ma20, ma60, lag60 = ma(5), ma(20), ma(60), ma(60, 20)
    close = bars[index]["close"]
    ret5 = close / bars[index - 5]["close"] - 1 if index >= 5 else None
    medium = (
        None
        if lag60 is None
        else (
            "medium_up"
            if close > ma60 and ma20 > ma60 > lag60
            else "medium_down"
            if close < ma60 and ma20 < ma60 < lag60
            else "medium_flat"
        )
    )
    recent = (
        None
        if ma20 is None
        else (
            "recent_strong"
            if close > ma20 and ma5 > ma20 and ret5 > 0
            else "recent_weak"
            if close < ma20 and ma5 < ma20 and ret5 < 0
            else "recent_unclear"
        )
    )
    return {
        "medium": medium,
        "recent": recent,
        "ma5": ma5,
        "ma20": ma20,
        "ma60": ma60,
        "ma60_lag20": lag60,
        "past_ret5": ret5,
    }


def oscillators(bars):
    """Wilder RSI6 and KDJ(9,3,3), matching tech_snapshot's initialization."""
    rsis, js = [None] * len(bars), [None] * len(bars)
    gain = loss = 0.0
    k = d = 50.0
    for i, bar in enumerate(bars):
        if i:
            change = bar["close"] - bars[i - 1]["close"]
            if i <= 6:
                gain += max(change, 0) / 6
                loss += max(-change, 0) / 6
            else:
                gain = (gain * 5 + max(change, 0)) / 6
                loss = (loss * 5 + max(-change, 0)) / 6
            if i >= 6:
                rsis[i] = 100 * gain / (gain + loss) if gain + loss else 50.0
        if i >= 8:
            high = max(b["high"] for b in bars[i - 8 : i + 1])
            low = min(b["low"] for b in bars[i - 8 : i + 1])
            rsv = 100 * (bar["close"] - low) / (high - low) if high > low else 50.0
            k = (2 * k + rsv) / 3
            d = (2 * d + k) / 3
            js[i] = 3 * k - 2 * d
    return rsis, js


def event_triggers(bars, i, values, rsis, js):
    b, previous = bars[i], bars[i - 1]
    t, pt = values[i], values[i - 1]
    avg = fmean(x["vol"] for x in bars[i - 4 : i + 1])
    ratio = b["vol"] / avg if avg else None
    red = b["close"] > b["open"]
    high20 = max(x["high"] for x in bars[i - 20 : i])
    triggers = {
        "pat_first_redk": i >= 21
        and combined_condition(bars, i)
        and not combined_condition(bars, i - 1),
        "pat_breakout20": b["close"] > high20,
        "pat_weak_volume": b["close"] > previous["close"] * 1.01
        and ratio is not None
        and ratio < 0.8,
        "pat_reversal_up": pt["ma5"] <= pt["ma20"]
        and t["ma5"] > t["ma20"]
        and b["close"] > t["ma20"]
        and ratio is not None
        and ratio >= 1,
        "pat_reversal_down": pt["ma5"] >= pt["ma20"]
        and t["ma5"] < t["ma20"]
        and b["close"] < t["ma20"],
        "pat_pullback_trend": t["medium"] == "medium_up"
        and t["ma20"] * 0.98 <= b["low"] <= t["ma20"] * 1.02
        and (red or b["close"] > t["ma20"]),
        "pat_oversold_fix": (
            rsis[i - 1] < 30 or (js[i - 1] is not None and js[i - 1] < 0)
        )
        and rsis[i] >= rsis[i - 1] + 5
        and red,
    }
    return triggers, ratio, high20


def pattern_history(bars, values, window):
    """Replay events without future bars. Counts later use current-day triggers.

    Draft leaves some lifecycle negations open; use trigger low/high for repair
    and cross reversal for reversal events. Box retest uses the breakout level.
    All returned events are reconstructed, never persistent first-seen records.
    """
    rsis, js = oscillators(bars)
    events = []
    latest = {}
    ratio = None
    start = max(21, len(bars) - window)
    for i in range(start, len(bars)):
        b, t = bars[i], values[i]
        triggers, ratio, high20 = event_triggers(bars, i, values, rsis, js)
        false_break = False
        box_retest = False
        for event in events:
            if event["status"] in ("invalidated", "released"):
                continue
            age = i - event["index"]
            kind, level = event["kind"], event["level"]
            invalid = False
            confirm = False
            if kind == "pat_breakout20":
                invalid = b["close"] < level
                confirm = age == 1 and b["close"] >= level
                if invalid and 1 <= age <= 3:
                    false_break = True
                if (
                    age > 0
                    and b["low"] <= level * 1.02
                    and b["low"] >= level
                    and b["close"] >= level
                ):
                    box_retest = True
            elif kind == "pat_reversal_up":
                invalid = t["ma5"] <= t["ma20"] or b["close"] <= t["ma20"]
                confirm = age >= 1
            elif kind == "pat_reversal_down":
                invalid = t["ma5"] >= t["ma20"] or b["close"] >= t["ma20"]
                confirm = age >= 1
            elif kind == "pat_pullback_trend":
                invalid = b["close"] < t["ma20"] * 0.97
                confirm = age == 1 and b["close"] > bars[i - 1]["close"]
            elif kind in ("pat_first_redk", "pat_oversold_fix"):
                invalid = b["low"] < level
                confirm = (
                    kind == "pat_oversold_fix"
                    and age >= 1
                    and b["close"] > bars[i - 1]["close"]
                )
            elif kind == "pat_box_retest":
                invalid = b["close"] < level
                confirm = age >= 1 and b["close"] >= level
            elif kind == "pat_weak_volume":
                if ratio is not None and ratio >= 0.8:
                    event["status"] = "released"
                    event["ended_on"] = b["date"]
                    continue
            if invalid:
                event["status"] = "invalidated"
                event["ended_on"] = b["date"]
            else:
                event["valid_days"] += 1
                if confirm and event["status"] == "pending":
                    event["status"] = "confirmed"
                    event["confirmed_on"] = b["date"]
        triggers["pat_breakdown_false"] = false_break
        triggers["pat_box_retest"] = box_retest
        for kind, hit in triggers.items():
            if not hit:
                continue
            level = high20 if kind == "pat_breakout20" else b["low"]
            if kind == "pat_box_retest":
                level = max(
                    e["level"]
                    for e in events
                    if e["kind"] == "pat_breakout20"
                    and e["status"] != "invalidated"
                    and e["level"] <= b["low"] <= e["level"] * 1.02
                )
            status = (
                "invalidated"
                if kind == "pat_breakdown_false"
                else "confirmed"
                if kind == "pat_first_redk"
                else "pending"
            )
            events.append(
                {
                    "kind": kind,
                    "index": i,
                    "level": level,
                    "first_seen": b["date"],
                    "valid_days": 0 if status == "invalidated" else 1,
                    "status": status,
                    "confirmed_on": b["date"] if status == "confirmed" else None,
                    "late_registration": True,
                }
            )
        latest = triggers
    return latest, [{k: v for k, v in e.items() if k != "index"} for e in events], ratio


def analyze_bars(bars, window=60):
    # 60+20 for today's medium slope, another 20 for the phase comparison.
    if len(bars) < max(window, 100):
        raise ValueError(f"insufficient history: {len(bars)} < {max(window, 100)}")
    values = [trend_values(bars, i) for i in range(len(bars))]
    t = values[-1]
    patterns, events, ratio = pattern_history(bars, values, window)
    if ratio is None:
        raise ValueError("insufficient volume: five-day average is zero")
    # Section 1.3's explicit endpoint equality rule; retain intervening switches.
    phase = (
        "phase_ongoing" if t["medium"] == values[-21]["medium"] else "phase_new_turn"
    )
    transitions = [
        {
            "date": bars[i]["date"],
            "medium": values[i]["medium"],
            "recent": values[i]["recent"],
        }
        for i in range(len(bars) - 20, len(bars))
        if values[i]["medium"] != values[i - 1]["medium"]
        or values[i]["recent"] != values[i - 1]["recent"]
    ]
    close = bars[-1]["close"]
    volume = (
        "vol_price_strong"
        if close > t["ma5"] and ratio >= 1
        else "vol_price_weak"
        if close < t["ma5"] and ratio >= 1
        else "vol_price_neutral"
    )
    labels = [t["medium"], t["recent"], phase, volume]
    triple = (
        t["medium"] == "medium_up"
        and t["recent"] == "recent_strong"
        and patterns["pat_first_redk"]
    )
    return {
        "labels": labels,
        "patterns": patterns,
        "events": events,
        "transitions": transitions,
        "combo_triple": triple,
        "as_of": bars[-1]["date"],
        "vol_ratio_5d": ratio,
    }


def scan(p, now=None):
    market = p["market"]
    selected = [
        (options[p[key]][0], f"{title}: {options[p[key]][1]}")
        for key, (title, options) in FILTERS.items()
        if p[key] != "any"
    ]
    now = now or datetime.now(ZoneInfo("Asia/Shanghai"))
    now = now.astimezone(ZoneInfo("Asia/Shanghai"))
    stocks, source, limitations = resolve_pool(p)
    markets = [m for m in MARKETS if any(s["market"] == m for s in stocks)]
    # Each market waits through its own close (including HK's closing auction).
    ends = {
        m: now.date()
        if (now.hour, now.minute) >= MARKETS[m]["close"]
        else now.date() - timedelta(days=1)
        for m in markets
    }
    starts = {
        m: end - timedelta(days=max(200, (p["window"] + 40) * 2))
        for m, end in ends.items()
    }
    start, end = min(starts.values()), max(ends.values())
    limitations.extend(
        [
            f"{' + '.join('hk/quote/daily' if m == 'hk' else 'stock-daily' for m in markets)} uses unadjusted OHLCV; corporate actions can distort tags",
            "first red-K ports validated lagged MA20 / >=5 below / rising-edge rule; draft new-low alternative is not used",
            "phase uses current vs T-20 medium equality; intervening switches are retained",
            "pattern counts and filters use today's triggers (false breakout = today's invalidation); picks intersect the selected five-dimensional filters; any imposes no restriction",
            "all tag counts and combo_triple use the eligible full pool; filtered_count is before the picks limit; picks.first_seen is the current scan observation date",
            "lifecycles are historical replays, late_registration=true; no persistent first-seen registry",
            "draft lifecycle conventions: box retest allows 0-2% above the box top; oversold repair confirms on a subsequent higher close and invalidates below its trigger low",
            "HK current-day bars are used only after 16:10 Asia/Shanghai (also on half-days)"
            if "hk" in markets
            else "CI member endpoint is CITIC, not CSI; only completed daily bars are evaluated",
        ]
    )
    # One read per represented market; auto screen already supplies both basics.
    basics = {}
    for m in markets:
        try:
            rows = (
                [s for s in stocks if s["market"] == m]
                if market in ("auto", "hk") and p["pool_type"] == "screen"
                else fetch_json(MARKETS[m]["basic"], MARKETS[m]["params"])["items"]
            )
            basics.update({stock_code(r["ts_code"], m): r for r in rows})
        except (RuntimeError, ValueError, KeyError):
            limitations.append(
                "hk/basic unavailable; missing names remain empty; required listing dates fail closed"
                if m == "hk"
                else "stock/basic unavailable; missing names fall back to code; required listing dates fail closed"
            )
    if "hk" in markets:
        missing_names = sum(
            not (s["name"] or basics.get(s["code"], {}).get("name"))
            for s in stocks
            if s["market"] == "hk"
        )
        if missing_names:
            limitations.append(f"HK missing names={missing_names}; name remains empty")
        limitations.append(
            "hk/basic has no market-cap field; min_market_cap_wan filter skipped "
            f"(requested={p['min_market_cap_wan']})"
        )

    def process(stock):
        code = stock["code"]
        market = stock["market"]
        start, end = starts[market], ends[market]
        basic = basics.get(code, stock)
        name = stock["name"] or basic.get("name") or ("" if market == "hk" else code)
        try:
            if p["min_list_days"]:
                listed = date.fromisoformat(str(basic.get("list_date", "")))
                if (end - listed).days < p["min_list_days"]:
                    return "filtered", {"code": code, "reason": "min_list_days"}
            bars = (
                load_bars(code, start, end, market="hk")
                if market == "hk"
                else load_bars(code, start, end)
            )
            if p["min_market_cap_wan"] and market == "cn":
                if not bars:
                    raise ValueError("no daily bars for market-cap date")
                day = bars[-1]["date"].replace("-", "")
                rows = fetch_json(
                    "/api/v1/tushare/stock/daily-basic",
                    {"ts_code": code, "trade_date": day},
                )["items"]
                rows = [
                    r
                    for r in rows
                    if r.get("ts_code", code) == code
                    and str(r.get("trade_date", day)).replace("-", "") == day
                ]
                mv = float(rows[0]["total_mv"]) if rows else float("nan")
                if not math.isfinite(mv) or mv < 0:
                    raise ValueError("market cap unavailable")
                if mv < p["min_market_cap_wan"]:
                    return "filtered", {"code": code, "reason": "min_market_cap_wan"}
            return "eligible", {
                "code": code,
                "market": market,
                "name": name,
                **analyze_bars(bars, p["window"]),
            }
        except (RuntimeError, ValueError, KeyError, TypeError, OverflowError) as exc:
            return "insufficient", {"code": code, "reason": str(exc)}

    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(process, stocks))
    eligible = [r for state, r in results if state == "eligible"]
    insufficient = [r for state, r in results if state == "insufficient"]
    filtered = [r for state, r in results if state == "filtered"]
    counts = dict.fromkeys(COUNTS, 0)
    picks = []
    dates = Counter(r["as_of"] for r in eligible)
    for r in eligible:
        for label in r["labels"]:
            counts[label] += 1
        for pattern, hit in r["patterns"].items():
            if pattern in counts:
                counts[pattern] += int(hit)
        counts["combo_triple"] += int(r["combo_triple"])
        if all(
            tag in r["labels"] or r["patterns"].get(tag, False) for tag, _ in selected
        ):
            picks.append(
                {
                    **r,
                    "label_summary": "/".join(
                        r["labels"] + [k for k, v in r["patterns"].items() if v]
                    ),
                    "first_seen": r["as_of"],
                }
            )
    if len(dates) > 1:
        limitations.append(
            "mixed latest trade dates; see last_date_counts (suspensions or stale upstream data)"
        )
    if not eligible:
        limitations.append(
            "no eligible samples; zero counts do not establish absence of signals"
        )
    return {
        "as_of": max(dates, default=""),
        "market": market,
        "pool_type": p["pool_type"],
        "actual_source": source,
        "pool_size": len(stocks),
        "eligible_size": len(eligible),
        "insufficient_count": len(insufficient),
        **counts,
        "filtered_count": len(picks),
        "filter_summary": (
            "；".join(label for _, label in selected) + f" → 共 {len(picks)} 只"
            if selected
            else "未设置条件（全池）"
        ),
        "picks": sorted(picks, key=lambda r: r["code"])[: p["limit"]],
        "insufficient_pct": round(100 * len(insufficient) / len(stocks), 2),
        "summary": {
            "actual_source": source,
            **{
                f"{m}_{label}": sum(infer_market(r["code"]) == m for r in rows)
                for m in MARKETS
                for label, rows in (
                    ("pool_size", stocks),
                    ("eligible", eligible),
                    ("insufficient", insufficient),
                    ("filtered", filtered),
                    ("filtered_count", picks),
                )
            },
            "limitations": limitations,
            "filtered": filtered,
            "insufficient": insufficient,
            "last_date_counts": dict(dates),
            "pat_box_retest": sum(r["patterns"]["pat_box_retest"] for r in eligible),
            "required_bars": max(100, p["window"]),
            "fetch_start": start.isoformat(),
            "fetch_end": end.isoformat(),
            **(
                {
                    "fetch_ranges": {
                        m: {"start": starts[m].isoformat(), "end": ends[m].isoformat()}
                        for m in markets
                    }
                }
                if market == "auto"
                else {}
            ),
            "adjustment": "none",
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_common_args(parser)
    args = parser.parse_args()
    try:
        p = validate_params(load_params(args.param))
        emit(True, data=scan(p))
        return 0
    except (RuntimeError, ValueError, TypeError, KeyError) as exc:
        emit(False, error=str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
