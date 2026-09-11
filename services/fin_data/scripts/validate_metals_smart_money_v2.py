#!/usr/bin/env python3
"""Read-only IC / quintile check for SHFE member + global ETP flow signals.

Predicts AU/AG continuous-main futures returns over 1/3/5 sessions.
No writes, no parameter search. Run after sourcing /etc/fin-data-prod.env.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.metals_store import connect

HORIZONS = (1, 3, 5)
Z_WINDOW = 60
ETF_SPECS = {
    "AU": (
        ("etf_gld_tonnage", "GLD", "tonnage_price_proxy"),
        ("etf_gldm_tonnage", "GLDM", "tonnage_price_proxy"),
        ("etf_iau_shares", "IAU", "shares_nav_proxy"),
    ),
    "AG": (("etf_slv_shares", "SLV", "shares_nav_proxy"),),
}
SIGNAL_LABELS = {
    "d_net_all": "会员净多变化(全榜)",
    "d_net_top5": "会员净多变化(top5)",
    "z_net_all_60": "会员净多水平z(60)",
    "d_oi": "Δoi",
    "d_oi_pct": "Δoi/oi",
    "etf_gld_tonnage": "GLD吨数估值流量",
    "etf_gldm_tonnage": "GLDM吨数估值流量",
    "etf_iau_shares": "IAU份额×NAV流量",
    "etf_slv_shares": "SLV份额×NAV流量",
    "etf_gld_tonnage_lag1": "GLD吨数估值流量(T-1)",
    "etf_gldm_tonnage_lag1": "GLDM吨数估值流量(T-1)",
    "etf_iau_shares_lag1": "IAU份额×NAV流量(T-1)",
    "etf_slv_shares_lag1": "SLV份额×NAV流量(T-1)",
}


def _num(value):
    if value is None or value == "":
        return float("nan")
    return float(value)


def _day(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value)
    return date.fromisoformat(text[:10])


def _records(conn, sql, params=()):
    rows = conn.execute(sql, params).fetchall()
    return [dict(row) for row in rows]


def spearman(x: pd.Series, y: pd.Series) -> dict:
    pair = pd.DataFrame({"x": x, "y": y}).dropna()
    n = len(pair)
    if n < 8:
        return {
            "n": n,
            "ic": None,
            "t": None,
            "start": None,
            "end": None,
        }
    ic = float(pair["x"].rank(method="average").corr(pair["y"].rank(method="average")))
    if ic is None or not math.isfinite(ic) or abs(ic) >= 1:
        t_stat = None
    else:
        t_stat = ic * math.sqrt((n - 2) / (1.0 - ic * ic))
    return {
        "n": n,
        "ic": ic,
        "t": None if t_stat is None else float(t_stat),
        "start": str(pair.index.min()),
        "end": str(pair.index.max()),
    }


def quintiles(signal: pd.Series, ret: pd.Series) -> dict:
    pair = pd.DataFrame({"s": signal, "r": ret}).dropna()
    n = len(pair)
    empty = {
        "n": n,
        "bins": 0,
        "means": {},
        "counts": {},
        "ls": None,
        "start": None,
        "end": None,
    }
    if n < 25:
        return empty
    ranks = pair["s"].rank(method="average")
    buckets = pd.qcut(ranks, 5, labels=False, duplicates="drop")
    bins = int(buckets.nunique())
    means = pair.groupby(buckets)["r"].mean()
    counts = pair.groupby(buckets)["r"].size()
    labeled = {f"Q{int(i) + 1}": float(means.loc[i]) for i in means.index}
    ls = None
    if 0 in means.index and (bins - 1) in means.index:
        ls = float(means.loc[bins - 1] - means.loc[0])
    return {
        "n": n,
        "bins": bins,
        "means": labeled,
        "counts": {f"Q{int(i) + 1}": int(counts.loc[i]) for i in counts.index},
        "ls": ls,
        "start": str(pair.index.min()),
        "end": str(pair.index.max()),
    }


def load_data(conn):
    daily = pd.DataFrame(
        _records(
            conn,
            "SELECT trade_date,ts_code,contract_code,metal,close,oi "
            "FROM metal_futures_daily WHERE metal IN ('AU','AG') "
            "ORDER BY metal,trade_date",
        )
    )
    members = pd.DataFrame(
        _records(
            conn,
            "SELECT p.trade_date,p.metal,p.contract_code,"
            "SUM(p.long_hld) AS sum_long,SUM(p.short_hld) AS sum_short,"
            "SUM(CASE WHEN p.long_rank<=5 THEN p.long_hld END) AS top5_long,"
            "SUM(CASE WHEN p.short_rank<=5 THEN p.short_hld END) AS top5_short,"
            "COUNT(p.long_hld) AS n_long,COUNT(p.short_hld) AS n_short "
            "FROM metal_member_position p "
            "INNER JOIN metal_futures_daily d "
            "ON d.metal=p.metal AND d.trade_date=p.trade_date "
            "AND d.contract_code=p.contract_code "
            "WHERE p.metal IN ('AU','AG') AND p.aggregation_level='contract' "
            "GROUP BY p.trade_date,p.metal,p.contract_code "
            "ORDER BY p.metal,p.trade_date",
        )
    )
    flows = pd.DataFrame(
        _records(
            conn,
            "SELECT ticker,as_of,method,flow_usd,delta_tons,delta_shares "
            "FROM global_metal_etp_flow "
            "WHERE ticker IN ('GLD','GLDM','IAU','SLV') "
            "ORDER BY ticker,method,as_of",
        )
    )
    coverage = _records(
        conn,
        "SELECT ticker,method,COUNT(*) AS n,"
        "SUM(flow_usd IS NOT NULL) AS computed,"
        "SUM(flow_usd IS NULL) AS unavailable,"
        "MIN(as_of) AS first_date,MAX(as_of) AS last_date "
        "FROM global_metal_etp_flow "
        "WHERE ticker IN ('GLD','GLDM','IAU','SLV') "
        "GROUP BY ticker,method ORDER BY ticker,method",
    )
    return daily, members, flows, coverage


def build_panel(
    metal: str, daily: pd.DataFrame, members: pd.DataFrame, flows: pd.DataFrame
):
    d = daily[daily["metal"] == metal].copy()
    d["trade_date"] = d["trade_date"].map(_day)
    d["close"] = d["close"].map(_num)
    d["oi"] = d["oi"].map(_num)
    d = (
        d.sort_values("trade_date")
        .drop_duplicates("trade_date")
        .set_index("trade_date")
    )
    m = members[members["metal"] == metal].copy()
    if not m.empty:
        m["trade_date"] = m["trade_date"].map(_day)
        for col in ("sum_long", "sum_short", "top5_long", "top5_short"):
            m[col] = m[col].map(_num)
        m = (
            m.sort_values("trade_date")
            .drop_duplicates("trade_date")
            .set_index("trade_date")
        )
        d = d.join(
            m[["sum_long", "sum_short", "top5_long", "top5_short", "n_long", "n_short"]]
        )
    else:
        for col in ("sum_long", "sum_short", "top5_long", "top5_short"):
            d[col] = float("nan")
    d["net_all"] = d["sum_long"] - d["sum_short"]
    d["net_top5"] = d["top5_long"] - d["top5_short"]
    rolled = d["contract_code"] != d["contract_code"].shift(1)
    rolled.iloc[0] = False
    d["roll_day"] = rolled
    d["d_net_all"] = d["net_all"].diff()
    d["d_net_top5"] = d["net_top5"].diff()
    d.loc[rolled, ["d_net_all", "d_net_top5"]] = float("nan")
    d["z_net_all_60"] = (
        d["net_all"] - d["net_all"].rolling(Z_WINDOW, min_periods=Z_WINDOW).mean()
    ) / d["net_all"].rolling(Z_WINDOW, min_periods=Z_WINDOW).std(ddof=1)
    d["d_oi"] = d["oi"].diff()
    d.loc[rolled, "d_oi"] = float("nan")
    d["d_oi_pct"] = d["d_oi"] / d["oi"].shift(1)
    d.loc[d["oi"].shift(1) <= 0, "d_oi_pct"] = float("nan")
    d["ret0"] = d["close"] / d["close"].shift(1) - 1.0
    for horizon in HORIZONS:
        fwd = d["close"].shift(-horizon) / d["close"] - 1.0
        d[f"ret{horizon}"] = fwd
    f = flows.copy()
    if not f.empty:
        f["as_of"] = f["as_of"].map(_day)
        f["flow_usd"] = f["flow_usd"].map(_num)
        for name, ticker, method in ETF_SPECS[metal]:
            series = f[(f["ticker"] == ticker) & (f["method"] == method)]
            series = series.dropna(subset=["as_of"]).drop_duplicates("as_of")
            mapped = series.set_index("as_of")["flow_usd"]
            d[name] = mapped.reindex(d.index)
            d[f"{name}_lag1"] = d[name].shift(1)
    d["metal"] = metal
    return d


def evaluate(panel: pd.DataFrame, signals: list[str]) -> list[dict]:
    rows = []
    for signal in signals:
        if signal not in panel.columns:
            continue
        sync = spearman(panel[signal], panel["ret0"])
        for horizon in HORIZONS:
            ret_col = f"ret{horizon}"
            ic = spearman(panel[signal], panel[ret_col])
            qtl = quintiles(panel[signal], panel[ret_col])
            rows.append(
                {
                    "metal": panel["metal"].iloc[0],
                    "signal": signal,
                    "label": SIGNAL_LABELS.get(signal, signal),
                    "horizon": horizon,
                    "n": ic["n"],
                    "start": ic["start"],
                    "end": ic["end"],
                    "ic": ic["ic"],
                    "t": ic["t"],
                    "q_n": qtl["n"],
                    "q_bins": qtl["bins"],
                    "q_means": qtl["means"],
                    "q_counts": qtl["counts"],
                    "ls": qtl["ls"],
                    "sync_n": sync["n"],
                    "sync_ic": sync["ic"],
                    "sync_t": sync["t"],
                }
            )
    return rows


def _fmt(value, digits=4):
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return "—"
    return f"{value:.{digits}f}"


def _pct(value):
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return "—"
    return f"{value * 100:.3f}%"


def compact_table(rows: list[dict]) -> str:
    by_signal: dict[str, dict[int, dict]] = {}
    order = []
    for row in rows:
        key = row["signal"]
        if key not in by_signal:
            by_signal[key] = {}
            order.append(key)
        by_signal[key][row["horizon"]] = row
    lines = [
        "| 信号 | 1日 IC (t) | 1日高-低 | 3日 IC (t) | 3日高-低 | 5日 IC (t) | 5日高-低 | N(1/3/5) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for key in order:
        cells = [SIGNAL_LABELS.get(key, key)]
        ns = []
        for horizon in HORIZONS:
            row = by_signal[key].get(horizon, {})
            ic = _fmt(row.get("ic"))
            t_stat = _fmt(row.get("t"), 2)
            cells.append(f"{ic} ({t_stat})" if row else "—")
            cells.append(_pct(row.get("ls")) if row else "—")
            ns.append(str(row.get("n", 0)) if row else "0")
        cells.append("/".join(ns))
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def detail_table(rows: list[dict]) -> str:
    lines = [
        "| 信号 | 期限 | N | 起 | 止 | IC | t | Q1 | Q2 | Q3 | Q4 | Q5 | 高-低 | 分位 |",
        "|---|---:|---:|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in rows:
        means = row.get("q_means") or {}
        qcols = " | ".join(_pct(means.get(f"Q{i}")) for i in range(1, 6))
        lines.append(
            "| {label} | {h} | {n} | {start} | {end} | {ic} | {t} | {q} | {ls} | {bins} |".format(
                label=row["label"],
                h=row["horizon"],
                n=row["n"],
                start=row["start"] or "—",
                end=row["end"] or "—",
                ic=_fmt(row["ic"]),
                t=_fmt(row["t"], 2),
                q=qcols,
                ls=_pct(row["ls"]),
                bins=row.get("q_bins") or "—",
            )
        )
    return "\n".join(lines)


def sync_table(rows: list[dict]) -> str:
    seen = set()
    lines = [
        "| 信号 | N | 同期 IC | 同期 t |",
        "|---|---:|---:|---:|",
    ]
    for row in rows:
        key = row["signal"]
        if key in seen:
            continue
        seen.add(key)
        lines.append(
            f"| {row['label']} | {row['sync_n']} | {_fmt(row['sync_ic'])} | {_fmt(row['sync_t'], 2)} |"
        )
    return "\n".join(lines)


def coverage_table(rows: list[dict]) -> str:
    lines = [
        "| ticker | method | 总行 | 可算 flow_usd | NULL | 起 | 止 |",
        "|---|---|---:|---:|---:|---|---|",
    ]
    for row in rows:
        lines.append(
            "| {ticker} | {method} | {n} | {computed} | {unavailable} | {first} | {last} |".format(
                ticker=row["ticker"],
                method=row["method"],
                n=row["n"],
                computed=row["computed"],
                unavailable=row["unavailable"],
                first=row["first_date"],
                last=row["last_date"],
            )
        )
    return "\n".join(lines)


def _pick(rows, signal, horizon):
    for row in rows:
        if row["signal"] == signal and row["horizon"] == horizon:
            return row
    return None


def verdict(au_rows: list[dict], ag_rows: list[dict]) -> str:
    def notable(rows):
        hits = []
        for row in rows:
            ic = row["ic"]
            t_stat = row["t"]
            if ic is None or t_stat is None:
                continue
            if abs(t_stat) >= 1.96:
                hits.append(row)
        return hits

    au_hits = notable(au_rows)
    ag_hits = notable(ag_rows)
    gld1 = _pick(au_rows, "etf_gld_tonnage", 1)
    gld1_lag = _pick(au_rows, "etf_gld_tonnage_lag1", 1)
    lines = [
        "本样本约两年、每个品种 491 个交易日。日频 Spearman 标准误大约 1/√N ≈ 0.045–0.05，",
        "|IC| 大致要到 0.09–0.10，近似 t 才会到常规 5% 双边阈值。",
        "这是预指定的探索性检验，不做多重检验校正，也不把 |t|≥1.96 写成证实。",
        "",
        "### 会员 / OI：几乎没有可交易的预测力",
        "黄金会员净多变化、top5、Δoi 的 1/3/5 日 IC 都在 0.02–0.06，|t|<1.3；",
        "净多 60 日 z 稍高（3 日 IC=0.078，t=1.62），仍不显著，分层也不单调。",
        "白银会员信号 1 日 IC 为负（全榜 -0.061 / top5 -0.074），|t|≤1.62，其后更接近 0。",
        "同期对照却很强：黄金全榜净多变化 vs 当日收益 IC=0.47（t=11.7），Δoi 同期 IC=0.43。",
        "含义：席位和持仓量主要是**跟着当天行情走**，不是领先 1–5 日的聪明钱。",
        "**不建议**把上期所会员净多变化或 Δoi 单独做成日频交易因子。",
        "",
        "### ETF：同日直连会夸大，滞后后大多消失",
        "GLD 吨数美元流量在同日直连下 1 日 IC=0.255（t=5.21），看起来很强；",
        f"同一信号滞后 1 个上海交易日后 1 日 IC={_fmt(gld1_lag['ic']) if gld1_lag else '—'}（t={_fmt(gld1_lag['t'], 2) if gld1_lag else '—'}），预测力消失。",
        "GLD(T-1) 的「同期 IC」数值上等于 GLD(T) 的 1 日前瞻 IC，这是日期错位的代数结果：",
        "美东 T 日流量（还乘了当日金价）对齐的是上海 T→T+1 这段，不是收盘后可交易的增量信息。",
        f"因此 GLD 同日 1 日 IC={_fmt(gld1['ic']) if gld1 else '—'} **不能**当成因子证据。",
        "GLDM 同日 3/5 日 |t| 略过 2，但零流量日很多、有效分位不足 5 档；滞后后 t 降到 1.7–1.8，不再过线。",
        "IAU 份额×NAV 在本样本没有信息量（1 日 IC≈0，分位因大量 0 流量塌缩到 3 档）。",
        "",
        "SLV 份额×NAV **不是 NULL**：研究窗口约 470 日可算。5 日 IC≈0.10（同日 t=2.27，T-1 t=2.32），",
        "高-低约 +2.4%～+3.4%。这是本实验里唯一在滞后后仍过线的格子。",
        "仍只是单期限、两年牛市样本、未做多重检验，只能当研究线索，不能当已验证因子。",
        "",
    ]
    if au_hits or ag_hits:
        lines.append("达到 |t|≥1.96 的格子（含不可交易的同日 GLD）：")
        for row in au_hits + ag_hits:
            lines.append(
                f"- {row['metal']} {row['label']} / {row['horizon']}日："
                f"IC={_fmt(row['ic'])}，t={_fmt(row['t'], 2)}，高-低={_pct(row['ls'])}，"
                f"N={row['n']}，分位={row['q_bins']}"
            )
        lines.append("")
    lines.extend(
        [
            "### 值不值得做「聪明钱 v2」因子",
            "- **会员持仓 / OI：不值得**做成日频因子。信息量在同期，不在未来。",
            "- **GLD 同日流量：不值得**按直连日期上线；那是时区/价格代理造成的假领先。",
            "- **GLDM / IAU：证据不足**，零值多、滞后后不显著。",
            "- **SLV 5 日流量：唯一值得留作研究线索**，先用更长样本和事件研究复验，不要现在加权。",
            "- 与现有 `gold_smart_money`（ETF 回撤段份额留存）不是同一构造；本结果不能给那个因子背书，也不能否定它。",
        ]
    )
    return "\n".join(lines)


def render_report(payload: dict) -> str:
    au = payload["results"]["AU"]
    ag = payload["results"]["AG"]
    cov = payload["etf_coverage"]
    sample = payload["sample"]
    return f"""# 期货口径聪明钱信息量验证（会员持仓 + 全球 ETP 流量）

生成时间（UTC）：{payload["generated_at_utc"]}
脚本：`services/fin_data/scripts/validate_metals_smart_money_v2.py`
库：只读 `START TRANSACTION READ ONLY`，未写表。

## 1. 信号口径

每日一个值，全部只用 T 日及更早数据；收益从 T 收盘之后起算。

| 代码 | 构造 |
|---|---|
| `d_net_all` | 主力实际合约、`aggregation_level='contract'`。净多 = Σ long_hld − Σ short_hld（SQL SUM 跳过 NULL，未上榜侧不按 0）。信号 = 净多一阶差分。换月日（当日 `contract_code` 与前日不同）差分置空。 |
| `d_net_top5` | 同上，但只加 `long_rank≤5` 与 `short_rank≤5`。多空分别排序，不混榜。 |
| `z_net_all_60` | 全榜净多水平的 60 日滚动 z（含当日，min_periods=60，样本标准差）。 |
| `d_oi` / `d_oi_pct` | 连续主力日线持仓量一阶差分，及 Δoi / 前日 oi。换月日置空。 |
| ETF | 黄金：GLD/GLDM 用 `tonnage_price_proxy`；IAU 用 `shares_nav_proxy`。白银：SLV 用 `shares_nav_proxy`。单位美元。缺腿保持 NULL。 |
| ETF T-1 | 预指定稳健项，不是寻优：把 ETF 流量再滞后 1 个上海交易日，缓解美东日期可能晚于上海收盘的问题。 |

目标：`ret[h] = close[T+h] / close[T] − 1`，h∈{{1,3,5}}。价格是连续主力未复权收盘价（`metal_futures_daily.close`）。
T 日会员/持仓/流量假定上海日盘收盘后可得，因此收益从 T+1 起计。

评估：Spearman IC 与近似 t = IC × √((N−2)/(1−IC²))；分层按信号平均秩 `qcut`。
大量 0 流量时有效分位会少于 5 档（IAU/GLDM 常见）；**高-低 = 最高档均值 − 最低档均值**，不是强行切出的空 Q5。
同期对照：信号 vs `close[T]/close[T−1]−1`，用来看是不是只是当天一起动。
吨数美元流量 = Δtons × 当日美元金价，信号本身含价格腿，同日对齐会把金价变动算进“流量”。

## 2. 日期对齐与前视

- 期货 `trade_date` 是上海交易日；ETF `as_of` 是发行人/美东日期标签。首版**按日历日直连**。
- 风险：美东 T 日 ETF 持仓/净值通常要到美东收盘后才稳定，对应北京时间已是 T+1 凌晨。上海黄金夜盘和次日开盘可能已经开始。因此「T 日 ETF → 预测上海 T+1 起收益」在直连口径下**偏乐观**，存在约一个海外交易日的信息滞后/前视争议。
- 换月：差分类会员/OI 信号在换月日留空；收益仍用连续主力未复权价，换月缺口会进收益噪声，本样本未做复权。
- 未做参数网格、未组合信号、未按结果改窗口。

## 3. 样本

| 品种 | 期货交易日 | 起 | 止 | 会员对齐日 | 换月日 | 说明 |
|---|---:|---|---|---:|---:|---|
| AU | {sample["AU"]["n_daily"]} | {sample["AU"]["first"]} | {sample["AU"]["last"]} | {sample["AU"]["n_member"]} | {sample["AU"]["n_roll"]} | 约两年，统计功效有限 |
| AG | {sample["AG"]["n_daily"]} | {sample["AG"]["first"]} | {sample["AG"]["last"]} | {sample["AG"]["n_member"]} | {sample["AG"]["n_roll"]} | 同上 |

z 分数消耗 59 个交易日；5 日收益再丢掉样本末 5 日。ETF 与上海交易日的交集更短（节假日不对齐）。

### ETF 流量覆盖（全历史，含研究窗口外）

{coverage_table(cov)}

SLV：若 `shares_nav_proxy` 的可算行 > 0，则白银 ETF 流量可用；NULL 行按缺失处理，不填 0。
研究窗口内实际参与 IC 的 N 见下表，不要用上表全历史行数当预测样本。

## 4. 黄金（AU）紧凑表

{compact_table(au)}

### 黄金明细（含五分位）

{detail_table(au)}

### 黄金：信号 vs 同期收益

{sync_table(au)}

## 5. 白银（AG）紧凑表

{compact_table(ag)}

### 白银明细（含五分位）

{detail_table(ag)}

### 白银：信号 vs 同期收益

{sync_table(ag)}

## 6. 结论

{verdict(au, ag)}

## 7. 复跑

```bash
cd /root/workspace/ai-agent-platform/services/fin_data
set -a
source .env
source /etc/fin-data-prod.env
set +a
.venv/bin/python scripts/validate_metals_smart_money_v2.py \\
  --md docs/metals_smart_money_v2_report.md \\
  --json docs/metals_smart_money_v2_report.json
```
"""


def jsonable(value):
    if isinstance(value, dict):
        return {k: jsonable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [jsonable(v) for v in value]
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return None
        return value
    if isinstance(value, Decimal):
        return jsonable(float(value))
    if hasattr(value, "item"):
        return jsonable(value.item())
    if isinstance(value, (date, datetime)):
        return str(value)
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--md",
        type=Path,
        default=ROOT / "docs" / "metals_smart_money_v2_report.md",
    )
    parser.add_argument(
        "--json",
        type=Path,
        default=ROOT / "docs" / "metals_smart_money_v2_report.json",
    )
    args = parser.parse_args()
    conn = connect()
    try:
        conn.execute("START TRANSACTION READ ONLY")
        daily, members, flows, coverage = load_data(conn)
    finally:
        conn.rollback()
        conn.close()

    payload = {
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        "assumptions": {
            "price": "continuous main close, unadjusted",
            "member": "dominant contract only; NULL not treated as 0",
            "etf_join": "as_of == trade_date; lag1 is pre-specified robustness",
            "no_grid_search": True,
            "z_window": Z_WINDOW,
        },
        "etf_coverage": coverage,
        "sample": {},
        "results": {},
    }
    for metal in ("AU", "AG"):
        panel = build_panel(metal, daily, members, flows)
        payload["sample"][metal] = {
            "n_daily": len(panel),
            "first": str(panel.index.min()) if len(panel) else None,
            "last": str(panel.index.max()) if len(panel) else None,
            "n_member": int(panel["net_all"].notna().sum()),
            "n_roll": int(panel["roll_day"].sum()),
        }
        member_signals = ["d_net_all", "d_net_top5", "z_net_all_60", "d_oi", "d_oi_pct"]
        etf_signals = [name for name, _, _ in ETF_SPECS[metal]]
        etf_lag = [f"{name}_lag1" for name in etf_signals]
        payload["results"][metal] = evaluate(
            panel, member_signals + etf_signals + etf_lag
        )

    args.md.parent.mkdir(parents=True, exist_ok=True)
    args.json.parent.mkdir(parents=True, exist_ok=True)
    args.json.write_text(
        json.dumps(jsonable(payload), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    args.md.write_text(render_report(payload), encoding="utf-8")
    print(args.md)
    print(args.json)
    print()
    print("## AU")
    print(compact_table(payload["results"]["AU"]))
    print()
    print("## AG")
    print(compact_table(payload["results"]["AG"]))


if __name__ == "__main__":
    main()
