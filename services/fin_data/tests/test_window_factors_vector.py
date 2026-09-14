"""向量化窗口因子 vs 纯函数参考：构造数据逐因子相等（含缺失与边界）。"""

from __future__ import annotations

import math
import statistics

from factors.window_factors import (
    WINDOW_FACTOR_KEYS,
    compute_all_window_factors,
    compute_window_factor,
    dist_to_252d_high,
    dist_to_252d_low,
    macd_golden_cross_days,
    price_mom_div,
    price_vol_div,
    vol_compress_21_252,
)
from factors.window_factors_vector import (
    compute_all_window_factors_batch,
    compute_all_window_factors_vector,
    nan_to_none,
)


def _iso(index: int, start: int = 20240101) -> str:
    return str(start + index)


def _ohlc(
    n: int,
    *,
    close: float | list[float] = 10.0,
    high: float | list[float] | None = None,
    low: float | list[float] | None = None,
    skip: set[int] | None = None,
    extra: dict[int, dict] | None = None,
) -> list[dict]:
    rows: list[dict] = []
    skipped = skip or set()
    for index in range(n):
        if index in skipped:
            continue
        c = close[index] if isinstance(close, list) else close
        if isinstance(high, list):
            h = high[index]
        elif high is None:
            h = c + 1.0
        else:
            h = high
        if isinstance(low, list):
            lo = low[index]
        elif low is None:
            lo = max(c - 1.0, 0.01)
        else:
            lo = low
        row = {
            "trade_date": _iso(index),
            "close_qfq": c,
            "high_qfq": h,
            "low_qfq": lo,
        }
        if extra and index in extra:
            row.update(extra[index])
        rows.append(row)
    return rows


def _closes_from_returns(returns: list[float], start: float = 100.0) -> list[float]:
    closes = [start]
    for ret in returns:
        closes.append(closes[-1] * (1.0 + ret))
    return closes


def _macd_rows(pairs: list[tuple[float, float]]) -> list[dict]:
    return [
        {
            "trade_date": _iso(index),
            "close_qfq": 10.0,
            "high_qfq": 11.0,
            "low_qfq": 9.0,
            "dif": dif,
            "dea": dea,
        }
        for index, (dif, dea) in enumerate(pairs)
    ]


def _assert_same(left, right, *, rel=1e-12):
    if left is None or right is None:
        assert left is None and right is None
        return
    if isinstance(left, float) and isinstance(right, float):
        if left == 0 and right == 0:
            return
        denom = max(abs(left), abs(right), 1e-18)
        assert abs(left - right) / denom <= rel, (left, right)
        return
    assert left == right


def _assert_row(bars: list[dict]):
    ref = compute_all_window_factors(bars)
    got = compute_all_window_factors_vector(bars)
    assert set(got) == set(WINDOW_FACTOR_KEYS)
    for key in WINDOW_FACTOR_KEYS:
        _assert_same(ref[key], got[key])
        if key == "macd_golden_cross_days":
            assert ref[key] == got[key]


def test_vector_matches_reference_dist_formula():
    highs = [10.0] * 251 + [20.0]
    lows = [8.0] * 251 + [4.0]
    bars = _ohlc(252, close=15.0, high=highs, low=lows)
    assert compute_all_window_factors_vector(bars)["dist_to_252d_high"] == 0.25
    assert compute_all_window_factors_vector(bars)["dist_to_252d_low"] == 2.75
    _assert_row(bars)


def test_vector_dist_insufficient_and_missing_fields():
    assert compute_all_window_factors_vector(_ohlc(251, close=15.0, high=20.0, low=4.0))[
        "dist_to_252d_high"
    ] is None
    rows = [
        {"trade_date": _iso(i), "close_qfq": 10.0 + i, "low_qfq": 9.0}
        for i in range(260)
    ]
    assert compute_all_window_factors_vector(rows)["dist_to_252d_high"] is None
    _assert_row(rows)
    lows_missing = [
        {"trade_date": _iso(i), "close_qfq": 10.0 + i, "high_qfq": 20.0}
        for i in range(260)
    ]
    _assert_row(lows_missing)


def test_vector_dist_halt_all_equal_zero_extreme_clip():
    rows = _ohlc(251, close=15.0, high=20.0, low=8.0)
    rows.append({"trade_date": _iso(251), "close_qfq": 15.0, "low_qfq": 8.0, "vol": 0})
    _assert_row(rows)
    _assert_row(_ohlc(252, close=10.0, high=10.0, low=10.0))
    _assert_row(_ohlc(252, close=1.0, high=0.0, low=0.0))
    highs = [1000.0] + [12.0] * 399
    _assert_row(_ohlc(400, close=10.0, high=highs, low=[8.0] * 400))


def test_vector_vol_compress_formula_and_edges():
    short_returns = [0.01 * k for k in range(1, 22)]
    long_returns = [0.01] * 231 + short_returns
    closes = _closes_from_returns(long_returns)
    bars = _ohlc(253, close=closes)
    expected = statistics.stdev(short_returns) / statistics.stdev(long_returns)
    got = compute_all_window_factors_vector(bars)["vol_compress_21_252"]
    assert got is not None
    assert abs(got - expected) < 1e-12
    _assert_row(bars)

    long_eq = [0.01] * 231 + [0.02] * 21
    _assert_row(_ohlc(len(_closes_from_returns(long_eq)), close=_closes_from_returns(long_eq)))
    _assert_row(_ohlc(252, close=[100.0 + i for i in range(252)]))
    _assert_row(_ohlc(260, close=100.0, high=101.0, low=99.0))
    _assert_row(
        [{"trade_date": _iso(i), "high_qfq": 11.0, "low_qfq": 9.0} for i in range(260)]
    )


def test_vector_price_mom_div_edges():
    bottom = []
    for index in range(19):
        bottom.append(
            {
                "trade_date": _iso(index),
                "close_qfq": 100.0 - index,
                "high_qfq": 101.0 - index,
                "low_qfq": 99.0 - index,
                "rsi_qfq_12": 40.0 - index,
                "macd_qfq": -index * 0.1,
            }
        )
    bottom.append(
        {
            "trade_date": _iso(19),
            "close_qfq": 70.0,
            "high_qfq": 71.0,
            "low_qfq": 69.0,
            "rsi_qfq_12": 55.0,
            "macd_qfq": 0.5,
        }
    )
    assert compute_all_window_factors_vector(bottom)["price_mom_div"] == 1.0
    _assert_row(bottom)

    top = []
    for index in range(19):
        top.append(
            {
                "trade_date": _iso(index),
                "close_qfq": 100.0 + index,
                "high_qfq": 101.0 + index,
                "low_qfq": 99.0 + index,
                "rsi_qfq_12": 50.0 + index,
                "macd_qfq": index * 0.1,
            }
        )
    top.append(
        {
            "trade_date": _iso(19),
            "close_qfq": 130.0,
            "high_qfq": 131.0,
            "low_qfq": 129.0,
            "rsi_qfq_12": 40.0,
            "macd_qfq": -0.4,
        }
    )
    assert compute_all_window_factors_vector(top)["price_mom_div"] == -1.0
    _assert_row(top)

    mid = [
        {
            "trade_date": _iso(i),
            "close_qfq": 10.0 + i,
            "high_qfq": 11.0 + i,
            "low_qfq": 9.0 + i,
            "rsi_qfq_12": 40.0 + i,
            "macd_qfq": i * 0.1,
        }
        for i in range(19)
    ]
    mid.append(
        {
            "trade_date": _iso(19),
            "close_qfq": 20.0,
            "high_qfq": 21.0,
            "low_qfq": 19.0,
            "rsi_qfq_12": 50.0,
            "macd_qfq": 0.2,
        }
    )
    assert compute_all_window_factors_vector(mid)["price_mom_div"] == 0.0
    _assert_row(mid)

    flat = [
        {
            "trade_date": _iso(i),
            "close_qfq": 10.0,
            "high_qfq": 11.0,
            "low_qfq": 9.0,
            "rsi_qfq_12": 40.0 + i,
            "macd_qfq": i * 0.1,
        }
        for i in range(20)
    ]
    _assert_row(flat)
    _assert_row(
        [
            {
                "trade_date": _iso(i),
                "close_qfq": 10.0 + i,
                "high_qfq": 11.0 + i,
                "low_qfq": 9.0 + i,
                "rsi_qfq_12": 50.0,
                "macd_qfq": 0.1,
            }
            for i in range(19)
        ]
    )
    _assert_row(
        [
            {
                "trade_date": _iso(i),
                "close_qfq": 10.0 + i,
                "high_qfq": 11.0 + i,
                "low_qfq": 9.0 + i,
            }
            for i in range(25)
        ]
    )


def test_vector_price_vol_div_halt_and_missing():
    rows = []
    for index in range(19):
        rows.append(
            {
                "trade_date": _iso(index),
                "close_qfq": 20.0 + index,
                "high_qfq": 21.0 + index,
                "low_qfq": 19.0 + index,
                "vol": 1000.0 + index,
                "obv_qfq": 100.0 + index,
                "vr_qfq": 80.0 + index,
            }
        )
    rows.append(
        {
            "trade_date": _iso(19),
            "close_qfq": 50.0,
            "high_qfq": 51.0,
            "low_qfq": 49.0,
            "vol": 100.0,
            "obv_qfq": 90.0,
            "vr_qfq": 70.0,
        }
    )
    assert compute_all_window_factors_vector(rows)["price_vol_div"] == -1.0
    _assert_row(rows)

    halted = list(rows[:-1])
    halted.append(
        {
            "trade_date": _iso(19),
            "close_qfq": 40.0,
            "high_qfq": 41.0,
            "low_qfq": 39.0,
            "vol": 0.0,
            "obv_qfq": 90.0,
            "vr_qfq": 70.0,
        }
    )
    halted.append(
        {
            "trade_date": _iso(20),
            "close_qfq": 50.0,
            "high_qfq": 51.0,
            "low_qfq": 49.0,
            "vol": 100.0,
            "obv_qfq": 90.0,
            "vr_qfq": 70.0,
        }
    )
    _assert_row(halted)
    _assert_row(halted[:-1])
    _assert_row(
        [
            {
                "trade_date": _iso(i),
                "close_qfq": 10.0 + i,
                "high_qfq": 11.0 + i,
                "low_qfq": 9.0 + i,
            }
            for i in range(25)
        ]
    )
    _assert_row(
        [
            {
                "trade_date": _iso(i),
                "close_qfq": 10.0,
                "high_qfq": 11.0,
                "low_qfq": 9.0,
                "vol": 1000.0 + i,
                "obv_qfq": 100.0 + i,
                "vr_qfq": 80.0 + i,
            }
            for i in range(20)
        ]
    )


def test_vector_macd_cross_days_and_aliases():
    assert (
        compute_all_window_factors_vector(_macd_rows([(-1.0, 0.0)] * 5 + [(1.0, 0.0)]))[
            "macd_golden_cross_days"
        ]
        == 1.0
    )
    _assert_row(_macd_rows([(-1.0, 0.0)] * 5 + [(1.0, 0.0)] * 3))
    _assert_row(_macd_rows([(-1.0, 0.0)] * 5 + [(1.0, 0.0)] * 3 + [(-1.0, 0.0)] * 3))
    _assert_row(_macd_rows([(2.0, 1.0), (3.0, 1.0)]))
    _assert_row(_ohlc(10, close=10.0))
    alias = [
        {
            "trade_date": _iso(0),
            "close_qfq": 10.0,
            "macd_dif_qfq": -1.0,
            "macd_dea_qfq": 0.0,
        },
        {
            "trade_date": _iso(1),
            "close_qfq": 10.0,
            "macd_dif_qfq": 1.0,
            "macd_dea_qfq": 0.0,
        },
    ]
    assert compute_all_window_factors_vector(alias)["macd_golden_cross_days"] == 1.0
    _assert_row(alias)
    _assert_row(_macd_rows([(-1.0, 0.0)] + [(1.0, 0.0)] * 399))
    _assert_row(_macd_rows([(-1.0, 0.0)] + [(1.0, 0.0)] * 319))


def test_vector_empty_and_none_bars():
    empty = compute_all_window_factors_vector([])
    assert set(empty) == set(WINDOW_FACTOR_KEYS)
    assert all(value is None for value in empty.values())
    assert compute_all_window_factors_vector(None) == empty


def test_vector_batch_matches_per_stock_reference():
    universe = [
        _ohlc(252, close=15.0, high=[10.0] * 251 + [20.0], low=[8.0] * 251 + [4.0]),
        _ohlc(251, close=15.0, high=20.0, low=4.0),
        _macd_rows([(-1.0, 0.0)] * 5 + [(1.0, 0.0)] * 7),
        _ohlc(260, close=100.0, high=101.0, low=99.0),
        [],
    ]
    batch = compute_all_window_factors_batch(universe)
    assert len(batch) == 5
    for bars, got in zip(universe, batch, strict=True):
        ref = compute_all_window_factors(bars)
        for key in WINDOW_FACTOR_KEYS:
            _assert_same(ref[key], got[key])
            if key == "macd_golden_cross_days":
                assert ref[key] == got[key]


def test_vector_last_success_div_skips_flat_tail():
    rows = []
    for index in range(19):
        rows.append(
            {
                "trade_date": _iso(index),
                "close_qfq": 100.0 - index,
                "high_qfq": 101.0 - index,
                "low_qfq": 99.0 - index,
                "rsi_qfq_12": 40.0 - index,
                "macd_qfq": -index * 0.1,
            }
        )
    rows.append(
        {
            "trade_date": _iso(19),
            "close_qfq": 70.0,
            "high_qfq": 71.0,
            "low_qfq": 69.0,
            "rsi_qfq_12": 55.0,
            "macd_qfq": 0.5,
        }
    )
    for index in range(20, 40):
        rows.append(
            {
                "trade_date": _iso(index),
                "close_qfq": 80.0,
                "high_qfq": 81.0,
                "low_qfq": 79.0,
                "rsi_qfq_12": 40.0,
                "macd_qfq": 0.1,
            }
        )
    # 末 20 根收盘全相等 → 末窗丢弃；取更早一个成功窗，须与纯函数一致
    assert price_mom_div(rows) is not None
    _assert_row(rows)


def test_nan_to_none_and_dispatch_parity():
    assert nan_to_none(math.nan) is None
    assert nan_to_none(float("inf")) is None
    assert nan_to_none(0.0) == 0.0
    bars = _ohlc(252, close=10.0, high=12.0, low=8.0)
    assert compute_window_factor("dist_to_252d_high", bars) == dist_to_252d_high(bars)
    assert compute_all_window_factors_vector(bars)["dist_to_252d_high"] == dist_to_252d_high(
        bars
    )
    assert compute_all_window_factors_vector(bars)["dist_to_252d_low"] == dist_to_252d_low(
        bars
    )
    assert vol_compress_21_252(_ohlc(20, close=10.0)) is None
    assert price_vol_div(_ohlc(5, close=10.0)) is None
    assert macd_golden_cross_days(_ohlc(3, close=10.0)) is None
