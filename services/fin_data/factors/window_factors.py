"""窗口类组合技术因子：纯函数、零 IO。

口径逐行对齐 myfund ``app/combo_tech_factors.py``（``algo_version = combo_tech_v1``）。
本模块不读库、不打接口、不改 service / 路由；只吃已经按交易日升序排好的瘦 bar。

瘦 bar 结构（``WindowBar``，字段名沿用 factor-pro，仅供后续脚本填充）::

    {
        "trade_date": "YYYYMMDD",   # 交易日，升序
        "close_qfq": float,         # 前复权收盘
        "high_qfq": float,          # 前复权最高；高点/低点不得用收盘价顶
        "low_qfq": float,           # 前复权最低
        "vol": float,               # 成交量；停牌为 0 / 缺失，不向前填充
        "rsi_qfq_12": float,        # 12 日 RSI
        "macd_qfq": float,          # MACD 柱
        "dif": float,               # MACD DIF（亦接受 macd_dif_qfq）
        "dea": float,               # MACD DEA（亦接受 macd_dea_qfq）
        "obv_qfq": float,           # OBV
        "vr_qfq": float,            # VR
    }

入参约定
    - 调用方保证按 ``trade_date`` 升序；本模块不排序、不补齐停牌日。
    - 窗长钉 ``WINDOW_BARS = 320``：只取序列末 320 根再算（与 myfund 拉 factor-pro
      ``limit=320`` 一致）。不足 320 根不硬拒绝，仍按各因子内部窗长（252/21/20）计算。
    - 出参为窗口内最后一次成功算出的 ``float``；整窗算不出则为 ``None``。
    - 缺失用 ``None``，不用 0 冒充。0 只表示「已算出的否」（无背离 / 波动比为 0）。
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Mapping, Sequence
from typing import Any

algo_version = "combo_tech_v1"

WINDOW_FACTOR_KEYS = frozenset(
    {
        "dist_to_252d_high",
        "dist_to_252d_low",
        "vol_compress_21_252",
        "price_mom_div",
        "price_vol_div",
        "macd_golden_cross_days",
    }
)

WINDOW_BARS = 320
HIGH_LOW_WINDOW = 252
VOL_SHORT_WINDOW = 21
VOL_LONG_WINDOW = 252
DIV_WINDOW = 20


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or value in (None, ""):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _first_finite(row: Mapping[str, Any], *keys: str) -> float | None:
    for key in keys:
        number = _finite(row.get(key))
        if number is not None:
            return number
    return None


def consistent_ohlc(
    raw: Mapping[str, Any],
) -> tuple[float | None, float | None, float | None]:
    """跨日可比的 OHLC（后复权）。

    ``stk_factor_pro`` 的 ``*_qfq`` 是静态前复权：不复权价 × 当日复权因子 /
    查询当时的最新复权因子。按 ``trade_date`` 当天拉取时，分母就是当天因子，
    所以落盘的 ``close_qfq`` 等于不复权价。文件之后不再重拉。下一次除权后，
    新的一天仍然等于当天不复权价，和已经落盘的历史 qfq 基准不同，
    ``dist_to_252d_high/low`` 与 ``vol_compress_21_252`` 会看到假跳空。

    后复权 = 不复权价 × 当日复权因子。过去日期的复权因子不随新的除权日改写，
    比值在除权前后连续。旧文件没有这两列时退回 qfq。
    """

    adj = _finite(raw.get("adj_factor"))
    close = _finite(raw.get("close"))
    high = _finite(raw.get("high"))
    low = _finite(raw.get("low"))
    if (
        adj is not None
        and adj > 0
        and close is not None
        and high is not None
        and low is not None
    ):
        return close * adj, high * adj, low * adj
    return (
        _first_finite(raw, "close_qfq", "close"),
        _first_finite(raw, "high_qfq", "high"),
        _first_finite(raw, "low_qfq", "low"),
    )


def _normalize_bar(raw: Mapping[str, Any]) -> dict[str, Any]:
    """瘦 bar → 内部字段。映射搬自 myfund ``extract_pro_bars`` 93-121 行。"""

    close, high, low = consistent_ohlc(raw)
    return {
        "trade_date": str(raw.get("trade_date") or ""),
        "close": close,
        "high": high,
        "low": low,
        "vol": _first_finite(raw, "vol", "volume"),
        "rsi": _first_finite(raw, "rsi_qfq_12", "pro_rsi_12", "rsi_12", "rsi"),
        "macd": _first_finite(raw, "macd_qfq", "pro_macd", "macd"),
        "dif": _first_finite(raw, "dif", "macd_dif_qfq", "pro_macd_dif", "macd_dif"),
        "dea": _first_finite(raw, "dea", "macd_dea_qfq", "pro_macd_dea", "macd_dea"),
        "obv": _first_finite(raw, "obv_qfq", "pro_obv", "obv"),
        "vr": _first_finite(raw, "vr_qfq", "pro_vr", "vr"),
    }


def _prepare(bars: Sequence[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    if not bars:
        return []
    items = [bar for bar in bars if isinstance(bar, Mapping)]
    if len(items) > WINDOW_BARS:
        items = items[-WINDOW_BARS:]
    return [_normalize_bar(bar) for bar in items]


def _last(series: list[tuple[str, float]]) -> float | None:
    return series[-1][1] if series else None


def _closes(bars: list[dict[str, Any]]) -> list[tuple[str, float]]:
    # 搬自 myfund combo_tech_factors.py:125-130
    return [
        (str(bar["trade_date"]), close)
        for bar in bars
        if (close := _finite(bar.get("close"))) is not None and close > 0
    ]


def _series_dist_to_252d_extreme(
    bars: list[dict[str, Any]], *, to_high: bool
) -> list[tuple[str, float]]:
    # 搬自 myfund combo_tech_factors.py:299-332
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


def dist_to_252d_high(bars: Sequence[Mapping[str, Any]]) -> float | None:
    """距 252 日高点。

    口径
        ``(window_high - close) / window_high``。``window_high`` 取最近 252 根
        有效 bar 的 ``high_qfq`` 最大值，**不用收盘价顶**。
    单位
        比率（0 表示收盘即窗口高点；越大离高点越远）。
    缺失（None）
        有效 OHLC 不足 252 根；缺 ``high_qfq`` / ``low_qfq`` / ``close_qfq``；
        ``close<=0``；窗口最高价为 0。停牌日不向前填充。
    合法 0
        收盘价等于窗口最高价。
    """

    return _last(_series_dist_to_252d_extreme(_prepare(bars), to_high=True))


def dist_to_252d_low(bars: Sequence[Mapping[str, Any]]) -> float | None:
    """距 252 日低点。

    口径
        ``(close - window_low) / window_low``。``window_low`` 取最近 252 根
        有效 bar 的 ``low_qfq`` 最小值，**不用收盘价顶**。
    单位
        比率（0 表示收盘即窗口低点）。
    缺失（None）
        有效 OHLC 不足 252 根；缺高低收；``close<=0``；窗口最低价为 0。
        停牌日不向前填充。
    合法 0
        收盘价等于窗口最低价。
    """

    return _last(_series_dist_to_252d_extreme(_prepare(bars), to_high=False))


def _series_vol_compress_21_252(bars: list[dict[str, Any]]) -> list[tuple[str, float]]:
    # 搬自 myfund combo_tech_factors.py:335-357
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


def vol_compress_21_252(bars: Sequence[Mapping[str, Any]]) -> float | None:
    """波动收缩：``return_std_21d / return_std_252d``。

    口径
        由 ``close_qfq`` 算日收益 ``r_t = c_t / c_{t-1} - 1``；短窗 21、长窗 252；
        ``stdev`` 使用样本标准差 **ddof=1**（``statistics.stdev``）。
    单位
        比率（<1 收缩，>1 扩张）。
    缺失（None）
        有效收益不足 252 根（通常需要 ≥253 根正收盘）；长窗 stdev≤0
        （例如序列全相等、收益全为 0）；``close`` 缺失或 ≤0。停牌日不向前填充。
    合法 0
        短窗收益标准差为 0 且长窗标准差 >0。
    """

    return _last(_series_vol_compress_21_252(_prepare(bars)))


def _window_rank(values: list[float], current: float) -> float | None:
    # 搬自 myfund combo_tech_factors.py:376-383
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
    # 搬自 myfund combo_tech_factors.py:386-402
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
    # 搬自 myfund combo_tech_factors.py:405-445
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


def _series_price_mom_div(bars: list[dict[str, Any]]) -> list[tuple[str, float]]:
    # 搬自 myfund combo_tech_factors.py:448-453
    return _signed_divergence(_divergence_points(bars, "rsi", "macd"), DIV_WINDOW)


def _series_price_vol_div(bars: list[dict[str, Any]]) -> list[tuple[str, float]]:
    # 搬自 myfund combo_tech_factors.py:456-465
    return _signed_divergence(
        _divergence_points(bars, "vol", "obv", "vr", require_positive_vol=True),
        DIV_WINDOW,
    )


def price_mom_div(bars: Sequence[Mapping[str, Any]]) -> float | None:
    """价动量背离（价格 vs RSI-12 / MACD 柱，窗长 20）。

    口径
        价格处窗口最低而振荡指标未处最低 → 正（底背离，值为振荡指标窗口分位均值）；
        价格处窗口最高而振荡指标未处最高 → 负（顶背离，值为 ``-(1 - 分位均值)``）；
        价格非窗口极值 → 0（无背离）。
    单位
        有符号分位（约 [-1, 1]）。
    缺失（None）
        有效点不足 20；``close`` 缺失或 ≤0；RSI/MACD 全缺；振荡序列窗口内全相等
        （分位无定义）；价格窗口内全相等。停牌日不向前填充。
    合法 0
        已算出且价格不是窗口独一高/低（无背离）。
    """

    return _last(_series_price_mom_div(_prepare(bars)))


def price_vol_div(bars: Sequence[Mapping[str, Any]]) -> float | None:
    """量价背离（价格 vs vol / OBV / VR，窗长 20）。

    口径
        与 ``price_mom_div`` 同一套 ``_signed_divergence``。价格新高而量能未确认 → 负；
        价格新低而量能未跟随 → 正；无背离 → 0。``vol`` 缺失或 ≤0 的停牌日直接丢掉，
        不向前填充。
    单位
        有符号分位（约 [-1, 1]）。
    缺失（None）
        有效（vol>0 且至少一根量能字段）点不足 20；价格窗口全相等；量能窗口全相等
        以致分位无定义。
    合法 0
        已算出且价格不是窗口独一高/低。
    """

    return _last(_series_price_vol_div(_prepare(bars)))


def _series_macd_golden_cross_days(
    bars: list[dict[str, Any]],
) -> list[tuple[str, float]]:
    # 搬自 myfund combo_tech_factors.py:237-269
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


def macd_golden_cross_days(bars: Sequence[Mapping[str, Any]]) -> float | None:
    """MACD 金叉强度：DIF 上穿 DEA 后的有符号天数。

    口径
        观察 ``dif`` / ``dea``（亦接受 ``macd_dif_qfq`` / ``macd_dea_qfq``）。
        上穿当日为 +1，之后仍在上方则 +2、+3、…；下穿当日为 -1，之后仍在下方则
        -2、-3、…。交叉日当天计入。只在末 320 根内找交叉。
    单位
        交易日天数（有符号整数，以 float 返回）。
    缺失（None）
        窗口内从未出现 DIF/DEA 交叉；DIF/DEA 字段缺失以致没有一对有效点。
        不用 0 表示「未见交叉」。
    合法 0
        本因子没有「已算出的 0」；未见交叉是缺失。
    """

    return _last(_series_macd_golden_cross_days(_prepare(bars)))


def compute_window_factor(
    factor_key: str, bars: Sequence[Mapping[str, Any]]
) -> float | None:
    """按 key 分发；未知 key 返回 None（不冒充 0）。"""

    key = str(factor_key or "").strip()
    if key == "dist_to_252d_high":
        return dist_to_252d_high(bars)
    if key == "dist_to_252d_low":
        return dist_to_252d_low(bars)
    if key == "vol_compress_21_252":
        return vol_compress_21_252(bars)
    if key == "price_mom_div":
        return price_mom_div(bars)
    if key == "price_vol_div":
        return price_vol_div(bars)
    if key == "macd_golden_cross_days":
        return macd_golden_cross_days(bars)
    return None


def compute_all_window_factors(
    bars: Sequence[Mapping[str, Any]],
) -> dict[str, float | None]:
    """一次算出 6 个窗口因子；口径仍走各纯函数，未知/算不出为 None。"""

    return {key: compute_window_factor(key, bars) for key in WINDOW_FACTOR_KEYS}


__all__ = [
    "DIV_WINDOW",
    "HIGH_LOW_WINDOW",
    "VOL_LONG_WINDOW",
    "VOL_SHORT_WINDOW",
    "WINDOW_BARS",
    "WINDOW_FACTOR_KEYS",
    "algo_version",
    "compute_all_window_factors",
    "compute_window_factor",
    "dist_to_252d_high",
    "dist_to_252d_low",
    "macd_golden_cross_days",
    "price_mom_div",
    "price_vol_div",
    "vol_compress_21_252",
]
