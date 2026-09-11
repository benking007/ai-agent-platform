#!/usr/bin/env python3
"""Reproducible stage-4 macro overlays; never writes a database."""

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
TROY_G = 31.1034768
BETA_W60 = 60
BETA_W120 = 120
REGIME_LOOKBACK = 250
REGIME_MIN = 120
REGIME_LO = 0.30
REGIME_HI = 0.70
F_ROLL = 250
F_MIN = 60
G_ROLL = 250
G_MIN = 60
H_WEEK_MIN = 26
OBS_MIN = 8
HORIZONS = (20, 60)

DEFINITIONS = """# 黄金因子研究：阶段 4 宏观增强（E/F/G/H）与 E 对 A/C 分层

## 先验定义与判定口径（代码固定，不按结果调参）

- 只读取阶段 1 主表 `data/clean/panel.csv`、阶段 1 已有 raw（`xauusd.csv` / `au9999.csv`）与阶段 4 `fetch_macro.py` 新 raw。不联网、不写库、不改阶段 1/2/3 脚本。A/C 切分函数从 `validate_cn_factors.py` 原样载入；自检要求完整 60 日上穿 = 36、已完成下跌段 = 12（与阶段 3 公布数一致；若样本末再出现截尾上穿，上穿总数可以多 1）。
- 主统计不做显著性检验。每组必须列出样本数。n<8 一律标「样本不足」，不作方向结论。短样本序列在数据审计中标「观察项」，不把短窗外推成长历史。
- 前瞻 h 日收益为 `P_(t+h)/P_t-1`，第一个计入的日收益是 T+1。不足完整 h 日剔除。事件独立往返净收益为 `(1+gross)*(1-0.0005)^2-1`，单边 5bp。日收益 `pct_change(fill_method=None)`，不跨空值。
- 海外序列按来源日历对齐；映射到 518880 日历时用向后 as-of（只取 ≤ 当日的最近有效值），再对用于信号的宏观变量 `shift(1)`，避免用当日未完成的海外点。

### E：宏观敏感度状态（核心）

- 金价：长历史用 `xauusd.csv` 的 `bid_close`（XAUUSD.FXCM，美元/盎司）；境内对照用主表 `etf_daily_close`（518880）。TIPS 用 `tips_10y.csv` 的 `y10`（百分点）。DXY 主序列用 `dxy_ice.csv`（ICE 官方权重，由六币种 FXCM `bid_close` 重建）：`50.14348112 × EURUSD^-0.576 × USDJPY^0.136 × GBPUSD^-0.119 × USDCAD^0.091 × USDSEK^0.042 × USDCHF^0.036`。`dxy_fred`（FRED DTWEXBGS，广义美元，API 上限 1200 点）与 `gold_snapshot.dxy`（约 2023-07 起）只作观察对照，不参与 regime 标签。
- 日变化：金价与 DXY 用简单收益率；TIPS 用一阶差分（百分点，不是百分比）。在各自日历上内连接后计算。
- 滚动 beta：金价日收益对因子日变化做带截距 OLS。窗口 60/120 日。训练窗为评估日前完整 W 对，**严格 shift(1)**：`x'=x.shift(1)`, `y'=y.shift(1)`，`beta = cov(x',y') / var(x')`（ddof=0）；零方差置缺失。因此 t 日的 beta 不含 t 日收益。
- **regime 标签（写死，用 120 日 beta_ir）**：`q = beta_ir_120` 在此前 250 个有效日（至少 120）中的分位，阈值 `shift(1)`，当前值不入阈值窗。`q<0.30` = 利率主导（beta 更负的一侧，金价对实际利率更敏感）；`q>0.70` = 脱锚/央行主导（beta 更接近 0 或转正）；其余 = 混合。未形成阈值 = 未就绪。口径一旦写下不按结果改 30/70 或改用 60 日 beta。
- A 分层：每个上穿事件取**信号日**已就绪的 regime；列事件数、60 日净均值/中位数/胜率。对照为同 regime 内 A 预热完成后任意日的 60 日净持有。C 分层：每个已完成段取**谷底日** regime；列留存率分布。假设（只描述、不检验）：央行主导下 A 的 60 日净收益与胜率更高、C 留存率更低（承接更强）。
- 518880 上的 beta/regime 只作境内对照，**A/C 主分层用 XAUUSD 日历映射到信号日/谷底日的 as-of regime**。

### F：内外价差（沪伦）

- 金衡盎司换算写死 `1 oz = 31.1034768 g`。沪金 `Au99.99` 为元/克；伦敦金为美元/盎司；USDCNH 为元/美元。
- `伦敦折合元/克 = XAUUSD × USDCNH / 31.1034768`。
- `沪伦价差 = Au99.99 / (XAUUSD × USDCNH / 31.1034768) − 1 = Au99.99 × 31.1034768 / (XAUUSD × USDCNH) − 1`。
- 三列均需同日 as-of 有效正值；USDCNH 自 2012-02 起，此前标缺失。标准化：价差在此前 250 日（至少 60）的滚动分位，阈值 shift(1)。分布用原始价差。极端组：分位 >80% / <20%；列此后 20/60 日 518880 价格与份额变化。
- 与 D 的区别：D 是 `518880收盘 / unit_nav − 1` 的**场内基金相对净值溢价**（份额申赎摩擦）；F 是**现货相对国际平价的进出口/汇率折算价差**。两者不是同一对象。

### G：金银比

- `GSR = XAUUSD bid_close / XAGUSD bid_close`（同一 FXCM 日历，能拉多长拉多长）。金价收益按 GSR 此前 250 日（至少 60）滚动分位分成高（>70%）/ 中 / 低（<30%），阈值 shift(1)；列 20/60 日 XAUUSD 收益。极端值均值回复：分位 >80% 或 <20% 后 20/60 日 GSR 自身变化。

### H：投机盘分离（观察项）

- CFTC 为周度 COMEX 黄金非商业净多，样本自 2023-08 起，**降级为观察项**。映射到 518880 日历用 as-of。CFTC 净多在此前 52 周（至少 26）的滚动分位，阈值 shift(1)。与份额 20 日变化方向交叉：投机极端=分位 >80% 或 <20%；温和=20%–80%；份额跟=份额 20 日变化与「极端方向」同号（高净多分位且份额升，或低净多分位且份额降）；不跟=反向。列 20/60 日 518880 收益。假设（只描述）：极端+不跟更弱，温和+跟随更稳。

以上门槛均为描述性筛选约定；不调优窗口。数字全部由本脚本实跑。
"""


def load_cn():
    path = Path(__file__).with_name("validate_cn_factors.py")
    spec = importlib.util.spec_from_file_location("validate_cn_factors", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CN = load_cn()


def fmt(value):
    return CN.fmt(value)


def table(rows, columns=None):
    return CN.table(rows, columns)


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read_csv(name):
    path = ROOT / "data/raw" / name
    if not path.exists():
        raise FileNotFoundError(path)
    frame = pd.read_csv(path)
    if "date" not in frame.columns:
        raise ValueError(f"{name}: missing date")
    frame["date"] = pd.to_datetime(frame["date"], errors="raise")
    return frame.sort_values("date").reset_index(drop=True), path


def to_num(frame, column):
    return pd.to_numeric(frame[column], errors="coerce")


def asof_series(target_dates, source, value):
    src = pd.DataFrame(
        {"date": pd.to_datetime(source["date"]), "value": pd.Series(value).to_numpy()}
    ).dropna()
    src = src.sort_values("date")
    left = pd.DataFrame(
        {
            "ord": np.arange(len(target_dates)),
            "date": pd.to_datetime(target_dates),
        }
    )
    merged = pd.merge_asof(
        left.sort_values("date"), src, on="date", direction="backward"
    )
    return merged.sort_values("ord")["value"].reset_index(drop=True)


def rolling_beta(y, x, window):
    xp, yp = x.shift(1), y.shift(1)
    valid = xp.rolling(window).count().ge(window) & yp.rolling(window).count().ge(
        window
    )
    vx = xp.rolling(window).var(ddof=0)
    cov = xp.rolling(window).cov(yp, ddof=0)
    beta = cov / vx.where(vx.gt(0))
    return beta.where(valid)


def rolling_pct(series, window=REGIME_LOOKBACK, min_periods=REGIME_MIN):
    values = pd.Series(series, dtype=float).to_numpy()
    out = np.full(len(values), np.nan)
    for i, current in enumerate(values):
        if not np.isfinite(current):
            continue
        hist = values[max(0, i - window) : i]
        hist = hist[np.isfinite(hist)]
        if len(hist) < min_periods:
            continue
        out[i] = float((hist < current).sum()) / float(len(hist))
    return pd.Series(out, index=getattr(series, "index", None))


def regime_from_pct(pct):
    out = pd.Series(np.where(pct.isna(), "未就绪", None), index=pct.index)
    out = out.mask(pct.lt(REGIME_LO), "利率主导")
    out = out.mask(pct.gt(REGIME_HI), "脱锚/央行主导")
    out = out.mask(pct.ge(REGIME_LO) & pct.le(REGIME_HI), "混合")
    return out


def returns_stats(values, already_net=False):
    s = pd.Series(values, dtype=float).dropna()
    if not already_net:
        s = CN.net_return(s)
    return {
        "n": len(s),
        "净均值%": s.mean() * 100,
        "净中位数%": s.median() * 100,
        "胜率%": s.gt(0).mean() * 100,
    }


def dist_rows(values, extra=None):
    row = CN.distribution(values)
    if extra:
        row = {**extra, **row}
    return row


def file_audit(path, frame, note=""):
    return {
        "文件": Path(path).name,
        "行数": len(frame),
        "起点": frame.date.min().strftime("%Y-%m-%d") if len(frame) else "—",
        "终点": frame.date.max().strftime("%Y-%m-%d") if len(frame) else "—",
        "SHA256": sha256(path),
        "备注": note,
    }


def load_all():
    panel_path = ROOT / "data/clean/panel.csv"
    p, audit, info, a0 = CN.read_inputs()
    xau, xau_path = read_csv("xauusd.csv")
    xau["price"] = to_num(xau, "bid_close")
    au, au_path = read_csv("au9999.csv")
    au["price"] = to_num(au, "close")
    tips, tips_path = read_csv("tips_10y.csv")
    tips["y10"] = to_num(tips, "y10")
    us10, us10_path = read_csv("us_10y.csv")
    us10["y10"] = to_num(us10, "y10")
    usdcnh, cnh_path = read_csv("usdcnh.csv")
    usdcnh["fx"] = to_num(usdcnh, "bid_close")
    xag, xag_path = read_csv("xagusd.csv")
    xag["price"] = to_num(xag, "bid_close")
    dxy, dxy_path = read_csv("dxy_ice.csv")
    dxy["dxy"] = to_num(dxy, "dxy")
    snap, snap_path = read_csv("gold_snapshot.csv")
    cot, cot_path = read_csv("cftc.csv")
    cot["net"] = to_num(cot, "noncomm_net")
    fred, fred_path = read_csv("dxy_fred.csv")
    fred["dxy"] = to_num(fred, "value")
    oi, oi_path = read_csv("au_oi.csv")
    oi["oi"] = to_num(oi, "oi")
    wsr, wsr_path = read_csv("au_wsr.csv")
    wsr["vol"] = to_num(wsr, "vol")
    hold, hold_path = read_csv("au_holding.csv")
    files = [
        file_audit(panel_path, p, "阶段1主表，A/C 事件日历"),
        file_audit(xau_path, xau, "E/G 长历史金价"),
        file_audit(au_path, au, "F 沪金，阶段1已有不重拉"),
        file_audit(tips_path, tips, "E 实际利率"),
        file_audit(us10_path, us10, "E 名义10Y，辅助"),
        file_audit(cnh_path, usdcnh, "F/E 离岸人民币"),
        file_audit(xag_path, xag, "G 伦敦银"),
        file_audit(dxy_path, dxy, "E 主 DXY（ICE 重建）"),
        file_audit(fred_path, fred, "观察项：FRED 广义美元，API≤1200"),
        file_audit(snap_path, snap, "观察项：快照 2023 起"),
        file_audit(cot_path, cot, "观察项：CFTC 周度"),
        file_audit(oi_path, oi, "H 沪金连续持仓"),
        file_audit(wsr_path, wsr, "H 沪金仓单，可能多仓库"),
        file_audit(hold_path, hold, "H 席位持仓，日×席位"),
    ]
    return {
        "p": p,
        "a0": a0,
        "audit": audit,
        "info": info,
        "xau": xau,
        "au": au,
        "tips": tips,
        "us10": us10,
        "usdcnh": usdcnh,
        "xag": xag,
        "dxy": dxy,
        "snap": snap,
        "cot": cot,
        "fred": fred,
        "oi": oi,
        "wsr": wsr,
        "hold": hold,
        "files": files,
        "panel_path": panel_path,
    }


def build_beta_frame(price_dates, price, tips, dxy):
    frame = pd.DataFrame({"date": pd.to_datetime(price_dates), "price": price})
    frame = frame.sort_values("date").reset_index(drop=True)
    frame["tips"] = asof_series(frame.date, tips, tips.y10)
    frame["dxy"] = asof_series(frame.date, dxy, dxy.dxy)
    frame["g_ret"] = frame.price.pct_change(fill_method=None)
    frame["d_tips"] = frame.tips.diff()
    frame["d_dxy"] = frame.dxy.pct_change(fill_method=None)
    for window, suffix in ((BETA_W60, "60"), (BETA_W120, "120")):
        frame[f"beta_ir_{suffix}"] = rolling_beta(frame.g_ret, frame.d_tips, window)
        frame[f"beta_dxy_{suffix}"] = rolling_beta(frame.g_ret, frame.d_dxy, window)
    frame["beta_ir_pct"] = rolling_pct(frame.beta_ir_120)
    frame["regime"] = regime_from_pct(frame.beta_ir_pct)
    return frame


def map_regime(event_dates, beta_frame):
    labels = []
    source = beta_frame.dropna(subset=["regime"]).sort_values("date")
    for day in event_dates:
        day = pd.Timestamp(day)
        past = source[source.date <= day]
        if past.empty:
            labels.append("未就绪")
        else:
            labels.append(past.regime.iloc[-1])
    return labels


def e_analysis(data):
    p, a0 = data["p"], data["a0"]
    xau_b = build_beta_frame(
        data["xau"].date, data["xau"].price, data["tips"], data["dxy"]
    )
    etf_b = build_beta_frame(p.date, p.price, data["tips"], data["dxy"])
    a_main = CN.event_block(p, p.known, a0, "主结果")
    events = pd.DataFrame(a_main["detail"])
    events = events[events["对照"] == "主结果"].copy()
    events["regime"] = map_regime(events["信号日"], xau_b)
    f60 = CN.net_return(CN.forward(p.price, 60))
    p = p.copy()
    p["regime"] = map_regime(p.date, xau_b)
    a_rows = []
    for label in ("利率主导", "混合", "脱锚/央行主导", "未就绪"):
        chosen = events[events.regime == label]
        bench = f60[(p.regime == label) & (p.index >= a0)]
        stats = returns_stats(chosen["60日净%"] / 100, already_net=True)
        bench_s = returns_stats(bench, already_net=True)
        a_rows.append(
            {
                "分层": label,
                "事件n": stats["n"],
                "上穿数": len(chosen),
                "事件60日净均值%": stats["净均值%"],
                "事件60日净中位数%": stats["净中位数%"],
                "事件胜率%": stats["胜率%"],
                "同regime任意日n": bench_s["n"],
                "同regime任意日60日净均值%": bench_s["净均值%"],
                "判定": (
                    "样本不足"
                    if stats["n"] < OBS_MIN
                    else (
                        "该层事件净中位>0且胜率>50%且净均值>同层任意日"
                        if (
                            stats["净中位数%"] > 0
                            and stats["胜率%"] > 50
                            and stats["净均值%"] > bench_s["净均值%"]
                        )
                        else "未达层内描述门槛"
                    )
                ),
            }
        )
    a_detail = events[["信号日", "年代", "regime", "60日毛%", "60日净%"]].rename(
        columns={"regime": "E_regime(信号日)"}
    )
    seg_rows, _ = CN.segment_rows(p, 0, "主结果")
    segs = pd.DataFrame(seg_rows)
    done = segs[segs["确认日"] != "未确认"].copy()
    done["regime"] = map_regime(done["谷底日"], xau_b)
    c_rows = []
    for label in ("利率主导", "混合", "脱锚/央行主导", "未就绪"):
        chosen = done[done.regime == label]["留存率比值"]
        row = dist_rows(chosen, {"分层": label})
        row["判定"] = "样本不足" if row["样本数"] < OBS_MIN else "可描述"
        c_rows.append(row)
    c_detail = done[
        ["前高日", "谷底日", "确认日", "留存率比值", "存量变化%", "regime"]
    ].rename(columns={"regime": "E_regime(谷底日)"})
    regime_counts = (
        xau_b.regime.value_counts(dropna=False)
        .rename_axis("regime")
        .reset_index(name="XAUUSD日历日数")
    )
    etf_counts = (
        etf_b.regime.value_counts(dropna=False)
        .rename_axis("regime")
        .reset_index(name="518880日历日数")
    )
    beta_dist = [
        dist_rows(xau_b.beta_ir_60, {"序列": "XAUUSD", "beta": "ir_60"}),
        dist_rows(xau_b.beta_ir_120, {"序列": "XAUUSD", "beta": "ir_120"}),
        dist_rows(xau_b.beta_dxy_60, {"序列": "XAUUSD", "beta": "dxy_60"}),
        dist_rows(xau_b.beta_dxy_120, {"序列": "XAUUSD", "beta": "dxy_120"}),
        dist_rows(etf_b.beta_ir_60, {"序列": "518880", "beta": "ir_60"}),
        dist_rows(etf_b.beta_ir_120, {"序列": "518880", "beta": "ir_120"}),
        dist_rows(etf_b.beta_dxy_60, {"序列": "518880", "beta": "dxy_60"}),
        dist_rows(etf_b.beta_dxy_120, {"序列": "518880", "beta": "dxy_120"}),
    ]
    cb = a_rows[2] if a_rows[2]["分层"] == "脱锚/央行主导" else None
    ir = a_rows[0]
    hyp_a = "样本不足"
    if cb and ir and cb["事件n"] >= OBS_MIN and ir["事件n"] >= OBS_MIN:
        hyp_a = (
            "描述上符合（央行主导60日净均值与胜率均不低于利率主导）"
            if cb["事件60日净均值%"] >= ir["事件60日净均值%"]
            and cb["事件胜率%"] >= ir["事件胜率%"]
            else "描述上不符合（央行主导未同时高于利率主导的净均值与胜率）"
        )
    else:
        hyp_a = "样本不足，不检验假设"
    c_cb = next(r for r in c_rows if r["分层"] == "脱锚/央行主导")
    c_ir = next(r for r in c_rows if r["分层"] == "利率主导")
    hyp_c = "样本不足，不检验假设"
    if c_cb["样本数"] >= OBS_MIN and c_ir["样本数"] >= OBS_MIN:
        hyp_c = (
            "描述上符合（央行主导留存率中位更低=承接更强）"
            if c_cb["中位数"] < c_ir["中位数"]
            else "描述上不符合（央行主导留存率中位并不更低）"
        )
    text = (
        "\n## E：宏观敏感度与 A/C 分层\n\n"
        "长历史 beta 用 XAUUSD；境内对照用 518880。regime 由 XAUUSD 的 `beta_ir_120` 250 日滚动分位生成。\n\n"
        "### E1 滚动 beta 分布\n\n"
        + table(beta_dist)
        + "\n### E2 regime 日数\n\n"
        + table(regime_counts.merge(etf_counts, on="regime", how="outer"))
        + "\n### E3 核心：regime × A 事件 60 日净收益/胜率\n\n"
        + table(a_rows)
        + "\n假设「央行主导下 A 更有效」："
        + hyp_a
        + "。\n\n"
        + "### E4 每个 A 上穿事件的 regime\n\n"
        + table(a_detail.to_dict("records"))
        + "\n### E5 核心：regime × C 留存率\n\n"
        + table(c_rows)
        + "\n假设「央行主导下 C 承接更强（留存率更低）」："
        + hyp_c
        + "。\n\n"
        + "### E6 每个已完成 C 段的 regime\n\n"
        + table(c_detail.to_dict("records"))
    )
    return text, a_rows, c_rows, hyp_a, hyp_c, events, done, xau_b, etf_b


def f_analysis(data):
    p = data["p"]
    au_map = data["au"].dropna(subset=["price"])
    xau_map = data["xau"].dropna(subset=["price"])
    cnh_map = data["usdcnh"].dropna(subset=["fx"])
    frame = p[["date", "price", "share"]].copy()
    frame["au"] = asof_series(frame.date, au_map, au_map.price)
    frame["xau"] = asof_series(frame.date, xau_map, xau_map.price)
    frame["cnh"] = asof_series(frame.date, cnh_map, cnh_map.fx)
    london_cny_g = frame.xau * frame.cnh / TROY_G
    frame["spread"] = frame.au / london_cny_g - 1
    frame["spread_pct"] = rolling_pct(frame.spread, F_ROLL, F_MIN)
    frame["bucket"] = np.where(
        frame.spread_pct.gt(0.80),
        ">80%",
        np.where(
            frame.spread_pct.lt(0.20),
            "<20%",
            np.where(frame.spread_pct.notna(), "中间", "未就绪"),
        ),
    )
    rows = []
    for h in HORIZONS:
        gold_fwd = CN.forward(frame.price, h)
        share_fwd = frame.share.shift(-h) / frame.share - 1
        for name in (">80%", "<20%", "中间"):
            mask = frame.bucket.eq(name)
            g = gold_fwd[mask]
            s = share_fwd[mask]
            rows.append(
                {
                    "极端组": name,
                    "前瞻日数": h,
                    "金价n": int(g.notna().sum()),
                    "金价均值%": g.mean() * 100,
                    "金价中位数%": g.median() * 100,
                    "金价胜率%": g.gt(0).mean() * 100,
                    "份额n": int(s.notna().sum()),
                    "份额均值%": s.mean() * 100,
                    "份额中位数%": s.median() * 100,
                    "判定": "样本不足" if g.notna().sum() < OBS_MIN else "可描述",
                }
            )
    dist = dist_rows(frame.spread, {"口径": "沪伦价差"})
    hi = next(r for r in rows if r["极端组"] == ">80%" and r["前瞻日数"] == 20)
    lo = next(r for r in rows if r["极端组"] == "<20%" and r["前瞻日数"] == 20)
    verdict = "样本不足"
    if hi["金价n"] >= OBS_MIN and lo["金价n"] >= OBS_MIN:
        verdict = (
            "高价差组20日金价中位弱于低价差组（进口溢价偏贵后偏弱）"
            if hi["金价中位数%"] < lo["金价中位数%"]
            else "高价差组20日金价中位并不弱于低价差组"
        )
    text = (
        "\n## F：沪伦价差\n\n"
        f"口径：`Au99.99 × {TROY_G} / (XAUUSD × USDCNH) − 1`；"
        "USDCNH 2012-02 起；与 D（场内相对净值溢价）不是同一对象。\n\n"
        + table([dist])
        + "\n### 极端分位后的金价与份额\n\n"
        + table(rows)
        + "\n一句话："
        + verdict
        + "。\n"
    )
    return text, rows, verdict, dist


def g_analysis(data):
    xau = data["xau"].dropna(subset=["price"]).copy()
    xag = data["xag"].dropna(subset=["price"])
    xau["xag"] = asof_series(xau.date, xag, xag.price)
    xau["gsr"] = xau.price / xau.xag
    xau["g_ret"] = xau.price.pct_change(fill_method=None)
    xau["gsr_pct"] = rolling_pct(xau.gsr, G_ROLL, G_MIN)
    xau["bucket"] = np.where(
        xau.gsr_pct.gt(0.70),
        "高(>70%)",
        np.where(
            xau.gsr_pct.lt(0.30),
            "低(<30%)",
            np.where(xau.gsr_pct.notna(), "中", "未就绪"),
        ),
    )
    rows = []
    for h in HORIZONS:
        fwd = CN.forward(xau.price, h)
        for name in ("高(>70%)", "中", "低(<30%)"):
            selected = fwd[xau.bucket.eq(name)]
            rows.append(
                {
                    "金银比分层": name,
                    "前瞻日数": h,
                    **returns_stats(selected),
                    "判定": "样本不足"
                    if selected.notna().sum() < OBS_MIN
                    else "可描述",
                }
            )
    revert = []
    extreme = np.where(
        xau.gsr_pct.gt(0.80),
        "GSR>80%",
        np.where(xau.gsr_pct.lt(0.20), "GSR<20%", None),
    )
    for h in HORIZONS:
        gsr_fwd = xau.gsr.shift(-h) - xau.gsr
        for name in ("GSR>80%", "GSR<20%"):
            selected = gsr_fwd[extreme == name]
            revert.append(
                {
                    "极端": name,
                    "前瞻日数": h,
                    "n": int(selected.notna().sum()),
                    "GSR变化均值": selected.mean(),
                    "GSR变化中位数": selected.median(),
                    "向中位回撤比例%": (
                        (selected.lt(0).mean() * 100)
                        if name == "GSR>80%"
                        else (selected.gt(0).mean() * 100)
                    ),
                    "判定": "样本不足"
                    if selected.notna().sum() < OBS_MIN
                    else "可描述",
                }
            )
    hi = next(r for r in rows if r["金银比分层"] == "高(>70%)" and r["前瞻日数"] == 20)
    lo = next(r for r in rows if r["金银比分层"] == "低(<30%)" and r["前瞻日数"] == 20)
    verdict = "样本不足"
    if hi["n"] >= OBS_MIN and lo["n"] >= OBS_MIN:
        verdict = (
            "高金银比组20日金价净中位弱于低组"
            if hi["净中位数%"] < lo["净中位数%"]
            else "高金银比组20日金价净中位并不弱于低组"
        )
    dist = dist_rows(xau.gsr, {"口径": "XAUUSD/XAGUSD"})
    text = (
        "\n## G：金银比\n\n"
        + table([dist])
        + "\n### 金价收益按金银比滚动分位\n\n"
        + table(rows)
        + "\n### 极端 GSR 后的均值回复\n\n"
        + table(revert)
        + "\n一句话："
        + verdict
        + "。\n"
    )
    return text, rows, verdict, dist


def h_analysis(data):
    p = data["p"].copy()
    cot = data["cot"].dropna(subset=["net"]).sort_values("date")
    p["cftc"] = asof_series(p.date, cot, cot.net)
    p["cftc_pct"] = rolling_pct(p.cftc, 52 * 5, H_WEEK_MIN * 5)
    # 52 weeks ≈ 260 trading days if mapped daily; use 52 unique as-of weeks via rank on weekly calendar
    weekly = cot.copy()
    weekly["cftc_pct"] = rolling_pct(weekly.net, 52, H_WEEK_MIN)
    p["cftc_pct"] = asof_series(p.date, weekly, weekly.cftc_pct)
    p["share_20"] = p.share / p.share.shift(20) - 1
    extreme = p.cftc_pct.gt(0.80) | p.cftc_pct.lt(0.20)
    mild = p.cftc_pct.ge(0.20) & p.cftc_pct.le(0.80)
    follow = (p.cftc_pct.gt(0.80) & p.share_20.gt(0)) | (
        p.cftc_pct.lt(0.20) & p.share_20.lt(0)
    )
    against = (p.cftc_pct.gt(0.80) & p.share_20.le(0)) | (
        p.cftc_pct.lt(0.20) & p.share_20.ge(0)
    )
    groups = {
        "投机极端+份额不跟": extreme & against,
        "投机极端+份额跟随": extreme & follow,
        "CFTC温和+份额升": mild & p.share_20.gt(0),
        "CFTC温和+份额降": mild & p.share_20.le(0),
    }
    rows = []
    for h in HORIZONS:
        fwd = CN.forward(p.price, h)
        for name, mask in groups.items():
            selected = fwd[mask & p.cftc_pct.notna() & p.share_20.notna()]
            rows.append(
                {
                    "分组": name,
                    "前瞻日数": h,
                    **returns_stats(selected),
                    "判定": "样本不足"
                    if selected.notna().sum() < OBS_MIN
                    else "观察项-可描述",
                }
            )
    wsr = data["wsr"].copy()
    wsr_daily = (
        wsr.dropna(subset=["vol"])
        .groupby("date", as_index=False)["vol"]
        .sum()
        .sort_values("date")
    )
    oi = data["oi"].dropna(subset=["oi"])
    extra = [
        {
            "序列": "CFTC净多(周)",
            "行数": int(cot.net.notna().sum()),
            "起点": cot.date.min().strftime("%Y-%m-%d") if len(cot) else "—",
            "终点": cot.date.max().strftime("%Y-%m-%d") if len(cot) else "—",
            "角色": "观察项",
        },
        {
            "序列": "AUL.SHF持仓oi",
            "行数": int(oi.oi.notna().sum()),
            "起点": oi.date.min().strftime("%Y-%m-%d") if len(oi) else "—",
            "终点": oi.date.max().strftime("%Y-%m-%d") if len(oi) else "—",
            "角色": "库存/持仓背景",
        },
        {
            "序列": "沪金仓单合计kg",
            "行数": len(wsr_daily),
            "起点": wsr_daily.date.min().strftime("%Y-%m-%d")
            if len(wsr_daily)
            else "—",
            "终点": wsr_daily.date.max().strftime("%Y-%m-%d")
            if len(wsr_daily)
            else "—",
            "角色": "库存/持仓背景",
        },
    ]
    frag = next(
        r for r in rows if r["分组"] == "投机极端+份额不跟" and r["前瞻日数"] == 20
    )
    stab = next(
        r for r in rows if r["分组"] == "CFTC温和+份额升" and r["前瞻日数"] == 20
    )
    verdict = "CFTC 样本短，整组为观察项"
    if frag["n"] >= OBS_MIN and stab["n"] >= OBS_MIN:
        verdict = (
            "观察项：极端+不跟的20日净中位弱于温和+份额升"
            if frag["净中位数%"] < stab["净中位数%"]
            else "观察项：极端+不跟的20日净中位并不弱于温和+份额升"
        )
    text = (
        "\n## H：投机盘分离（观察项）\n\n"
        + table(extra)
        + "\n### CFTC 净多分位 × 份额 20 日变化\n\n"
        + table(rows)
        + "\n一句话："
        + verdict
        + "。\n"
    )
    return text, rows, verdict


def availability(data):
    snap = data["snap"]
    rows = []
    specs = [
        ("TIPS 10Y", data["tips"], "y10", "主序列，E", False),
        ("名义 10Y", data["us10"], "y10", "辅助", False),
        ("ICE DXY", data["dxy"], "dxy", "主序列，E", False),
        (
            "FRED DTWEXBGS",
            data["fred"],
            "dxy",
            "观察项（与ICE不同指数，API≤1200）",
            True,
        ),
        ("USDCNH", data["usdcnh"], "fx", "F 必需，2012 起", False),
        ("XAUUSD", data["xau"], "price", "已有，不重拉", False),
        ("XAGUSD", data["xag"], "price", "G 主序列", False),
        ("Au99.99", data["au"], "price", "已有，不重拉", False),
        ("gold_snapshot.dxy", snap, "dxy", "观察项，约2023-07起", True),
        ("gold_snapshot.tips_10y", snap, "tips_10y", "观察项", True),
        ("gold_snapshot.gsr", snap, "gsr", "观察项", True),
        ("CFTC净多", data["cot"], "net", "观察项，周度", True),
        ("AUL持仓", data["oi"], "oi", "H 背景", False),
        ("沪金仓单", data["wsr"], "vol", "H 背景", False),
        ("沪金席位", data["hold"], None, "H 背景，日×席位", False),
    ]
    for name, frame, col, role, obs in specs:
        series = (
            frame[col]
            if col and col in frame.columns
            else pd.Series([True] * len(frame))
        )
        if col:
            series = pd.to_numeric(series, errors="coerce")
            valid = frame.loc[series.notna()]
        else:
            valid = frame
        rows.append(
            {
                "序列": name,
                "有效行数": len(valid),
                "起点": valid.date.min().strftime("%Y-%m-%d") if len(valid) else "—",
                "终点": valid.date.max().strftime("%Y-%m-%d") if len(valid) else "—",
                "观察项": "是" if obs else "否",
                "角色": role,
            }
        )
    return rows


def self_test(data, events, done, xau_b):
    rng = np.random.default_rng(20260911)
    x = pd.Series(rng.normal(0, 1, 400))
    y = 2.5 * x + rng.normal(0, 0.1, 400)
    beta = rolling_beta(y, x, 60)
    design_x = x.iloc[200 - 60 : 200]
    design_y = y.iloc[200 - 60 : 200]
    coef = np.linalg.lstsq(
        np.column_stack([np.ones(60), design_x.to_numpy()]),
        design_y.to_numpy(),
        rcond=None,
    )[0][1]
    np.testing.assert_allclose(beta.iloc[200], coef, atol=1e-10)
    prefix = rolling_beta(y.iloc[:250], x.iloc[:250], 60)
    pd.testing.assert_series_equal(beta.iloc[:250], prefix)
    assert pd.isna(beta.iloc[59])
    assert beta.notna().iloc[60]
    oz = TROY_G
    au, xau, cnh = 500.0, 2000.0, 7.2
    spread = au * oz / (xau * cnh) - 1
    london = xau * cnh / oz
    np.testing.assert_allclose(spread, au / london - 1, atol=1e-12)
    complete_a = events["60日净%"].notna().sum()
    assert complete_a == 36
    assert len(done) == 12
    assert xau_b.regime.isin(["利率主导", "混合", "脱锚/央行主导", "未就绪"]).all()
    sample = pd.Series([100.0, 200.0, 220.0, 198.0])
    np.testing.assert_allclose(CN.forward(sample, 2).iloc[1], -0.01)
    dxy_row = data["dxy"].dropna(subset=["dxy"]).iloc[100]
    rebuilt = 50.14348112
    for col, weight in (
        ("eurusd", -0.576),
        ("usdjpy", 0.136),
        ("gbpusd", -0.119),
        ("usdcad", 0.091),
        ("usdsek", 0.042),
        ("usdchf", 0.036),
    ):
        rebuilt *= float(dxy_row[col]) ** weight
    np.testing.assert_allclose(float(dxy_row.dxy), rebuilt, rtol=1e-8)
    return (
        "通过：滚动beta与独立OLS一致且前缀不变、窗口不含当日、"
        "沪伦盎司公式自洽、A完整60日事件=36（上穿含截尾共"
        f"{len(events)}）、C已完成段=12、regime标签闭合、"
        "T+1前瞻、ICE DXY公式复算。"
    )


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    started = time.perf_counter()
    data = load_all()
    e_text, a_rows, c_rows, hyp_a, hyp_c, events, done, xau_b, _etf_b = e_analysis(data)
    checks = self_test(data, events, done, xau_b)
    if args.self_test:
        print(checks)
        print(f"elapsed_seconds={time.perf_counter() - started:.3f}")
        return
    f_text, _f_rows, f_verdict, _f_dist = f_analysis(data)
    g_text, _g_rows, g_verdict, _g_dist = g_analysis(data)
    h_text, _h_rows, h_verdict = h_analysis(data)
    avail = availability(data)
    summary = [
        {
            "模块": "E×A",
            "假设": "央行主导下A更有效",
            "判定": hyp_a,
        },
        {
            "模块": "E×C",
            "假设": "央行主导下C承接更强",
            "判定": hyp_c,
        },
        {"模块": "F", "假设": "沪伦价差极端后的金价/份额", "判定": f_verdict},
        {"模块": "G", "假设": "金银比分层与极端回复", "判定": g_verdict},
        {"模块": "H", "假设": "CFTC极端×份额方向", "判定": h_verdict},
    ]
    text = DEFINITIONS
    text += "\n## 数据审计\n\n" + table(data["files"])
    text += "\n### 序列可得性（实测）\n\n" + table(avail)
    text += (
        "\n观察项清单：FRED DTWEXBGS（API 最多 1200 点，且不是 ICE DXY）；"
        "gold_snapshot 的 dxy/gsr/tips（2023 起，dxy 约 2023-07 起才稳定）；"
        "CFTC 周度净多（约 2023-08 起）。这些序列只描述所覆盖窗口，不外推。\n"
    )
    text += f"\n软件：Python {sys.version.split()[0]}；pandas {pd.__version__}；NumPy {np.__version__}。\n"
    text += (
        f"\n脚本 SHA256：{hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}。\n"
    )
    text += "\n## 核心汇总\n\n" + table(summary)
    text += e_text + f_text + g_text + h_text
    text += (
        "\n## 校验与风险\n\n"
        + checks
        + "\n\n"
        + "- regime 的 30/70 与 120 日窗口是先验写死，不是事后挑选。"
        "A 事件窗口重叠，名义 n 不是独立样本。\n"
        "- 2022 后 A 事件本来就密，央行主导日数若也集中在这段，分层会与年代混叠，"
        "不能单独证明「时代依赖已被宏观状态解释」。\n"
        "- ICE DXY 需六币种同日；USDSEK 2007 前缺失，故 DXY 主序列短于 XAUUSD。"
        "FRED 广义美元与 ICE DXY 不是同一指数。\n"
        "- 沪伦价差用 as-of 汇率与伦敦金，不是海关同步成交价；单位换算用 31.1034768。"
        "与 D 溢价不可互换。\n"
        "- CFTC 仅约三年周度，H 全表都是观察项。沪金仓单/持仓未进入 E 分层。\n"
        "- 本报告是历史描述，不能替代实盘建议。\n"
    )
    text += "\n报告不写运行时间戳；运行耗时由命令标准输出给出，以保证同输入同代码的报告字节幂等。\n"
    output = ROOT / "data/analysis/stage4_macro_report.md"
    output.parent.mkdir(parents=True, exist_ok=True)
    if not output.exists() or output.read_text() != text:
        temporary = output.with_suffix(".md.tmp")
        temporary.write_text(text)
        temporary.replace(output)
    print(table(summary))
    print(table(a_rows))
    print(table(c_rows))
    print(
        json.dumps(
            {
                "report": str(output),
                "sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
                "elapsed_seconds": round(time.perf_counter() - started, 3),
                "checks": checks,
                "a_events": len(events),
                "c_segments": len(done),
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    run()
