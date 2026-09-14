"""Pure combination technical factors from existing pro_* / qfq kline fields.

No new data source. Bars come from stk_factor_pro (via factor-pro) already used
by the return_* local fallback. Missing inputs stay missing — never filled with 0.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Iterable, Mapping
from typing import Any

COMBO_TECH_FACTOR_KEYS = frozenset(
    {
        "ma_bull_align",
        "ma_bear_align",
        "macd_golden_cross_days",
        "bb_width",
        "dist_to_252d_high",
        "dist_to_252d_low",
        "vol_compress_21_252",
        "ma_tightness",
        "price_mom_div",
        "price_vol_div",
    }
)
# Combo keys already served by fin-data /factor/value (with cross-section pct).
# Local compute stays as fallback only — do not delete the functions.
FINDATA_PCT_COMBO_KEYS = frozenset(
    {
        "ma_bull_align",
        "ma_bear_align",
        "ma_tightness",
        "bb_width",
        "dist_to_252d_high",
        "dist_to_252d_low",
        "vol_compress_21_252",
        "price_mom_div",
        "price_vol_div",
        "macd_golden_cross_days",
    }
)
BB_SMA_WINDOW = 20
BB_STD_MULT = 2.0
VOL_SHORT_WINDOW = 21
VOL_LONG_WINDOW = 252
HIGH_LOW_WINDOW = 252
DIV_WINDOW = 20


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


def _first_finite(row: Mapping[str, Any], *keys: str) -> float | None:
    for key in keys:
        number = _finite(row.get(key))
        if number is not None:
            return number
    return None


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
            "dif": _first_finite(raw, "macd_dif_qfq", "pro_macd_dif", "macd_dif"),
            "dea": _first_finite(raw, "macd_dea_qfq", "pro_macd_dea", "macd_dea"),
            "boll_upper": _first_finite(
                raw, "boll_upper_qfq", "pro_boll_upper", "boll_upper"
            ),
            "boll_mid": _first_finite(raw, "boll_mid_qfq", "pro_boll_mid", "boll_mid"),
            "boll_lower": _first_finite(
                raw, "boll_lower_qfq", "pro_boll_lower", "boll_lower"
            ),
            "vol": _first_finite(raw, "vol", "volume"),
            "obv": _first_finite(raw, "obv_qfq", "pro_obv", "obv"),
            "vr": _first_finite(raw, "vr_qfq", "pro_vr", "vr"),
            "rsi": _first_finite(
                raw, "rsi_qfq_12", "pro_rsi_12", "rsi_12", "rsi"
            ),
            "macd": _first_finite(raw, "macd_qfq", "pro_macd", "macd"),
        }
    return [bars[key] for key in sorted(bars)]


def _closes(bars: list[dict[str, Any]]) -> list[tuple[str, float]]:
    return [
        (str(bar["trade_date"]), close)
        for bar in bars
        if (close := _finite(bar.get("close"))) is not None and close > 0
    ]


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


def compute_macd_golden_cross_days(
    bars: list[dict[str, Any]],
) -> list[tuple[str, float]]:
    """Signed days since the last DIF/DEA cross.

    Positive = still above after a golden cross; negative = still below after a
    death cross. The cross day itself is ±1. No observed cross → omit (not 0).
    """

    pairs: list[tuple[str, float, float]] = []
    for bar in bars:
        dif = _finite(bar.get("dif"))
        dea = _finite(bar.get("dea"))
        if dif is None or dea is None:
            continue
        pairs.append((str(bar["trade_date"]), dif, dea))
    out: list[tuple[str, float]] = []
    last_cross_index: int | None = None
    last_cross_sign = 0
    previous_above: bool | None = None
    for index, (date_value, dif, dea) in enumerate(pairs):
        above = dif > dea
        if previous_above is not None and above != previous_above:
            last_cross_index = index
            last_cross_sign = 1 if above else -1
        previous_above = above
        if last_cross_index is None:
            continue
        if (last_cross_sign > 0 and not above) or (last_cross_sign < 0 and above):
            continue
        days = index - last_cross_index + 1
        out.append((date_value, float(last_cross_sign * days)))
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


def compute_bb_width_expand(bars: list[dict[str, Any]]) -> list[tuple[str, float]]:
    """Signed bandwidth change vs the previous computed width. First bar omitted."""

    widths = compute_bb_width(bars)
    return [
        (date_value, current - previous)
        for (date_value, current), (_prev_date, previous) in zip(
            widths[1:], widths, strict=False
        )
    ]


def compute_dist_to_252d_extreme(
    bars: list[dict[str, Any]], *, to_high: bool
) -> list[tuple[str, float]]:
    """Distance to the 252-session qfq high or low.

    High: (window_high - close) / window_high.
    Low: (close - window_low) / window_low.
    Uses high_qfq / low_qfq; does not substitute close when they are missing.
    """

    window: list[tuple[str, float, float, float]] = []
    out: list[tuple[str, float]] = []
    for bar in bars:
        close = _finite(bar.get("close"))
        high = _finite(bar.get("high"))
        low = _finite(bar.get("low"))
        if close is None or close <= 0 or high is None or low is None:
            continue
        window.append((str(bar["trade_date"]), close, high, low))
        if len(window) < HIGH_LOW_WINDOW:
            continue
        sample = window[-HIGH_LOW_WINDOW:]
        date_value, last_close, _last_high, _last_low = sample[-1]
        if to_high:
            extreme = max(item[2] for item in sample)
            if extreme == 0:
                continue
            out.append((date_value, (extreme - last_close) / extreme))
        else:
            extreme = min(item[3] for item in sample)
            if extreme == 0:
                continue
            out.append((date_value, (last_close - extreme) / extreme))
    return out


def compute_vol_compress_21_252(bars: list[dict[str, Any]]) -> list[tuple[str, float]]:
    """return_std_21d / return_std_252d from qfq close. Long std<=0 → omit."""

    points = _closes(bars)
    returns: list[tuple[str, float]] = []
    for index in range(1, len(points)):
        prev = points[index - 1][1]
        current = points[index][1]
        if prev <= 0:
            continue
        returns.append((points[index][0], current / prev - 1))
    out: list[tuple[str, float]] = []
    for end in range(VOL_LONG_WINDOW, len(returns) + 1):
        long_sample = [value for _date, value in returns[end - VOL_LONG_WINDOW : end]]
        short_sample = [value for _date, value in returns[end - VOL_SHORT_WINDOW : end]]
        if len(long_sample) < 2 or len(short_sample) < 2:
            continue
        long_std = statistics.stdev(long_sample)
        short_std = statistics.stdev(short_sample)
        if long_std <= 0:
            continue
        out.append((returns[end - 1][0], short_std / long_std))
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


def _window_rank(values: list[float], current: float) -> float | None:
    if not values:
        return None
    low = min(values)
    high = max(values)
    if high == low:
        return None
    return (current - low) / (high - low)


def _divergence_points(
    bars: list[dict[str, Any]], *fields: str, require_positive_vol: bool = False
) -> list[tuple[str, float, tuple[float | None, ...]]]:
    points: list[tuple[str, float, tuple[float | None, ...]]] = []
    for bar in bars:
        close = _finite(bar.get("close"))
        if close is None or close <= 0:
            continue
        if require_positive_vol:
            volume = _finite(bar.get("vol"))
            if volume is None or volume <= 0:
                continue
        osc = tuple(_finite(bar.get(field)) for field in fields)
        if all(item is None for item in osc):
            continue
        points.append((str(bar["trade_date"]), close, osc))
    return points


def _signed_divergence(
    points: list[tuple[str, float, tuple[float | None, ...]]], window: int
) -> list[tuple[str, float]]:
    """Price at N-day extreme vs oscillator location in the same window.

    + = price at window low while oscillators are away from their lows (底背离).
    - = price at window high while oscillators are away from their highs (顶背离).
    0 = computed and no divergence. Insufficient window / flat oscillator → omit.
    """

    out: list[tuple[str, float]] = []
    for end in range(window, len(points) + 1):
        sample = points[end - window : end]
        date_value, close, _osc = sample[-1]
        closes = [item[1] for item in sample]
        window_low = min(closes)
        window_high = max(closes)
        if window_low == window_high:
            continue
        ranks: list[float] = []
        osc_count = len(sample[0][2])
        for index in range(osc_count):
            series = [item[2][index] for item in sample]
            if any(value is None for value in series):
                continue
            numbers = [float(value) for value in series]
            rank = _window_rank(numbers, numbers[-1])
            if rank is not None:
                ranks.append(rank)
        if not ranks:
            continue
        mean_rank = statistics.fmean(ranks)
        at_low = close == window_low
        at_high = close == window_high
        if at_low and not at_high:
            out.append((date_value, mean_rank))
        elif at_high and not at_low:
            out.append((date_value, -(1.0 - mean_rank)))
        else:
            out.append((date_value, 0.0))
    return out


def compute_price_mom_div(bars: list[dict[str, Any]]) -> list[tuple[str, float]]:
    """Price vs RSI-12 / MACD histogram regular divergence over ``DIV_WINDOW``."""

    return _signed_divergence(
        _divergence_points(bars, "rsi", "macd"), DIV_WINDOW
    )


def compute_price_vol_div(bars: list[dict[str, Any]]) -> list[tuple[str, float]]:
    """Price vs volume / OBV (VR as extra energy) over ``DIV_WINDOW``.

    Halt days (vol missing or <=0) are dropped, not filled.
    """

    return _signed_divergence(
        _divergence_points(bars, "vol", "obv", "vr", require_positive_vol=True),
        DIV_WINDOW,
    )


def compute_combo_tech_values(
    factor_key: str, payload: Any
) -> list[tuple[str, float]]:
    """Dispatch one combo key over a factor-pro payload or constructed rows."""

    key = str(factor_key or "").strip()
    bars = extract_pro_bars(payload)
    if key == "ma_bull_align":
        return compute_ma_align(bars, bullish=True)
    if key == "ma_bear_align":
        return compute_ma_align(bars, bullish=False)
    if key == "macd_golden_cross_days":
        return compute_macd_golden_cross_days(bars)
    if key == "bb_width":
        return compute_bb_width(bars)
    if key == "dist_to_252d_high":
        return compute_dist_to_252d_extreme(bars, to_high=True)
    if key == "dist_to_252d_low":
        return compute_dist_to_252d_extreme(bars, to_high=False)
    if key == "vol_compress_21_252":
        return compute_vol_compress_21_252(bars)
    if key == "ma_tightness":
        return compute_ma_tightness(bars)
    if key == "price_mom_div":
        return compute_price_mom_div(bars)
    if key == "price_vol_div":
        return compute_price_vol_div(bars)
    return []


def combo_values_from_rows(
    factor_key: str, rows: Iterable[Mapping[str, Any]]
) -> list[tuple[str, float]]:
    return compute_combo_tech_values(factor_key, {"items": list(rows)})


__all__ = [
    "COMBO_TECH_FACTOR_KEYS",
    "FINDATA_PCT_COMBO_KEYS",
    "combo_values_from_rows",
    "compute_bb_width",
    "compute_bb_width_expand",
    "compute_combo_tech_values",
    "compute_dist_to_252d_extreme",
    "compute_ma_align",
    "compute_ma_tightness",
    "compute_macd_golden_cross_days",
    "compute_price_mom_div",
    "compute_price_vol_div",
    "compute_vol_compress_21_252",
    "extract_pro_bars",
]
