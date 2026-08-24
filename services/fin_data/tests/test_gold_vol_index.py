"""伦敦金 GVZ 引擎单测：§5.4 / §7 数值示例 + realized vol + 空数据。"""
from __future__ import annotations

import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.gold_vol_index import (
    build_gold_vol_index,
    calculate_gvz,
    calculate_variance,
    calculate_variance_black76,
    interpolate_var30,
    realized_vol_30d,
    variance_from_sum,
)

# 文档 §7
T1 = 0.06849
R1 = 0.048
T2 = 0.14521
R2 = 0.0475
F_EX = 2502.35
K0_EX = 2500.0
SUM_EX = 0.000182
VAR1_EX = 0.0356
VAR2_EX = 0.0382
VAR30_EX = 0.0369
GVZ_EX = 19.21


def _delta_k(strikes: list[float], i: int) -> float:
    n = len(strikes)
    if i == 0:
        return strikes[1] - strikes[0]
    if i == n - 1:
        return strikes[-1] - strikes[-2]
    return 0.5 * (strikes[i + 1] - strikes[i - 1])


def _make_parity_chain(
    T: float,
    r: float,
    F: float,
    K0: float,
    target_var: float,
    k_lo: int = 2400,
    k_hi: int = 2600,
    dk: int = 5,
) -> list[dict]:
    """认购认沽平价锁定 F，均匀 Q 反推使 σ²≈target_var（ΔK=5，K=2400–2600）。"""
    strikes = [float(k) for k in range(k_lo, k_hi + 1, dk)]
    sum_w = sum(_delta_k(strikes, i) / (k * k) for i, k in enumerate(strikes))
    sum_target = (target_var + (1.0 / T) * (F / K0 - 1.0) ** 2) * T / (
        2.0 * math.exp(r * T)
    )
    q = sum_target / sum_w
    df = math.exp(-r * T)
    rows = []
    for k in strikes:
        parity = df * (F - k)
        if k < K0:
            put = q
            call = put + parity
        elif k > K0:
            call = q
            put = call - parity
        else:
            call = q + 0.5 * parity
            put = q - 0.5 * parity
        rows.append(
            {
                "strike": k,
                "call_bid": call,
                "call_ask": call,
                "put_bid": put,
                "put_ask": put,
            }
        )
    return rows


def test_variance_formula_components():
    """σ² 公式对 §7 中间量：sum=0.000182 代入得 ≈0.00532（与文中 0.0356 不一致，断言公式本身）。"""
    var = variance_from_sum(SUM_EX, T1, R1, F_EX, K0_EX)
    expected = (2.0 * math.exp(R1 * T1) / T1) * SUM_EX - (1.0 / T1) * (
        F_EX / K0_EX - 1.0
    ) ** 2
    assert abs(var - expected) < 1e-12
    assert abs(var - 0.00532) < 0.001


def test_interpolate_var30_and_gvz_scale():
    var30 = interpolate_var30(VAR1_EX, T1, VAR2_EX, T2)
    # 线性插值 ≈0.03606；文中 0.0369 为四舍五入
    assert abs(var30 - 0.03606) < 0.001
    assert abs(100.0 * math.sqrt(VAR30_EX) - GVZ_EX) < 0.01


def test_calculate_variance_example_var1():
    """合成链对齐 §7：F≈2502.35、K0=2500、σ1²≈0.0356 ±0.001。"""
    chain = _make_parity_chain(T1, R1, F_EX, K0_EX, VAR1_EX)
    out = calculate_variance(chain, T1, R1)
    assert out.get("error") is None
    assert abs(out["F"] - F_EX) < 0.05
    assert out["K0"] == K0_EX
    assert abs(out["variance"] - VAR1_EX) < 0.001


def test_calculate_gvz_two_month_example():
    chain1 = _make_parity_chain(T1, R1, F_EX, K0_EX, VAR1_EX)
    chain2 = _make_parity_chain(T2, R2, F_EX, K0_EX, VAR2_EX)
    out = calculate_gvz(
        "2024-08-20",
        {
            "expirations": [
                {"T": T1, "r": R1, "chain": chain1},
                {"T": T2, "r": R2, "chain": chain2},
            ]
        },
    )
    assert out.get("errors") in (None, [])
    assert abs(out["T1"] - T1) < 1e-8
    assert abs(out["T2"] - T2) < 1e-8
    assert abs(out["var1"] - VAR1_EX) < 0.001
    assert abs(out["var2"] - VAR2_EX) < 0.001
    assert abs(out["F1"] - F_EX) < 0.05
    assert out["K0"] == K0_EX
    expected_gvz = 100.0 * math.sqrt(interpolate_var30(out["var1"], T1, out["var2"], T2))
    assert abs(out["gvz"] - round(expected_gvz, 2)) < 0.02


def test_realized_vol_constant_1pct():
    prices = [100.0 * math.exp(0.01 * i) for i in range(31)]
    out = realized_vol_30d(prices, window=30, annual=252)
    expected = 0.01 * math.sqrt(252) * 100.0  # 1%·√252 ≈15.87
    assert out["error"] is None
    assert abs(out["realized_30d"] - expected) < 0.05
    assert abs(out["realized_30d"] - 15.87) < 0.05


def test_ewma_recurrence():
    prices = [100.0, 100.0 * math.exp(0.01), 100.0 * math.exp(0.03)]
    out = realized_vol_30d(prices, window=30, annual=252)
    var = 0.01 * 0.01
    var = 0.94 * var + 0.06 * (0.02 * 0.02)
    expected = round(100.0 * math.sqrt(252.0 * var), 2)
    assert out["ewma_30d"] == expected


def test_build_empty_and_single_row_errors():
    empty = build_gold_vol_index(prices=[])
    assert empty.get("errors")
    assert empty.get("gvz") is None
    assert empty.get("realized_30d") is None

    single = build_gold_vol_index(prices=[2000.0])
    assert single.get("errors")
    assert single.get("gvz") is None
    assert single.get("realized_30d") is None


def test_black76_smile_and_atm_parity():
    smile = calculate_variance_black76(
        2500.0,
        None,
        0.05,
        {"atm": 0.19, "rr25": 0.02, "bf25": 0.005, "strikes": [2400, 2500, 2600]},
        T1,
    )
    assert smile.get("error") is None
    assert abs(smile["sigma_25c"] - (0.19 + 0.005 + 0.01)) < 1e-12
    assert abs(smile["sigma_25p"] - (0.19 + 0.005 - 0.01)) < 1e-12
    assert smile["F"] > 0
    assert all(it["call_mid"] > 0 and it["put_mid"] > 0 for it in smile["items"])

    atm = calculate_variance_black76(
        2500.0, 2500.0, 0.05, {"atm": 0.20, "strikes": [2500]}, 0.10
    )
    row = atm["items"][0]
    assert abs(row["call_mid"] - row["put_mid"]) < 1e-9


def test_calculate_variance_klen_error():
    out = calculate_variance(
        [{"strike": 2500, "call_mid": 10, "put_mid": 8}],
        T1,
        R1,
    )
    assert out["variance"] is None
    assert out["error"] == "klen_lt_3"
