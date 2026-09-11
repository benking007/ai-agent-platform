#!/usr/bin/env python3
"""Reproducible, offline GLD/XAUUSD methodology checks; never writes a database."""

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
WARMUP = 250
HORIZONS = (5, 10, 20, 60)

DEFINITIONS = """# 黄金因子研究：阶段 2 方法论验证

## 先验定义与判定口径（代码固定，不按结果调参）

- 只读取阶段 1 的 `raw/gld.csv` 与 `raw/xauusd.csv`，不使用起点较晚的 A 股 panel，不联网、不连接或写入数据库。输入 SHA256、软件版本与输出口径均记录在本报告。
- XAUUSD 使用且只使用 `bid_close`。沿用阶段 1 的日期标签解释：FX 源日期 +1 自然日为研究日期；研究日历保留其中周一至周五的有效报价行，不另造交易所节假日。周末行合并到下一保留报价间的收益，所有“交易日”指该报价日历的观测步数。收益由保留报价的日收益 `P_t/P_(t-1)-1` 复合，等价于跨周末复合原始报价收益；不使用源 pct_change。
- 持仓描述序列 H：GLD 原始日期 <= 研究日的最近吨数；因子序列 K：GLD 原始日期 +1 自然日 <= 研究日的最近吨数。K 是次日可用的保守假设；最多前填 7 自然日，不后填。确切收盘/公告时刻缺失，因此另给额外延后一个研究日的 A/B 敏感性结果。H 仅用于事后顶底与下跌段归因。
- 联合历史从 K 首个有效值开始，前 250 个研究日作为共同预热（降低 GLD 上市初期募集干扰）。所有方法主样本从第 251 行开始，前置窗口可使用预热数据。源非正值、重复日期直接报错；过期持仓导致报错，禁止静默删除日历行或算跨空值收益。
- 前瞻 h 日收益为 `prod(1+r[t+1:t+h+1])-1 = P_(t+h)/P_t-1`，第一个计入的日收益是 T+1，绝不计入信号日收益。不足完整 h 日的样本剔除。按信号日收盘作为持有基准，实际成交滑点/公告时点需境内迁移时补齐。事件独立往返净收益为 `(1+gross)*(1-0.0005)^2-1`，单边 5bp；资金曲线按实际开平仓次数扣费。

### 1. 顶底（仅事后描述，不能充当实时信号）

- 价格与 H 分别检测：中心日前后各 30 个研究日（共 61 点，约 60 日窗口）的局部最高/最低；同值平台选第一个满足者。必须有完整右侧 30 日。
- 顶部此前最多 250 日内从低点上涨至少 10%，此后最多 250 日内回撤至少 10%；底部此前最多 250 日内下跌至少 10%，此后最多 250 日内反弹至少 10%。尾部允许不足 250 日但必须实际观察到反转，未确认尾部不算极值。确认日为右侧局部窗口完成日与首次阈值反转日的较晚者。
- 同类极值间距至少 30 日：按时间扫描，距离不足则保留更极端者，同值留早者；顶与底间不强制交替。极值日期必须处在共同主样本内。
- 同类价格/持仓极值最大匹配距离 126 个研究日；按绝对距离最小优先、同距先价格日期再持仓日期，贪心一对一匹配。允许两种方向，不凭预期方向挑选；未配对单列。顶部滞后 = 持仓顶索引−价格顶索引；底部领先 = 价格底索引−持仓底索引，正值分别支持所述方向；同时给自然日差。
- 按价格极值年份分组：2007–09、2010–13、2014–16、2019–21、2022–23、2024–26，其余为“其他”。敏感性固定检查匹配半径 63/126/250，以及中心半窗 20/30/45（极值间隔仍为 30）。
- 补充覆盖审计：对上述固定年份区间分别取价格/H 的区间最高与最低（同值取最早），列出日期差、边界极值、是否通过主规则。不将这种区间极值强行加入主配对分布。该审计用于暴露被10%过滤或匹配距离排除的重要周期，不能当作另一套实时信号。
- “约18日/约7日重复出现”的描述性支持条件：配对 n>=8、正值比例>=60%、中位数>0，且中位数距相应目标不超过 10 个研究日；否则不支持，n<8 为样本不足。容差仅为本次操作定义，不是置信区间。

### 2. C：下跌段留存率

- 主样本起点开始维护运行前高；前高回撤达到 10% 才激活下跌段，段起点追溯到该前高。激活后跟踪最低收盘，直到收盘回到原前高的 97% 以上，或严格高于此前 20 日最高收盘（不含当日），且确认日在谷底之后。确认即结束，下一段从确认日重设前高，段间不重叠。
- 最大回撤/价格变化为 `P_谷底/P_前高-1`；持仓变化为 `H_谷底/H_前高-1`；留存率按用户定义为两者比值。负值代表金价下跌时持仓增加，较高正值代表赎回更重，不能把较高比值自动解释成较强留存。另列实际存量保留比例 H_谷底/H_前高。
- 时长同时列前高至谷底、前高至确认。台阶完好 = 前高至确认（未完成则至样本末）的 H 最小值不低于前高之前 60 日的 H 最小值。它是段属性，只有确认后可观察。
- 后续 60/120 日收益从确认日之后计算；绝不从事后谷底起算可交易收益。样本末未确认段列出但不纳入已完成段分布或列联表。
- 比值分布给 min/Q1/median/Q3/max/mean。0.75 代表性定义：已完成段 n>=8，0.75 落在 IQR 内且距中位数<=0.25；否则不支持，n<8 样本不足。列联表按全样本已完成段中位数分高/低，仅作描述，非实时分组、不做显著性检验。

### 3. A：存量台阶突破

- M=K 的 MA20；上/下沿分别是此前 60 日 M 的 max/min（先 shift(1)，不含当日）。区间使用同一个 MA20 序列。首次满足 M>上沿且前一天该不等式不成立为上穿事件；首次 M<下沿且前一天不成立为下穿事件。主样本内全部上穿均纳入事件研究，包括已持仓时的再次上穿，故前瞻窗口可能重叠。
- 对每个上穿列 5/10/20/60 日毛/净收益，并汇总均值/中位数/胜率。对照为同一主样本所有满足完整前瞻窗口的日期直接持有，亦扣同样往返成本。另列固定子期间结果以识别单一时代贡献。
- 资金曲线为单一资金、空仓收到上穿才开多，持仓收到下穿平仓，不叠仓；信号收盘后下一个日收益才生效，样本末强制平仓，现金收益为零。对照是在完全相同起止日期一次买入并持有金价；同时列实际持仓区间逐笔直接持有的毛/净收益（与复合日收益核对）。净值是黄金报价上的模型组合，不是 GLD 或 518880 实盘净值。
- A 描述性支持条件：完整 60 日事件 n>=20，净中位数>0、净胜率>50%，且净平均收益高于同期间无条件 60 日持有均值；否则不支持，n<20 样本不足。不是风险调整 alpha 或显著性证明。

### 4. B：背离否决检验

- x=P/P.shift(20)-1，y=K/K.shift(20)-1。B1 = y 的滚动分位−x 的滚动分位，250 日窗口、min_periods=60，当前值包含在窗口中，平值用平均秩/有效样本数。
- B2 用此前完整 250 对 (x,y) 拟合带截距 OLS（训练窗口严格 shift(1)），当日残差除以该训练样本的残差总体标准差；不使用未来数据或未来拟合参数，零方差置缺失。
- 每天按该分数此前最多 250 个有效日（至少 60）的 20/40/60/80% 分位阈值分为 Q1–Q5，相等归较低组；阈值 shift(1)。这是实时滚动五分组，组样本数不要求相等，不用全历史 quantile 回看分组。
- 列各组前瞻 20 日收益中位数、均值、胜率与样本数；最高/最低组中位数乘积<0 才通过异号检验。相关系数为同一有效评估样本的 Pearson corr(B,x)，同时报告绝对值；|corr|>0.7（包括反向动量）判动量换皮。
- 每组 n>=60、Q5/Q1 异号且 Q5>Q1、|corr|<=0.7 才记“支持”；不满足记“不支持”，任一组 n<60 为“样本不足”。通过仅表示未被本轮否决，不代表预测显著有效。另给固定年代分组及额外一天可用滞后敏感性。

### 5. D：溢价

- 必须有同一 GLD 每份收盘价与每份 NAV 的同币种同日序列才可算 price/NAV−1。阶段 1 raw 已含库中 nav_usd 的快照，先核对字段语义；总 NAV 与 XAUUSD 每盎司价格不可直接相除，不用 NAV/持仓盎司伪造 ETF 份额溢价。如缺 GLD 每份收盘价/NAV，则标“需补数据、样本不足”，不估计半衰期。

以上门槛均为描述性筛选约定；不做显著性检验、不调优窗口，相关/事后配对不证明因果，未实施多重检验校正。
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
        "正值比例%": 100 * s.gt(0).mean(),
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
    for start, end, name in [
        (2007, 2009, "2007–09（约2008）"),
        (2010, 2013, "2010–13"),
        (2014, 2016, "2014–16"),
        (2019, 2021, "2019–21（约2020）"),
        (2022, 2023, "2022–23"),
        (2024, 2026, "2024–26"),
    ]:
        if start <= year <= end:
            return name
    return "其他"


def read_inputs():
    source = {}
    audit = []
    for name, fields in [("gld", ["tons"]), ("xauusd", ["bid_close"])]:
        path = ROOT / "data/raw" / f"{name}.csv"
        d = (
            pd.read_csv(path, parse_dates=["date"])
            .sort_values("date")
            .reset_index(drop=True)
        )
        if d.date.isna().any() or d.date.duplicated().any():
            raise ValueError(f"{name}: invalid/duplicate dates")
        for field in fields:
            d[field] = pd.to_numeric(d[field], errors="raise")
            if not np.isfinite(d[field]).all() or d[field].le(0).any():
                raise ValueError(f"{name}: nonpositive/nonfinite {field}")
        audit.append(
            {
                "文件": path.name,
                "行数": len(d),
                "起点": date_at(d, 0),
                "终点": date_at(d, len(d) - 1),
                "SHA256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }
        )
        source[name] = d
    p = source["xauusd"][["date", "bid_close"]].rename(
        columns={"date": "source_date", "bid_close": "price"}
    )
    p["date"] = p.source_date + pd.Timedelta(days=1)
    weekends = int(p.date.dt.dayofweek.ge(5).sum())
    p = p[p.date.dt.dayofweek.lt(5)].copy()
    for col, delay in [("holding", 0), ("known", 1)]:
        g = source["gld"][["date", "tons"]].rename(
            columns={"date": f"{col}_source", "tons": col}
        )
        g[f"{col}_available"] = g[f"{col}_source"] + pd.Timedelta(days=delay)
        p = pd.merge_asof(
            p, g, left_on="date", right_on=f"{col}_available", direction="backward"
        )
        p[f"{col}_age"] = (p.date - p[f"{col}_available"]).dt.days
        p.loc[p[f"{col}_age"].gt(7), col] = np.nan
    p = p.loc[p.known.first_valid_index() :].reset_index(drop=True)
    if p[["holding", "known"]].isna().any().any():
        raise ValueError(
            "Holdings gaps exceed 7 days; do not silently compress calendar"
        )
    if len(p) <= WARMUP + 250:
        raise ValueError("Insufficient common history")
    assert p.known_source.lt(p.date).all()
    p["ret"] = p.price.pct_change(fill_method=None)
    info = [
        {"指标": "原始周末研究日期行数（并入下一报价收益）", "值": weekends},
        {"指标": "联合报价日数（含预热）", "值": len(p)},
        {"指标": "联合历史区间", "值": f"{date_at(p, 0)} 至 {date_at(p, len(p) - 1)}"},
        {"指标": "主样本报价日数", "值": len(p) - WARMUP},
        {
            "指标": "主样本区间",
            "值": f"{date_at(p, WARMUP)} 至 {date_at(p, len(p) - 1)}",
        },
        {
            "指标": "主样本跨度（自然年，365.25日/年）",
            "值": (p.date.iloc[-1] - p.date.iloc[WARMUP]).days / 365.25,
        },
        {
            "指标": "K 前填行数（可用日期早于研究日）",
            "值": int(p.known_age.gt(0).sum()),
        },
        {"指标": "K 最大前填自然日数", "值": int(p.known_age.max())},
        {"指标": "研究报价最大间隔（自然日）", "值": int(p.date.diff().dt.days.max())},
        {
            "指标": "研究日收益绝对值>10%行数（保留）",
            "值": int(p.ret.abs().gt(0.10).sum()),
        },
    ]
    return p, source, audit, info


def extrema(series, kind, half=30, start=WARMUP):
    values = np.asarray(series, dtype=float)
    candidates = []
    for i in range(max(half, start), len(values) - half):
        local = values[i - half : i + half + 1]
        peak = values[i]
        # A flat plateau is one extremum, even if it lasts over 30 sessions.
        if i > 0 and values[i - 1] == peak:
            continue
        extreme = np.max(local) if kind == "top" else np.min(local)
        if peak != extreme:
            continue
        left = values[max(0, i - 250) : i]
        right = values[i + 1 : min(len(values), i + 251)]
        if kind == "top":
            before = peak / left.min() - 1 >= 0.10
            reverse = np.flatnonzero(right / peak - 1 <= -0.10)
        else:
            before = peak / left.max() - 1 <= -0.10
            reverse = np.flatnonzero(right / peak - 1 >= 0.10)
        if not before or not len(reverse):
            continue
        item = {"i": i, "confirm": max(i + half, i + 1 + int(reverse[0]))}
        if candidates and i - candidates[-1]["i"] < 30:
            old = values[candidates[-1]["i"]]
            if (kind == "top" and peak > old) or (kind == "bottom" and peak < old):
                candidates[-1] = item
        else:
            candidates.append(item)
    return candidates


def pair_extrema(prices, holdings, radius=126):
    candidates = sorted(
        (abs(p["i"] - h["i"]), p["i"], h["i"])
        for p in prices
        for h in holdings
        if abs(p["i"] - h["i"]) <= radius
    )
    used_p, used_h, pairs = set(), set(), []
    for _, p, h in candidates:
        if p not in used_p and h not in used_h:
            pairs.append((p, h))
            used_p.add(p)
            used_h.add(h)
    return sorted(pairs)


def turning_analysis(p):
    detail, stats, counts, unmatched, sensitivity, summary = [], [], [], [], [], []
    for kind, label, target in [
        ("top", "顶部滞后约18日", 18),
        ("bottom", "底部领先约7日", 7),
    ]:
        ep = extrema(p.price, kind)
        eh = extrema(p.holding, kind)
        pairs = pair_extrema(ep, eh)
        diffs = [(h - a) * (1 if kind == "top" else -1) for a, h in pairs]
        dist = distribution(diffs)
        stats.append({"假设": label, **dist})
        counts.append(
            {
                "类型": kind,
                "价格极值": len(ep),
                "持仓极值": len(eh),
                "配对": len(pairs),
                "未配对价格": len(ep) - len(pairs),
                "未配对持仓": len(eh) - len(pairs),
            }
        )
        for a, h in pairs:
            detail.append(
                {
                    "类型": kind,
                    "周期": era(p.date.iloc[a].year),
                    "价格极值日": date_at(p, a),
                    "持仓极值日": date_at(p, h),
                    "价格": p.price.iloc[a],
                    "持仓吨数": p.holding.iloc[h],
                    "有符号研究日差": (h - a) * (1 if kind == "top" else -1),
                    "有符号自然日差": (p.date.iloc[h] - p.date.iloc[a]).days
                    * (1 if kind == "top" else -1),
                    "价格确认日": date_at(
                        p, next(e["confirm"] for e in ep if e["i"] == a)
                    ),
                    "持仓确认日": date_at(
                        p, next(e["confirm"] for e in eh if e["i"] == h)
                    ),
                }
            )
        for name, items, used in [
            ("价格", ep, {a for a, _ in pairs}),
            ("持仓", eh, {h for _, h in pairs}),
        ]:
            for item in items:
                if item["i"] not in used:
                    unmatched.append(
                        {
                            "类型": kind,
                            "序列": name,
                            "日期": date_at(p, item["i"]),
                            "确认日": date_at(p, item["confirm"]),
                        }
                    )
        supported = (
            dist["中位数"] > 0
            and dist["正值比例%"] >= 60
            and abs(dist["中位数"] - target) <= 10
        )
        verdict = "样本不足" if len(pairs) < 8 else "支持" if supported else "不支持"
        summary.append(
            {
                "假设": label,
                "样本数": len(pairs),
                "关键统计量": f"中位数 {fmt(dist['中位数'])} 日；均值 {fmt(dist['均值'])} 日；正值 {fmt(dist['正值比例%'])}%",
                "判定": verdict,
                "结论": "仅合格配对达到门槛，不能外推未配对周期。"
                if verdict == "支持"
                else "不足以重复确认短样本的目标时差。",
            }
        )
        for half, radius in [(30, 63), (30, 126), (30, 250), (20, 126), (45, 126)]:
            pairs_s = pair_extrema(
                extrema(p.price, kind, half), extrema(p.holding, kind, half), radius
            )
            sensitivity.append(
                {
                    "类型": kind,
                    "中心半窗": half,
                    "匹配半径": radius,
                    **distribution(
                        [(h - a) * (1 if kind == "top" else -1) for a, h in pairs_s]
                    ),
                }
            )
    frame = pd.DataFrame(detail)
    cycles = []
    cycle_names = [
        "2007–09（约2008）",
        "2010–13",
        "2014–16",
        "2019–21（约2020）",
        "2022–23",
        "2024–26",
        "其他",
    ]
    for cycle in cycle_names:
        for kind in ("top", "bottom"):
            values = (
                frame.loc[
                    (frame["周期"] == cycle) & (frame["类型"] == kind), "有符号研究日差"
                ]
                if not frame.empty
                else []
            )
            cycles.append({"周期": cycle, "类型": kind, **distribution(values)})
    coverage = []
    for lo, hi in [
        (2007, 2009),
        (2010, 2013),
        (2014, 2016),
        (2019, 2021),
        (2022, 2023),
        (2024, 2026),
    ]:
        period = p.loc[p.date.dt.year.between(lo, hi) & (p.index >= WARMUP)]
        if period.empty:
            continue
        for kind in ("top", "bottom"):
            a = int(period.price.idxmax() if kind == "top" else period.price.idxmin())
            h = int(
                period.holding.idxmax() if kind == "top" else period.holding.idxmin()
            )
            ep = extrema(p.price, kind)
            eh = extrema(p.holding, kind)
            accepted = (a, h) in pair_extrema(ep, eh)
            reasons = []
            if a not in {e["i"] for e in ep}:
                reasons.append("价格未通过局部/10%规则")
            if h not in {e["i"] for e in eh}:
                reasons.append("持仓未通过局部/10%规则")
            if abs(h - a) > 126:
                reasons.append("距离超过126日")
            if not accepted and not reasons:
                reasons.append("一对一最近匹配选择了其他极值")
            coverage.append(
                {
                    "固定区间": f"{lo}–{hi}",
                    "类型": kind,
                    "价格极值日": date_at(p, a),
                    "价格": p.price.iloc[a],
                    "持仓极值日": date_at(p, h),
                    "吨数": p.holding.iloc[h],
                    "有符号研究日差": (h - a) * (1 if kind == "top" else -1),
                    "有符号自然日差": (p.date.iloc[h] - p.date.iloc[a]).days
                    * (1 if kind == "top" else -1),
                    "任一极值在区间首尾": "是"
                    if a in (period.index[0], period.index[-1])
                    or h in (period.index[0], period.index[-1])
                    else "否",
                    "纳入主配对": "是" if accepted else "否",
                    "排除原因": "；".join(reasons) if reasons else "—",
                }
            )
    text = (
        "\n## 1. 顶底配对结果\n\n"
        + table(counts)
        + "\n### 时差分布（研究日）\n\n"
        + table(stats)
        + "\n### 周期分布（零样本不代表不存在周期）\n\n"
        + table(cycles)
        + "\n### 固定周期区间极值覆盖审计（不并入主分布）\n\n"
        + table(coverage)
        + "\n### 每一对极值及确认日\n\n"
        + table(detail)
        + "\n### 未配对极值\n\n"
        + table(unmatched)
        + "\n### 固定参数敏感性\n\n"
        + table(sensitivity)
    )
    return text, summary


def drawdown_segments(price, start=WARMUP):
    values = np.asarray(price, dtype=float)
    peak = start
    active = False
    trough = start
    segments = []
    for i in range(start + 1, len(values)):
        if not active:
            if values[i] > values[peak]:
                peak = i
            if values[i] / values[peak] - 1 <= -0.10:
                active = True
                trough = i
        if active:
            if values[i] < values[trough]:
                trough = i
            recovered = values[i] >= 0.97 * values[peak]
            new_high = values[i] > values[max(0, i - 20) : i].max()
            if i > trough and (recovered or new_high):
                segments.append((peak, trough, i))
                peak, trough, active = i, i, False
    if active:
        segments.append((peak, trough, None))
    return segments


def decline_analysis(p):
    rows, samples = [], []
    for peak, trough, end in drawdown_segments(p.price):
        pr = p.price.iloc[trough] / p.price.iloc[peak] - 1
        hr = p.holding.iloc[trough] / p.holding.iloc[peak] - 1
        limit = len(p) - 1 if end is None else end
        baseline = p.holding.iloc[max(0, peak - 60) : peak].min()
        seg_min = p.holding.iloc[peak : limit + 1].min()
        ratio = hr / pr
        row = {
            "前高日": date_at(p, peak),
            "谷底日": date_at(p, trough),
            "确认日": "未确认" if end is None else date_at(p, end),
            "至谷底日数": trough - peak,
            "至确认/末日数": limit - peak,
            "最大回撤%": -pr * 100,
            "存量变化%": hr * 100,
            "留存率比值": ratio,
            "存量保留%": (1 + hr) * 100,
            "此前60日H低点": baseline,
            "段内H低点": seg_min,
            "台阶完好": "是" if seg_min >= baseline else "否",
        }
        sample = {"ratio": ratio, "intact": seg_min >= baseline}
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
    s = pd.DataFrame(samples, columns=["ratio", "intact", 60, 120])
    dist = distribution(s.ratio)
    median = s.ratio.median()
    cross = []
    for h in (60, 120):
        for group, mask in [
            ("低（<=全样本中位）", s.ratio.le(median)),
            ("高（>全样本中位）", s.ratio.gt(median)),
        ]:
            r = s.loc[mask, h].dropna()
            cross.append(
                {
                    "前瞻日数": h,
                    "留存率组": group,
                    "有效n": len(r),
                    "上涨": int(r.gt(0).sum()),
                    "持平": int(r.eq(0).sum()),
                    "下跌": int(r.lt(0).sum()),
                    "缺完整前瞻": int(mask.sum() - len(r)),
                    "收益中位数%": r.median() * 100,
                    "收益均值%": r.mean() * 100,
                }
            )
    supported = dist["Q1"] <= 0.75 <= dist["Q3"] and abs(median - 0.75) <= 0.25
    verdict = "样本不足" if len(s) < 8 else "支持" if supported else "不支持"
    summary = {
        "假设": "C：留存率0.75有代表性",
        "样本数": len(s),
        "关键统计量": f"中位数 {fmt(median)}；IQR [{fmt(dist['Q1'])}, {fmt(dist['Q3'])}]",
        "判定": verdict,
        "结论": "0.75满足本次中心位置门槛。"
        if verdict == "支持"
        else "不宜把0.75固定为通用回撤留存基准。",
    }
    text = (
        "\n## 2. C：全部下跌段\n\n"
        + table(rows)
        + "\n### 已完成段比值分布\n\n"
        + table([dist])
        + "\n### 留存率高低与确认后收益方向\n\n"
        + table(cross)
    )
    return text, [summary]


def a_signals(known):
    ma = known.rolling(20, min_periods=20).mean()
    upper = ma.shift(1).rolling(60, min_periods=60).max()
    lower = ma.shift(1).rolling(60, min_periods=60).min()
    high, low = ma.gt(upper), ma.lt(lower)
    return high & ~high.shift(1, fill_value=False), low & ~low.shift(
        1, fill_value=False
    )


def strategy(p, up, down):
    n = len(p)
    pos = np.zeros(n)
    turnover = np.zeros(n)
    opened = None
    trades = []
    for i in range(WARMUP, n):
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
    gross_curve = pd.Series(np.cumprod(gross_factors[WARMUP:]))
    net_curve = pd.Series(np.cumprod(net_factors[WARMUP:]))
    bh = p.price.iloc[WARMUP:].reset_index(drop=True) / p.price.iloc[WARMUP]
    bh_net = bh * (1 - COST)
    bh_net.iloc[-1] *= 1 - COST
    if trades:
        np.testing.assert_allclose(
            net_curve.iloc[-1],
            np.prod([1 + r["净收益%"] / 100 for r in trades]),
            rtol=1e-12,
        )
    years = (p.date.iloc[-1] - p.date.iloc[WARMUP]).days / 365.25
    metrics = []
    for name, curve, exposure, count in [
        ("A 毛净值", gross_curve, lagpos[WARMUP + 1 :].mean(), len(trades)),
        ("A 扣费净值", net_curve, lagpos[WARMUP + 1 :].mean(), len(trades)),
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
        {"date": p.date.iloc[WARMUP:].to_numpy(), "A": net_curve, "BH": bh_net}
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


def event_analysis(p):
    up, down = a_signals(p.known)
    mask = up & (p.index >= WARMUP)
    events = list(p.index[mask])
    aggregate, detail = [], []
    for h in HORIZONS:
        fwd = forward(p.price, h)
        for name, selected in [
            ("上穿事件", fwd[mask]),
            ("同期任意日直接持有", fwd.iloc[WARMUP:]),
        ]:
            aggregate.append(
                {"组别": name, "前瞻日数": h, "口径": "毛", **returns_stats(selected)}
            )
            aggregate.append(
                {
                    "组别": name,
                    "前瞻日数": h,
                    "口径": "净",
                    **returns_stats(net_return(selected)),
                }
            )
    for i in events:
        row = {"信号日": date_at(p, i)}
        for h in HORIZONS:
            value = forward(p.price, h).iloc[i]
            row[f"{h}日毛%"] = value * 100
            row[f"{h}日净%"] = net_return(value) * 100
        detail.append(row)
    subperiods = []
    f60 = forward(p.price, 60)
    for lo, hi in [(2005, 2012), (2013, 2019), (2020, 2026)]:
        period = p.date.dt.year.between(lo, hi) & (p.index >= WARMUP)
        for name, selected in [
            ("上穿事件", f60[period & up]),
            ("同期任意日直接持有", f60[period]),
        ]:
            subperiods.append(
                {
                    "时期": f"{lo}–{hi}",
                    "组别": name,
                    **returns_stats(net_return(selected)),
                }
            )
    extra_up, _ = a_signals(p.known.shift(1))
    extra = net_return(f60[extra_up & (p.index >= WARMUP)])
    sensitivity = [
        {"额外持仓滞后日数": 0, **returns_stats(net_return(f60[mask]))},
        {"额外持仓滞后日数": 1, **returns_stats(extra)},
    ]
    r = net_return(f60[mask]).dropna()
    bench = net_return(f60.iloc[WARMUP:]).dropna()
    supported = r.median() > 0 and r.gt(0).mean() > 0.5 and r.mean() > bench.mean()
    verdict = "样本不足" if len(r) < 20 else "支持" if supported else "不支持"
    summary = {
        "假设": "A：台阶突破后金价偏强",
        "样本数": len(r),
        "关键统计量": f"60日净均值 {r.mean() * 100:.4f}%（基准 {bench.mean() * 100:.4f}%）；净中位数 {r.median() * 100:.4f}%；胜率 {r.gt(0).mean() * 100:.4f}%",
        "判定": verdict,
        "结论": "事件效应达到筛选门槛；不代表择时净值优于持有。"
        if verdict == "支持"
        else "未达到描述性事件筛选门槛。",
    }
    metrics, trades, annual = strategy(p, up, down)
    count = [
        {
            "上穿事件总数": len(events),
            "下穿事件总数": int((down & (p.index >= WARMUP)).sum()),
            "实际往返笔数": len(trades),
            "主样本起点": date_at(p, WARMUP),
            "主样本终点": date_at(p, len(p) - 1),
        }
    ]
    text = (
        "\n## 3. A：事件研究与资金曲线\n\n"
        + table(count)
        + "\n### 事件收益与同期直接持有对照\n\n"
        + table(aggregate)
        + "\n### 固定年代的60日净收益\n\n"
        + table(subperiods)
        + "\n### 额外可用滞后敏感性（60日净收益）\n\n"
        + table(sensitivity)
        + "\n### 同期单一资金组合\n\n"
        + table(metrics)
        + "\n### 年度关键图表数据\n\n"
        + table(annual)
        + "\n### 每个上穿事件的完整前瞻（缺失表示样本末截尾）\n\n"
        + table(detail)
        + "\n### 实际交易区间直接持有对照\n\n"
        + table(trades)
    )
    return text, [summary]


def b_scores(price, known):
    x = price / price.shift(20) - 1
    y = known / known.shift(20) - 1
    b1 = y.rolling(250, min_periods=60).rank(pct=True) - x.rolling(
        250, min_periods=60
    ).rank(pct=True)
    xp, yp = x.shift(1), y.shift(1)
    mx, my = xp.rolling(250).mean(), yp.rolling(250).mean()
    vx, vy = xp.rolling(250).var(ddof=0), yp.rolling(250).var(ddof=0)
    cov = xp.rolling(250).cov(yp, ddof=0)
    beta = cov / vx.where(vx.gt(0))
    residual_sd = (vy - cov * beta).clip(lower=0).pow(0.5)
    b2 = (y - my - beta * (x - mx)) / residual_sd.where(residual_sd.gt(1e-12))
    return x, {"B1分位差": b1, "B2回归残差Z": b2}


def rolling_groups(score):
    past = score.shift(1).rolling(250, min_periods=60)
    cuts = pd.concat([past.quantile(q) for q in (0.2, 0.4, 0.6, 0.8)], axis=1)
    groups = cuts.lt(score, axis=0).sum(axis=1) + 1
    return groups.where(cuts.notna().all(axis=1) & score.notna())


def divergence_analysis(p):
    x, scores = b_scores(p.price, p.known)
    fwd = forward(p.price, 20)
    rows, tests, periods, sensitivity, summaries = [], [], [], [], []
    for name, score in scores.items():
        groups = rolling_groups(score)
        valid = groups.notna() & score.notna() & fwd.notna() & (p.index >= WARMUP)
        medians, ns = {}, []
        for q in range(1, 6):
            selected = fwd[valid & groups.eq(q)]
            medians[q] = selected.median()
            ns.append(len(selected))
            rows.append({"版本": name, "组": f"Q{q}", **returns_stats(selected)})
        corr = score[valid].corr(x[valid])
        opposite = medians[1] * medians[5] < 0
        skin = abs(corr) > 0.7
        supported = opposite and medians[5] > medians[1] and not skin
        verdict = "样本不足" if min(ns) < 60 else "支持" if supported else "不支持"
        tests.append(
            {
                "版本": name,
                "有效n": int(valid.sum()),
                "Q1中位数%": medians[1] * 100,
                "Q5中位数%": medians[5] * 100,
                "Q5−Q1百分点": (medians[5] - medians[1]) * 100,
                "异号": "是" if opposite else "否",
                "corr(B,价格20日动量)": corr,
                "绝对相关": abs(corr),
                "动量换皮": "是" if skin else "否",
                "判定": verdict,
            }
        )
        for lo, hi in [(2005, 2012), (2013, 2019), (2020, 2026)]:
            period = valid & p.date.dt.year.between(lo, hi)
            a, b = fwd[period & groups.eq(1)], fwd[period & groups.eq(5)]
            periods.append(
                {
                    "版本": name,
                    "时期": f"{lo}–{hi}",
                    "Q1 n": len(a),
                    "Q5 n": len(b),
                    "Q1中位数%": a.median() * 100,
                    "Q5中位数%": b.median() * 100,
                    "异号": "是" if a.median() * b.median() < 0 else "否",
                    "corr": score[period].corr(x[period]),
                }
            )
        for delay in (0, 1):
            x2, scores2 = b_scores(p.price, p.known.shift(delay))
            score2 = scores2[name]
            group2 = rolling_groups(score2)
            v2 = group2.notna() & fwd.notna() & (p.index >= WARMUP)
            a, b = fwd[v2 & group2.eq(1)], fwd[v2 & group2.eq(5)]
            sensitivity.append(
                {
                    "版本": name,
                    "额外滞后日数": delay,
                    "n": int(v2.sum()),
                    "Q1中位数%": a.median() * 100,
                    "Q5中位数%": b.median() * 100,
                    "corr": score2[v2].corr(x2[v2]),
                }
            )
        summaries.append(
            {
                "假设": f"{name}：通过背离否决检验",
                "样本数": int(valid.sum()),
                "关键统计量": f"Q1/Q5中位数 {medians[1] * 100:.4f}%/{medians[5] * 100:.4f}%；corr={corr:.4f}",
                "判定": verdict,
                "结论": "通过异号、方向和非动量门槛，仍需独立验证。"
                if verdict == "支持"
                else "未通过预设背离否决条件，不宜直接迁移。",
            }
        )
    text = (
        "\n## 4. B：五分组与否决检验\n\n"
        + table(rows)
        + "\n### 核心否决表\n\n"
        + table(tests)
        + "\n### 固定年代的首尾组\n\n"
        + table(periods)
        + "\n### 额外可用滞后敏感性\n\n"
        + table(sensitivity)
    )
    return text, summaries


def premium_analysis(source):
    g = source["gld"]
    nav = pd.to_numeric(g.get("nav_usd", pd.Series(dtype=float)), errors="coerce")
    rows = [
        {
            "字段/数据": "GLD nav_usd 非空记录",
            "可用样本数": int(nav.notna().sum()),
            "说明": "源解析器 composite_routes/gold_market_extra.py:parse_gld_xlsx_history 取 raw[10]，注释为 Total NAV；不是每份 NAV。",
        },
        {
            "字段/数据": "GLD 每份收盘价 + 同日每份 NAV",
            "可用样本数": 0,
            "说明": "阶段1快照没有这两个字段；XAUUSD 是美元/盎司，不能替代 GLD 美元/份。",
        },
    ]
    text = (
        "\n## 5. D：字段语义检查\n\n"
        + table(rows)
        + "\n需补数据：GLD 同日每份收盘价、每份 NAV 及发布时间。库表的 nav_usd 已随阶段1快照取得，但为总资产口径；不重复读库，也不对单位不一致的伪溢价拟合 AR(1)。本次半衰期：不可估计。\n"
    )
    summary = {
        "假设": "D：GLD溢价均值回复",
        "样本数": 0,
        "关键统计量": f"总NAV {int(nav.notna().sum())}行；有效每份溢价0行",
        "判定": "样本不足",
        "结论": "需补GLD每份收盘价与每份NAV。",
    }
    return text, [summary]


def self_test():
    # Causality: appending arbitrary future observations cannot change past signals.
    rng = np.random.default_rng(20260911)
    price = pd.Series(100 * np.exp(np.cumsum(rng.normal(0, 0.02, 700))))
    known = pd.Series(500 * np.exp(np.cumsum(rng.normal(0, 0.01, 700))))
    for full, prefix in zip(a_signals(known), a_signals(known.iloc[:550]), strict=True):
        pd.testing.assert_series_equal(full.iloc[:550], prefix)
    _, full_scores = b_scores(price, known)
    _, prefix_scores = b_scores(price.iloc[:550], known.iloc[:550])
    for name in full_scores:
        pd.testing.assert_series_equal(
            full_scores[name].iloc[:550], prefix_scores[name]
        )
        pd.testing.assert_series_equal(
            rolling_groups(full_scores[name]).iloc[:550],
            rolling_groups(prefix_scores[name]),
        )
    # Verify closed-form rolling OLS against an independent least-squares fit.
    x = price / price.shift(20) - 1
    y = known / known.shift(20) - 1
    at = 500
    design = np.column_stack([np.ones(250), x.iloc[at - 250 : at]])
    coefficients = np.linalg.lstsq(design, y.iloc[at - 250 : at], rcond=None)[0]
    training_residual = y.iloc[at - 250 : at].to_numpy() - design @ coefficients
    z = (y.iloc[at] - np.array([1, x.iloc[at]]) @ coefficients) / training_residual.std(
        ddof=0
    )
    np.testing.assert_allclose(full_scores["B2回归残差Z"].iloc[at], z, atol=1e-10)
    # A long, flat top must not produce repeated local extrema.
    plateau = pd.Series(
        np.r_[np.linspace(80, 100, 50), np.full(80, 120), np.linspace(100, 80, 50)]
    )
    plateau_tops = extrema(plateau, "top", half=10, start=10)
    assert [e["i"] for e in plateau_tops] == [50]
    # Forward returns exclude the signal-day jump; terminal horizons stay missing.
    sample = pd.Series([100.0, 200.0, 220.0, 198.0])
    np.testing.assert_allclose(forward(sample, 2).iloc[1], -0.01)
    assert pd.isna(forward(sample, 2).iloc[-2])
    np.testing.assert_allclose(net_return(0), (1 - COST) ** 2 - 1)
    # A drawdown ends only after its trough; a censored drawdown remains explicit.
    segment_price = pd.Series([100.0, 110.0, 98.0, 88.0, 95.0, 107.0, 105.0, 90.0])
    assert drawdown_segments(segment_price, start=0) == [(1, 3, 5), (5, 7, None)]
    paired = pair_extrema([{"i": 100}, {"i": 130}], [{"i": 110}], 126)
    assert paired == [(100, 110)]
    # Explicit entry/exit boundaries and round-trip cost, including last-day exit.
    toy = pd.DataFrame(
        {"date": pd.date_range("2000-01-01", periods=255), "price": np.ones(255) * 100}
    )
    toy.loc[251:, "price"] = [110, 121, 130, 140]
    toy["ret"] = toy.price.pct_change(fill_method=None)
    up, down = pd.Series(False, index=toy.index), pd.Series(False, index=toy.index)
    up.iloc[250], down.iloc[252] = True, True
    metrics, trades, _ = strategy(toy, up, down)
    np.testing.assert_allclose(metrics[1]["终值（初值1）"], 1.21 * (1 - COST) ** 2)
    assert trades[0]["持有日数"] == 2
    down.iloc[252] = False
    metrics, trades, _ = strategy(toy, up, down)
    np.testing.assert_allclose(metrics[1]["终值（初值1）"], 1.4 * (1 - COST) ** 2)
    assert trades[0]["末日强平"] == "是"
    return "通过：A/B与滚动分组前缀不变性、独立OLS核对、平台极值去重、T+1收益/截尾、成本、回撤确认/未完成段、一对一匹配、仓位生效与末日平仓。"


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
    p, source, audit, info = read_inputs()
    sections, summaries = [], []
    for analysis in (
        turning_analysis,
        decline_analysis,
        event_analysis,
        divergence_analysis,
    ):
        body, rows = analysis(p)
        sections.append(body)
        summaries.extend(rows)
    body, rows = premium_analysis(source)
    sections.append(body)
    summaries.extend(rows)
    # An independent product-of-daily-returns identity check on actual observations.
    for h in (*HORIZONS, 120):
        for i in (WARMUP, WARMUP + 333, len(p) - h - 1):
            np.testing.assert_allclose(
                np.prod(1 + p.ret.iloc[i + 1 : i + h + 1]) - 1,
                forward(p.price, h).iloc[i],
                atol=1e-12,
            )
    summary_table = table(summaries)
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
    text += "".join(sections)
    text += (
        "\n## 校验与风险\n\n"
        + checks
        + " 实际数据的多期限前瞻收益另与逐日收益乘积核对通过；A净值与逐笔净收益连乘核对通过。\n\n"
    )
    text += "- 时点：源日期+1和GLD次日可用是约定，缺真实发布时间。额外延后一日结果只能检查敏感性，不能替代时点数据库。\n- 顶底用未来确认，匹配具有事后选择和未配对删失，末端未确认极值不入样；时差不具直接交易含义。窗口/匹配半径改变时应一并看敏感性。\n- C段长依赖复苏确认规则；比值不是存量保留百分比；小样本高低组列联不证明因果。\n- A事件窗口与B逐日20日收益重叠，名义n不是独立样本数；长期金价上涨可令全部组为正。全样本直接持有基准未按市场状态匹配，超额均值不是alpha。\n- 历史覆盖包括ETF成熟期与近年上涨期；预热仅降低上市募集影响。原始报价日历并非经交易所认证，异常收益保留；周末标签通过固定规则聚合，未以结果筛数据。\n- D需补每份价格/NAV。境内518880另需公告可用时间、份额单位/折算、成交成本与可交易价格核验；本报告结论不能直接替代境内验证或实盘建议。\n"
    # Exclude timestamps/durations from report content so reruns are byte-identical.
    text += "\n报告不写运行时间戳；运行耗时由命令标准输出给出，以保证同输入同代码的报告字节幂等。\n"
    output = ROOT / "data/analysis/stage2_methodology_report.md"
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
