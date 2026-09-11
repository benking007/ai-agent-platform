#!/usr/bin/env python3
"""Reproducible, offline 518880 factor checks; never writes a database."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
COST = 0.0005
A_MA = 20
A_BAND = 60
B_CHANGE = 20
B_ROLL = 250
B_GROUP_MIN = 60
C_LOOKBACK = 60
C_LISTING_SKIP = 250
D_RV = 20
D_GROUP_MIN = 60
HORIZONS = (5, 10, 20, 60)
ERAS = ((2013, 2015), (2016, 2018), (2019, 2021), (2022, 2026))
CONVERSION_RATIO = 0.377745

DEFINITIONS = """# 黄金因子研究：阶段 3 境内四构造验证

## 先验定义与判定口径（代码固定，不按结果调参）

- 只读取阶段 1 主表 `data/clean/panel.csv`，不联网、不连接或写入数据库，不改阶段 1/2 脚本。输入 SHA256、软件版本与输出口径均记录在本报告。列名以 CSV 表头为准。
- 主索引是 518880 行情日期。价格一律用 `etf_daily_close`。份额 H 用 `etf_share_size_total_share`（万份，同日，仅事后归因）。2013-07-24 份额折算已确认（约 1:0.377745）；主表自 2013-07-29 起已是折算后口径，脚本不回改份额。`unit_nav` 在折算日断裂，**凡用净值算收益率只使用 `etf_nav_adj_nav`**，禁止用 `unit_nav` 算收益。
- 份额 T 日 19:00 后入库，当日 15:00 收盘不可成交。研究日 T 的因子序列 K=`share.shift(1)`：即用 T−1 日份额在 T 日成交。这与「信号用份额公布日、T+1 成交」同一记账，`shift(1)` 硬编码。另给 K=`share.shift(2)` 的额外延后一日敏感性。H 不滞后，只用于 C 的段内存量变化。
- 前瞻 h 日收益为 `P_(t+h)/P_t-1`，第一个计入的日收益是 T+1，绝不计入信号日收益。不足完整 h 日的样本剔除。事件独立往返净收益为 `(1+gross)*(1-0.0005)^2-1`，单边 5bp。日收益由收盘价 `pct_change(fill_method=None)` 计算，不跨空值偷算。
- 预热按方法窗口整段剔除，不压缩日历：A 从 MA20 与此前 60 日区间均已形成的首日起；B 的 20 日变化率、250 日滚动（B2 训练窗严格 250 对）及分组至少 60 日滚动阈值未齐的日期不进入该法统计；C 从首个有效收盘日起切段，台阶完好所需峰前 60 日不足则单列「预热不足」，不并入是/否分层；D 的可交易溢价需 `unit_nav.shift(1)`，AR(1)/五分组另有各自最小样本。主统计不另设与窗口无关的上市日数切割。
- filled 行：`etf_share_size_filled` / `etf_daily_filled` / `etf_nav_filled` 为真的日期，主结果仍用面板原值；凡统计用到这些行，另给「将对应序列置缺失、不压缩日历」的对照。海外 filled 不进入 518880 价格/份额构造。
- 源非正价格/净值/份额置缺失后若关键列仍非有限正值则报错。禁止静默删除日历行。异常标记行保留，不按阈值删样本。

### A：份额台阶突破（事件研究）

- M=K 的 MA20；上/下沿是此前 60 日 M 的 max/min（先 shift(1)，不含当日）。首次 M>上沿且前一日不成立为上穿；首次 M<下沿且前一日不成立为下穿。预热完成后全部上穿均入事件研究，含已持仓时再次上穿，前瞻窗口可重叠。
- 对每个上穿列 5/10/20/60 日 518880 收盘毛/净收益，汇总均值/中位数/胜率/事件数。对照为同一 A 主样本所有满足完整前瞻窗口的日期直接持有，亦扣同样往返成本。年代分层固定为 2013–15 / 2016–18 / 2019–21 / 2022–26。
- 资金曲线：空仓遇上穿开多、持仓遇下穿平仓、不叠仓；信号收盘后下一个日收益才生效，样本末强制平仓。对照为相同起止一次买入持有。净值是 518880 收盘上的模型组合，不是实盘。
- **支持条件（写死）**：完整 60 日事件 n≥20，且净中位数>0，且净胜率>50%，且净均值高于同期无条件 60 日持有均值；否则不支持；n<20 为样本不足。不是风险调整 alpha。

### B：份额-价格背离度（否决检验）

- x=K 的 20 日变化率，y=收盘 20 日变化率。B1=x 的 250 日滚动分位−y 的 250 日滚动分位（min_periods=60，当前值入窗，平值平均秩）；正值表示份额分位高于价格分位。B2=y 对 x 的滚动 250 日带截距 OLS 残差 / 该训练样本残差总体标准差；训练窗为此前完整 250 对，严格 shift(1)，零方差置缺失。
- 每天按该分数此前最多 250 个有效日（至少 60）的 20/40/60/80% 分位分为 Q1–Q5，相等归较低组；阈值 shift(1)。不用全历史分位回看。
- 列各组前瞻 20 日收益中位数/均值/胜率/n。否决线：每组 n≥60，且 Q5 与 Q1 中位数异号，且 Q5>Q1，且 |corr(B, y)|≤0.7（y=价格 20 日动量）。任一组 n<60 为样本不足；否则不满足则不支持。通过仅表示未被本轮否决。
- 另报 x 与 y 在 20 日变化率均有效样本上的波动量级（标准差比、绝对变化中位数比），以实算为准。另给年代分层与额外一日滞后、filled 对照。

### C：下跌段留存率（境内分布基准）

- 切分规则同阶段 2：从 C 起点维护运行前高；回撤达 10% 激活，段起点追溯该前高；跟踪最低收盘，直到收盘回到前高 97% 以上，或严格高于此前 20 日最高收盘（不含当日），且确认日在谷底之后。确认即结束，下一段从确认日重设前高，段间不重叠。未确认段列出但不入分布/列联。
- 价格变化=`P_谷底/P_前高-1`；份额变化=`H_谷底/H_前高-1`；留存率=份额变化/价格变化。**比值越低=存量跌得越少（或金价跌时份额升）=承接越强；比值越高=赎回越重。** 负值=下跌中份额增加。另列存量保留比例 H_谷底/H_前高。
- 急跌（写死）=以谷底为终点、回看最多 20 个交易日（若前高更近则从前高起）的收盘跌幅≤−10%。台阶完好=前高至确认（未完成则至样本末）的 H 最小值不低于前高之前 60 日 H 最小值；峰前不足 60 日标「预热不足」，不进入完好是/否分层。
- 确认后 60/120 日收益从确认日之后计算，不从谷底起算。列联按已完成段的**境内留存率中位数**分高/低，并按急跌、台阶完好性分层。用该中位数与 IQR 作为境内分布基准，**不以 0.75 为判定锚**。
- **支持条件（写死）**：已完成段 n≥8 则记「支持」（境内分布基准可建立）；n<8 为样本不足。0.75 是否落在 IQR 只作对照备注，不改判定。敏感性：跳过前 250 个研究日后再切段。

### D：场内溢价

- prem_research=`close/unit_nav−1`（同日，不可交易）。prem_tradeable=`close/unit_nav.shift(1)−1`（可交易版）。折价（负溢价）保留，不取绝对值、不删号。
- 分布给 min/Q1/median/Q3/max/mean/负值比例。分状态：20 日已实现波动率=日收益滚动 20 日标准差；**事后**全样本分位>0.7 为高波动，其余为平静，只用于半衰期对照，不是交易信号。
- 半衰期：溢价对自身滞后一期做带截距 AR(1)，`phi` 为斜率；仅当 0<phi<1 时半衰期=`−ln(2)/ln(phi)`（交易日），否则标不可估计。最小有效 n=60。
- 可交易溢价按与 B 相同的滚动五分组，列前瞻 5/10/20 日收益。交互：同一评估日按份额 20 日变化率正/负拆开各溢价组的 20 日收益。
- **支持条件（写死）**：可交易溢价五分组每组 n≥60，且全样本 AR(1) 满足 0<phi<1，且 20 日前瞻 Q5 中位数<Q1 中位数（高溢价弱于折价，均值回复方向）；否则不支持；任一组 n<60 或 AR(1) 有效 n<60 为样本不足。不做显著性检验。

以上门槛均为描述性筛选约定；不调优窗口，相关与列联不证明因果，未做多重检验校正。数字全部由本脚本实跑，禁止手填。
"""


def fmt(value):
    if value is None or pd.isna(value):
        return "—"
    if isinstance(value, (float, np.floating)):
        return f"{value:.4f}"
    return str(value).replace("|", "/").replace("\n", " ")


def table(rows, columns=None):
    frame = pd.DataFrame(rows, columns=columns)
    if frame.empty:
        return "（无符合定义的样本）\n"
    header = list(frame.columns)
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join(["---"] * len(header)) + " |",
    ]
    lines.extend(
        "| " + " | ".join(fmt(v) for v in row) + " |"
        for row in frame.itertuples(index=False, name=None)
    )
    return "\n".join(lines) + "\n"


def date_at(frame, i):
    return frame.date.iloc[int(i)].strftime("%Y-%m-%d")


def forward(price, horizon):
    return price.shift(-horizon) / price - 1


def net_return(value):
    return (1 + value) * (1 - COST) ** 2 - 1


def distribution(values):
    s = pd.Series(values, dtype=float).dropna()
    return {
        "样本数": len(s),
        "最小": s.min(),
        "Q1": s.quantile(0.25),
        "中位数": s.median(),
        "Q3": s.quantile(0.75),
        "最大": s.max(),
        "均值": s.mean(),
        "正值比例%": 100 * s.gt(0).mean() if len(s) else np.nan,
    }


def returns_stats(values):
    s = pd.Series(values, dtype=float).dropna()
    return {
        "n": len(s),
        "均值%": s.mean() * 100,
        "中位数%": s.median() * 100,
        "胜率%": s.gt(0).mean() * 100,
    }


def era(year):
    for start, end in ERAS:
        if start <= year <= end:
            return f"{start}–{end % 100:02d}" if end < 2100 else f"{start}–{end}"
    return "其他"


def era_label(lo, hi):
    return f"{lo}–{str(hi)[2:]}"


def as_bool(series):
    if pd.api.types.is_bool_dtype(series):
        return series.fillna(False).astype(bool)
    return series.astype(str).str.lower().isin(("true", "1", "yes"))


def a_signals(known):
    ma = known.rolling(A_MA, min_periods=A_MA).mean()
    upper = ma.shift(1).rolling(A_BAND, min_periods=A_BAND).max()
    lower = ma.shift(1).rolling(A_BAND, min_periods=A_BAND).min()
    high, low = ma.gt(upper), ma.lt(lower)
    return high & ~high.shift(1, fill_value=False), low & ~low.shift(
        1, fill_value=False
    )


def a_ready_index(known):
    ma = known.rolling(A_MA, min_periods=A_MA).mean()
    upper = ma.shift(1).rolling(A_BAND, min_periods=A_BAND).max()
    idx = upper.first_valid_index()
    if idx is None:
        raise ValueError("A: MA20/60-day band never becomes valid")
    return int(idx)


def b_scores(price, known):
    x = known / known.shift(B_CHANGE) - 1
    y = price / price.shift(B_CHANGE) - 1
    b1 = x.rolling(B_ROLL, min_periods=60).rank(pct=True) - y.rolling(
        B_ROLL, min_periods=60
    ).rank(pct=True)
    xp, yp = x.shift(1), y.shift(1)
    mx, my = xp.rolling(B_ROLL).mean(), yp.rolling(B_ROLL).mean()
    vx, vy = xp.rolling(B_ROLL).var(ddof=0), yp.rolling(B_ROLL).var(ddof=0)
    cov = xp.rolling(B_ROLL).cov(yp, ddof=0)
    beta = cov / vx.where(vx.gt(0))
    residual_sd = (vy - cov * beta).clip(lower=0).pow(0.5)
    b2 = (y - my - beta * (x - mx)) / residual_sd.where(residual_sd.gt(1e-12))
    return x, y, {"B1分位差": b1, "B2回归残差Z": b2}


def rolling_groups(score):
    past = score.shift(1).rolling(B_ROLL, min_periods=B_GROUP_MIN)
    cuts = pd.concat([past.quantile(q) for q in (0.2, 0.4, 0.6, 0.8)], axis=1)
    groups = cuts.lt(score, axis=0).sum(axis=1) + 1
    return groups.where(cuts.notna().all(axis=1) & score.notna())


def drawdown_segments(price, start=0):
    values = np.asarray(price, dtype=float)
    peak = start
    active = False
    trough = start
    segments = []
    for i in range(start + 1, len(values)):
        if not np.isfinite(values[i]):
            continue
        if not active:
            if np.isfinite(values[peak]) and values[i] > values[peak]:
                peak = i
            if np.isfinite(values[peak]) and values[i] / values[peak] - 1 <= -0.10:
                active = True
                trough = i
        if active:
            if values[i] < values[trough]:
                trough = i
            recovered = values[i] >= 0.97 * values[peak]
            window = values[max(0, i - 20) : i]
            window = window[np.isfinite(window)]
            new_high = len(window) > 0 and values[i] > window.max()
            if i > trough and (recovered or new_high):
                segments.append((peak, trough, i))
                peak, trough, active = i, i, False
    if active:
        segments.append((peak, trough, None))
    return segments


def crash_20(price, peak, trough):
    start = max(int(peak), int(trough) - 20)
    left, right = price.iloc[start], price.iloc[trough]
    if not (np.isfinite(left) and np.isfinite(right) and left > 0):
        return False
    return right / left - 1 <= -0.10


def ar1_stats(series, min_n=60):
    y = pd.Series(series, dtype=float)
    x = y.shift(1)
    valid = x.notna() & y.notna()
    n = int(valid.sum())
    out = {
        "n": n,
        "截距": np.nan,
        "phi": np.nan,
        "半衰期交易日": np.nan,
        "phi区间": "样本不足",
    }
    if n < min_n:
        return out
    design = np.column_stack([np.ones(n), x[valid].to_numpy()])
    coef = np.linalg.lstsq(design, y[valid].to_numpy(), rcond=None)[0]
    phi = float(coef[1])
    out["截距"] = float(coef[0])
    out["phi"] = phi
    if 0 < phi < 1:
        out["半衰期交易日"] = float(-np.log(2) / np.log(phi))
        out["phi区间"] = "0<phi<1"
    elif phi <= 0:
        out["phi区间"] = "phi≤0（振荡/立即衰减）"
    else:
        out["phi区间"] = "phi≥1（不回复/发散）"
    return out


def mask_filled(p):
    out = p.copy()
    share_f = out.share_filled.to_numpy()
    price_f = out.price_filled.to_numpy()
    nav_f = out.nav_filled.to_numpy()
    out.loc[share_f, "share"] = np.nan
    out.loc[price_f, "price"] = np.nan
    out.loc[nav_f, ["unit_nav", "adj_nav"]] = np.nan
    out["known"] = out.share.shift(1)
    out["ret"] = out.price.pct_change(fill_method=None)
    out["adj_ret"] = out.adj_nav.pct_change(fill_method=None)
    return out


def read_inputs():
    path = ROOT / "data/clean/panel.csv"
    raw = pd.read_csv(path)
    needed = [
        "date",
        "etf_share_size_total_share",
        "etf_daily_close",
        "etf_nav_unit_nav",
        "etf_nav_adj_nav",
        "etf_share_size_filled",
        "etf_daily_filled",
        "etf_nav_filled",
    ]
    missing = [c for c in needed if c not in raw.columns]
    if missing:
        raise ValueError(f"panel missing columns: {missing}")
    p = pd.DataFrame(
        {
            "date": pd.to_datetime(raw["date"], errors="raise"),
            "share": pd.to_numeric(raw["etf_share_size_total_share"], errors="coerce"),
            "price": pd.to_numeric(raw["etf_daily_close"], errors="coerce"),
            "unit_nav": pd.to_numeric(raw["etf_nav_unit_nav"], errors="coerce"),
            "adj_nav": pd.to_numeric(raw["etf_nav_adj_nav"], errors="coerce"),
            "share_filled": as_bool(raw["etf_share_size_filled"]),
            "price_filled": as_bool(raw["etf_daily_filled"]),
            "nav_filled": as_bool(raw["etf_nav_filled"]),
        }
    ).sort_values("date")
    p = p.reset_index(drop=True)
    if p.date.isna().any() or p.date.duplicated().any():
        raise ValueError("panel: invalid/duplicate dates")
    for field in ("share", "price", "unit_nav", "adj_nav"):
        bad = p[field].notna() & ~(np.isfinite(p[field]) & p[field].gt(0))
        if bad.any():
            raise ValueError(f"panel: nonpositive/nonfinite {field}")
    if p[["share", "price", "unit_nav", "adj_nav"]].isna().any().any():
        raise ValueError("panel: domestic share/price/nav has gaps; do not compress")
    p["known"] = p.share.shift(1)
    p["ret"] = p.price.pct_change(fill_method=None)
    p["adj_ret"] = p.adj_nav.pct_change(fill_method=None)
    p["unit_ret"] = p.unit_nav.pct_change(fill_method=None)
    p["filled_any"] = p.share_filled | p.price_filled | p.nav_filled
    a0 = a_ready_index(p.known)
    x, y, _ = b_scores(p.price, p.known)
    xy = x.notna() & y.notna()
    share_vol = float(x[xy].std(ddof=0))
    price_vol = float(y[xy].std(ddof=0))
    share_abs = float(x[xy].abs().median())
    price_abs = float(y[xy].abs().median())
    audit = [
        {
            "文件": path.name,
            "行数": len(p),
            "起点": date_at(p, 0),
            "终点": date_at(p, len(p) - 1),
            "SHA256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }
    ]
    info = [
        {"指标": "主表行情日数", "值": len(p)},
        {"指标": "主表区间", "值": f"{date_at(p, 0)} 至 {date_at(p, len(p) - 1)}"},
        {
            "指标": "折算约定",
            "值": (
                f"2013-07-24 已确认 1:{CONVERSION_RATIO}；"
                "主表份额为折算后口径；净值收益只用 adj_nav"
            ),
        },
        {
            "指标": "K 口径",
            "值": "share.shift(1)；T−1 日份额、T 日成交",
        },
        {"指标": "K 首个有效日", "值": date_at(p, int(p.known.first_valid_index()))},
        {"指标": "A 预热完成后首日", "值": date_at(p, a0)},
        {"指标": "A 预热剔除日数", "值": a0},
        {
            "指标": "B 的 20 日变化率有效日数",
            "值": int(xy.sum()),
        },
        {
            "指标": "份额20日变化率标准差",
            "值": share_vol,
        },
        {
            "指标": "收盘20日变化率标准差",
            "值": price_vol,
        },
        {
            "指标": "份额/价格 20日变化率标准差比",
            "值": share_vol / price_vol if price_vol else np.nan,
        },
        {
            "指标": "份额/价格 20日变化率绝对中位数比",
            "值": share_abs / price_abs if price_abs else np.nan,
        },
        {"指标": "份额 filled 行数", "值": int(p.share_filled.sum())},
        {"指标": "行情 filled 行数", "值": int(p.price_filled.sum())},
        {"指标": "净值 filled 行数", "值": int(p.nav_filled.sum())},
        {"指标": "任一境内 filled 行数", "值": int(p.filled_any.sum())},
        {
            "指标": "unit_nav 与 adj_nav 日收益最大绝对差（仅审计，策略不用 unit_nav 收益）",
            "值": float((p.unit_ret - p.adj_ret).abs().max()),
        },
        {
            "指标": "研究日收益绝对值>10%行数（保留）",
            "值": int(p.ret.abs().gt(0.10).sum()),
        },
        {
            "指标": "研究报价最大间隔（自然日）",
            "值": int(p.date.diff().dt.days.max()),
        },
    ]
    return p, audit, info, a0


def strategy(p, up, down, start):
    n = len(p)
    pos = np.zeros(n)
    turnover = np.zeros(n)
    opened = None
    trades = []
    for i in range(start, n):
        if opened is None and up.iloc[i] and i < n - 1:
            opened = i
            turnover[i] += 1
        elif opened is not None and (down.iloc[i] or i == n - 1):
            gross = p.price.iloc[i] / p.price.iloc[opened] - 1
            trades.append(
                {
                    "开仓信号日": date_at(p, opened),
                    "退出日": date_at(p, i),
                    "持有日数": i - opened,
                    "末日强平": "是" if i == n - 1 and not down.iloc[i] else "否",
                    "直接持有毛收益%": gross * 100,
                    "净收益%": net_return(gross) * 100,
                }
            )
            opened = None
            turnover[i] += 1
        pos[i] = opened is not None
    lagpos = np.roll(pos, 1)
    lagpos[0] = 0
    gross_factors = 1 + p.ret.fillna(0).to_numpy() * lagpos
    net_factors = gross_factors * (1 - COST) ** turnover
    gross_curve = pd.Series(np.cumprod(gross_factors[start:]))
    net_curve = pd.Series(np.cumprod(net_factors[start:]))
    bh = p.price.iloc[start:].reset_index(drop=True) / p.price.iloc[start]
    bh_net = bh * (1 - COST)
    bh_net.iloc[-1] *= 1 - COST
    if trades:
        np.testing.assert_allclose(
            net_curve.iloc[-1],
            np.prod([1 + r["净收益%"] / 100 for r in trades]),
            rtol=1e-12,
        )
    years = (p.date.iloc[-1] - p.date.iloc[start]).days / 365.25
    metrics = []
    for name, curve, exposure, count in [
        ("A 毛净值", gross_curve, lagpos[start + 1 :].mean(), len(trades)),
        ("A 扣费净值", net_curve, lagpos[start + 1 :].mean(), len(trades)),
        ("同期直接持有毛净值", bh, 1, 1),
        ("同期直接持有扣费净值", bh_net, 1, 1),
    ]:
        v = pd.concat([pd.Series([1.0]), curve], ignore_index=True)
        metrics.append(
            {
                "组合": name,
                "终值（初值1）": v.iloc[-1],
                "总收益%": (v.iloc[-1] - 1) * 100,
                "自然年CAGR%": (v.iloc[-1] ** (1 / years) - 1) * 100,
                "最大回撤%": (1 - v / v.cummax()).max() * 100,
                "持仓日占比%": exposure * 100,
                "完整往返笔数": count,
            }
        )
    annual = []
    curves = pd.DataFrame(
        {"date": p.date.iloc[start:].to_numpy(), "A": net_curve, "BH": bh_net}
    )
    prev_a = prev_b = 1.0
    for year, group in curves.groupby(curves.date.dt.year):
        a, b = group.A.iloc[-1], group.BH.iloc[-1]
        annual.append(
            {
                "年": year,
                "A年末净值": a,
                "持有年末净值": b,
                "A年内收益%": (a / prev_a - 1) * 100,
                "持有年内收益%": (b / prev_b - 1) * 100,
            }
        )
        prev_a, prev_b = a, b
    return metrics, trades, annual


def a_verdict(net60, bench60):
    r = pd.Series(net60, dtype=float).dropna()
    bench = pd.Series(bench60, dtype=float).dropna()
    supported = (
        len(r) and r.median() > 0 and r.gt(0).mean() > 0.5 and r.mean() > bench.mean()
    )
    verdict = "样本不足" if len(r) < 20 else "支持" if supported else "不支持"
    return (
        r,
        bench,
        verdict,
        {
            "假设": "A：台阶突破后518880偏强",
            "样本数": len(r),
            "关键统计量": (
                f"60日净均值 {r.mean() * 100:.4f}%（基准 {bench.mean() * 100:.4f}%）；"
                f"净中位数 {r.median() * 100:.4f}%；胜率 {r.gt(0).mean() * 100:.4f}%"
                if len(r) and len(bench)
                else "样本不足"
            ),
            "判定": verdict,
            "结论": (
                "事件效应达到筛选门槛；不代表择时净值优于持有。"
                if verdict == "支持"
                else "未达到描述性事件筛选门槛。"
                if verdict == "不支持"
                else "完整60日事件不足20个。"
            ),
        },
    )


def event_block(p, known, start, label):
    up, down = a_signals(known)
    mask = up & (p.index >= start)
    events = list(p.index[mask])
    aggregate, detail = [], []
    for h in HORIZONS:
        fwd = forward(p.price, h)
        for name, selected in [
            ("上穿事件", fwd[mask]),
            ("同期任意日直接持有", fwd.iloc[start:]),
        ]:
            aggregate.append(
                {
                    "对照": label,
                    "组别": name,
                    "前瞻日数": h,
                    "口径": "毛",
                    **returns_stats(selected),
                }
            )
            aggregate.append(
                {
                    "对照": label,
                    "组别": name,
                    "前瞻日数": h,
                    "口径": "净",
                    **returns_stats(net_return(selected)),
                }
            )
    for i in events:
        row = {"对照": label, "信号日": date_at(p, i), "年代": era(p.date.iloc[i].year)}
        for h in HORIZONS:
            value = forward(p.price, h).iloc[i]
            row[f"{h}日毛%"] = value * 100
            row[f"{h}日净%"] = net_return(value) * 100
        detail.append(row)
    subperiods = []
    f60 = forward(p.price, 60)
    for lo, hi in ERAS:
        period = p.date.dt.year.between(lo, hi) & (p.index >= start)
        for name, selected in [
            ("上穿事件", f60[period & up]),
            ("同期任意日直接持有", f60[period]),
        ]:
            subperiods.append(
                {
                    "对照": label,
                    "时期": era_label(lo, hi),
                    "组别": name,
                    **returns_stats(net_return(selected)),
                }
            )
    extra_up, _ = a_signals(known.shift(1))
    extra = net_return(f60[extra_up & (p.index >= start)])
    sensitivity = [
        {
            "对照": label,
            "额外持仓滞后日数": 0,
            **returns_stats(net_return(f60[mask])),
        },
        {"对照": label, "额外持仓滞后日数": 1, **returns_stats(extra)},
    ]
    r, _bench, verdict, summary = a_verdict(
        net_return(f60[mask]), net_return(f60.iloc[start:])
    )
    summary["假设"] = (
        f"A：台阶突破后518880偏强（{label}）" if label != "主结果" else summary["假设"]
    )
    metrics = trades = annual = None
    if label == "主结果":
        metrics, trades, annual = strategy(p, up, down, start)
    count = {
        "对照": label,
        "上穿事件总数": len(events),
        "下穿事件总数": int((down & (p.index >= start)).sum()),
        "实际往返笔数": None if trades is None else len(trades),
        "主样本起点": date_at(p, start),
        "主样本终点": date_at(p, len(p) - 1),
        "完整60日事件n": len(r),
        "判定": verdict,
    }
    return {
        "count": count,
        "aggregate": aggregate,
        "subperiods": subperiods,
        "sensitivity": sensitivity,
        "detail": detail,
        "metrics": metrics,
        "trades": trades,
        "annual": annual,
        "summary": summary,
    }


def event_analysis(p, start):
    main = event_block(p, p.known, start, "主结果")
    filled = event_block(mask_filled(p), mask_filled(p).known, start, "filled置缺失")
    text = (
        "\n## 3. A：事件研究与资金曲线\n\n"
        + table([main["count"], filled["count"]])
        + "\n### 事件收益与同期直接持有对照\n\n"
        + table(main["aggregate"])
        + "\n### filled 置缺失对照（同口径）\n\n"
        + table(filled["aggregate"])
        + "\n### 固定年代的60日净收益\n\n"
        + table(main["subperiods"])
        + "\n### 额外可用滞后敏感性（60日净收益）\n\n"
        + table(main["sensitivity"] + filled["sensitivity"])
        + "\n### 同期单一资金组合\n\n"
        + table(main["metrics"])
        + "\n### 年度关键图表数据\n\n"
        + table(main["annual"])
        + "\n### 每个上穿事件的完整前瞻（缺失表示样本末截尾）\n\n"
        + table(main["detail"])
        + "\n### 实际交易区间直接持有对照\n\n"
        + table(main["trades"])
    )
    return text, [main["summary"], filled["summary"]]


def b_block(p, known, label):
    _x, y, scores = b_scores(p.price, known)
    fwd = forward(p.price, 20)
    rows, tests, periods, sensitivity, summaries = [], [], [], [], []
    for name, score in scores.items():
        groups = rolling_groups(score)
        valid = groups.notna() & score.notna() & fwd.notna()
        medians, ns = {}, []
        for q in range(1, 6):
            selected = fwd[valid & groups.eq(q)]
            medians[q] = selected.median()
            ns.append(len(selected))
            rows.append(
                {"对照": label, "版本": name, "组": f"Q{q}", **returns_stats(selected)}
            )
        corr = score[valid].corr(y[valid])
        opposite = (
            pd.notna(medians[1])
            and pd.notna(medians[5])
            and medians[1] * medians[5] < 0
        )
        skin = pd.notna(corr) and abs(corr) > 0.7
        q5_gt = (
            pd.notna(medians[1]) and pd.notna(medians[5]) and medians[5] > medians[1]
        )
        supported = opposite and q5_gt and not skin
        verdict = "样本不足" if min(ns) < 60 else "支持" if supported else "不支持"
        tests.append(
            {
                "对照": label,
                "版本": name,
                "有效n": int(valid.sum()),
                "Q1中位数%": medians[1] * 100,
                "Q5中位数%": medians[5] * 100,
                "Q5−Q1百分点": (medians[5] - medians[1]) * 100,
                "异号": "是" if opposite else "否",
                "corr(B,价格20日动量)": corr,
                "绝对相关": abs(corr) if pd.notna(corr) else np.nan,
                "动量换皮": "是" if skin else "否",
                "判定": verdict,
            }
        )
        for lo, hi in ERAS:
            period = valid & p.date.dt.year.between(lo, hi)
            a, b = fwd[period & groups.eq(1)], fwd[period & groups.eq(5)]
            periods.append(
                {
                    "对照": label,
                    "版本": name,
                    "时期": era_label(lo, hi),
                    "Q1 n": len(a.dropna()),
                    "Q5 n": len(b.dropna()),
                    "Q1中位数%": a.median() * 100,
                    "Q5中位数%": b.median() * 100,
                    "异号": "是"
                    if pd.notna(a.median())
                    and pd.notna(b.median())
                    and a.median() * b.median() < 0
                    else "否",
                    "corr": score[period].corr(y[period]),
                }
            )
        for delay in (0, 1):
            _x2, y2, scores2 = b_scores(p.price, known.shift(delay))
            score2 = scores2[name]
            group2 = rolling_groups(score2)
            v2 = group2.notna() & fwd.notna()
            a, b = fwd[v2 & group2.eq(1)], fwd[v2 & group2.eq(5)]
            sensitivity.append(
                {
                    "对照": label,
                    "版本": name,
                    "额外滞后日数": delay,
                    "n": int(v2.sum()),
                    "Q1中位数%": a.median() * 100,
                    "Q5中位数%": b.median() * 100,
                    "corr": score2[v2].corr(y2[v2]),
                }
            )
        summaries.append(
            {
                "假设": f"{name}：通过背离否决检验"
                + ("" if label == "主结果" else f"（{label}）"),
                "样本数": int(valid.sum()),
                "关键统计量": (
                    f"Q1/Q5中位数 {medians[1] * 100:.4f}%/{medians[5] * 100:.4f}%；"
                    f"corr={corr:.4f}"
                    if pd.notna(medians[1]) and pd.notna(medians[5]) and pd.notna(corr)
                    else "样本不足"
                ),
                "判定": verdict,
                "结论": (
                    "通过异号、方向和非动量门槛，仍需独立验证。"
                    if verdict == "支持"
                    else "组样本不足60。"
                    if verdict == "样本不足"
                    else "未通过预设背离否决条件，不宜当作可迁移背离因子。"
                ),
            }
        )
    return rows, tests, periods, sensitivity, summaries


def divergence_analysis(p):
    rows, tests, periods, sensitivity, summaries = b_block(p, p.known, "主结果")
    f_rows, f_tests, f_periods, f_sens, f_sum = b_block(
        mask_filled(p), mask_filled(p).known, "filled置缺失"
    )
    text = (
        "\n## 4. B：五分组与否决检验\n\n"
        + table(rows)
        + "\n### 核心否决表\n\n"
        + table(tests + f_tests)
        + "\n### 固定年代的首尾组\n\n"
        + table(periods)
        + "\n### filled 置缺失后的年代首尾组\n\n"
        + table(f_periods)
        + "\n### 额外可用滞后敏感性\n\n"
        + table(sensitivity + f_sens)
        + "\n### filled 对照五分组\n\n"
        + table(f_rows)
    )
    return text, summaries + f_sum


def segment_rows(p, start, label):
    rows, samples = [], []
    for peak, trough, end in drawdown_segments(p.price, start=start):
        pr = p.price.iloc[trough] / p.price.iloc[peak] - 1
        hr = p.share.iloc[trough] / p.share.iloc[peak] - 1
        limit = len(p) - 1 if end is None else end
        warmup_ok = peak >= C_LOOKBACK
        baseline = p.share.iloc[max(0, peak - C_LOOKBACK) : peak].min()
        seg_min = p.share.iloc[peak : limit + 1].min()
        ratio = hr / pr if pr != 0 else np.nan
        crash = crash_20(p.price, peak, trough)
        intact = bool(seg_min >= baseline) if warmup_ok else None
        filled_used = bool(p.filled_any.iloc[peak : limit + 1].any())
        row = {
            "对照": label,
            "前高日": date_at(p, peak),
            "谷底日": date_at(p, trough),
            "确认日": "未确认" if end is None else date_at(p, end),
            "至谷底日数": trough - peak,
            "至确认/末日数": limit - peak,
            "最大回撤%": -pr * 100,
            "存量变化%": hr * 100,
            "留存率比值": ratio,
            "存量保留%": (1 + hr) * 100,
            "急跌": "是" if crash else "否",
            "台阶预热": "足" if warmup_ok else "不足",
            "台阶完好": "—" if intact is None else ("是" if intact else "否"),
            "段内用到filled": "是" if filled_used else "否",
        }
        sample = {
            "ratio": ratio,
            "intact": intact,
            "crash": crash,
            "filled": filled_used,
        }
        for horizon in (60, 120):
            value = (
                np.nan
                if end is None or end + horizon >= len(p)
                else p.price.iloc[end + horizon] / p.price.iloc[end] - 1
            )
            row[f"确认后{horizon}日%"] = value * 100
            sample[horizon] = value
        rows.append(row)
        if end is not None:
            samples.append(sample)
    return rows, pd.DataFrame(samples)


def cross_table(s, key, labels, label):
    cross = []
    if s.empty:
        return cross
    median = s.ratio.median()
    groups = [
        ("低（<=境内中位）", s.ratio.le(median)),
        ("高（>境内中位）", s.ratio.gt(median)),
    ]
    if key == "crash":
        groups = [(name, s.crash.eq(flag)) for flag, name in labels]
    elif key == "intact":
        known = s.intact.notna()
        groups = [(name, known & s.intact.eq(flag)) for flag, name in labels]
    for h in (60, 120):
        for group, mask in groups:
            r = s.loc[mask, h].dropna()
            cross.append(
                {
                    "对照": label,
                    "分层": key,
                    "前瞻日数": h,
                    "组": group,
                    "有效n": len(r),
                    "上涨": int(r.gt(0).sum()),
                    "持平": int(r.eq(0).sum()),
                    "下跌": int(r.lt(0).sum()),
                    "缺完整前瞻": int(mask.sum() - len(r)),
                    "收益中位数%": r.median() * 100,
                    "收益均值%": r.mean() * 100,
                }
            )
    return cross


def c_summary(s, label):
    dist = distribution(s.ratio if len(s) else [])
    median = s.ratio.median() if len(s) else np.nan
    verdict = "样本不足" if len(s) < 8 else "支持"
    note_075 = (
        "—"
        if len(s) < 8 or pd.isna(dist["Q1"])
        else (
            "0.75在IQR内"
            if dist["Q1"] <= 0.75 <= dist["Q3"]
            else "0.75不在IQR内（仅备注）"
        )
    )
    return dist, {
        "假设": "C：境内下跌段留存率分布基准"
        + ("" if label == "主结果" else f"（{label}）"),
        "样本数": len(s),
        "关键统计量": (
            f"中位数 {fmt(median)}；IQR [{fmt(dist['Q1'])}, {fmt(dist['Q3'])}]；{note_075}"
        ),
        "判定": verdict,
        "结论": (
            "已完成段足够，以境内中位数与IQR为分布基准；比值低=承接强，高=赎回重。"
            if verdict == "支持"
            else "已完成段不足8，境内分布基准样本不足。"
        ),
    }


def decline_analysis(p):
    rows, s = segment_rows(p, 0, "主结果")
    skip_rows, skip_s = segment_rows(p, C_LISTING_SKIP, "跳过前250日")
    filled_p = mask_filled(p)
    filled_rows, filled_s = segment_rows(filled_p, 0, "filled置缺失")
    dist, summary = c_summary(s, "主结果")
    skip_dist, skip_sum = c_summary(skip_s, "跳过前250日")
    filled_dist, filled_sum = c_summary(filled_s, "filled置缺失")
    layers = []
    for frame, tag in (
        (s, "主结果"),
        (skip_s, "跳过前250日"),
        (filled_s, "filled置缺失"),
    ):
        if frame.empty:
            continue
        for name, mask in [
            ("急跌", frame.crash),
            ("非急跌", ~frame.crash),
            ("台阶完好", frame.intact.eq(True)),
            ("台阶不完好", frame.intact.eq(False)),
            ("台阶预热不足", frame.intact.isna()),
        ]:
            layers.append(
                {"对照": tag, "分层": name, **distribution(frame.loc[mask, "ratio"])}
            )
    cross = []
    for frame, tag in ((s, "主结果"), (skip_s, "跳过前250日")):
        cross.extend(cross_table(frame, "ratio", None, tag))
        cross.extend(
            cross_table(frame, "crash", ((True, "急跌"), (False, "非急跌")), tag)
        )
        cross.extend(
            cross_table(
                frame, "intact", ((True, "台阶完好"), (False, "台阶不完好")), tag
            )
        )
    text = (
        "\n## 2. C：全部下跌段\n\n"
        + table(rows)
        + "\n### 已完成段比值分布\n\n"
        + table(
            [
                {"对照": "主结果", **dist},
                {"对照": "跳过前250日", **skip_dist},
                {"对照": "filled置缺失", **filled_dist},
            ]
        )
        + "\n### 按急跌与台阶完好性的比值分布\n\n"
        + table(layers)
        + "\n### 留存率/急跌/台阶与确认后收益方向\n\n"
        + table(cross)
        + "\n### 跳过前250日后的段明细\n\n"
        + table(skip_rows)
        + "\n### filled 置缺失后的段明细\n\n"
        + table(filled_rows)
    )
    return text, [summary, skip_sum, filled_sum]


def premium_series(p):
    research = p.price / p.unit_nav - 1
    tradeable = p.price / p.unit_nav.shift(1) - 1
    return research, tradeable


def d_groups_table(p, score, label):
    groups = rolling_groups(score)
    rows = []
    tests = []
    for h in (5, 10, 20):
        fwd = forward(p.price, h)
        valid = groups.notna() & score.notna() & fwd.notna()
        medians, ns = {}, []
        for q in range(1, 6):
            selected = fwd[valid & groups.eq(q)]
            medians[q] = selected.median()
            ns.append(len(selected.dropna()))
            rows.append(
                {
                    "对照": label,
                    "前瞻日数": h,
                    "组": f"Q{q}",
                    **returns_stats(selected),
                }
            )
        if h == 20:
            tests.append((medians, ns, valid, groups, fwd))
    return rows, tests[0]


def premium_analysis(p):
    research, tradeable = premium_series(p)
    rv = p.ret.rolling(D_RV, min_periods=D_RV).std()
    high = rv.rank(pct=True) > 0.7
    calm = rv.notna() & ~high
    dist_rows = [
        {"序列": "prem_research（同日）", **distribution(research)},
        {"序列": "prem_tradeable（可交易）", **distribution(tradeable)},
        {
            "序列": "prem_research 负溢价（折价）",
            **distribution(research[research.lt(0)]),
        },
        {
            "序列": "prem_tradeable 负溢价（折价）",
            **distribution(tradeable[tradeable.lt(0)]),
        },
    ]
    half = []
    for seq_name, series in (
        ("prem_research", research),
        ("prem_tradeable", tradeable),
    ):
        for state, mask in (
            ("全样本", series.notna()),
            ("高波动（RV20分位>0.7，事后）", high),
            ("平静", calm),
        ):
            stats = ar1_stats(series.where(mask))
            half.append({"序列": seq_name, "状态": state, **stats})
    rows, (medians, ns, valid, groups, fwd20) = d_groups_table(p, tradeable, "主结果")
    share_chg = p.known / p.known.shift(B_CHANGE) - 1
    interact = []
    for q in range(1, 6):
        for name, mask in (
            ("份额20日变化>0", share_chg.gt(0)),
            ("份额20日变化<0", share_chg.lt(0)),
            ("份额20日变化=0", share_chg.eq(0)),
        ):
            selected = fwd20[valid & groups.eq(q) & mask]
            interact.append(
                {
                    "溢价组": f"Q{q}",
                    "份额变化": name,
                    **returns_stats(selected),
                }
            )
    sign_rows = []
    for name, mask in (
        ("折价 prem_tradeable<0", tradeable.lt(0)),
        ("溢价 prem_tradeable>0", tradeable.gt(0)),
        ("平价 =0", tradeable.eq(0)),
    ):
        for h in (5, 10, 20):
            selected = forward(p.price, h)[mask]
            sign_rows.append({"状态": name, "前瞻日数": h, **returns_stats(selected)})
    corr = tradeable[valid].corr(share_chg[valid]) if valid.any() else np.nan
    fp = mask_filled(p)
    _, f_tradeable = premium_series(fp)
    f_rows, (f_medians, f_ns, _, _, _) = d_groups_table(fp, f_tradeable, "filled置缺失")
    f_half = ar1_stats(f_tradeable)
    phi_row = next(
        r for r in half if r["序列"] == "prem_tradeable" and r["状态"] == "全样本"
    )
    phi_ok = phi_row["phi区间"] == "0<phi<1"
    q_ok = pd.notna(medians[1]) and pd.notna(medians[5]) and medians[5] < medians[1]
    verdict = (
        "样本不足"
        if min(ns) < D_GROUP_MIN or phi_row["n"] < 60
        else "支持"
        if phi_ok and q_ok
        else "不支持"
    )
    f_verdict = (
        "样本不足"
        if min(f_ns) < D_GROUP_MIN or f_half["n"] < 60
        else "支持"
        if f_half["phi区间"] == "0<phi<1"
        and pd.notna(f_medians[1])
        and pd.notna(f_medians[5])
        and f_medians[5] < f_medians[1]
        else "不支持"
    )
    summaries = [
        {
            "假设": "D：场内溢价均值回复（可交易口径）",
            "样本数": int(valid.sum()),
            "关键统计量": (
                f"phi={fmt(phi_row['phi'])}；半衰期 {fmt(phi_row['半衰期交易日'])} 日；"
                f"Q1/Q5 20日中位数 {fmt(medians[1] * 100)}%/{fmt(medians[5] * 100)}%；"
                f"corr(溢价,份额20日变化)={fmt(corr)}"
            ),
            "判定": verdict,
            "结论": (
                "可交易溢价呈现可估计半衰期，且高溢价组20日弱于折价组。"
                if verdict == "支持"
                else "AR(1)或五分组样本不足。"
                if verdict == "样本不足"
                else "未同时满足半衰期可估计与高溢价弱于折价。"
            ),
        },
        {
            "假设": "D：场内溢价均值回复（filled置缺失）",
            "样本数": int(sum(f_ns)),
            "关键统计量": (
                f"phi={fmt(f_half['phi'])}；"
                f"Q1/Q5 20日中位数 {fmt(f_medians[1] * 100)}%/{fmt(f_medians[5] * 100)}%"
            ),
            "判定": f_verdict,
            "结论": "filled 对照，口径与主结果相同。",
        },
    ]
    text = (
        "\n## 5. D：场内溢价\n\n"
        + table(dist_rows)
        + "\n### AR(1) 半衰期（分状态为事后标签）\n\n"
        + table(half)
        + "\n### 可交易溢价五分组前瞻收益\n\n"
        + table(rows)
        + "\n### 折价/溢价符号的无条件前瞻\n\n"
        + table(sign_rows)
        + "\n### 可交易溢价组 × 份额20日变化方向（20日前瞻）\n\n"
        + table(interact)
        + "\n### filled 置缺失对照五分组\n\n"
        + table(f_rows)
        + f"\n同日审计：research 与 tradeable 有效日数分别为 {int(research.notna().sum())} / {int(tradeable.notna().sum())}。\n"
    )
    return text, summaries


def self_test():
    rng = np.random.default_rng(20260911)
    price = pd.Series(100 * np.exp(np.cumsum(rng.normal(0, 0.02, 700))))
    share = pd.Series(500 * np.exp(np.cumsum(rng.normal(0, 0.03, 700))))
    known = share.shift(1)
    for full, prefix in zip(a_signals(known), a_signals(known.iloc[:550]), strict=True):
        pd.testing.assert_series_equal(full.iloc[:550], prefix)
    _, _, full_scores = b_scores(price, known)
    _, _, prefix_scores = b_scores(price.iloc[:550], known.iloc[:550])
    for name in full_scores:
        pd.testing.assert_series_equal(
            full_scores[name].iloc[:550], prefix_scores[name]
        )
        pd.testing.assert_series_equal(
            rolling_groups(full_scores[name]).iloc[:550],
            rolling_groups(prefix_scores[name]),
        )
    x = known / known.shift(20) - 1
    y = price / price.shift(20) - 1
    at = 500
    design = np.column_stack([np.ones(250), x.iloc[at - 250 : at]])
    coefficients = np.linalg.lstsq(design, y.iloc[at - 250 : at], rcond=None)[0]
    training_residual = y.iloc[at - 250 : at].to_numpy() - design @ coefficients
    z = (y.iloc[at] - np.array([1, x.iloc[at]]) @ coefficients) / training_residual.std(
        ddof=0
    )
    np.testing.assert_allclose(full_scores["B2回归残差Z"].iloc[at], z, atol=1e-10)
    sample = pd.Series([100.0, 200.0, 220.0, 198.0])
    np.testing.assert_allclose(forward(sample, 2).iloc[1], -0.01)
    assert pd.isna(forward(sample, 2).iloc[-2])
    np.testing.assert_allclose(net_return(0), (1 - COST) ** 2 - 1)
    segment_price = pd.Series([100.0, 110.0, 98.0, 88.0, 95.0, 107.0, 105.0, 90.0])
    assert drawdown_segments(segment_price, start=0) == [(1, 3, 5), (5, 7, None)]
    assert crash_20(segment_price, 1, 3)
    assert not crash_20(pd.Series([100.0] * 25 + [94.0]), 0, 25)
    toy = pd.DataFrame(
        {"date": pd.date_range("2013-07-29", periods=255), "price": np.ones(255) * 100}
    )
    toy.loc[251:, "price"] = [110, 121, 130, 140]
    toy["ret"] = toy.price.pct_change(fill_method=None)
    up, down = pd.Series(False, index=toy.index), pd.Series(False, index=toy.index)
    up.iloc[250], down.iloc[252] = True, True
    metrics, trades, _ = strategy(toy, up, down, start=80)
    np.testing.assert_allclose(metrics[1]["终值（初值1）"], 1.21 * (1 - COST) ** 2)
    assert trades[0]["持有日数"] == 2
    down.iloc[252] = False
    metrics, trades, _ = strategy(toy, up, down, start=80)
    np.testing.assert_allclose(metrics[1]["终值（初值1）"], 1.4 * (1 - COST) ** 2)
    assert trades[0]["末日强平"] == "是"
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
    phi_series = pd.Series(0.5 * (0.8 ** np.arange(80)))
    hl = ar1_stats(phi_series, min_n=60)
    assert hl["phi区间"] == "0<phi<1"
    assert hl["半衰期交易日"] > 0
    known_idx = a_ready_index(pd.Series(np.linspace(100, 200, 200)))
    assert known_idx == A_MA + A_BAND - 1
    return (
        "通过：A/B与滚动分组前缀不变性、独立OLS核对、T+1收益/截尾、成本、"
        "回撤确认/未完成段、急跌定义、仓位生效与末日平仓、"
        "adj_nav与unit_nav收益不可互换、溢价公式、AR(1)半衰期、A预热起点。"
    )


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="Run synthetic accounting/causality checks only; write nothing",
    )
    args = parser.parse_args()
    started = time.perf_counter()
    checks = self_test()
    if args.self_test:
        print(checks)
        print(f"elapsed_seconds={time.perf_counter() - started:.3f}")
        return
    p, audit, info, a0 = read_inputs()
    sections, summaries = [], []
    for analysis in (
        decline_analysis,
        lambda frame: event_analysis(frame, a0),
        divergence_analysis,
        premium_analysis,
    ):
        body, rows = analysis(p)
        sections.append(body)
        summaries.extend(rows)
    for h in (*HORIZONS, 120):
        for i in (a0, a0 + 333, len(p) - h - 1):
            np.testing.assert_allclose(
                np.prod(1 + p.ret.iloc[i + 1 : i + h + 1]) - 1,
                forward(p.price, h).iloc[i],
                atol=1e-12,
            )
    core = [
        row
        for row in summaries
        if "filled" not in row["假设"] and "跳过" not in row["假设"]
    ]
    summary_table = table(core)
    text = DEFINITIONS + "\n## 数据审计\n\n" + table(audit) + "\n" + table(info)
    gaps = []
    for i in p.index[p.date.diff().dt.days.gt(4)]:
        gaps.append(
            {
                "前一研究日": date_at(p, i - 1),
                "当前研究日": date_at(p, i),
                "自然日间隔": (p.date.iloc[i] - p.date.iloc[i - 1]).days,
                "区间复合收益%": p.ret.iloc[i] * 100,
            }
        )
    text += "\n### 报价间隔超过4自然日的明细（保留，不填造报价）\n\n" + table(gaps)
    extreme_returns = [
        {
            "日期": date_at(p, i),
            "单日复合收益%": p.ret.iloc[i] * 100,
            "收盘价": p.price.iloc[i],
        }
        for i in p.index[p.ret.abs().gt(0.10)]
    ]
    text += "\n### 日收益绝对值超过10%的源数据明细（未剔除）\n\n" + table(
        extreme_returns
    )
    text += f"\n软件：Python {sys.version.split()[0]}；pandas {pd.__version__}；NumPy {np.__version__}。\n"
    text += (
        f"\n脚本 SHA256：{hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}。\n"
    )
    text += "\n## 6. 方法成立性核心汇总\n\n" + summary_table
    text += "\n### 敏感性对照（不计入核心判定行）\n\n" + table(
        [row for row in summaries if row not in core]
    )
    text += "".join(sections)
    text += (
        "\n## 校验与风险\n\n"
        + checks
        + " 实际数据的多期限前瞻收益另与逐日收益乘积核对通过；A净值与逐笔净收益连乘核对通过。\n\n"
    )
    text += (
        "- 时点：份额 19:00 入库与 T+1 成交是约定，`shift(1)` 不能替代真实发布时间戳。"
        "额外延后一日只检查敏感性。\n"
        "- C 段长依赖复苏确认；比值不是存量保留百分比；列联不证明因果。"
        "急跌与台阶完好是段属性，确认前不可交易。\n"
        "- A 事件窗口与 B/D 逐日前瞻重叠，名义 n 不是独立样本。"
        "长期上涨可令多数组为正。无条件持有基准未按市场状态匹配。\n"
        "- 境内份额波动量级与价格不同，B 的分位差与残差不可与 GLD 阶段数量级直接混用。\n"
        "- D 的高波动标签用全样本分位，是事后分层；可交易五分组才是滚动阈值。\n"
        "- filled 对照在境内主序列无填充时应与主结果一致；若不一致须先查数据。\n"
        "- 本报告是 518880 历史描述性验证，不能替代实盘建议或交易指令。\n"
    )
    text += "\n报告不写运行时间戳；运行耗时由命令标准输出给出，以保证同输入同代码的报告字节幂等。\n"
    output = ROOT / "data/analysis/stage3_cn_report.md"
    output.parent.mkdir(parents=True, exist_ok=True)
    if not output.exists() or output.read_text() != text:
        temporary = output.with_suffix(".md.tmp")
        temporary.write_text(text)
        temporary.replace(output)
    print(summary_table)
    print(
        json.dumps(
            {
                "report": str(output),
                "sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
                "elapsed_seconds": round(time.perf_counter() - started, 3),
                "checks": checks,
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    run()
