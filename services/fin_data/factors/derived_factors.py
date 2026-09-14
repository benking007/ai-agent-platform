"""当日可算的派生技术因子。

口径对齐 myfund ``combo_tech_factors.py``：同名同义、同边界。
取数复用 ``pro_tech_factors.fetch_pro_dataset``（stk_factor_pro 数据集缓存），
需要前值时最多再取前 2 个交易日，不拉长窗口。
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Callable, Mapping
from datetime import date, datetime, timedelta
from typing import Any, NoReturn

from core._timeutil import BJ_TZ
from factors.local_factors import is_a_share_ts_code
from factors.pro_tech_factors import fetch_pro_dataset
from factors.window_factors import WINDOW_FACTOR_KEYS

DERIVED_FACTOR_KEYS = frozenset(
    {
        "ma_bull_align",
        "ma_bear_align",
        "ma_tightness",
        "bb_width",
    }
)
# 经确认可全市场计算、允许 with_pct 的 Local 因子。
# 窗口 6 键仅在该日预热结果文件存在时由 service 放行。
CROSS_SECTION_PCT_LOCAL_FACTORS = DERIVED_FACTOR_KEYS | WINDOW_FACTOR_KEYS
ALIGN_FACTORS = frozenset({"ma_bull_align", "ma_bear_align"})
MAX_PREV_SESSIONS = 2
PREV_CALENDAR_LOOKBACK_DAYS = 16
SNAPSHOT_PROBE_LIMIT = 1
SNAPSHOT_PROBE_FIELDS = "ts_code,trade_date"
BB_SMA_WINDOW = 20
BB_STD_MULT = 2.0


def _factor_error(code: str, message: str, *, status_code: int = 400) -> NoReturn:
    from factors.service import FactorError

    raise FactorError(code, message, status_code=status_code)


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


def _parse_ymd(compact: str) -> date:
    return date.fromisoformat(f"{compact[:4]}-{compact[4:6]}-{compact[6:]}")


def _shift_days(compact: str, days: int) -> str:
    return (_parse_ymd(compact) - timedelta(days=days)).strftime("%Y%m%d")


def _first_finite(row: Mapping[str, Any], *keys: str) -> float | None:
    for key in keys:
        number = _finite(row.get(key))
        if number is not None:
            return number
    return None


def _records(value: Any) -> list[dict[str, Any]]:
    if value is None:
        return []
    if isinstance(value, list):
        return [dict(row) for row in value if isinstance(row, dict)]
    if isinstance(value, dict):
        items = value.get("items")
        if isinstance(items, list):
            return [dict(row) for row in items if isinstance(row, dict)]
    if hasattr(value, "to_dict"):
        return [dict(row) for row in value.to_dict(orient="records")]
    return [dict(row) for row in value]


def extract_pro_bars(payload: Any) -> list[dict[str, Any]]:
    """Normalise factor-pro / constructed rows to dated qfq bars.

    Prefers ``*_qfq`` fields so a split in raw OHLC does not invent a signal.
    Halt days are simply absent — callers must not forward-fill.
    """

    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict):
        rows = payload.get("items")
        if not isinstance(rows, list) and isinstance(payload.get("data"), dict):
            rows = payload["data"].get("items")
    else:
        rows = None
    bars: dict[str, dict[str, Any]] = {}
    for raw in rows or []:
        if not isinstance(raw, dict):
            continue
        date_value = _compact_date(
            raw.get("trade_date") or raw.get("end_date") or raw.get("date")
        )
        if not date_value:
            continue
        close = _first_finite(raw, "close_qfq", "close")
        high = _first_finite(raw, "high_qfq", "high")
        low = _first_finite(raw, "low_qfq", "low")
        bars[date_value] = {
            "trade_date": date_value,
            "close": close,
            "high": high,
            "low": low,
            "ma5": _first_finite(raw, "ma_qfq_5", "pro_ma_5", "ma5"),
            "ma10": _first_finite(raw, "ma_qfq_10", "pro_ma_10", "ma10"),
            "ma20": _first_finite(raw, "ma_qfq_20", "pro_ma_20", "ma20"),
            "ma60": _first_finite(raw, "ma_qfq_60", "pro_ma_60", "ma60"),
            "boll_upper": _first_finite(
                raw, "boll_upper_qfq", "pro_boll_upper", "boll_upper"
            ),
            "boll_mid": _first_finite(raw, "boll_mid_qfq", "pro_boll_mid", "boll_mid"),
            "boll_lower": _first_finite(
                raw, "boll_lower_qfq", "pro_boll_lower", "boll_lower"
            ),
        }
    return [bars[key] for key in sorted(bars)]


def _simple_ma(values: list[float], window: int) -> float | None:
    if window <= 0 or len(values) < window:
        return None
    sample = values[-window:]
    if any(_finite(item) is None for item in sample):
        return None
    return statistics.fmean(float(item) for item in sample)


def _fill_ma_from_close(bars: list[dict[str, Any]]) -> list[dict[str, Any]]:
    closes = [(_finite(bar.get("close"))) for bar in bars]
    filled: list[dict[str, Any]] = []
    for index, bar in enumerate(bars):
        item = dict(bar)
        if closes[index] is None:
            filled.append(item)
            continue
        prefix = [value for value in closes[: index + 1] if value is not None]
        for field, window in (
            ("ma5", 5),
            ("ma10", 10),
            ("ma20", 20),
            ("ma60", 60),
        ):
            if _finite(item.get(field)) is None:
                item[field] = _simple_ma(prefix, window)
        filled.append(item)
    return filled


def _fill_boll_from_close(bars: list[dict[str, Any]]) -> list[dict[str, Any]]:
    closes = [(_finite(bar.get("close"))) for bar in bars]
    filled: list[dict[str, Any]] = []
    for index, bar in enumerate(bars):
        item = dict(bar)
        have = (
            _finite(item.get("boll_upper")) is not None
            and _finite(item.get("boll_mid")) is not None
            and _finite(item.get("boll_lower")) is not None
        )
        if not have and closes[index] is not None:
            prefix = [value for value in closes[: index + 1] if value is not None]
            mid = _simple_ma(prefix, BB_SMA_WINDOW)
            if mid is not None and len(prefix) >= BB_SMA_WINDOW:
                sample = prefix[-BB_SMA_WINDOW:]
                if len(sample) >= 2:
                    width = statistics.stdev(sample) * BB_STD_MULT
                    item["boll_mid"] = mid
                    item["boll_upper"] = mid + width
                    item["boll_lower"] = mid - width
        filled.append(item)
    return filled


def _ma_tuple(bar: Mapping[str, Any]) -> tuple[float, float, float, float] | None:
    values = [
        _finite(bar.get("ma5")),
        _finite(bar.get("ma10")),
        _finite(bar.get("ma20")),
        _finite(bar.get("ma60")),
    ]
    if any(item is None for item in values):
        return None
    return values[0], values[1], values[2], values[3]  # type: ignore[return-value]


def _rising(current: float, previous: float) -> bool:
    return current > previous


def _falling(current: float, previous: float) -> bool:
    return current < previous


def compute_ma_align(
    bars: list[dict[str, Any]], *, bullish: bool
) -> list[tuple[str, float]]:
    """1 if MA5/10/20/60 stacked and all sloping with the trend; else 0.

    0 means “computed, not aligned”. Insufficient history is omitted (not 0).
    """

    series = _fill_ma_from_close(bars)
    out: list[tuple[str, float]] = []
    previous: tuple[float, float, float, float] | None = None
    for bar in series:
        current = _ma_tuple(bar)
        if current is None or previous is None:
            previous = current
            continue
        stacked = (
            current[0] > current[1] > current[2] > current[3]
            if bullish
            else current[0] < current[1] < current[2] < current[3]
        )
        slope = all(
            _rising(now, prev) if bullish else _falling(now, prev)
            for now, prev in zip(current, previous, strict=True)
        )
        out.append((str(bar["trade_date"]), 1.0 if stacked and slope else 0.0))
        previous = current
    return out


def compute_bb_width(bars: list[dict[str, Any]]) -> list[tuple[str, float]]:
    """(upper - lower) / mid. Mid<=0 or missing bands → omit."""

    series = _fill_boll_from_close(bars)
    out: list[tuple[str, float]] = []
    for bar in series:
        upper = _finite(bar.get("boll_upper"))
        mid = _finite(bar.get("boll_mid"))
        lower = _finite(bar.get("boll_lower"))
        if upper is None or mid is None or lower is None or mid == 0:
            continue
        out.append((str(bar["trade_date"]), (upper - lower) / mid))
    return out


def compute_ma_tightness(bars: list[dict[str, Any]]) -> list[tuple[str, float]]:
    """(max MA - min MA) / mean MA for MA5/10/20/60. Mean==0 → omit."""

    series = _fill_ma_from_close(bars)
    out: list[tuple[str, float]] = []
    for bar in series:
        values = _ma_tuple(bar)
        if values is None:
            continue
        mean = statistics.fmean(values)
        if mean == 0:
            continue
        out.append((str(bar["trade_date"]), (max(values) - min(values)) / mean))
    return out


def compute_derived_series(
    factor_key: str, bars: list[dict[str, Any]]
) -> list[tuple[str, float]]:
    key = str(factor_key or "").strip()
    if key == "ma_bull_align":
        return compute_ma_align(bars, bullish=True)
    if key == "ma_bear_align":
        return compute_ma_align(bars, bullish=False)
    if key == "bb_width":
        return compute_bb_width(bars)
    if key == "ma_tightness":
        return compute_ma_tightness(bars)
    return []


def _value_row(
    factor_name: str, ts_code: str, trade_date: str, factor_value: float
) -> dict[str, Any]:
    return {
        "factor_name": factor_name,
        "ts_code": ts_code,
        "trade_date": trade_date,
        "factor_value": factor_value,
    }


def _sort_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        rows, key=lambda row: (row["trade_date"], row["factor_name"], row["ts_code"])
    )


def recent_open_trade_dates(
    call_fn: Callable[..., Any], as_of: str, n: int
) -> list[str]:
    """as_of 及之前最近 n 个开市日（新→旧）。trade_cal 窗口不超过 PREV_CALENDAR_LOOKBACK_DAYS。"""
    if n <= 0:
        return []
    start = _shift_days(as_of, PREV_CALENDAR_LOOKBACK_DAYS)
    payload = call_fn(
        "trade_cal",
        exchange="SSE",
        start_date=start,
        end_date=as_of,
        is_open=1,
        fields="cal_date,is_open",
    )
    dates = {
        _compact_date(row.get("cal_date"))
        for row in _records(payload)
        if str(row.get("is_open", "1")) in {"1", "True", "true"}
    }
    ordered = sorted(
        (item for item in dates if item and item <= as_of),
        reverse=True,
    )
    return ordered[:n]


def prev_open_trade_dates(
    call_fn: Callable[..., Any], as_of: str, n: int = MAX_PREV_SESSIONS
) -> list[str]:
    """as_of 之前最近 n 个开市日（新→旧）。trade_cal 窗口不超过 PREV_CALENDAR_LOOKBACK_DAYS。"""
    if n <= 0:
        return []
    return [
        session
        for session in recent_open_trade_dates(call_fn, as_of, n + 1)
        if session < as_of
    ][:n]


def _market_snapshot_nonempty(call_fn: Callable[..., Any], session: str) -> bool:
    """当日全市场截面是否非空。只取 1 行，禁止把寻日做成逐日全市场扫描。"""
    payload = call_fn(
        "stk_factor_pro",
        trade_date=session,
        limit=SNAPSHOT_PROBE_LIMIT,
        fields=SNAPSHOT_PROBE_FIELDS,
    )
    return any(
        _compact_date(row.get("trade_date")) == session for row in _records(payload)
    )


def resolve_latest_snapshot_date(call_fn: Callable[..., Any], as_of: str) -> str:
    """解析最近一个全市场快照可用日：交易日历 + 截面非空，最多往回探测 2 个交易日。"""
    candidates = recent_open_trade_dates(call_fn, as_of, 1 + MAX_PREV_SESSIONS)
    if not candidates:
        _factor_error(
            "derived_factor_unavailable",
            f"无法解析最近可用交易日（trade_cal 在 {as_of} 及之前为空）",
            status_code=503,
        )
    probed: list[str] = []
    for session in candidates:
        probed.append(session)
        if _market_snapshot_nonempty(call_fn, session):
            return session
    _factor_error(
        "derived_factor_unavailable",
        f"最近可用交易日无全市场快照（已探测: {', '.join(probed)}）",
        status_code=503,
    )


def _load_pro_rows(
    call_fn: Callable[..., Any],
    *,
    ts_codes: list[str],
    dates: list[str],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for session in dates:
        rows.extend(
            fetch_pro_dataset(
                call_fn,
                ts_codes=ts_codes,
                trade_date=session,
                start_date=None,
                end_date=None,
            )
        )
    return rows


def _target_session(rows: list[dict[str, Any]], as_of: str) -> str | None:
    populated = sorted(
        {
            compact
            for row in rows
            if (compact := _compact_date(row.get("trade_date"))) and compact <= as_of
        }
    )
    return populated[-1] if populated else None


def compute_derived_values(
    factor_name: str,
    *,
    call_fn: Callable[..., Any],
    ts_codes: list[str] | None = None,
    trade_date: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """计算一个派生因子，返回与 /factor/value items 对齐的行。"""
    if factor_name not in DERIVED_FACTOR_KEYS:
        _factor_error(
            "unknown_factor",
            f"不是可计算的派生因子：{factor_name}",
            status_code=404,
        )
    codes = [code.strip().upper() for code in (ts_codes or []) if code and code.strip()]
    if not codes and (start_date or end_date) and not trade_date:
        _factor_error(
            "invalid_parameters",
            "本地因子全市场查询仅支持 trade_date，不支持 start_date/end_date 区间",
        )
    if not codes and not trade_date and not start_date and not end_date:
        _factor_error(
            "invalid_parameters",
            "本地因子全市场查询必须提供 trade_date",
        )
    clock = now or datetime.now(BJ_TZ)
    as_of = trade_date or end_date or clock.strftime("%Y%m%d")
    snapshot = bool(trade_date)
    # 单只且完全无日期：默认最近全市场快照日，返回该日单行（与旧 Local「不传日期取最近可用日」一致；
    # 旧 Local 另附近 10 期，派生因子按截面快照口径只回该日，避免把寻日做成区间扫）。
    defaulting = bool(codes) and not trade_date and not start_date and not end_date
    if defaulting:
        as_of = resolve_latest_snapshot_date(call_fn, as_of)
        snapshot = True
    need_prev = factor_name in ALIGN_FACTORS
    wanted = set(codes) if codes else None

    if snapshot or not codes:
        raw_rows = _load_pro_rows(call_fn, ts_codes=codes, dates=[as_of])
        if need_prev or not raw_rows:
            lookback = MAX_PREV_SESSIONS if need_prev else 1
            prevs = prev_open_trade_dates(call_fn, as_of, lookback)
            raw_rows.extend(_load_pro_rows(call_fn, ts_codes=codes, dates=prevs))
        target = _target_session(raw_rows, as_of)
        if target is None:
            if defaulting:
                min_date = max_date = as_of
            else:
                return []
        else:
            # 全市场无当日截面时回退到已取窗口内最近有数日（最多前 2 个交易日）。
            min_date = max_date = target
    else:
        fetch_end = as_of
        fetch_start = start_date or as_of
        extra_dates = [fetch_end]
        if fetch_start != fetch_end:
            extra_dates.append(fetch_start)
        if need_prev:
            extra_dates.extend(
                prev_open_trade_dates(call_fn, fetch_start, MAX_PREV_SESSIONS)
            )
        range_start = min(extra_dates)
        raw_rows = fetch_pro_dataset(
            call_fn,
            ts_codes=codes,
            trade_date=None,
            start_date=range_start,
            end_date=fetch_end,
        )
        min_date = start_date or as_of
        max_date = as_of

    by_code: dict[str, list[dict[str, Any]]] = {}
    for row in raw_rows:
        ts_code = str(row.get("ts_code") or "").strip().upper()
        if not is_a_share_ts_code(ts_code):
            continue
        if wanted is not None and ts_code not in wanted:
            continue
        compact = _compact_date(row.get("trade_date"))
        if not compact:
            continue
        by_code.setdefault(ts_code, []).append(row)

    items: list[dict[str, Any]] = []
    for ts_code, rows in by_code.items():
        series = compute_derived_series(factor_name, extract_pro_bars(rows))
        for date_value, value in series:
            if date_value < min_date or date_value > max_date:
                continue
            items.append(_value_row(factor_name, ts_code, date_value, value))
    if defaulting:
        on_target = [row for row in items if row["trade_date"] == as_of]
        if not on_target:
            _factor_error(
                "derived_factor_unavailable",
                f"{factor_name} 在最近可用交易日 {as_of} 无有效读数（上游空或字段缺失）",
                status_code=503,
            )
        return _sort_rows(on_target)
    return _sort_rows(items)


__all__ = [
    "ALIGN_FACTORS",
    "CROSS_SECTION_PCT_LOCAL_FACTORS",
    "DERIVED_FACTOR_KEYS",
    "compute_bb_width",
    "compute_derived_series",
    "compute_derived_values",
    "compute_ma_align",
    "compute_ma_tightness",
    "extract_pro_bars",
    "prev_open_trade_dates",
    "recent_open_trade_dates",
    "resolve_latest_snapshot_date",
]
