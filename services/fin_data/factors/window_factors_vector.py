"""窗口因子的全市场向量化实现。

口径与 ``window_factors.py`` 纯函数逐行对齐（``algo_version = combo_tech_v1``）。
本模块把「股票 × 窗口 bar」收成 numpy 矩阵，一次算出 6 个因子；纯函数模块
仍是口径参考与单测基准，这里不改它。

矩阵约定
    - 列按交易日升序；某股某日不在瘦 bar 文件里 → ``present=False``（不是 0）。
    - 先按 ``present`` 收成末 ``WINDOW_BARS`` 根（与 ``_prepare`` 截窗一致），
      再按各因子自己的有效点规则丢行（停牌 / 缺字段 / close<=0 不前填）。
    - 缺失用 NaN；调用方落盘时再变成 ``None``。合法 0 保持 0。
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from factors.window_factors import (
    DIV_WINDOW,
    HIGH_LOW_WINDOW,
    VOL_LONG_WINDOW,
    VOL_SHORT_WINDOW,
    WINDOW_BARS,
    WINDOW_FACTOR_KEYS,
    consistent_ohlc,
)

_CLOSE_KEYS = ("close_qfq", "close")
_HIGH_KEYS = ("high_qfq", "high")
_LOW_KEYS = ("low_qfq", "low")
_VOL_KEYS = ("vol", "volume")
_RSI_KEYS = ("rsi_qfq_12", "pro_rsi_12", "rsi_12", "rsi")
_MACD_KEYS = ("macd_qfq", "pro_macd", "macd")
_DIF_KEYS = ("dif", "macd_dif_qfq", "pro_macd_dif", "macd_dif")
_DEA_KEYS = ("dea", "macd_dea_qfq", "pro_macd_dea", "macd_dea")
_OBV_KEYS = ("obv_qfq", "pro_obv", "obv")
_VR_KEYS = ("vr_qfq", "pro_vr", "vr")

FACTOR_ORDER = (
    "dist_to_252d_high",
    "dist_to_252d_low",
    "vol_compress_21_252",
    "price_mom_div",
    "price_vol_div",
    "macd_golden_cross_days",
)

_VOL_CLOSE_NEED = VOL_LONG_WINDOW + 1


def _finite_nan(value: Any) -> float:
    if isinstance(value, bool) or value in (None, ""):
        return math.nan
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return math.nan
    return number if math.isfinite(number) else math.nan


def _first_finite_nan(row: Mapping[str, Any], keys: tuple[str, ...]) -> float:
    for key in keys:
        number = _finite_nan(row.get(key))
        if not math.isnan(number):
            return number
    return math.nan


def _canonical_or_alias(bar: Mapping[str, Any], key: str, aliases: tuple[str, ...]) -> float:
    """瘦 bar 主路径只碰规范字段；别名仅在规范键缺失时回退。"""

    if key in bar:
        number = _finite_nan(bar.get(key))
        if not math.isnan(number):
            return number
    return _first_finite_nan(bar, aliases)


def extract_bar_fields(bar: Mapping[str, Any]) -> tuple[float, ...]:
    """瘦 bar / 原始行 → 10 个内部字段（NaN=缺失）。映射同 ``_normalize_bar``。"""

    close, high, low = consistent_ohlc(bar)
    return (
        close if close is not None else math.nan,
        high if high is not None else math.nan,
        low if low is not None else math.nan,
        _canonical_or_alias(bar, "vol", _VOL_KEYS),
        _canonical_or_alias(bar, "rsi_qfq_12", _RSI_KEYS),
        _canonical_or_alias(bar, "macd_qfq", _MACD_KEYS),
        _canonical_or_alias(bar, "dif", _DIF_KEYS),
        _canonical_or_alias(bar, "dea", _DEA_KEYS),
        _canonical_or_alias(bar, "obv_qfq", _OBV_KEYS),
        _canonical_or_alias(bar, "vr_qfq", _VR_KEYS),
    )


def _finite_mask(arr: np.ndarray) -> np.ndarray:
    return np.isfinite(arr)


def _sample_std(values: np.ndarray, axis: int = -1) -> np.ndarray:
    """样本标准差 ddof=1，公式对齐 ``statistics.stdev``。"""

    count = values.shape[axis]
    mean = values.mean(axis=axis, keepdims=True)
    return np.sqrt(((values - mean) ** 2).sum(axis=axis) / (count - 1))


def pack_last_n(
    arrays: dict[str, np.ndarray],
    mask: np.ndarray,
    n: int,
) -> tuple[dict[str, np.ndarray], np.ndarray, np.ndarray]:
    """把 ``mask`` 为真的末 n 列收成右对齐矩阵。

    返回 ``(packed, slot_ok, count)``。``slot_ok`` 标记该格是真实在场 bar，
    字段本身仍可能是 NaN。
    """

    if n <= 0:
        raise ValueError("n must be positive")
    n_stocks, width = mask.shape
    packed = {
        name: np.full((n_stocks, n), np.nan, dtype=np.float64) for name in arrays
    }
    slot_ok = np.zeros((n_stocks, n), dtype=bool)
    if width == 0 or n_stocks == 0:
        return packed, slot_ok, np.zeros(n_stocks, dtype=np.int32)

    rev_mask = mask[:, ::-1]
    cum = np.cumsum(rev_mask.astype(np.int32), axis=1)
    rank_from_end = np.where(rev_mask, cum - 1, -1)
    rank = rank_from_end[:, ::-1]
    keep = (rank >= 0) & (rank < n)
    stock_i, time_i = np.where(keep)
    dest = n - 1 - rank[stock_i, time_i]
    slot_ok[stock_i, dest] = True
    for name, arr in arrays.items():
        packed[name][stock_i, dest] = arr[stock_i, time_i]
    count = np.minimum(mask.sum(axis=1, dtype=np.int32), n)
    return packed, slot_ok, count


def _last_valid(values: np.ndarray, valid: np.ndarray) -> np.ndarray:
    """沿时间轴取最后一个 ``valid`` 位置的值；全无则 NaN。"""

    n_stocks, n_steps = values.shape
    out = np.full(n_stocks, np.nan, dtype=np.float64)
    if n_steps == 0:
        return out
    index = np.where(valid, np.arange(n_steps, dtype=np.int32), -1)
    last = index.max(axis=1)
    ok = last >= 0
    rows = np.nonzero(ok)[0]
    out[rows] = values[rows, last[rows]]
    return out


def _dist_to_extreme(
    close: np.ndarray,
    high: np.ndarray,
    low: np.ndarray,
    slot_ok: np.ndarray,
    *,
    to_high: bool,
) -> np.ndarray:
    valid = slot_ok & _finite_mask(close) & (close > 0) & _finite_mask(high) & _finite_mask(
        low
    )
    packed, _ok, count = pack_last_n(
        {"close": close, "high": high, "low": low}, valid, HIGH_LOW_WINDOW
    )
    enough = count >= HIGH_LOW_WINDOW
    last_close = packed["close"][:, -1]
    with np.errstate(divide="ignore", invalid="ignore"):
        if to_high:
            extreme = packed["high"].max(axis=1)
            out = (extreme - last_close) / extreme
        else:
            extreme = packed["low"].min(axis=1)
            out = (last_close - extreme) / extreme
        out = np.where(enough & (extreme != 0) & _finite_mask(out), out, np.nan)
    return out


def _vol_compress(close: np.ndarray, slot_ok: np.ndarray) -> np.ndarray:
    valid = slot_ok & _finite_mask(close) & (close > 0)
    packed, _ok, count = pack_last_n({"close": close}, valid, _VOL_CLOSE_NEED)
    enough = count >= _VOL_CLOSE_NEED
    prices = packed["close"]
    prev = prices[:, :-1]
    curr = prices[:, 1:]
    returns = curr / prev - 1.0
    short = returns[:, -VOL_SHORT_WINDOW:]
    long = returns[:, -VOL_LONG_WINDOW:]
    with np.errstate(divide="ignore", invalid="ignore"):
        short_std = _sample_std(short, axis=1)
        long_std = _sample_std(long, axis=1)
        out = short_std / long_std
        out = np.where(enough & (long_std > 0) & _finite_mask(out), out, np.nan)
    return out


def _signed_divergence_matrix(
    close: np.ndarray,
    oscillators: list[np.ndarray],
    point_ok: np.ndarray,
    window: int,
) -> np.ndarray:
    packed_fields = {"close": close}
    for index, series in enumerate(oscillators):
        packed_fields[f"osc{index}"] = series
    packed, slot_ok, _count = pack_last_n(packed_fields, point_ok, close.shape[1])
    n_stocks, width = packed["close"].shape
    out = np.full(n_stocks, np.nan, dtype=np.float64)
    if width < window or n_stocks == 0:
        return out

    close_p = packed["close"]
    osc_p = [packed[f"osc{index}"] for index in range(len(oscillators))]
    close_win = sliding_window_view(close_p, window, axis=1)
    slot_win = sliding_window_view(slot_ok, window, axis=1)
    full = slot_win.all(axis=-1) & np.isfinite(close_win).all(axis=-1)
    close_min = close_win.min(axis=-1)
    close_max = close_win.max(axis=-1)
    flat_price = close_min == close_max
    last_close = close_win[..., -1]
    at_low = last_close == close_min
    at_high = last_close == close_max

    ranks: list[np.ndarray] = []
    for series in osc_p:
        osc_win = sliding_window_view(series, window, axis=1)
        any_nan = ~np.isfinite(osc_win).all(axis=-1)
        with np.errstate(invalid="ignore"):
            osc_min = np.min(osc_win, axis=-1)
            osc_max = np.max(osc_win, axis=-1)
            span = osc_max - osc_min
            rank = (osc_win[..., -1] - osc_min) / span
        rank = np.where(any_nan | (span == 0) | ~np.isfinite(rank), np.nan, rank)
        ranks.append(rank)

    stacked = np.stack(ranks, axis=0)
    rank_count = np.isfinite(stacked).sum(axis=0)
    with np.errstate(invalid="ignore"):
        mean_rank = np.nansum(stacked, axis=0) / rank_count
    no_rank = rank_count == 0
    valid = full & ~flat_price & ~no_rank
    values = np.zeros(valid.shape, dtype=np.float64)
    values = np.where(at_low & ~at_high, mean_rank, values)
    values = np.where(at_high & ~at_low, -(1.0 - mean_rank), values)
    values = np.where(valid, values, np.nan)
    return _last_valid(values, valid)


def _price_mom_div(
    close: np.ndarray, rsi: np.ndarray, macd: np.ndarray, slot_ok: np.ndarray
) -> np.ndarray:
    point_ok = (
        slot_ok
        & _finite_mask(close)
        & (close > 0)
        & (_finite_mask(rsi) | _finite_mask(macd))
    )
    return _signed_divergence_matrix(close, [rsi, macd], point_ok, DIV_WINDOW)


def _price_vol_div(
    close: np.ndarray,
    vol: np.ndarray,
    obv: np.ndarray,
    vr: np.ndarray,
    slot_ok: np.ndarray,
) -> np.ndarray:
    point_ok = (
        slot_ok
        & _finite_mask(close)
        & (close > 0)
        & _finite_mask(vol)
        & (vol > 0)
        & (_finite_mask(vol) | _finite_mask(obv) | _finite_mask(vr))
    )
    return _signed_divergence_matrix(close, [vol, obv, vr], point_ok, DIV_WINDOW)


def _macd_golden_cross_days(
    dif: np.ndarray, dea: np.ndarray, slot_ok: np.ndarray
) -> np.ndarray:
    valid = slot_ok & _finite_mask(dif) & _finite_mask(dea)
    packed, packed_ok, count = pack_last_n({"dif": dif, "dea": dea}, valid, dif.shape[1])
    n_stocks, width = packed_ok.shape
    out = np.full(n_stocks, np.nan, dtype=np.float64)
    if width < 2 or n_stocks == 0:
        return out

    above = packed["dif"] > packed["dea"]
    prev_ok = packed_ok[:, :-1]
    cur_ok = packed_ok[:, 1:]
    both = prev_ok & cur_ok
    crossed = both & (above[:, 1:] != above[:, :-1])
    time_index = np.arange(width, dtype=np.int32)
    cross_at = np.where(crossed, time_index[1:], -1)
    last_cross = cross_at.max(axis=1)
    last_valid = np.where(packed_ok, time_index, -1).max(axis=1)
    has = (last_cross >= 0) & (last_valid >= 0) & (count >= 2)
    rows = np.nonzero(has)[0]
    if rows.size == 0:
        return out
    sign = np.where(above[rows, last_cross[rows]], 1.0, -1.0)
    still_above = above[rows, last_valid[rows]]
    match = ((sign > 0) & still_above) | ((sign < 0) & ~still_above)
    days = (last_valid[rows] - last_cross[rows] + 1).astype(np.float64)
    chosen = rows[match]
    out[chosen] = sign[match] * days[match]
    return out


def compute_window_factors_from_arrays(
    *,
    close: np.ndarray,
    high: np.ndarray,
    low: np.ndarray,
    vol: np.ndarray,
    rsi: np.ndarray,
    macd: np.ndarray,
    dif: np.ndarray,
    dea: np.ndarray,
    obv: np.ndarray,
    vr: np.ndarray,
    present: np.ndarray | None = None,
) -> dict[str, np.ndarray]:
    """一次算出全市场 6 因子。输入 ``(n_stocks, n_bars)``，缺失为 NaN。"""

    close = np.asarray(close, dtype=np.float64)
    high = np.asarray(high, dtype=np.float64)
    low = np.asarray(low, dtype=np.float64)
    vol = np.asarray(vol, dtype=np.float64)
    rsi = np.asarray(rsi, dtype=np.float64)
    macd = np.asarray(macd, dtype=np.float64)
    dif = np.asarray(dif, dtype=np.float64)
    dea = np.asarray(dea, dtype=np.float64)
    obv = np.asarray(obv, dtype=np.float64)
    vr = np.asarray(vr, dtype=np.float64)
    if present is None:
        present = np.ones(close.shape, dtype=bool)
    else:
        present = np.asarray(present, dtype=bool)

    arrays = {
        "close": close,
        "high": high,
        "low": low,
        "vol": vol,
        "rsi": rsi,
        "macd": macd,
        "dif": dif,
        "dea": dea,
        "obv": obv,
        "vr": vr,
    }
    packed, slot_ok, _count = pack_last_n(arrays, present, WINDOW_BARS)
    close_p = packed["close"]
    return {
        "dist_to_252d_high": _dist_to_extreme(
            close_p, packed["high"], packed["low"], slot_ok, to_high=True
        ),
        "dist_to_252d_low": _dist_to_extreme(
            close_p, packed["high"], packed["low"], slot_ok, to_high=False
        ),
        "vol_compress_21_252": _vol_compress(close_p, slot_ok),
        "price_mom_div": _price_mom_div(close_p, packed["rsi"], packed["macd"], slot_ok),
        "price_vol_div": _price_vol_div(
            close_p, packed["vol"], packed["obv"], packed["vr"], slot_ok
        ),
        "macd_golden_cross_days": _macd_golden_cross_days(
            packed["dif"], packed["dea"], slot_ok
        ),
    }


def stack_bar_lists(
    universe: Sequence[Sequence[Mapping[str, Any] | None] | None],
) -> dict[str, np.ndarray]:
    """把多只股票的 bar 序列叠成右对齐矩阵（不足处 ``present=False``）。"""

    n_stocks = len(universe)
    widths = [
        len(list(bars)) if bars is not None else 0 for bars in universe
    ]
    width = max(widths, default=0)
    fields = {
        name: np.full((n_stocks, width), np.nan, dtype=np.float64)
        for name in (
            "close",
            "high",
            "low",
            "vol",
            "rsi",
            "macd",
            "dif",
            "dea",
            "obv",
            "vr",
        )
    }
    present = np.zeros((n_stocks, width), dtype=bool)
    for row, bars in enumerate(universe):
        if not bars:
            continue
        items = [bar for bar in bars if isinstance(bar, Mapping)]
        if len(items) > WINDOW_BARS:
            items = items[-WINDOW_BARS:]
        offset = width - len(items)
        for col, bar in enumerate(items):
            close, high, low, vol, rsi, macd, dif, dea, obv, vr = extract_bar_fields(
                bar
            )
            dest = offset + col
            present[row, dest] = True
            fields["close"][row, dest] = close
            fields["high"][row, dest] = high
            fields["low"][row, dest] = low
            fields["vol"][row, dest] = vol
            fields["rsi"][row, dest] = rsi
            fields["macd"][row, dest] = macd
            fields["dif"][row, dest] = dif
            fields["dea"][row, dest] = dea
            fields["obv"][row, dest] = obv
            fields["vr"][row, dest] = vr
    fields["present"] = present
    return fields


def compute_all_window_factors_vector(
    bars: Sequence[Mapping[str, Any]] | None,
) -> dict[str, float | None]:
    """单股入口：与 ``compute_all_window_factors`` 相同的 key → float|None。"""

    stacked = stack_bar_lists([bars or []])
    present = stacked.pop("present")
    matrix = compute_window_factors_from_arrays(present=present, **stacked)
    return {key: nan_to_none(matrix[key][0]) for key in WINDOW_FACTOR_KEYS}


def compute_all_window_factors_batch(
    universe: Sequence[Sequence[Mapping[str, Any] | None] | None],
) -> list[dict[str, float | None]]:
    """多股一次算完；空序列得到 6 个 None。"""

    stacked = stack_bar_lists(universe)
    present = stacked.pop("present")
    if present.shape[0] == 0:
        return []
    matrix = compute_window_factors_from_arrays(present=present, **stacked)
    rows: list[dict[str, float | None]] = []
    for index in range(present.shape[0]):
        rows.append(
            {key: nan_to_none(matrix[key][index]) for key in WINDOW_FACTOR_KEYS}
        )
    return rows


def nan_to_none(value: Any) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(number):
        return None
    return number


def matrix_to_items(
    codes: Sequence[str],
    present_any: np.ndarray,
    matrix: dict[str, np.ndarray],
) -> tuple[dict[str, dict[str, float | None]], int]:
    """矩阵 → 落盘 items。``present_any`` 为真才写该行。返回 (items, missing_count)。

    窗口落盘传入的是「目标日当天有 bar」的掩码，不是回看窗内任意一天。
    """

    items: dict[str, dict[str, float | None]] = {}
    missing = 0
    for index, code in enumerate(codes):
        if not bool(present_any[index]):
            continue
        row = {key: nan_to_none(matrix[key][index]) for key in FACTOR_ORDER}
        items[str(code)] = row
        missing += sum(1 for value in row.values() if value is None)
    return items, missing


__all__ = [
    "FACTOR_ORDER",
    "compute_all_window_factors_batch",
    "compute_all_window_factors_vector",
    "compute_window_factors_from_arrays",
    "extract_bar_fields",
    "matrix_to_items",
    "nan_to_none",
    "pack_last_n",
    "stack_bar_lists",
]
