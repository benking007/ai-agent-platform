#!/usr/bin/env python3
"""Stage-5 portfolio rules: frozen A/C/D/E overlays, no parameter search."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
COST = 0.0005
C_MEDIAN = -1.49
PREM_ROLL = 250
PREM_MIN = 60
PREM_CROWDED = 0.80
R5_STREAK = 5
PERIODS = (
    ("全期", None, None),
    ("2013-2021", "2013-01-01", "2021-12-31"),
    ("2022-2026", "2022-01-01", "2026-12-31"),
)
RULE_ORDER = ("R1", "R2", "R3", "R3b", "R4", "R5", "买入持有")


def load_module(name):
    path = Path(__file__).with_name(f"{name}.py")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CN = load_module("validate_cn_factors")
MACRO = load_module("validate_macro")

DEFINITIONS = """# 黄金因子研究：阶段 5 组合规则回测（A+C 路线，不调参）

## 先验定义与判定口径（代码固定，全部引用阶段 3/4 已公布数字，不按结果调参）

- 只读取阶段 1 主表 `data/clean/panel.csv` 与阶段 4 已有 raw（`xauusd.csv` / `tips_10y.csv` / `dxy_ice.csv`）。不联网、不写库、不改阶段 1–4 脚本。A/C/D 构造从 `validate_cn_factors.py` 原样载入；E regime 从 `validate_macro.py` 原样载入。
- 主索引是 518880 行情日期。价格一律用 `etf_daily_close`。份额 H 用 `etf_share_size_total_share`。研究日因子 K=`share.shift(1)`。**凡用净值算收益率只使用 `etf_nav_adj_nav`**；溢价才用 `unit_nav`。
- 回测框架写死：单一资金；信号收盘确认后 T+1 生效（当日收益不计入新仓位）；单边 5bp，按 `|Δ仓位|` 计，`(1-0.0005)^|Δ|`；样本末强制平仓；现金收益 0。R1–R4 为空仓/全仓二态；仅 R5 允许一次性减半仓。
- 对照为**同一评估窗**的买入持有（窗口首日收盘买入、末日收盘卖出，同样双边 5bp）。分期固定为全期 / 2013-2021 / 2022-2026。全期起点 = A 预热完成日（与阶段 3 A 资金曲线同一日），不另切上市日数。
- 预热、滚动窗、分位阈值一律 `shift(1)`，当前值不入阈值窗。禁止静默删日历行。数字全部由本脚本实跑。发现的任何「更好参数」只进附注，不进主结果。

### 规则（5+1 对照，逐条独立回测）

- **R1（基线）**：A 上穿（K 的 MA20 上穿此前 60 日 M 上沿，口径同阶段 3）→ T+1 开满仓；A 下穿 → T+1 平仓。不叠仓。应复现阶段 3 A 扣费净值。
- **R2（R1 + D 拥挤过滤）**：上穿日若可交易溢价 `close/unit_nav.shift(1)−1` 相对此前 250 日（至少 60）的分位 >80%，该次不开仓。分位未就绪则不过滤。其余同 R1。
- **R3（R1 + E regime）**：仅当信号日 as-of regime = 脱锚/央行主导时开仓。regime 口径同阶段 4：XAUUSD 的 120 日 `beta_ir` 在此前 250 个有效日（至少 120）的分位，阈值 shift(1)，`q>0.70`。其余同 R1。
- **R3b（对照，非候选）**：仅当信号日 regime = 利率主导（`q<0.30`）时开仓。用于证明 R3 是方向性条件而非事后择优；不把它当作可推广规则。
- **R4（C 承接入场，独立对照）**：不用 A 上穿。在阶段 3 同口径「回撤 ≥10%」的活跃下跌段内，底部质量**首次**达标则 T+1 开仓，A 下穿平仓。底部质量写死 = 段内实时留存率（`(H_t/H_前高−1)/(P_t/P_前高−1)`，H 不滞后，与阶段 3 C 归因相同）**低于境内中位数 −1.49**，**或** 段内份额对前高以来严格创新高 **且** 收盘高于此前 20 日最低收盘。−1.49 是阶段 3 已完成 12 段中位 −1.4881 的公布取整，不是新估参数。
- **R5（R1 + D 减仓）**：R1 开平。持仓期间可交易溢价分位 >80% **连续 5 个交易日**则一次性减至半仓，不自动回补；下穿或样本末仍全平。减仓按半边 5bp。

### 指标

每条规则、每个分期：扣费净值终值、自然年 CAGR、最大回撤、完整往返笔数、持仓日占比（有效仓位>0 的日数占比）、同期买入持有扣费终值/年化/回撤。主比较用扣费口径。
"""


def fmt(value):
    return CN.fmt(value)


def table(rows, columns=None):
    return CN.table(rows, columns)


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_regime(p):
    xau, xau_path = MACRO.read_csv("xauusd.csv")
    xau["price"] = MACRO.to_num(xau, "bid_close")
    tips, tips_path = MACRO.read_csv("tips_10y.csv")
    tips["y10"] = MACRO.to_num(tips, "y10")
    dxy, dxy_path = MACRO.read_csv("dxy_ice.csv")
    dxy["dxy"] = MACRO.to_num(dxy, "dxy")
    xau_b = MACRO.build_beta_frame(xau.date, xau.price, tips, dxy)
    regime = pd.Series(MACRO.map_regime(p.date, xau_b), index=p.index)
    files = [
        {
            "文件": "xauusd.csv",
            "行数": len(xau),
            "起点": xau.date.iloc[0].strftime("%Y-%m-%d"),
            "终点": xau.date.iloc[-1].strftime("%Y-%m-%d"),
            "SHA256": sha256(xau_path),
        },
        {
            "文件": "tips_10y.csv",
            "行数": len(tips),
            "起点": tips.date.iloc[0].strftime("%Y-%m-%d"),
            "终点": tips.date.iloc[-1].strftime("%Y-%m-%d"),
            "SHA256": sha256(tips_path),
        },
        {
            "文件": "dxy_ice.csv",
            "行数": len(dxy),
            "起点": dxy.date.iloc[0].strftime("%Y-%m-%d"),
            "终点": dxy.date.iloc[-1].strftime("%Y-%m-%d"),
            "SHA256": sha256(dxy_path),
        },
    ]
    return regime, xau_b, files


def premium_percentile(tradeable):
    past = tradeable.shift(1)
    out = pd.Series(np.nan, index=tradeable.index)
    values = tradeable.to_numpy(dtype=float)
    hist = past.to_numpy(dtype=float)
    for i, current in enumerate(values):
        if not np.isfinite(current):
            continue
        window = hist[max(0, i - PREM_ROLL + 1) : i + 1]
        window = window[np.isfinite(window)]
        if len(window) < PREM_MIN:
            continue
        out.iloc[i] = float((window < current).sum()) / float(len(window))
    return out


def crowded_flag(tradeable):
    pct = premium_percentile(tradeable)
    return pct.gt(PREM_CROWDED), pct


def r4_quality_entries(p):
    price = np.asarray(p.price, dtype=float)
    share = np.asarray(p.share, dtype=float)
    n = len(p)
    peak = 0
    active = False
    trough = 0
    fired = False
    entries = np.zeros(n, dtype=bool)
    details = []
    for i in range(1, n):
        if not np.isfinite(price[i]):
            continue
        if not active:
            if np.isfinite(price[peak]) and price[i] > price[peak]:
                peak = i
            if np.isfinite(price[peak]) and price[i] / price[peak] - 1 <= -0.10:
                active = True
                trough = i
                fired = False
        if not active:
            continue
        if price[i] < price[trough]:
            trough = i
        if not fired:
            pr = price[i] / price[peak] - 1
            hr = (
                share[i] / share[peak] - 1
                if np.isfinite(share[i])
                and np.isfinite(share[peak])
                and share[peak] > 0
                else np.nan
            )
            ratio = hr / pr if np.isfinite(hr) and pr != 0 else np.nan
            prior_share = share[peak:i]
            prior_share = prior_share[np.isfinite(prior_share)]
            share_high = (
                np.isfinite(share[i])
                and len(prior_share) > 0
                and share[i] > prior_share.max()
            )
            prior_px = price[max(0, i - 20) : i]
            prior_px = prior_px[np.isfinite(prior_px)]
            not_low = len(prior_px) > 0 and price[i] > prior_px.min()
            by_ratio = bool(np.isfinite(ratio) and ratio < C_MEDIAN)
            by_share = bool(share_high and not_low)
            if by_ratio or by_share:
                entries[i] = True
                fired = True
                details.append(
                    {
                        "信号日": CN.date_at(p, i),
                        "前高日": CN.date_at(p, peak),
                        "段内留存率": ratio,
                        "低于-1.49": "是" if by_ratio else "否",
                        "段内份额新高": "是" if share_high else "否",
                        "收盘20日不新低": "是" if not_low else "否",
                        "触发支路": (
                            "留存率"
                            if by_ratio and not by_share
                            else "份额新高+不新低"
                            if by_share and not by_ratio
                            else "两支路同时"
                        ),
                    }
                )
        recovered = price[i] >= 0.97 * price[peak]
        window = price[max(0, i - 20) : i]
        window = window[np.isfinite(window)]
        new_high = len(window) > 0 and price[i] > window.max()
        if i > trough and (recovered or new_high):
            peak, trough, active, fired = i, i, False, False
    return pd.Series(entries, index=p.index), details


def positions_binary(n, start, open_signal, close_signal):
    pos = np.zeros(n)
    turnover = np.zeros(n)
    opened = None
    trades = []
    skipped = 0
    for i in range(start, n):
        want_open = (
            bool(open_signal.iloc[i])
            if hasattr(open_signal, "iloc")
            else bool(open_signal[i])
        )
        want_close = (
            bool(close_signal.iloc[i])
            if hasattr(close_signal, "iloc")
            else bool(close_signal[i])
        )
        if opened is None and want_open and i < n - 1:
            opened = i
            turnover[i] += 1
            pos[i] = 1
        elif opened is not None and (want_close or i == n - 1):
            trades.append((opened, i, i == n - 1 and not want_close))
            opened = None
            turnover[i] += 1
            pos[i] = 0
        else:
            pos[i] = 0 if opened is None else 1
            if opened is None and want_open and i == n - 1:
                skipped += 1
    return pos, turnover, trades, skipped


def positions_r5(n, start, open_signal, close_signal, crowded):
    pos = np.zeros(n)
    turnover = np.zeros(n)
    opened = None
    reduced = False
    streak = 0
    trades = []
    reductions = []
    holding = 0.0
    for i in range(start, n):
        want_open = bool(open_signal.iloc[i])
        want_close = bool(close_signal.iloc[i])
        is_crowd = bool(crowded.iloc[i]) if pd.notna(crowded.iloc[i]) else False
        if holding > 0:
            streak = streak + 1 if is_crowd else 0
        else:
            streak = 0
        if holding == 0 and want_open and i < n - 1:
            opened = i
            holding = 1.0
            reduced = False
            streak = 1 if is_crowd else 0
            turnover[i] += 1
        elif holding > 0 and (want_close or i == n - 1):
            trades.append((opened, i, i == n - 1 and not want_close, reduced))
            turnover[i] += holding
            opened = None
            holding = 0.0
            reduced = False
            streak = 0
        elif holding == 1.0 and not reduced and streak >= R5_STREAK:
            holding = 0.5
            reduced = True
            turnover[i] += 0.5
            reductions.append(i)
        pos[i] = holding
    return pos, turnover, trades, reductions


def account(p, start, pos, turnover, trades, extra=None):
    n = len(p)
    lagpos = np.roll(pos, 1)
    lagpos[0] = 0.0
    ret = p.ret.fillna(0).to_numpy()
    gross_factors = 1 + ret * lagpos
    net_factors = gross_factors * np.power(1 - COST, turnover)
    trade_rows = []
    for item in trades:
        opened, ended = item[0], item[1]
        forced = item[2]
        reduced = item[3] if len(item) > 3 else False
        trade_rows.append(
            {
                "开仓信号日": CN.date_at(p, opened),
                "退出日": CN.date_at(p, ended),
                "持有日数": ended - opened,
                "末日强平": "是" if forced else "否",
                "曾减半仓": "是" if reduced else "否",
                "开仓价": float(p.price.iloc[opened]),
                "平仓价": float(p.price.iloc[ended]),
            }
        )
    payload = {
        "pos": pos,
        "lagpos": lagpos,
        "turnover": turnover,
        "gross_factors": gross_factors,
        "net_factors": net_factors,
        "trades": trade_rows,
        "start": start,
        "n": n,
    }
    if extra:
        payload.update(extra)
    return payload


def window_bounds(p, start, lo, hi):
    left = start
    right = len(p) - 1
    if lo is not None:
        stamp = pd.Timestamp(lo)
        hits = p.index[(p.date >= stamp) & (p.index >= start)]
        if len(hits) == 0:
            return None
        left = int(hits[0])
    if hi is not None:
        stamp = pd.Timestamp(hi)
        hits = p.index[(p.date <= stamp) & (p.index >= start)]
        if len(hits) == 0:
            return None
        right = int(hits[-1])
    if right < left:
        return None
    return left, right


def curve_metrics(p, factors, left, right, exposure, trade_count, name):
    years = (p.date.iloc[right] - p.date.iloc[left]).days / 365.25
    curve = np.cumprod(factors[left : right + 1])
    values = np.concatenate([[1.0], curve])
    final = float(values[-1])
    cagr = float(final ** (1 / years) - 1) if years > 0 and final > 0 else np.nan
    drawdown = float((1 - values / np.maximum.accumulate(values)).max())
    return {
        "规则": name,
        "分期": None,
        "终值": final,
        "年化": cagr,
        "最大回撤": drawdown,
        "交易次数": trade_count,
        "持仓日占比": exposure,
        "样本日数": right - left + 1,
        "起点": CN.date_at(p, left),
        "终点": CN.date_at(p, right),
        "自然年": years,
    }


def buy_hold(p, left, right):
    n = len(p)
    factors = np.ones(n)
    if right > left:
        rets = p.ret.fillna(0).to_numpy()
        factors[left + 1 : right + 1] = 1 + rets[left + 1 : right + 1]
    factors[left] *= 1 - COST
    factors[right] *= 1 - COST
    return factors


def period_slice(p, run, lo, hi, name):
    bounds = window_bounds(p, run["start"], lo, hi)
    if bounds is None:
        return {
            "规则": name,
            "分期": None,
            "终值": np.nan,
            "年化": np.nan,
            "最大回撤": np.nan,
            "交易次数": 0,
            "持仓日占比": np.nan,
            "样本日数": 0,
            "起点": "—",
            "终点": "—",
            "自然年": np.nan,
            "样本不足": "是",
        }, {
            "规则": "买入持有",
            "分期": None,
            "终值": np.nan,
            "年化": np.nan,
            "最大回撤": np.nan,
            "交易次数": 0,
            "持仓日占比": 1.0,
            "样本日数": 0,
            "起点": "—",
            "终点": "—",
            "自然年": np.nan,
            "样本不足": "是",
        }
    left, right = bounds
    if right > left:
        exposure = float((run["lagpos"][left + 1 : right + 1] > 0).mean())
    else:
        exposure = 0.0
    lo_ts = p.date.iloc[left]
    hi_ts = p.date.iloc[right]
    count = 0
    for row in run["trades"]:
        opened = pd.Timestamp(row["开仓信号日"])
        if lo_ts <= opened <= hi_ts:
            count += 1
    rule = curve_metrics(p, run["net_factors"], left, right, exposure, count, name)
    thin = count < 3 or rule["样本日数"] < 60
    rule["样本不足"] = "是" if thin else "否"
    bh_factors = buy_hold(p, left, right)
    hold = curve_metrics(p, bh_factors, left, right, 1.0, 1, "买入持有")
    hold["样本不足"] = "否"
    return rule, hold


def build_rules(p, a0, regime):
    up, down = CN.a_signals(p.known)
    _research, tradeable = CN.premium_series(p)
    crowded, prem_pct = crowded_flag(tradeable)
    r4_open, r4_detail = r4_quality_entries(p)
    open_r2 = up & ~crowded.fillna(False)
    open_r3 = up & regime.eq("脱锚/央行主导")
    open_r3b = up & regime.eq("利率主导")
    specs = {}

    def pack(name, pos, turnover, trades, extra):
        specs[name] = account(p, a0, pos, turnover, trades, extra)

    pos, turn, trades, _ = positions_binary(len(p), a0, up, down)
    pack("R1", pos, turn, trades, {"skipped": 0, "reductions": []})
    pos, turn, trades, _skipped = positions_binary(len(p), a0, open_r2, down)
    pack(
        "R2",
        pos,
        turn,
        trades,
        {
            "skipped": int((up & crowded.fillna(False) & (p.index >= a0)).sum()),
            "reductions": [],
        },
    )
    pos, turn, trades, _ = positions_binary(len(p), a0, open_r3, down)
    pack("R3", pos, turn, trades, {"skipped": 0, "reductions": []})
    pos, turn, trades, _ = positions_binary(len(p), a0, open_r3b, down)
    pack("R3b", pos, turn, trades, {"skipped": 0, "reductions": []})
    pos, turn, trades, _ = positions_binary(len(p), a0, r4_open, down)
    pack(
        "R4",
        pos,
        turn,
        trades,
        {"skipped": 0, "reductions": [], "r4_detail": r4_detail},
    )
    pos, turn, trades, reductions = positions_r5(len(p), a0, up, down, crowded)
    pack("R5", pos, turn, trades, {"skipped": 0, "reductions": reductions})
    return {
        "up": up,
        "down": down,
        "tradeable": tradeable,
        "crowded": crowded,
        "prem_pct": prem_pct,
        "r4_open": r4_open,
        "r4_detail": r4_detail,
        "regime": regime,
        "runs": specs,
    }


def evaluate(p, bundle):
    rows = []
    holds = {}
    by_rule = {name: {} for name in RULE_ORDER}
    for period, lo, hi in PERIODS:
        hold_row = None
        for name in ("R1", "R2", "R3", "R3b", "R4", "R5"):
            rule, hold = period_slice(p, bundle["runs"][name], lo, hi, name)
            rule["分期"] = period
            hold["分期"] = period
            rows.append(rule)
            by_rule[name][period] = rule
            hold_row = hold
        holds[period] = hold_row
        by_rule["买入持有"][period] = hold_row
        rows.append(hold_row)
    return rows, by_rule, holds


def compare_text(by_rule):
    r1 = by_rule["R1"]["全期"]["终值"]
    bh = by_rule["买入持有"]["全期"]["终值"]
    beat_r1 = []
    beat_bh = []
    for name in ("R2", "R3", "R3b", "R4", "R5"):
        value = by_rule[name]["全期"]["终值"]
        if pd.notna(value) and pd.notna(r1) and value > r1:
            beat_r1.append(f"{name}（全期终值 {fmt(value)} > R1 {fmt(r1)}）")
        if pd.notna(value) and pd.notna(bh) and value > bh:
            beat_bh.append(f"{name}（全期终值 {fmt(value)} > 持有 {fmt(bh)}）")
    if pd.notna(r1) and pd.notna(bh) and r1 > bh:
        beat_bh.append(f"R1（全期终值 {fmt(r1)} > 持有 {fmt(bh)}）")
    return beat_r1, beat_bh, r1, bh


def pct(value):
    if value is None or pd.isna(value):
        return np.nan
    return float(value) * 100


def master_table(by_rule):
    rows = []
    for name in RULE_ORDER:
        row = {"规则": name}
        for period, _lo, _hi in PERIODS:
            item = by_rule[name][period]
            prefix = period
            row[f"{prefix}终值"] = item["终值"]
            row[f"{prefix}年化%"] = pct(item["年化"])
            row[f"{prefix}最大回撤%"] = pct(item["最大回撤"])
            row[f"{prefix}交易次数"] = item["交易次数"]
        rows.append(row)
    return rows


def rule_detail_table(by_rule, holds, name):
    rows = []
    for period, _lo, _hi in PERIODS:
        item = by_rule[name][period]
        hold = holds[period]
        rows.append(
            {
                "分期": period,
                "起点": item["起点"],
                "终点": item["终点"],
                "规则终值": item["终值"],
                "规则年化%": pct(item["年化"]),
                "规则最大回撤%": pct(item["最大回撤"]),
                "交易次数": item["交易次数"],
                "持仓日占比%": pct(item["持仓日占比"]),
                "持有终值": hold["终值"],
                "持有年化%": pct(hold["年化"]),
                "持有最大回撤%": pct(hold["最大回撤"]),
                "终值−持有": (
                    item["终值"] - hold["终值"]
                    if pd.notna(item["终值"]) and pd.notna(hold["终值"])
                    else np.nan
                ),
                "样本不足": item["样本不足"],
            }
        )
    return rows


def annual_rows(p, run, start):
    dates = p.date.iloc[start:].to_numpy()
    curve = np.cumprod(run["net_factors"][start:])
    frame = pd.DataFrame({"date": dates, "nav": curve})
    rows = []
    prev = 1.0
    for year, group in frame.groupby(frame.date.dt.year):
        value = float(group.nav.iloc[-1])
        rows.append(
            {
                "年": int(year),
                "年末净值": value,
                "年内收益%": (value / prev - 1) * 100,
            }
        )
        prev = value
    return rows


def self_test(p, a0, bundle, by_rule):
    cn_msg = CN.self_test()
    up, down = bundle["up"], bundle["down"]
    ref_metrics, ref_trades, _ = CN.strategy(p, up, down, a0)
    r1_final = by_rule["R1"]["全期"]["终值"]
    np.testing.assert_allclose(r1_final, ref_metrics[1]["终值（初值1）"], rtol=1e-12)
    assert by_rule["R1"]["全期"]["交易次数"] == len(ref_trades) == 15
    np.testing.assert_allclose(r1_final, 2.2722, atol=5e-5)
    events = list(p.index[up & (p.index >= a0)])
    fwd60 = CN.forward(p.price, 60)
    complete = int(fwd60.iloc[events].notna().sum())
    assert complete == 36
    assert len(events) in (36, 37)
    segs = CN.drawdown_segments(p.price, start=0)
    done = [row for row in segs if row[2] is not None]
    assert len(done) == 12
    ratios = []
    for peak, trough, _end in done:
        pr = p.price.iloc[trough] / p.price.iloc[peak] - 1
        hr = p.share.iloc[trough] / p.share.iloc[peak] - 1
        ratios.append(hr / pr)
    median = float(pd.Series(ratios).median())
    np.testing.assert_allclose(median, -1.4881, atol=5e-4)
    assert bundle["regime"].isin(["利率主导", "混合", "脱锚/央行主导", "未就绪"]).all()
    toy = pd.DataFrame(
        {"date": pd.date_range("2013-07-29", periods=255), "price": np.ones(255) * 100}
    )
    toy.loc[251:, "price"] = [110, 121, 130, 140]
    toy["ret"] = toy.price.pct_change(fill_method=None)
    up_t = pd.Series(False, index=toy.index)
    down_t = pd.Series(False, index=toy.index)
    up_t.iloc[250] = True
    down_t.iloc[252] = True
    pos, turn, trades, _ = positions_binary(len(toy), 80, up_t, down_t)
    acc = account(toy, 80, pos, turn, trades)
    np.testing.assert_allclose(
        np.prod(acc["net_factors"][80:]), 1.21 * (1 - COST) ** 2, rtol=1e-12
    )
    assert trades[0][1] - trades[0][0] == 2
    down_t.iloc[252] = False
    pos, turn, trades, _ = positions_binary(len(toy), 80, up_t, down_t)
    acc = account(toy, 80, pos, turn, trades)
    np.testing.assert_allclose(
        np.prod(acc["net_factors"][80:]), 1.4 * (1 - COST) ** 2, rtol=1e-12
    )
    assert trades[0][2] is True
    unit = pd.Series([1.0, 2.687, 2.70])
    adj = pd.Series([1.0, 1.014, 1.019])
    assert adj.pct_change(fill_method=None).notna().sum() == 2
    assert abs(unit.pct_change(fill_method=None).iloc[1]) > 1
    close = pd.Series([2.70, 2.71, 2.69])
    nav = pd.Series([2.70, 2.70, 2.70])
    research = close / nav - 1
    tradeable = close / nav.shift(1) - 1
    np.testing.assert_allclose(research.iloc[2], 2.69 / 2.70 - 1)
    np.testing.assert_allclose(tradeable.iloc[2], 2.69 / 2.70 - 1)
    series = pd.Series(np.linspace(-0.02, 0.05, 300))
    full = premium_percentile(series)
    prefix = premium_percentile(series.iloc[:220])
    pd.testing.assert_series_equal(full.iloc[:220], prefix)
    assert pd.isna(full.iloc[PREM_MIN - 1])
    half = pd.DataFrame(
        {
            "date": pd.date_range("2020-01-01", periods=12),
            "price": [100, 101, 102, 103, 104, 105, 106, 107, 108, 109, 110, 100],
        }
    )
    half["ret"] = half.price.pct_change(fill_method=None)
    up_h = pd.Series(False, index=half.index)
    down_h = pd.Series(False, index=half.index)
    crowd = pd.Series(True, index=half.index)
    up_h.iloc[0] = True
    down_h.iloc[10] = True
    pos, turn, trades, reductions = positions_r5(len(half), 0, up_h, down_h, crowd)
    assert reductions == [4]
    np.testing.assert_allclose(pos[4], 0.5)
    np.testing.assert_allclose(pos[9], 0.5)
    np.testing.assert_allclose(pos[10], 0.0)
    np.testing.assert_allclose(turn[0], 1.0)
    np.testing.assert_allclose(turn[4], 0.5)
    np.testing.assert_allclose(turn[10], 0.5)
    acc = account(half, 0, pos, turn, trades)
    np.testing.assert_allclose(acc["lagpos"][1], 1.0)
    np.testing.assert_allclose(acc["lagpos"][5], 0.5)
    r1_run = bundle["runs"]["R1"]
    if r1_run["trades"]:
        binary_nav = float(np.prod(r1_run["net_factors"][a0:]))
        recon = 1.0
        opened = None
        for i in range(a0, len(p)):
            if r1_run["turnover"][i] == 1 and r1_run["pos"][i] == 1 and opened is None:
                opened = i
            elif (
                opened is not None
                and r1_run["pos"][i] == 0
                and r1_run["turnover"][i] == 1
            ):
                recon *= (1 + p.price.iloc[i] / p.price.iloc[opened] - 1) * (
                    1 - COST
                ) ** 2
                opened = None
        np.testing.assert_allclose(binary_nav, recon, rtol=1e-12)
    r2_open = int(
        (bundle["up"] & ~bundle["crowded"].fillna(False) & (p.index >= a0)).sum()
    )
    r1_open = int((bundle["up"] & (p.index >= a0)).sum())
    assert r2_open <= r1_open
    assert by_rule["R3b"]["全期"]["交易次数"] >= 0
    return (
        cn_msg + " 另通过：R1 与阶段 3 `strategy` 终值/15 笔一致（扣费终值 2.2722）、"
        "A 完整 60 日事件=36、C 已完成段=12 且中位≈-1.4881、"
        "regime 标签闭合、溢价分位前缀不变、T+1/末日强平、R5 半仓一次性减仓、"
        "adj_nav 与 unit_nav 收益不可互换、R1 净值与往返净收益连乘核对。"
    )


def write_report(p, a0, audit, info, macro_files, bundle, rows, by_rule, holds, checks):
    beat_r1, beat_bh, r1, bh = compare_text(by_rule)
    master = master_table(by_rule)
    up_n = int((bundle["up"] & (p.index >= a0)).sum())
    down_n = int((bundle["down"] & (p.index >= a0)).sum())
    r4_n = int((bundle["r4_open"] & (p.index >= a0)).sum())
    crowd_up = int(
        (bundle["up"] & bundle["crowded"].fillna(False) & (p.index >= a0)).sum()
    )
    regime_up = (
        pd.DataFrame({"up": bundle["up"], "regime": bundle["regime"]})
        .loc[p.index >= a0]
        .query("up == True")
        .regime.value_counts()
    )
    regime_rows = [
        {"信号日regime": key, "上穿次数": int(value)}
        for key, value in regime_up.items()
    ]
    if not regime_rows:
        regime_rows = [{"信号日regime": "—", "上穿次数": 0}]
    text = DEFINITIONS
    text += "\n## 数据审计\n\n" + table(audit) + "\n" + table(info)
    text += "\n### 阶段 4 宏观输入（仅 E regime）\n\n" + table(macro_files)
    text += (
        f"\n软件：Python {sys.version.split()[0]}；pandas {pd.__version__}；"
        f"NumPy {np.__version__}。\n"
    )
    text += (
        f"\n脚本 SHA256：{hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}。\n"
    )
    text += (
        f"\nA 预热完成后上穿 {up_n}、下穿 {down_n}；"
        f"上穿日拥挤（溢价分位>80%）{crowd_up} 次；"
        f"R4 底部质量信号（全样本）{len(bundle['r4_detail'])} 次，"
        f"其中预热后 {r4_n} 次。\n"
    )
    text += "\n### 上穿事件的信号日 regime\n\n" + table(regime_rows)
    text += "\n## 规则对照总表（扣费）\n\n" + table(master)
    text += (
        "\n终值为倍数（初值 1）；年化与最大回撤为百分数。"
        "交易次数=该分期开仓的完整往返笔数。买入持有每个分期独立进出一次。\n"
    )
    for name, title in (
        ("R1", "R1 基线（A 上穿开、下穿平）"),
        ("R2", "R2（R1 + D 拥挤过滤）"),
        ("R3", "R3（R1 + 仅央行主导开仓）"),
        ("R3b", "R3b（对照：仅利率主导开仓）"),
        ("R4", "R4（C 承接入场，下穿平仓）"),
        ("R5", "R5（R1 + 拥挤连续 5 日减半仓）"),
    ):
        text += f"\n## {title}\n\n" + table(rule_detail_table(by_rule, holds, name))
        text += "\n### 交易明细\n\n" + table(bundle["runs"][name]["trades"])
        if name == "R1":
            text += "\n### 年度净值（R1 扣费）\n\n" + table(
                annual_rows(p, bundle["runs"]["R1"], a0)
            )
        if name == "R4":
            text += (
                "\n### R4 底部质量首次达标日（阶段 3 C 中位 −1.49 的直接应用）\n\n"
                + table(bundle["r4_detail"])
            )
        if name == "R5":
            red = [
                {"减仓信号日": CN.date_at(p, i)}
                for i in bundle["runs"]["R5"]["reductions"]
            ]
            text += "\n### R5 减半仓日期\n\n" + (
                table(red) if red else "（无减半仓触发）\n"
            )
    text += "\n## 结论\n\n"
    late_r1 = by_rule["R1"]["2022-2026"]["终值"]
    late_r3 = by_rule["R3"]["2022-2026"]["终值"]
    if beat_r1:
        text += (
            "1. **扣费后全期终值高于 R1 的规则**："
            + "；".join(beat_r1)
            + "。这只是终值排序，不是显著性结论。\n"
        )
    else:
        extra = ""
        if pd.notna(late_r3) and pd.notna(late_r1) and late_r3 > late_r1:
            extra = (
                f" 2022-2026 切片上 R3 终值 {fmt(late_r3)} 略高于 R1 {fmt(late_r1)}，"
                "只作为时代切片观察，不升格为「R3 优于 R1」。"
            )
        text += (
            "1. **扣费后全期没有任何一条规则的终值高于 R1**"
            f"（R1 终值 {fmt(r1)}）。过滤/减仓/C 承接均未在全期扣费终值上改进基线。"
            f"{extra}\n"
        )
    if beat_bh:
        text += (
            "2. **扣费后全期终值高于同期买入持有的规则**："
            + "；".join(beat_bh)
            + "。\n"
        )
    else:
        text += (
            "2. **扣费后全期没有任何一条规则（含 R1）的终值高于同期买入持有**"
            f"（持有终值 {fmt(bh)}，R1 终值 {fmt(r1)}）。"
            "阶段 3 已提示 A 事件效应≠择时净值优于持有，本回测确认该缺口仍在。\n"
        )
    early = by_rule["R1"]["2013-2021"]["终值"]
    late = by_rule["R1"]["2022-2026"]["终值"]
    early_bh = by_rule["买入持有"]["2013-2021"]["终值"]
    late_bh = by_rule["买入持有"]["2022-2026"]["终值"]
    text += (
        f"3. **时代依赖**：R1 在 2013-2021 终值 {fmt(early)}、对照持有 {fmt(early_bh)}；"
        f"2022-2026 终值 {fmt(late)}、对照持有 {fmt(late_bh)}。"
        "A 上穿在 2022 后更密，R3 的央行主导开仓与该年代重叠，不能把分期差解释成纯 regime 技能。\n"
    )
    r3 = by_rule["R3"]["全期"]["终值"]
    r3b = by_rule["R3b"]["全期"]["终值"]
    if pd.notna(r3) and pd.notna(r3b) and r3 > r3b:
        text += (
            f"4. **R3 对 R3b**：全期央行主导开仓终值 {fmt(r3)} 高于利率主导对照 {fmt(r3b)}，"
            "方向与阶段 4 描述一致，但仍与 2022-26 混叠，且两者都未证明优于买入持有。\n"
        )
    else:
        text += (
            f"4. **R3 对 R3b**：全期央行主导开仓终值 {fmt(r3)} 并不高于利率主导对照 {fmt(r3b)}，"
            "不能把「只做央行主导」写成已验证的增强。R3b 仅为方向对照，不是候选规则。\n"
        )
    r4 = by_rule["R4"]["全期"]
    text += (
        f"5. **R4**：全期终值 {fmt(r4['终值'])}、往返 {r4['交易次数']} 笔、"
        f"持仓日占比 {fmt(pct(r4['持仓日占比']))}%。"
        "入场次数受已完成/活跃下跌段数量约束（阶段 3 仅 12 段），样本薄，不作推广。\n"
    )
    text += "\n## 局限\n\n"
    text += (
        "- **趋势市偏差**：样本期 518880 长期上行，买入持有本身偏强；空仓期放弃的上行是规则相对持有落后的主因，不是「选股能力」。\n"
        "- **样本重叠**：A 上穿前瞻窗重叠，往返笔数不是独立样本；R2/R3/R5 与 R1 共用同一组上穿，差别来自过滤而非新信息集。\n"
        "- **无显著性检验**：终值/回撤差没有 bootstrap 或白噪声门槛，排序可被少数长持仓主导。\n"
        "- **R4 口径主观性**：−1.49 虽是阶段 3 中位的公布取整，但「份额新高 + 20 日不新低」是把 C 的段后观察改写成实时触发的一种直接译法，不是阶段 3 已回测过的交易规则；段内 H 用当日份额（19:00 入库），靠 T+1 成交补时点，仍不是同步成交。\n"
        "- **regime 与年代混叠**：阶段 4 已写明央行主导层与 2022-26 重叠。R3 更好看若集中在后半段，不能称为宏观状态已解释时代依赖。R3b 只排除「我们专挑了好看的那一层」这一条，不排除混叠。\n"
        "- 单一标的、无容量/冲击、无现金利率、无涨跌停/停牌执行；净值是 518880 收盘记账，不是实盘。\n"
        "- 本报告是历史描述，不能替代投资建议或交易指令。\n"
    )
    text += "\n## 未采纳的观察（不进主结果）\n\n"
    text += (
        "- 未扫描 MA 窗口、回撤阈值、溢价分位、连续日数或 regime 分位的替代值。"
        "若把 R3 改成「央行主导或混合」或把拥挤阈值从 80% 改到其他分位，即使看起来更好，也只是事后观察，本阶段不采纳、不重跑进主表。\n"
        "- R5 半仓后再遇上穿不回补是写死纪律；允许回补会改变终值，本阶段不试。\n"
    )
    text += "\n## 校验与风险\n\n" + checks + "\n"
    text += "\n报告不写运行时间戳；运行耗时由命令标准输出给出，以保证同输入同代码的报告字节幂等。\n"
    output = ROOT / "data/analysis/stage5_portfolio_report.md"
    output.parent.mkdir(parents=True, exist_ok=True)
    if not output.exists() or output.read_text() != text:
        temporary = output.with_suffix(".md.tmp")
        temporary.write_text(text)
        temporary.replace(output)
    return output, master, beat_r1, beat_bh


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="Run synthetic plus live accounting checks; write nothing",
    )
    args = parser.parse_args()
    started = time.perf_counter()
    p, audit, info, a0 = CN.read_inputs()
    regime, xau_b, macro_files = load_regime(p)
    bundle = build_rules(p, a0, regime)
    _rows, by_rule, holds = evaluate(p, bundle)
    checks = self_test(p, a0, bundle, by_rule)
    if args.self_test:
        print(checks)
        print(f"elapsed_seconds={time.perf_counter() - started:.3f}")
        return
    output, master, beat_r1, beat_bh = write_report(
        p, a0, audit, info, macro_files, bundle, _rows, by_rule, holds, checks
    )
    print(table(master))
    print(
        json.dumps(
            {
                "report": str(output),
                "sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
                "elapsed_seconds": round(time.perf_counter() - started, 3),
                "checks": checks,
                "beat_r1": beat_r1,
                "beat_bh": beat_bh,
                "r1_trades": by_rule["R1"]["全期"]["交易次数"],
                "c_median_frozen": C_MEDIAN,
                "regime_ready": int(bundle["regime"].ne("未就绪").sum()),
                "xau_regimes": xau_b.regime.value_counts().to_dict(),
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    run()
