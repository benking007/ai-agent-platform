"""OnePage 的确定性计算模块。

输入行情序列默认按时间从旧到新排列。函数只做数值计算，不访问网络，
并把不足窗口的数据保留为 ``None``，方便直接序列化给前端。
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from typing import Any

import numpy as np
import pandas as pd

DEFAULT_MA_WINDOWS = (5, 10, 20, 60, 120, 250)
# OnePage 2.0 主评分：好生意 / 好公司 / 好财务 / 好价格 / 催化剂
SCORE_WEIGHTS = {
    "business": 25.0,
    "company": 25.0,
    "finance": 20.0,
    "price": 20.0,
    "catalyst": 10.0,
}
SCORE_LABELS = {
    "business": "好生意",
    "company": "好公司",
    "finance": "好财务",
    "price": "好价格",
    "catalyst": "催化剂",
}
DIMENSION_KEYS = tuple(SCORE_WEIGHTS)
LEGACY_SCORE_WEIGHTS = {
    "fundamental": 30.0,
    "valuation": 25.0,
    "flow": 15.0,
    "technical": 15.0,
    "sentiment": 15.0,
}
LEGACY_DIMENSION_KEYS = tuple(LEGACY_SCORE_WEIGHTS)
# 默认阈值保持 80/60/40；可通过 ONEPAGE_RATING_THRESHOLDS 覆盖（未拍板前不要改默认）。
DEFAULT_RATING_THRESHOLDS = (
    (80.0, "优秀"),
    (60.0, "良好"),
    (40.0, "中性"),
    (0.0, "警惕"),
)
RATING_THRESHOLDS = DEFAULT_RATING_THRESHOLDS
_RATING_LABELS = ("优秀", "良好", "中性", "警惕")


def parse_rating_thresholds(raw: str | None) -> tuple[tuple[float, str], ...] | None:
    """Parse ``80,60,40`` or ``80:优秀,60:良好,40:中性,0:警惕``. Invalid input → None."""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    parts = [item.strip() for item in text.replace(";", ",").split(",") if item.strip()]
    if not parts:
        return None
    parsed: list[tuple[float, str]] = []
    labelled = all((":" in item or "：" in item) for item in parts)
    if labelled:
        for item in parts:
            key, _, label = item.replace("：", ":").partition(":")
            try:
                value = float(key.strip())
            except ValueError:
                return None
            name = label.strip()
            if not name:
                return None
            parsed.append((value, name))
    else:
        if len(parts) not in {3, 4}:
            return None
        try:
            values = [float(item) for item in parts]
        except ValueError:
            return None
        if len(values) == 3:
            values.append(0.0)
        parsed = list(zip(values, _RATING_LABELS, strict=True))
    parsed.sort(key=lambda item: item[0], reverse=True)
    numbers = [item[0] for item in parsed]
    if len(set(numbers)) != len(numbers):
        return None
    if numbers != sorted(numbers, reverse=True):
        return None
    return tuple(parsed)


def get_rating_thresholds() -> tuple[tuple[float, str], ...]:
    """Return configured thresholds, falling back to the shipped defaults."""
    parsed = parse_rating_thresholds(os.getenv("ONEPAGE_RATING_THRESHOLDS"))
    return parsed or DEFAULT_RATING_THRESHOLDS


def _as_float_array(values: Iterable[Any]) -> np.ndarray:
    """Convert a sequence/Series to a one-dimensional float array."""
    if isinstance(values, np.ndarray):
        raw = values
    elif isinstance(values, pd.Series):
        raw = values.to_numpy()
    else:
        raw = list(values)
    return pd.to_numeric(pd.Series(raw), errors="coerce").to_numpy(dtype=float)


def _optional_list(values: Iterable[Any]) -> list[float | None]:
    result: list[float | None] = []
    for value in values:
        number = float(value) if value is not None else float("nan")
        result.append(number if np.isfinite(number) else None)
    return result


def _finite_values(values: Iterable[Any]) -> np.ndarray:
    array = _as_float_array(values)
    return array[np.isfinite(array)]


def calculate_moving_average(values: Iterable[Any], window: int) -> list[float | None]:
    """Return a same-length simple moving average series.

    The first ``window - 1`` entries are ``None`` because a full window is not
    available. NaN/None values inside a window also produce ``None`` for that
    position, matching pandas' default rolling semantics.
    """
    if not isinstance(window, int) or isinstance(window, bool) or window <= 0:
        raise ValueError("window must be a positive integer")
    array = _as_float_array(values)
    series = pd.Series(array).rolling(window=window, min_periods=window).mean()
    return _optional_list(series.to_numpy())


def calculate_moving_averages(
    values: Iterable[Any],
    windows: Iterable[int] = DEFAULT_MA_WINDOWS,
) -> dict[str, list[float | None]]:
    """Calculate MA5/10/20/60/120/250 (or the supplied windows)."""
    values_list = list(values)
    return {
        f"ma{window}": calculate_moving_average(values_list, int(window))
        for window in windows
    }


# Short aliases are useful to callers that use the conventional names.
moving_average = calculate_moving_average
moving_averages = calculate_moving_averages


def _percentile_rank(sample: np.ndarray, current: float) -> float:
    """Percentile rank in [0, 100], with min/max at 0/100 when distinct."""
    if sample.size == 0 or not np.isfinite(current):
        return float("nan")
    if sample.size == 1:
        return 0.0
    less = float(np.count_nonzero(sample < current))
    equal = float(np.count_nonzero(sample == current))
    # Mid-rank gives stable results for duplicate PE/PB observations.
    position = less + (equal - 1.0) / 2.0
    return float(np.clip(position / (sample.size - 1.0) * 100.0, 0.0, 100.0))


def rolling_percentile(
    values: Iterable[Any],
    window: int = 250,
    *,
    min_periods: int = 1,
) -> list[float | None]:
    """Return trailing-window percentile ranks for each value.

    Percentiles are expressed as 0--100. The default ``min_periods=1`` makes
    the function useful for short live samples while still respecting the
    requested trailing window once enough history exists.
    """
    if not isinstance(window, int) or isinstance(window, bool) or window <= 0:
        raise ValueError("window must be a positive integer")
    if not isinstance(min_periods, int) or isinstance(min_periods, bool) or min_periods <= 0:
        raise ValueError("min_periods must be a positive integer")

    array = _as_float_array(values)
    output: list[float | None] = []
    for index, current in enumerate(array):
        start = max(0, index - window + 1)
        sample = array[start : index + 1]
        sample = sample[np.isfinite(sample)]
        if not np.isfinite(current) or sample.size < min_periods:
            output.append(None)
        else:
            output.append(_percentile_rank(sample, float(current)))
    return output


def cross_sectional_percentile(values: Iterable[Any], current: Any) -> float | None:
    """Percentile rank of ``current`` among a cross-section (0--100).

    Used for industry PE/ROE/margin ranks. Missing or non-finite inputs
    stay ``None`` so callers can display 「数据缺失」 without inventing 0.
    """
    try:
        current_value = float(current)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(current_value):
        return None
    sample = _finite_values(values)
    if sample.size == 0:
        return None
    rank = _percentile_rank(sample, current_value)
    return None if not np.isfinite(rank) else float(rank)


def historical_percentile(
    values: Iterable[Any],
    window: int = 250,
    *,
    current: Any | None = None,
) -> float | None:
    """Return the latest (or supplied current) trailing historical percentile."""
    array = _as_float_array(values)
    if array.size == 0:
        return None

    if current is None:
        series = rolling_percentile(array, window=window)
        for value in reversed(series):
            if value is not None:
                return value
        return None

    try:
        current_value = float(current)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(current_value):
        return None
    finite_history = array[np.isfinite(array)]
    sample = finite_history[-window:]
    return _percentile_rank(sample, current_value) if sample.size else None


def valuation_percentiles(
    pe_values: Iterable[Any],
    pb_values: Iterable[Any],
    window: int = 250,
) -> dict[str, float | None]:
    """Convenience wrapper for the current PE/PB historical percentiles."""
    return {
        "pe": historical_percentile(pe_values, window=window),
        "pb": historical_percentile(pb_values, window=window),
    }


def _last_window(values: Iterable[Any], window: int | None) -> np.ndarray:
    array = _finite_values(values)
    if window is not None:
        if not isinstance(window, int) or isinstance(window, bool) or window <= 0:
            raise ValueError("window must be a positive integer or None")
        array = array[-window:]
    return array


def annualized_volatility(
    prices: Iterable[Any],
    window: int = 250,
    *,
    periods_per_year: int = 252,
) -> float | None:
    """Return annualised standard deviation of simple daily returns."""
    series = _last_window(prices, window)
    if series.size < 2:
        return None
    returns = series[1:] / series[:-1] - 1.0
    returns = returns[np.isfinite(returns)]
    if returns.size == 0:
        return None
    if returns.size == 1:
        return 0.0
    return float(np.std(returns, ddof=1) * np.sqrt(periods_per_year))


def rolling_annualized_volatility(
    prices: Iterable[Any],
    window: int = 250,
    *,
    periods_per_year: int = 252,
) -> list[float | None]:
    """Return a same-length trailing annualised volatility series."""
    array = _as_float_array(prices)
    output: list[float | None] = []
    for index in range(array.size):
        start = max(0, index - window + 1)
        output.append(
            annualized_volatility(array[start : index + 1], window=None,
                                  periods_per_year=periods_per_year)
        )
    return output


def beta(
    asset_prices: Iterable[Any],
    benchmark_prices: Iterable[Any],
    window: int = 250,
) -> float | None:
    """Return asset beta to a benchmark using aligned daily returns."""
    asset = _as_float_array(asset_prices)
    benchmark = _as_float_array(benchmark_prices)
    length = min(asset.size, benchmark.size)
    if length < 2:
        return None
    asset = asset[-length:]
    benchmark = benchmark[-length:]
    asset_returns = asset[1:] / asset[:-1] - 1.0
    benchmark_returns = benchmark[1:] / benchmark[:-1] - 1.0
    valid = np.isfinite(asset_returns) & np.isfinite(benchmark_returns)
    asset_returns = asset_returns[valid]
    benchmark_returns = benchmark_returns[valid]
    if window is not None:
        if not isinstance(window, int) or isinstance(window, bool) or window <= 0:
            raise ValueError("window must be a positive integer or None")
        asset_returns = asset_returns[-window:]
        benchmark_returns = benchmark_returns[-window:]
    if asset_returns.size < 2:
        return None
    benchmark_variance = float(np.var(benchmark_returns, ddof=1))
    if not np.isfinite(benchmark_variance) or benchmark_variance == 0.0:
        return None
    covariance = float(np.cov(asset_returns, benchmark_returns, ddof=1)[0, 1])
    return covariance / benchmark_variance


def maximum_drawdown(prices: Iterable[Any], window: int | None = None) -> float | None:
    """Return maximum peak-to-trough drawdown as a negative fraction."""
    series = _last_window(prices, window)
    if series.size == 0:
        return None
    running_peak = np.maximum.accumulate(series)
    drawdowns = series / running_peak - 1.0
    return float(np.min(drawdowns))


max_drawdown = maximum_drawdown


def normalize_score(value: Any, *, default: float = 50.0) -> float:
    """Map a dimension score to the inclusive 0--100 range."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = default
    if not np.isfinite(number):
        number = default
    return float(np.clip(number, 0.0, 100.0))


def rating_for_score(total: Any) -> str:
    """Map a total score to the OnePage 2.0 Chinese rating labels."""
    score = normalize_score(total)
    thresholds = get_rating_thresholds()
    for threshold, label in thresholds:
        if score >= threshold:
            return label
    return thresholds[-1][1]


def is_v2_score(score: Mapping[str, Any] | None) -> bool:
    """True when a score object already uses the 2.0 dimension keys."""
    if not isinstance(score, Mapping):
        return False
    breakdown = score.get("breakdown")
    if not isinstance(breakdown, Mapping):
        return False
    return any(key in breakdown for key in DIMENSION_KEYS)


def _band_score(value: Any, bands: tuple[tuple[float, float], ...]) -> float | None:
    """Apply ordered ``(lower_bound, score)`` bands to a numeric value."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(number):
        return None
    for lower_bound, score in sorted(bands, reverse=True):
        if number >= lower_bound:
            return float(score)
    return float(bands[-1][1])


def growth_score(growth: Any) -> float | None:
    """Map a YoY percentage to a 0--100 fundamental-growth score.

    Formula (``g`` is percentage points): ``g >= 30 -> 100``;
    ``15 <= g < 30 -> 85``; ``5 <= g < 15 -> 70``;
    ``0 <= g < 5 -> 55``; ``-10 <= g < 0 -> 40``; and
    ``g < -10 -> 20``. Missing growth stays missing so the caller can
    down-weight the fundamental dimension instead of inventing a value.
    """
    return _band_score(growth, ((30.0, 100.0), (15.0, 85.0), (5.0, 70.0),
                                (0.0, 55.0), (-10.0, 40.0), (-1e18, 20.0)))


def roe_score(roe: Any) -> float | None:
    """Map ROE percentage to a deterministic fundamental score.

    Formula: ``ROE >= 25 -> 100``; ``15--25 -> 85``; ``8--15 -> 70``;
    ``0--8 -> 50``; and negative ROE -> 20.
    """
    return _band_score(roe, ((25.0, 100.0), (15.0, 85.0), (8.0, 70.0),
                             (0.0, 50.0), (-1e18, 20.0)))


def fundamental_score_from_metrics(
    *,
    revenue_growth: Any | None = None,
    netprofit_growth: Any | None = None,
    roe: Any | None = None,
    cashflow_positive: bool | None = None,
) -> float:
    """Average the available growth, ROE and operating-cash-flow mappings.

    Operating cash flow contributes 100 when positive and 35 when negative.
    The average is over available signals only; ``calculate_score`` receives
    the corresponding coverage ratio and reduces the dimension weight when
    the source is incomplete.
    """
    scores: list[float] = []
    for value in (growth_score(revenue_growth), growth_score(netprofit_growth), roe_score(roe)):
        if value is not None:
            scores.append(value)
    if cashflow_positive is not None:
        scores.append(100.0 if cashflow_positive else 35.0)
    return float(sum(scores) / len(scores)) if scores else 50.0


def percentile_score(percentile: Any) -> float | None:
    """Map a historical PE/PB percentile to an inverse valuation score.

    Formula: ``p < 20% -> 100``; ``20--40% -> 80``;
    ``40--60% -> 60``; ``60--80% -> 40``; and ``p >= 80% -> 20``.
    Lower historical valuation percentiles therefore receive higher scores.
    """
    try:
        number = float(percentile)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(number):
        return None
    if number < 20.0:
        return 100.0
    if number < 40.0:
        return 80.0
    if number < 60.0:
        return 60.0
    if number < 80.0:
        return 40.0
    return 20.0


def valuation_score_from_percentiles(
    pe_percentile: Any | None = None,
    pb_percentile: Any | None = None,
) -> float:
    """Average the inverse historical-percentile scores for PE and PB."""
    scores = [
        score for score in (percentile_score(pe_percentile), percentile_score(pb_percentile))
        if score is not None
    ]
    return float(sum(scores) / len(scores)) if scores else 50.0


def flow_score_from_20d(net_flow_20d: Any, *, reference: Any = 1.0) -> float:
    """Score 20-day main-fund flow by sign and relative magnitude.

    Let ``x = net_flow_20d / max(abs(reference), epsilon)``. The mapping is
    ``x >= 2 -> 100``; ``1 <= x < 2 -> 80``; ``0 < x < 1 -> 60``;
    ``x == 0 -> 50``; ``-1 < x < 0 -> 40``; ``-2 <= x <= -1 -> 30``;
    and ``x < -2 -> 20``. ``reference`` is normally a market-cap or recent
    absolute-flow scale, so both direction and size affect the result.
    """
    try:
        flow = float(net_flow_20d)
        scale = abs(float(reference))
    except (TypeError, ValueError):
        return 50.0
    if not np.isfinite(flow) or not np.isfinite(scale) or scale <= 0:
        return 50.0
    ratio = flow / max(scale, np.finfo(float).eps)
    if ratio >= 2.0:
        return 100.0
    if ratio >= 1.0:
        return 80.0
    if ratio > 0.0:
        return 60.0
    if ratio == 0.0:
        return 50.0
    if ratio > -1.0:
        return 40.0
    if ratio >= -2.0:
        return 30.0
    return 20.0


def technical_score_from_signals(signals: Iterable[Any]) -> float:
    """Map technical booleans to a 0--100 average.

    Each available bullish signal (price above a key MA, bullish MA
    alignment, or MACD/golden-cross confirmation) contributes 100; each
    available bearish signal contributes 20; missing signals are excluded.
    This makes the score formula ``mean(100 if s else 20)`` explicit.
    """
    values = [value for value in signals if value is not None]
    if not values:
        return 50.0
    return float(sum(100.0 if bool(value) else 20.0 for value in values) / len(values))


SENTIMENT_SCORE_CAP = 80.0


def sentiment_score_from_proxies(
    *,
    research_count: Any = 0,
    positive_research_count: Any = 0,
    negative_research_count: Any = 0,
    topic_count: Any = 0,
    catalyst_event_count: Any = 0,
    negative_event_count: Any = 0,
    forecast_count: Any = 0,
) -> float:
    """Score sentiment/catalyst proxies without using an LLM.

    Formula: ``50 + 3*min(research,3) + 8*(positive-negative)/research
    + 3*min(topic,2) + 3*min(catalyst_events,2)
    - 5*min(negative_events,2) + 1*min(forecast,3)``, then clamped to
    ``0--SENTIMENT_SCORE_CAP`` (80). Research-count bonuses used to push
    well-covered names to ~95 and systematically lift the total by 16+
    points; the cap and smaller count weights keep coverage from minting
    a near-perfect dimension score.
    """
    def _count(value: Any) -> float:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return 0.0
        return max(0.0, number) if np.isfinite(number) else 0.0

    research = _count(research_count)
    positive = min(_count(positive_research_count), research)
    negative = min(_count(negative_research_count), research)
    rating_balance = ((positive - negative) / research) if research else 0.0
    raw = (
        50.0
        + 3.0 * min(research, 3.0)
        + 8.0 * float(np.clip(rating_balance, -1.0, 1.0))
        + 3.0 * min(_count(topic_count), 2.0)
        + 3.0 * min(_count(catalyst_event_count), 2.0)
        - 5.0 * min(_count(negative_event_count), 2.0)
        + 1.0 * min(_count(forecast_count), 3.0)
    )
    return normalize_score(min(raw, SENTIMENT_SCORE_CAP))


def detect_cashflow_divergence(
    rows: Iterable[Mapping[str, Any]],
    *,
    min_periods: int = 2,
) -> bool:
    """Detect consecutive negative CFO periods while reported profit is positive.

    The rows are ordered by ``end_date``/``ann_date``. A period qualifies when
    operating cash flow (``n_cashflow_act`` or its common aliases) is below
    zero and ``net_profit`` is above zero. ``min_periods`` consecutive
    qualifying periods activate the negative-list risk flag.
    """
    if min_periods <= 0:
        raise ValueError("min_periods must be a positive integer")
    ordered = sorted(
        (row for row in rows if isinstance(row, Mapping)),
        key=lambda row: str(row.get("end_date") or row.get("ann_date") or ""),
    )
    streak = 0
    for row in ordered:
        cfo = next((row.get(key) for key in (
            "n_cashflow_act", "im_net_cashflow_oper_act", "net_cashflow_oper_act"
        ) if row.get(key) not in (None, "")), None)
        net_profit = row.get("net_profit")
        try:
            qualifies = float(cfo) < 0.0 and float(net_profit) > 0.0
        except (TypeError, ValueError):
            qualifies = False
        if qualifies:
            streak += 1
            if streak >= min_periods:
                return True
        else:
            streak = 0
    return False


def risk_penalty(
    *,
    pledge_ratio: Any | None = None,
    goodwill_to_net_assets: Any | None = None,
    cashflow_divergence: bool = False,
) -> dict[str, Any]:
    """Apply the OnePage negative-list deductions.

    Ratios are percentages. For inputs expressed as fractions in ``[0, 1]``
    they are converted to percentage points. Pledge ratio above 50% deducts
    15 points; goodwill/net-assets above 30% deducts 10; and consecutive
    negative-CFO/positive-profit divergence deducts 10. The deductions are
    intentionally bounded to the requested -5 to -15 range per item.
    """
    def _percent(value: Any) -> float | None:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        if not np.isfinite(number):
            return None
        return number * 100.0 if abs(number) <= 1.0 else number

    items: dict[str, float] = {}
    pledge = _percent(pledge_ratio)
    goodwill = _percent(goodwill_to_net_assets)
    if pledge is not None and pledge > 50.0:
        items["pledge_ratio"] = -15.0
    if goodwill is not None and goodwill > 30.0:
        items["goodwill_to_net_assets"] = -10.0
    if cashflow_divergence:
        items["cashflow_divergence"] = -10.0
    return {"total": float(sum(items.values())), "items": items}


def margin_absolute_score(value: Any) -> float | None:
    """Phase-1 absolute band for gross/net margin (industry percentile is phase 2).

    ``>=80 -> 100``; ``60--80 -> 80``; ``40--60 -> 60``; ``20--40 -> 40``;
    ``<20 -> 20``.
    """
    return _band_score(value, ((80.0, 100.0), (60.0, 80.0), (40.0, 60.0),
                               (20.0, 40.0), (-1e18, 20.0)))


def cfo_to_ni_score(ratio: Any) -> float | None:
    """Score operating-cash-flow / net-income quality."""
    try:
        number = float(ratio)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(number):
        return None
    if number >= 1.0:
        return 100.0
    if number >= 0.8:
        return 80.0
    if number >= 0.5:
        return 60.0
    if number >= 0.0:
        return 40.0
    return 0.0


def ar_to_revenue_score(ratio_percent: Any) -> float | None:
    """Score accounts-receivable / revenue (percentage points)."""
    try:
        number = float(ratio_percent)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(number):
        return None
    if number <= 10.0:
        return 100.0
    if number <= 20.0:
        return 80.0
    if number <= 30.0:
        return 60.0
    if number <= 50.0:
        return 40.0
    return 0.0


def roe_three_year_score(roe: Any) -> float | None:
    """Score three-year average diluted ROE."""
    return _band_score(roe, ((20.0, 100.0), (15.0, 80.0), (10.0, 60.0),
                             (5.0, 40.0), (-1e18, 20.0)))


def pledge_ratio_score(ratio_percent: Any) -> float | None:
    """Score controlling-shareholder pledge ratio."""
    try:
        number = float(ratio_percent)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(number):
        return None
    if number <= 10.0:
        return 100.0
    if number <= 30.0:
        return 80.0
    if number <= 50.0:
        return 60.0
    return 0.0


def goodwill_to_equity_score(ratio_percent: Any) -> float | None:
    """Score goodwill / net assets."""
    try:
        number = float(ratio_percent)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(number):
        return None
    if number <= 5.0:
        return 100.0
    if number <= 10.0:
        return 80.0
    if number <= 20.0:
        return 60.0
    if number <= 30.0:
        return 40.0
    return 0.0


def interest_bearing_score(ratio_percent: Any) -> float | None:
    """Score interest-bearing debt / total assets."""
    try:
        number = float(ratio_percent)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(number):
        return None
    if number <= 10.0:
        return 100.0
    if number <= 30.0:
        return 80.0
    if number <= 50.0:
        return 60.0
    if number <= 70.0:
        return 40.0
    return 0.0


def yoy_versus_revenue_score(item_yoy: Any, revenue_yoy: Any) -> float | None:
    """Compare an asset YoY with revenue YoY (receivable / inventory quality)."""
    try:
        item = float(item_yoy)
        revenue = float(revenue_yoy)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(item) or not np.isfinite(revenue):
        return None
    delta = item - revenue
    if delta <= 0.0:
        return 100.0
    if delta <= 10.0:
        return 70.0
    return 40.0


def peg_score(peg: Any, *, negative_growth: bool = False) -> float | None:
    """Score PEG; negative growth is forced to 20."""
    if negative_growth:
        return 20.0
    try:
        number = float(peg)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(number) or number < 0:
        return 20.0
    if number <= 0.8:
        return 100.0
    if number <= 1.2:
        return 80.0
    if number <= 1.8:
        return 60.0
    if number <= 2.5:
        return 40.0
    return 20.0


def dividend_yield_score(yield_percent: Any) -> float | None:
    """Score trailing dividend yield."""
    return _band_score(yield_percent, ((3.0, 100.0), (2.0, 80.0), (1.0, 60.0),
                                      (0.5, 40.0), (-1e18, 20.0)))


def _upper_band_score(value: Any, bands: tuple[tuple[float, float], ...]) -> float | None:
    """Apply ordered ``(upper_inclusive, score)`` bands; lower values score higher."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(number):
        return None
    for upper_bound, score in sorted(bands):
        if number <= upper_bound:
            return float(score)
    return float(bands[-1][1])


def quality_percentile_score(percentile: Any) -> float | None:
    """High historical/peer percentile → high quality score (margins, not PE)."""
    return _band_score(percentile, ((80.0, 100.0), (60.0, 80.0), (40.0, 60.0),
                                   (20.0, 40.0), (-1e18, 20.0)))


def rd_exp_ratio_score(ratio_percent: Any) -> float | None:
    """Score R&D / revenue (percentage points); higher investment scores higher."""
    return _band_score(ratio_percent, ((10.0, 100.0), (5.0, 85.0), (3.0, 70.0),
                                      (1.0, 55.0), (-1e18, 40.0)))


def sell_exp_ratio_score(ratio_percent: Any) -> float | None:
    """Score selling expense / revenue; lower ratio scores higher for consumer brands."""
    return _upper_band_score(ratio_percent, ((8.0, 100.0), (15.0, 80.0), (25.0, 60.0),
                                            (40.0, 40.0), (1e18, 20.0)))


def contract_liab_to_rev_score(ratio_percent: Any) -> float | None:
    """Score contract liability / revenue; higher prepayments signal pricing power."""
    return _band_score(ratio_percent, ((40.0, 100.0), (20.0, 80.0), (10.0, 60.0),
                                      (5.0, 40.0), (-1e18, 20.0)))


def capex_to_depr_score(ratio: Any) -> float | None:
    """Score capex / depreciation; near-or-above replacement is healthier."""
    return _band_score(ratio, ((0.8, 100.0), (0.5, 80.0), (0.3, 60.0),
                              (0.1, 40.0), (-1e18, 20.0)))


def cfo_to_revenue_score(ratio_percent: Any) -> float | None:
    """Score operating cash flow / revenue (percentage points)."""
    return _band_score(ratio_percent, ((20.0, 100.0), (10.0, 80.0), (5.0, 60.0),
                                      (0.0, 40.0), (-1e18, 0.0)))


def ebitda_interest_coverage_score(ratio: Any) -> float | None:
    """Score EBITDA / interest expense. Missing EBITDA stays missing."""
    return _band_score(ratio, ((8.0, 100.0), (4.0, 80.0), (2.0, 60.0),
                              (1.0, 40.0), (-1e18, 20.0)))


def forward_pe_score(forward_pe: Any) -> float | None:
    """Score forward PE (price / consensus EPS); lower is cheaper."""
    try:
        number = float(forward_pe)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(number) or number <= 0:
        return None
    return _upper_band_score(number, ((20.0, 100.0), (30.0, 80.0), (45.0, 60.0),
                                     (60.0, 40.0), (1e18, 20.0)))


def ev_ebitda_score(ratio: Any) -> float | None:
    """Score EV/EBITDA; both inputs must exist and EBITDA must be positive."""
    try:
        number = float(ratio)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(number) or number <= 0:
        return None
    return _upper_band_score(number, ((6.0, 100.0), (10.0, 80.0), (15.0, 60.0),
                                     (20.0, 40.0), (1e18, 20.0)))


def gross_margin_trend_score(values: Iterable[Any]) -> float | None:
    """Score multi-period gross-margin trend using last minus first (percentage points)."""
    series = [float(item) for item in _finite_values(values)]
    if len(series) < 2:
        return None
    return _band_score(series[-1] - series[0], ((2.0, 100.0), (0.0, 80.0),
                                                (-2.0, 60.0), (-5.0, 40.0),
                                                (-1e18, 20.0)))


def cfo_positive_score(cfo: Any) -> float | None:
    """Cyclical-bottom cash-flow continuity: operating CFO must stay positive."""
    number = None
    try:
        number = float(cfo)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(number):
        return None
    return 100.0 if number > 0.0 else 20.0


def average_available_scores(values: Iterable[Any]) -> float:
    """Average finite scores; missing inputs stay missing instead of becoming 0."""
    scores = []
    for value in values:
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if np.isfinite(number):
            scores.append(number)
    return float(sum(scores) / len(scores)) if scores else 50.0


def resolve_score_weights(weights: Mapping[str, Any] | None = None) -> dict[str, float]:
    """Return five-dimension weights; missing/invalid keys fall back to SCORE_WEIGHTS."""
    if not isinstance(weights, Mapping) or not weights:
        return dict(SCORE_WEIGHTS)
    result: dict[str, float] = {}
    for name, default in SCORE_WEIGHTS.items():
        raw = weights.get(name, default)
        try:
            number = float(raw)
        except (TypeError, ValueError):
            number = default
        if not np.isfinite(number) or number < 0:
            number = default
        result[name] = number
    if sum(result.values()) <= 0:
        return dict(SCORE_WEIGHTS)
    return result


def calculate_score(
    fundamental: Mapping[str, Any] | Any | None = None,
    valuation: Any | None = None,
    flow: Any | None = None,
    technical: Any | None = None,
    sentiment: Any | None = None,
    *,
    scores: Mapping[str, Any] | None = None,
    coverage: Mapping[str, Any] | None = None,
    risk_penalties: Mapping[str, Any] | None = None,
    risk_penalty: Any | None = None,
    weights: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Calculate the weighted five-dimension score and rating.

    Callers may pass five positional/named values or one mapping. Every input
    is clamped to 0--100; missing/non-numeric dimensions become neutral 50.

    Configured 2.0 weights are business 25%, company 25%, finance 20%,
    price 20%, and catalyst 10%. ``weights`` may override that preset (profile
    进攻/平衡/防御); the default keeps the existing 169 tests unchanged.
    ``coverage`` is a 0--1 source completeness ratio. A fully missing
    dimension (coverage 0) keeps its configured weight and is scored as
    neutral 50, so dropping data cannot upgrade the total. Partial coverage
    still scales that dimension's weight and the remaining effective weights
    are renormalized to 100%. Configured ``weights`` stay in the response for
    auditability. Negative-list deductions are applied after the weighted
    base score.
    """
    if scores is not None:
        raw: Mapping[str, Any] = scores
    elif isinstance(fundamental, Mapping):
        raw = fundamental
    else:
        raw = {
            "business": fundamental,
            "company": valuation,
            "finance": flow,
            "price": technical,
            "catalyst": sentiment,
        }

    weight_map = resolve_score_weights(weights)
    breakdown = {
        name: normalize_score(raw.get(name))
        for name in SCORE_WEIGHTS
    }
    coverage_values: dict[str, float] = {}
    for name in SCORE_WEIGHTS:
        raw_coverage = 1.0 if coverage is None else coverage.get(name, 1.0)
        try:
            coverage_values[name] = float(np.clip(float(raw_coverage), 0.0, 1.0))
        except (TypeError, ValueError):
            coverage_values[name] = 0.0
    for name in SCORE_WEIGHTS:
        if coverage_values[name] <= 0.0:
            breakdown[name] = 50.0
    covered_weights = {
        name: (
            weight_map[name]
            if coverage_values[name] <= 0.0
            else weight_map[name] * coverage_values[name]
        )
        for name in SCORE_WEIGHTS
    }
    covered_total = sum(covered_weights.values())
    if covered_total > 0.0:
        effective_weights = {
            name: round(covered_weights[name] / covered_total * 100.0, 4)
            for name in SCORE_WEIGHTS
        }
    else:
        effective_weights = dict(weight_map)
    contributions = {
        name: round(breakdown[name] * effective_weights[name] / 100.0, 4)
        for name in SCORE_WEIGHTS
    }
    base_total = round(sum(contributions.values()), 2)
    if risk_penalty is not None:
        try:
            penalty_total = float(risk_penalty)
        except (TypeError, ValueError):
            penalty_total = 0.0
    else:
        penalty_total = 0.0
        for value in (risk_penalties or {}).values():
            try:
                penalty_total += float(value)
            except (TypeError, ValueError):
                continue
    total = round(normalize_score(base_total + penalty_total), 2)
    return {
        "total": total,
        "base_total": base_total,
        "risk_penalty": round(penalty_total, 2),
        "risk_penalties": dict(risk_penalties or {}),
        "breakdown": breakdown,
        "contributions": contributions,
        "weights": dict(weight_map),
        "effective_weights": effective_weights,
        "coverage": coverage_values,
        "rating": rating_for_score(total),
    }


score_dimensions = calculate_score


__all__ = [
    "DEFAULT_MA_WINDOWS",
    "DIMENSION_KEYS",
    "LEGACY_DIMENSION_KEYS",
    "LEGACY_SCORE_WEIGHTS",
    "DEFAULT_RATING_THRESHOLDS",
    "RATING_THRESHOLDS",
    "SCORE_LABELS",
    "SCORE_WEIGHTS",
    "SENTIMENT_SCORE_CAP",
    "annualized_volatility",
    "ar_to_revenue_score",
    "average_available_scores",
    "beta",
    "calculate_moving_average",
    "calculate_moving_averages",
    "calculate_score",
    "capex_to_depr_score",
    "cfo_positive_score",
    "cfo_to_ni_score",
    "cfo_to_revenue_score",
    "contract_liab_to_rev_score",
    "cross_sectional_percentile",
    "detect_cashflow_divergence",
    "dividend_yield_score",
    "ebitda_interest_coverage_score",
    "ev_ebitda_score",
    "forward_pe_score",
    "gross_margin_trend_score",
    "flow_score_from_20d",
    "fundamental_score_from_metrics",
    "get_rating_thresholds",
    "goodwill_to_equity_score",
    "growth_score",
    "historical_percentile",
    "interest_bearing_score",
    "is_v2_score",
    "margin_absolute_score",
    "max_drawdown",
    "maximum_drawdown",
    "moving_average",
    "moving_averages",
    "normalize_score",
    "parse_rating_thresholds",
    "peg_score",
    "percentile_score",
    "pledge_ratio_score",
    "quality_percentile_score",
    "rd_exp_ratio_score",
    "sell_exp_ratio_score",
    "risk_penalty",
    "roe_score",
    "roe_three_year_score",
    "rating_for_score",
    "resolve_score_weights",
    "rolling_annualized_volatility",
    "rolling_percentile",
    "score_dimensions",
    "sentiment_score_from_proxies",
    "technical_score_from_signals",
    "valuation_percentiles",
    "valuation_score_from_percentiles",
    "yoy_versus_revenue_score",
]
