"""Market-wide aggregate factors from limit_list_d / daily / moneyflow_mkt_dc.

Same serving path as combo tech: ``factor_insight._local_fallback``. No new
pipeline. Missing inputs stay missing — never filled with 0 unless 0 is the
observed count (e.g. a trading day with no limit-up names).
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import Any

MARKET_AGG_FACTOR_KEYS = frozenset(
    {
        "mkt_limit_up_cnt",
        "mkt_limit_down_cnt",
        "mkt_limit_height",
        "mkt_limit_board_cnt",
        "mkt_limit_break_rate",
        "mkt_limit_seal_rate",
        "mkt_adv_cnt",
        "mkt_dec_cnt",
        "mkt_flat_cnt",
        "mkt_adl",
        "mkt_mf_lg_net",
        "mkt_mf_md_net",
        "mkt_mf_sm_net",
    }
)
LIMIT_COUNT_KEYS = frozenset(
    {
        "mkt_limit_up_cnt",
        "mkt_limit_down_cnt",
        "mkt_limit_height",
        "mkt_limit_board_cnt",
        "mkt_limit_break_rate",
        "mkt_limit_seal_rate",
    }
)
BREADTH_KEYS = frozenset(
    {"mkt_adv_cnt", "mkt_dec_cnt", "mkt_flat_cnt", "mkt_adl"}
)
MONEYFLOW_KEYS = frozenset(
    {"mkt_mf_lg_net", "mkt_mf_md_net", "mkt_mf_sm_net"}
)
LIMIT_LIST_PATH = "/api/v1/tushare/stock/limit/list"
DAILY_PATH = "/api/v1/tushare/stock/quote/daily"
INDEX_DAILY_PATH = "/api/v1/tushare/index/quote/daily"
MONEYFLOW_MKT_PATH = "/api/v1/tushare/raw/moneyflow_mkt_dc"
BREADTH_LOOKBACK_DAYS = 10


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or value in (None, ""):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _compact_date(value: Any) -> str:
    digits = "".join(character for character in str(value or "") if character.isdigit())
    return digits[:8] if len(digits) >= 8 else ""


def _payload_items(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict):
        rows = payload.get("items")
        if not isinstance(rows, list) and isinstance(payload.get("data"), dict):
            rows = payload["data"].get("items")
    else:
        rows = None
    return [dict(row) for row in (rows or []) if isinstance(row, dict)]


def extract_trade_dates(payload: Any) -> list[str]:
    dates = {
        _compact_date(row.get("trade_date") or row.get("end_date") or row.get("date"))
        for row in _payload_items(payload)
    }
    return sorted(date for date in dates if date)


def extract_limit_rows(payload: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for raw in _payload_items(payload):
        date_value = _compact_date(raw.get("trade_date"))
        if not date_value:
            continue
        limit_flag = str(raw.get("limit") or raw.get("limit_type") or "").strip().upper()
        if limit_flag in {"涨停", "涨停池"}:
            limit_flag = "U"
        elif limit_flag in {"跌停", "跌停池"}:
            limit_flag = "D"
        elif limit_flag in {"炸板", "炸板池"}:
            limit_flag = "Z"
        rows.append(
            {
                "trade_date": date_value,
                "limit": limit_flag,
                "limit_times": _finite(raw.get("limit_times")),
                "open_times": _finite(raw.get("open_times")),
                "ts_code": str(raw.get("ts_code") or "").strip(),
            }
        )
    return rows


def _group_limit_rows(
    rows: Iterable[Mapping[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        date_value = _compact_date(row.get("trade_date"))
        if date_value:
            grouped[date_value].append(dict(row))
    return dict(grouped)


def _limit_day_stats(rows: Iterable[Mapping[str, Any]]) -> dict[str, float | None]:
    up = 0
    down = 0
    broken = 0
    heights: list[float] = []
    boards = 0
    for row in rows:
        flag = str(row.get("limit") or "").strip().upper()
        times = _finite(row.get("limit_times"))
        if flag == "U":
            up += 1
            if times is not None:
                heights.append(times)
                if times >= 2:
                    boards += 1
        elif flag == "D":
            down += 1
        elif flag == "Z":
            broken += 1
    attempted = up + broken
    return {
        "up": float(up),
        "down": float(down),
        "broken": float(broken),
        "height": max(heights) if heights else None,
        "boards": float(boards),
        "break_rate": (broken / attempted) if attempted else None,
        "seal_rate": (up / attempted) if attempted else None,
    }


def compute_limit_series(
    factor_key: str,
    payload: Any,
    *,
    trading_dates: Iterable[str] | None = None,
) -> list[tuple[str, float]]:
    """One value per known trading date. Empty U/D/Z on a trading day is 0.

    Rates and board height stay missing when the denominator or height sample
    is empty — 0 would pretend a sealed/broken board existed.
    """

    grouped = _group_limit_rows(extract_limit_rows(payload))
    dates = sorted(set(trading_dates or []) | set(grouped))
    key = str(factor_key or "").strip()
    field = {
        "mkt_limit_up_cnt": "up",
        "mkt_limit_down_cnt": "down",
        "mkt_limit_height": "height",
        "mkt_limit_board_cnt": "boards",
        "mkt_limit_break_rate": "break_rate",
        "mkt_limit_seal_rate": "seal_rate",
    }.get(key)
    if field is None:
        return []
    out: list[tuple[str, float]] = []
    for date_value in dates:
        stats = _limit_day_stats(grouped.get(date_value, []))
        number = stats.get(field)
        if number is None:
            continue
        out.append((date_value, float(number)))
    return out


def classify_daily_breadth(payload: Any) -> tuple[str, int, int, int] | None:
    """Return (trade_date, up, down, flat). Halted names (vol<=0) are omitted.

    A day with no classifiable rows is missing, not (0,0,0).
    """

    dates: set[str] = set()
    up = down = flat = 0
    classified = 0
    for row in _payload_items(payload):
        date_value = _compact_date(row.get("trade_date"))
        if date_value:
            dates.add(date_value)
        volume = _finite(row.get("vol"))
        pct = _finite(row.get("pct_chg", row.get("pct_change")))
        if volume is None or volume <= 0 or pct is None:
            continue
        classified += 1
        if pct > 0:
            up += 1
        elif pct < 0:
            down += 1
        else:
            flat += 1
    if classified == 0 or len(dates) != 1:
        return None
    return next(iter(dates)), up, down, flat


def compute_breadth_series(
    factor_key: str, payloads: Iterable[Any]
) -> list[tuple[str, float]]:
    key = str(factor_key or "").strip()
    days: list[tuple[str, int, int, int]] = []
    for payload in payloads:
        classified = classify_daily_breadth(payload)
        if classified is not None:
            days.append(classified)
    days.sort(key=lambda item: item[0])
    if key == "mkt_adl":
        running = 0
        out: list[tuple[str, float]] = []
        for date_value, up, down, _flat in days:
            running += up - down
            out.append((date_value, float(running)))
        return out
    field_index = {"mkt_adv_cnt": 1, "mkt_dec_cnt": 2, "mkt_flat_cnt": 3}.get(key)
    if field_index is None:
        return []
    return [(day[0], float(day[field_index])) for day in days]


def extract_moneyflow_mkt_rows(payload: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for raw in _payload_items(payload):
        date_value = _compact_date(raw.get("trade_date"))
        if not date_value:
            continue
        large = _finite(raw.get("buy_elg_amount"))
        large_core = _finite(raw.get("buy_lg_amount"))
        large_net = (
            None if large is None or large_core is None else large + large_core
        )
        rows.append(
            {
                "trade_date": date_value,
                "lg": large_net,
                "md": _finite(raw.get("buy_md_amount")),
                "sm": _finite(raw.get("buy_sm_amount")),
            }
        )
    rows.sort(key=lambda item: str(item["trade_date"]))
    return rows


def compute_moneyflow_series(
    factor_key: str, payload: Any
) -> list[tuple[str, float]]:
    field = {
        "mkt_mf_lg_net": "lg",
        "mkt_mf_md_net": "md",
        "mkt_mf_sm_net": "sm",
    }.get(str(factor_key or "").strip())
    if field is None:
        return []
    out: list[tuple[str, float]] = []
    for row in extract_moneyflow_mkt_rows(payload):
        number = _finite(row.get(field))
        if number is None:
            continue
        out.append((str(row["trade_date"]), number))
    return out


def compute_market_agg_values(
    factor_key: str,
    *,
    limit_payload: Any = None,
    daily_payloads: Iterable[Any] | None = None,
    moneyflow_payload: Any = None,
    trading_dates: Iterable[str] | None = None,
) -> list[tuple[str, float]]:
    key = str(factor_key or "").strip()
    if key in LIMIT_COUNT_KEYS:
        return compute_limit_series(
            key, limit_payload, trading_dates=trading_dates
        )
    if key in BREADTH_KEYS:
        return compute_breadth_series(key, daily_payloads or [])
    if key in MONEYFLOW_KEYS:
        return compute_moneyflow_series(key, moneyflow_payload)
    return []


__all__ = [
    "BREADTH_KEYS",
    "BREADTH_LOOKBACK_DAYS",
    "DAILY_PATH",
    "INDEX_DAILY_PATH",
    "LIMIT_COUNT_KEYS",
    "LIMIT_LIST_PATH",
    "MARKET_AGG_FACTOR_KEYS",
    "MONEYFLOW_KEYS",
    "MONEYFLOW_MKT_PATH",
    "classify_daily_breadth",
    "compute_breadth_series",
    "compute_limit_series",
    "compute_market_agg_values",
    "compute_moneyflow_series",
    "extract_limit_rows",
    "extract_moneyflow_mkt_rows",
    "extract_trade_dates",
]
