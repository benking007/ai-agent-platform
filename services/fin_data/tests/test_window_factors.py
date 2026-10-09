"""窗口类因子：手工构造序列的口径、边界与金叉天数。不 mock 计算逻辑。"""

from __future__ import annotations

import statistics

import pytest

from factors.window_factors import (
    WINDOW_BARS,
    WINDOW_FACTOR_KEYS,
    _normalize_bar,
    algo_version,
    compute_window_factor,
    consistent_ohlc,
    dist_to_252d_high,
    dist_to_252d_low,
    macd_golden_cross_days,
    price_mom_div,
    price_vol_div,
    vol_compress_21_252,
)
from factors.window_factors_vector import extract_bar_fields


def test_ex_rights_qfq_snapshot_gaps_but_raw_times_adj_does_not():
    """当天拉取的 qfq 等于不复权价；除权后直接拼接会假跳空，自行复权不会。"""

    before = {
        "close": 20.0,
        "high": 21.0,
        "low": 19.0,
        "adj_factor": 1.0,
        "close_qfq": 20.0,
        "high_qfq": 21.0,
        "low_qfq": 19.0,
    }
    # 10 送 10 后不复权价约腰斩，当天再拉 qfq 时最新因子就是当日因子，qfq 仍等于不复权价。
    after = {
        "close": 10.1,
        "high": 10.6,
        "low": 9.9,
        "adj_factor": 2.0,
        "close_qfq": 10.1,
        "high_qfq": 10.6,
        "low_qfq": 9.9,
    }
    naive = after["close_qfq"] / before["close_qfq"] - 1.0
    assert naive == pytest.approx(10.1 / 20.0 - 1.0)
    assert naive < -0.4

    close_before, _, _ = consistent_ohlc(before)
    close_after, high_after, _low_after = consistent_ohlc(after)
    assert close_before == pytest.approx(20.0)
    assert close_after / close_before - 1.0 == pytest.approx(0.01)
    assert high_after / close_after == pytest.approx(10.6 / 10.1)

    norm_before = _normalize_bar(before)
    norm_after = _normalize_bar(after)
    assert norm_after["close"] / norm_before["close"] - 1.0 == pytest.approx(0.01)
    fields_before = extract_bar_fields(before)
    fields_after = extract_bar_fields(after)
    assert fields_after[0] / fields_before[0] - 1.0 == pytest.approx(0.01)

    legacy = {"close_qfq": 20.0, "high_qfq": 21.0, "low_qfq": 19.0}
    assert consistent_ohlc(legacy) == (20.0, 21.0, 19.0)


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


# ---------------------------------------------------------------------------
# 模块常量
# ---------------------------------------------------------------------------


def test_keys_and_algo_version():
    assert algo_version == "combo_tech_v1"
    assert WINDOW_BARS == 320
    assert WINDOW_FACTOR_KEYS == frozenset(
        {
            "dist_to_252d_high",
            "dist_to_252d_low",
            "vol_compress_21_252",
            "price_mom_div",
            "price_vol_div",
            "macd_golden_cross_days",
        }
    )


def test_unknown_key_is_none_not_zero():
    bars = _ohlc(252, close=15.0, high=20.0, low=4.0)
    assert compute_window_factor("not_a_window_factor", bars) is None


# ---------------------------------------------------------------------------
# dist_to_252d_high / dist_to_252d_low
# ---------------------------------------------------------------------------


def test_dist_to_252d_high_formula():
    # 推导：252 根有效 OHLC；high = [10]*251 + [20]，close 全 15
    # window_high = max(high) = 20（取 high_qfq，不是 close）
    # (20 - 15) / 20 = 0.25
    highs = [10.0] * 251 + [20.0]
    lows = [8.0] * 251 + [4.0]
    bars = _ohlc(252, close=15.0, high=highs, low=lows)
    assert dist_to_252d_high(bars) == 0.25
    assert compute_window_factor("dist_to_252d_high", bars) == 0.25


def test_dist_to_252d_low_formula():
    # 推导：同上，window_low = min(low) = 4
    # (15 - 4) / 4 = 2.75
    highs = [10.0] * 251 + [20.0]
    lows = [8.0] * 251 + [4.0]
    bars = _ohlc(252, close=15.0, high=highs, low=lows)
    assert dist_to_252d_low(bars) == 2.75
    assert compute_window_factor("dist_to_252d_low", bars) == 2.75


def test_dist_insufficient_bars_is_none():
    bars = _ohlc(251, close=15.0, high=20.0, low=4.0)
    assert dist_to_252d_high(bars) is None
    assert dist_to_252d_low(bars) is None


def test_dist_exactly_252_is_boundary_ok():
    # 窗口正好卡在 252 根：能算；251 已在上一测覆盖缺失
    bars = _ohlc(252, close=10.0, high=12.0, low=8.0)
    # (12 - 10) / 12 = 1/6
    assert dist_to_252d_high(bars) == (12.0 - 10.0) / 12.0
    # (10 - 8) / 8 = 0.25
    assert dist_to_252d_low(bars) == (10.0 - 8.0) / 8.0


def test_dist_missing_high_does_not_substitute_close():
    rows = [
        {"trade_date": _iso(i), "close_qfq": 10.0 + i, "low_qfq": 9.0}
        for i in range(260)
    ]
    assert dist_to_252d_high(rows) is None


def test_dist_missing_low_does_not_substitute_close():
    rows = [
        {"trade_date": _iso(i), "close_qfq": 10.0 + i, "high_qfq": 20.0}
        for i in range(260)
    ]
    assert dist_to_252d_low(rows) is None


def test_dist_halt_not_forward_filled():
    # 251 根完整 OHLC + 1 根缺 high（停牌形态）→ 有效点 251 < 252 → None
    # 若向前填充 high，会得到一个数。
    rows = _ohlc(251, close=15.0, high=20.0, low=8.0)
    rows.append({"trade_date": _iso(251), "close_qfq": 15.0, "low_qfq": 8.0, "vol": 0})
    assert dist_to_252d_high(rows) is None


def test_dist_all_equal_is_computed_zero():
    # 高低收全相等：window_high=close → (H-C)/H = 0；window_low=close → 0
    bars = _ohlc(252, close=10.0, high=10.0, low=10.0)
    assert dist_to_252d_high(bars) == 0.0
    assert dist_to_252d_low(bars) == 0.0


def test_dist_zero_extreme_is_none():
    bars = _ohlc(252, close=1.0, high=0.0, low=0.0)
    # close>0 但 high=0 → extreme==0 → 跳过
    assert dist_to_252d_high(bars) is None
    assert dist_to_252d_low(bars) is None


def test_dist_clips_to_last_320():
    # 400 根：第 0 根 high=1000，其后 high=12、close=10
    # 截到末 320 后，252 窗内看不到 1000
    # (12 - 10) / 12 = 1/6
    highs = [1000.0] + [12.0] * 399
    lows = [8.0] * 400
    bars = _ohlc(400, close=10.0, high=highs, low=lows)
    assert dist_to_252d_high(bars) == (12.0 - 10.0) / 12.0


# ---------------------------------------------------------------------------
# vol_compress_21_252
# ---------------------------------------------------------------------------


def _closes_from_returns(returns: list[float], start: float = 100.0) -> list[float]:
    closes = [start]
    for ret in returns:
        closes.append(closes[-1] * (1.0 + ret))
    return closes


def test_vol_compress_formula():
    # 推导：
    # 需要 252 根收益 → 253 根正收盘。
    # 长窗 231 根收益 = 0.01，短窗 21 根收益 = 0.01, 0.02, …, 0.21
    # short_mean = 0.01*(1+…+21)/21 = 2.31/21 = 0.11
    # Σ(x-mean)^2 = 0.01^2 * 2*(1^2+…+10^2) = 0.0001 * 2*385 = 0.077
    # short_std = sqrt(0.077 / 20) = sqrt(0.00385)  （ddof=1）
    # long = 231*0.01 + short；long_std = stdev(long, ddof=1)
    # expected = short_std / long_std
    short_returns = [0.01 * k for k in range(1, 22)]
    long_returns = [0.01] * 231 + short_returns
    closes = _closes_from_returns(long_returns)
    assert len(closes) == 253
    bars = _ohlc(253, close=closes)
    short_std = statistics.stdev(short_returns)
    long_std = statistics.stdev(long_returns)
    expected = short_std / long_std
    assert short_std == statistics.stdev(short_returns)  # ddof=1
    assert abs(vol_compress_21_252(bars) - expected) < 1e-12
    assert abs(compute_window_factor("vol_compress_21_252", bars) - expected) < 1e-12


def test_vol_compress_short_std_zero_is_computed_zero():
    # 短窗收益全相等 → short_std=0；长窗有变化 → long_std>0 → 0.0（合法 0）
    long_returns = [0.01] * 231 + [0.02] * 21
    closes = _closes_from_returns(long_returns)
    bars = _ohlc(len(closes), close=closes)
    assert vol_compress_21_252(bars) == 0.0


def test_vol_compress_insufficient_returns_is_none():
    # 252 根收盘 → 251 根收益 < 252
    bars = _ohlc(252, close=[100.0 + i for i in range(252)])
    assert vol_compress_21_252(bars) is None


def test_vol_compress_exactly_253_closes_boundary():
    long_returns = [0.01] * 231 + [0.01 * k for k in range(1, 22)]
    closes = _closes_from_returns(long_returns)
    assert len(closes) == 253
    expected = statistics.stdev(long_returns[-21:]) / statistics.stdev(long_returns)
    assert abs(vol_compress_21_252(_ohlc(253, close=closes)) - expected) < 1e-12


def test_vol_compress_all_equal_is_none():
    # 收益全 0 → long_std=0 → 缺失，不用 0 冒充
    bars = _ohlc(260, close=100.0, high=101.0, low=99.0)
    assert vol_compress_21_252(bars) is None


def test_vol_compress_missing_close_is_none():
    rows = [
        {"trade_date": _iso(i), "high_qfq": 11.0, "low_qfq": 9.0} for i in range(260)
    ]
    assert vol_compress_21_252(rows) is None


# ---------------------------------------------------------------------------
# price_mom_div
# ---------------------------------------------------------------------------


def test_price_mom_div_bottom_expected():
    # 推导（窗长 20）：
    # 前 19 根 close=100..82，rsi=40..22，macd=0..-1.8
    # 末根 close=70（窗口独一最低），rsi=55，macd=0.5
    # rsi 窗：[40..22, 55]，min=22, max=55，rank=(55-22)/(55-22)=1
    # macd 窗：[0..-1.8, 0.5]，min=-1.8, max=0.5，rank=1
    # mean_rank=1；at_low → +1.0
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
    assert price_mom_div(rows) == 1.0
    assert compute_window_factor("price_mom_div", rows) == 1.0


def test_price_mom_div_top_expected():
    # 推导：前 19 根 close=100..118，rsi=50..68，macd=0..1.8
    # 末根 close=130（窗口独一最高），rsi=40，macd=-0.4
    # rsi rank=(40-40)/(68-40)=0；macd rank=0；mean=0
    # at_high → -(1-0) = -1.0
    rows = []
    for index in range(19):
        rows.append(
            {
                "trade_date": _iso(index),
                "close_qfq": 100.0 + index,
                "high_qfq": 101.0 + index,
                "low_qfq": 99.0 + index,
                "rsi_qfq_12": 50.0 + index,
                "macd_qfq": index * 0.1,
            }
        )
    rows.append(
        {
            "trade_date": _iso(19),
            "close_qfq": 130.0,
            "high_qfq": 131.0,
            "low_qfq": 129.0,
            "rsi_qfq_12": 40.0,
            "macd_qfq": -0.4,
        }
    )
    assert price_mom_div(rows) == -1.0


def test_price_mom_div_no_divergence_is_zero():
    # 末根 close=20，窗口 high=28、low=10，非极值 → 合法 0
    rows = []
    for index in range(19):
        rows.append(
            {
                "trade_date": _iso(index),
                "close_qfq": 10.0 + index,
                "high_qfq": 11.0 + index,
                "low_qfq": 9.0 + index,
                "rsi_qfq_12": 40.0 + index,
                "macd_qfq": index * 0.1,
            }
        )
    rows.append(
        {
            "trade_date": _iso(19),
            "close_qfq": 20.0,
            "high_qfq": 21.0,
            "low_qfq": 19.0,
            "rsi_qfq_12": 50.0,
            "macd_qfq": 0.2,
        }
    )
    assert price_mom_div(rows) == 0.0


def test_price_mom_div_flat_price_is_none():
    rows = [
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
    assert price_mom_div(rows) is None


def test_price_mom_div_insufficient_is_none():
    rows = [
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
    assert price_mom_div(rows) is None


def test_price_mom_div_missing_osc_is_none():
    rows = [
        {
            "trade_date": _iso(i),
            "close_qfq": 10.0 + i,
            "high_qfq": 11.0 + i,
            "low_qfq": 9.0 + i,
        }
        for i in range(25)
    ]
    assert price_mom_div(rows) is None


def test_price_mom_div_exactly_20_boundary():
    rows = [
        {
            "trade_date": _iso(i),
            "close_qfq": 10.0 + i,
            "high_qfq": 11.0 + i,
            "low_qfq": 9.0 + i,
            "rsi_qfq_12": 30.0 + i,
            "macd_qfq": i * 0.1,
        }
        for i in range(19)
    ]
    rows.append(
        {
            "trade_date": _iso(19),
            "close_qfq": 50.0,
            "high_qfq": 51.0,
            "low_qfq": 49.0,
            "rsi_qfq_12": 20.0,
            "macd_qfq": -1.0,
        }
    )
    # 末根创价新高，osc 处窗口最低 → rank=0 → -(1-0)=-1
    assert price_mom_div(rows) == -1.0


# ---------------------------------------------------------------------------
# price_vol_div
# ---------------------------------------------------------------------------


def test_price_vol_div_top_unconfirmed_volume():
    # 推导：前 19 根 close=20..38，vol=1000..1018，obv=100..118，vr=80..98
    # 末根 close=50（独一最高），vol=100，obv=90，vr=70（三者都是窗口最低）
    # 各 rank=0，mean=0，at_high → -1.0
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
    assert price_vol_div(rows) == -1.0
    assert compute_window_factor("price_vol_div", rows) == -1.0


def test_price_vol_div_bottom_expected():
    # 价格新低、量能处窗口最高 → rank=1 → +1.0
    rows = []
    for index in range(19):
        rows.append(
            {
                "trade_date": _iso(index),
                "close_qfq": 50.0 - index,
                "high_qfq": 51.0 - index,
                "low_qfq": 49.0 - index,
                "vol": 100.0 + index,
                "obv_qfq": 100.0 + index,
                "vr_qfq": 80.0 + index,
            }
        )
    rows.append(
        {
            "trade_date": _iso(19),
            "close_qfq": 10.0,
            "high_qfq": 11.0,
            "low_qfq": 9.0,
            "vol": 500.0,
            "obv_qfq": 200.0,
            "vr_qfq": 120.0,
        }
    )
    assert price_vol_div(rows) == 1.0


def test_price_vol_div_no_divergence_is_zero():
    rows = []
    for index in range(19):
        rows.append(
            {
                "trade_date": _iso(index),
                "close_qfq": 10.0 + index,
                "high_qfq": 11.0 + index,
                "low_qfq": 9.0 + index,
                "vol": 1000.0 + index,
                "obv_qfq": 100.0 + index,
                "vr_qfq": 80.0 + index,
            }
        )
    rows.append(
        {
            "trade_date": _iso(19),
            "close_qfq": 20.0,
            "high_qfq": 21.0,
            "low_qfq": 19.0,
            "vol": 1010.0,
            "obv_qfq": 110.0,
            "vr_qfq": 90.0,
        }
    )
    assert price_vol_div(rows) == 0.0


def test_price_vol_div_halt_vol_zero_not_filled():
    # 19 根有效 + 1 根 vol=0（停牌）+ 1 根有效 = 有效点 20，停牌日不进窗
    # 若把停牌当 vol=0 填进窗，末根不一定是独一最高。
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
            "close_qfq": 40.0,
            "high_qfq": 41.0,
            "low_qfq": 39.0,
            "vol": 0.0,
            "obv_qfq": 90.0,
            "vr_qfq": 70.0,
        }
    )
    rows.append(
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
    assert price_vol_div(rows) == -1.0


def test_price_vol_div_halt_reduces_valid_count_to_missing():
    # 19 根有效 + 1 根 vol=0 → 有效点 19 < 20 → None（不把停牌填成 0 量参与）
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
            "vol": 0.0,
            "obv_qfq": 90.0,
            "vr_qfq": 70.0,
        }
    )
    assert price_vol_div(rows) is None


def test_price_vol_div_missing_volume_fields_is_none():
    rows = [
        {
            "trade_date": _iso(i),
            "close_qfq": 10.0 + i,
            "high_qfq": 11.0 + i,
            "low_qfq": 9.0 + i,
        }
        for i in range(25)
    ]
    assert price_vol_div(rows) is None


def test_price_vol_div_flat_is_none():
    rows = [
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
    assert price_vol_div(rows) is None


# ---------------------------------------------------------------------------
# macd_golden_cross_days
# ---------------------------------------------------------------------------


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


def test_macd_golden_cross_day_1():
    # 5 天 DIF<DEA，第 6 天 DIF>DEA → 上穿当日 +1
    pairs = [(-1.0, 0.0)] * 5 + [(1.0, 0.0)]
    assert macd_golden_cross_days(_macd_rows(pairs)) == 1.0


def test_macd_golden_cross_day_3():
    pairs = [(-1.0, 0.0)] * 5 + [(1.0, 0.0)] * 3
    assert macd_golden_cross_days(_macd_rows(pairs)) == 3.0


def test_macd_golden_cross_day_n():
    n = 7
    pairs = [(-1.0, 0.0)] * 5 + [(1.0, 0.0)] * n
    assert macd_golden_cross_days(_macd_rows(pairs)) == float(n)


def test_macd_death_cross_days():
    # 上穿 3 天后下穿：当日 -1，再 2 天 → -3
    pairs = [(-1.0, 0.0)] * 5 + [(1.0, 0.0)] * 3 + [(-1.0, 0.0)] * 3
    assert macd_golden_cross_days(_macd_rows(pairs)) == -3.0
    assert compute_window_factor("macd_golden_cross_days", _macd_rows(pairs)) == -3.0


def test_macd_death_cross_day_1():
    pairs = [(-1.0, 0.0)] * 5 + [(1.0, 0.0)] * 3 + [(-1.0, 0.0)]
    assert macd_golden_cross_days(_macd_rows(pairs)) == -1.0


def test_macd_never_crossed_is_none_not_zero():
    pairs = [(2.0, 1.0), (3.0, 1.0)]
    assert macd_golden_cross_days(_macd_rows(pairs)) is None


def test_macd_missing_dif_dea_is_none():
    rows = _ohlc(10, close=10.0)
    assert macd_golden_cross_days(rows) is None


def test_macd_accepts_factor_pro_dif_aliases():
    rows = [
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
    assert macd_golden_cross_days(rows) == 1.0


def test_macd_clips_cross_history_to_320():
    # 第 0 根下方、第 1 根上穿，其后一直上方，总共 400 根。
    # 截到末 320 后全部 DIF>DEA，窗内从未交叉 → None（不是 +399）
    pairs = [(-1.0, 0.0)] + [(1.0, 0.0)] * 399
    assert len(pairs) == 400
    assert macd_golden_cross_days(_macd_rows(pairs)) is None


def test_macd_cross_survives_when_inside_320():
    # 末 320 内第 1 根下方、其后上方 → 上穿后第 319 天
    pairs = [(-1.0, 0.0)] + [(1.0, 0.0)] * 319
    assert len(pairs) == 320
    assert macd_golden_cross_days(_macd_rows(pairs)) == 319.0
