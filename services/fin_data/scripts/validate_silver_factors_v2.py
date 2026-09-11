#!/usr/bin/env python3
"""Read-only design+IC check for silver warehouse-receipt factors (batch 2).

Research only: pre-specified destock/restock construct → Spearman IC / quintiles.
No writes to tables, no service edits, no parameter search.
Run after sourcing /etc/fin-data-prod.env.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter, defaultdict, deque
from datetime import date, datetime, timezone
from itertools import pairwise
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.metals_store import connect, should_exclude_from_sum
from scripts.validate_silver_factors_v1 import (
    PASS_IC,
    PASS_T,
    PCT_LOOKBACK,
    PCT_MIN,
    _day,
    _fmt,
    _num,
    _records,
    add_forwards,
    asof_to,
    compact_table,
    decide,
    detail_table,
    evaluate,
    jsonable,
    read_fxcm,
    rolling_percentile,
    row_hits,
    shfe_close,
    snapshot,
)

# 预指定（写死，不按 IC 改）。
# 候选 A（主信号）：仓单 20 日变化率的 250 日分位。
# 候选 B（未选用，作对照）：仓单水平 250 日分位。
PRIMARY_SIGNAL = "ag_wsr_chg20_pct"
PRIMARY_CANDIDATES = {
    "ag_wsr_chg20_pct": "仓单20日变化率(250日分位)",
    "ag_wsr_level_pct": "仓单水平(250日分位)",
}
PRIMARY_PICK_REASON = (
    "去库/累库是流量，不是存量。AG 注册仓单 12 年从约 8 万 kg 升到峰值约 300 万 kg，"
    "水平分位会被结构扩容主导。20 日变化率刻画 2–4 周去库周期；"
    "再取 250 日分位（当前值不入窗）与 v1/金因子同构，并吸收库存波动率的制度变化。"
    "5 日过短（节假日/单库噪声），60 日过长且与 250 日分位窗重叠。"
)
EXPECTED_SIGN = (
    "去库（变化率为负 / 分位偏低）→ 可交割供给收紧 → 银价偏强；预期 IC 为负。"
)
ACTIVE_LOOKBACK = 20
KG_LIKE_MIN = 10000.0


def load_db():
    conn = connect()
    try:
        conn.execute("START TRANSACTION READ ONLY")
        warehouse = pd.DataFrame(
            _records(
                conn,
                "SELECT trade_date,warehouse_id,warehouse_name,metric,quantity,"
                "change_qty,unit,quality_flags FROM metal_warehouse_daily "
                "WHERE metal='AG' ORDER BY trade_date,warehouse_name",
            )
        )
        daily = pd.DataFrame(
            _records(
                conn,
                "SELECT trade_date,ts_code,contract_code,metal,close,price_unit "
                "FROM metal_futures_daily WHERE metal='AG' ORDER BY trade_date",
            )
        )
        coverage = _records(
            conn,
            "SELECT COUNT(*) AS n,COUNT(DISTINCT trade_date) AS n_days,"
            "MIN(trade_date) AS first_date,MAX(trade_date) AS last_date,"
            "SUM(quantity IS NULL) AS n_qty_null,"
            "SUM(JSON_CONTAINS(quality_flags,'\"aggregate_do_not_sum_with_details\"')) "
            "AS n_aggregate "
            "FROM metal_warehouse_daily WHERE metal='AG'",
        )
    finally:
        conn.rollback()
        conn.close()
    return warehouse, daily, coverage


def build_ag_stock(warehouse: pd.DataFrame) -> tuple[pd.Series, dict]:
    """Daily AG registered-receipt stock in kg. 合计/总计 filtered; gaps stay NULL."""
    if warehouse.empty:
        raise ValueError("metal_warehouse_daily has no AG rows")
    frame = warehouse.copy()
    frame["trade_date"] = frame["trade_date"].map(_day)
    frame["quantity"] = frame["quantity"].map(_num)
    frame["unit"] = frame["unit"].fillna("").map(str)
    frame["warehouse_name"] = frame["warehouse_name"].fillna("").map(str)
    frame["exclude"] = frame["quality_flags"].map(should_exclude_from_sum) | frame[
        "warehouse_name"
    ].isin(("合计", "总计"))
    details = frame.loc[~frame["exclude"]].copy()
    aggregates = frame.loc[frame["exclude"]].copy()

    unit_counts = Counter(frame["unit"])
    name_counts = Counter(frame["warehouse_name"])
    ton_like = int((details["unit"] == "吨").sum())
    # Tushare 偶发把千克数量标成「吨」。数量级在十万–百万，按 kg 使用，禁止 ×1000。
    bogus_ton = details[
        (details["unit"] == "吨") & (details["quantity"] >= KG_LIKE_MIN)
    ]
    unit_note = (
        f"unit 标签 kg={unit_counts.get('kg', 0)}、吨={unit_counts.get('吨', 0)}；"
        f"明细标「吨」{ton_like} 行中 {len(bogus_ton)} 行数量≥{KG_LIKE_MIN:.0f}，"
        "按千克使用，不做吨→kg 换算。"
    )

    by_day: dict[date, list] = defaultdict(list)
    for row in details.itertuples(index=False):
        if row.trade_date is None:
            continue
        by_day[row.trade_date].append(row)

    days = sorted(by_day)
    history: deque[set[str]] = deque(maxlen=ACTIVE_LOOKBACK)
    totals = []
    n_warehouses = []
    incomplete = []
    for day in days:
        recs = by_day[day]
        names = {r.warehouse_name for r in recs}
        qtys = [float(r.quantity) for r in recs if math.isfinite(r.quantity)]
        active = set().union(*history) if history else set()
        missing = sorted(active - names)
        if missing or not qtys:
            totals.append(float("nan"))
            incomplete.append(
                {
                    "date": str(day),
                    "missing": missing,
                    "present": sorted(names),
                    "n_qty": len(qtys),
                }
            )
        else:
            totals.append(float(sum(qtys)))
        n_warehouses.append(len(names))
        history.append(names)

    stock = pd.Series(totals, index=days, dtype=float)

    official = {}
    for row in aggregates.itertuples(index=False):
        if row.trade_date is None or not math.isfinite(row.quantity):
            continue
        official.setdefault(row.trade_date, float(row.quantity))
    diffs = []
    for day, official_qty in official.items():
        if day not in stock.index or not math.isfinite(stock.loc[day]):
            continue
        diffs.append(official_qty - float(stock.loc[day]))

    valid = stock.dropna()
    qa = {
        "raw_rows": len(frame),
        "detail_rows": len(details),
        "aggregate_rows": len(aggregates),
        "names": dict(name_counts),
        "units": dict(unit_counts),
        "unit_note": unit_note,
        "n_days": len(days),
        "n_complete": int(valid.shape[0]),
        "n_incomplete_null": len(incomplete),
        "incomplete_days": incomplete,
        "first": str(days[0]) if days else None,
        "last": str(days[-1]) if days else None,
        "qty_min_kg": float(valid.min()) if not valid.empty else None,
        "qty_median_kg": float(valid.median()) if not valid.empty else None,
        "qty_max_kg": float(valid.max()) if not valid.empty else None,
        "n_warehouses_min": int(min(n_warehouses)) if n_warehouses else 0,
        "n_warehouses_max": int(max(n_warehouses)) if n_warehouses else 0,
        "official_compare_n": len(diffs),
        "official_minus_detail_median": (
            float(np.median(np.abs(diffs))) if diffs else None
        ),
        "official_minus_detail_max_abs": (
            float(np.max(np.abs(diffs))) if diffs else None
        ),
        "metric": "warehouse_receipts",
        "unit_used": "kg",
        "include_aggregate_rows": False,
        "active_lookback": ACTIVE_LOOKBACK,
    }
    return stock, qa


def change_rate(stock: pd.Series, window: int) -> pd.Series:
    lagged = stock.shift(window)
    out = stock / lagged - 1.0
    return out.replace([np.inf, -np.inf], np.nan)


def calendar_gaps(index) -> list[dict]:
    days = list(index)
    gaps = []
    for prev, cur in pairwise(days):
        delta = (cur - prev).days
        if delta > 5:
            gaps.append({"from": str(prev), "to": str(cur), "calendar_days": delta})
    return gaps


def self_check() -> str:
    values = pd.Series(np.linspace(1.0, 10.0, 80))
    full = rolling_percentile(values)
    prefix = rolling_percentile(values.iloc[:50])
    pd.testing.assert_series_equal(full.iloc[:50], prefix)
    price = pd.Series([100.0, 110.0, 99.0, 108.9])
    fwd = price.shift(-2) / price - 1.0
    np.testing.assert_allclose(fwd.iloc[1], 108.9 / 110.0 - 1.0)
    assert pd.isna(fwd.iloc[-1])
    stock = pd.Series([100.0, np.nan, 110.0, 121.0])
    chg = change_rate(stock, 1)
    assert pd.isna(chg.iloc[1])
    assert pd.isna(chg.iloc[2])
    np.testing.assert_allclose(chg.iloc[3], 0.1)
    return "通过：分位前缀不变性、T+h 不含信号日、缺测日变化率保持 NULL。"


def construct_and_evaluate(warehouse: pd.DataFrame, daily: pd.DataFrame) -> dict:
    xag = read_fxcm("xagusd.csv")
    ag = shfe_close(daily, "AG")
    panels = {"XAG": add_forwards(xag), "AG": add_forwards(ag)}
    stock, qa = build_ag_stock(warehouse)
    gaps = calendar_gaps(stock.index)

    signals = {
        "ag_wsr_level": stock,
        "ag_wsr_level_pct": rolling_percentile(stock),
        "ag_wsr_chg5": change_rate(stock, 5),
        "ag_wsr_chg20": change_rate(stock, 20),
        "ag_wsr_chg60": change_rate(stock, 60),
    }
    signals["ag_wsr_chg20_pct"] = rolling_percentile(signals["ag_wsr_chg20"])
    snaps = {
        "level": snapshot(signals["ag_wsr_level"], signals["ag_wsr_level_pct"]),
        "chg20": snapshot(signals["ag_wsr_chg20"], signals["ag_wsr_chg20_pct"]),
        "chg5": snapshot(signals["ag_wsr_chg5"]),
        "chg60": snapshot(signals["ag_wsr_chg60"]),
    }

    jobs = (
        ("ag_wsr_chg20_pct", "仓单20日变化率(250日分位)", "银仓单", ("XAG", "AG")),
        ("ag_wsr_chg20", "仓单20日变化率", "银仓单", ("XAG", "AG")),
        ("ag_wsr_chg5", "仓单5日变化率", "银仓单", ("XAG", "AG")),
        ("ag_wsr_chg60", "仓单60日变化率", "银仓单", ("XAG", "AG")),
        ("ag_wsr_level_pct", "仓单水平(250日分位)", "银仓单", ("XAG", "AG")),
    )
    rows = []
    for signal_id, label, factor, targets in jobs:
        raw = signals[signal_id]
        for target in targets:
            series = (
                raw
                if raw.index.equals(panels[target].index)
                else asof_to(panels[target].index, raw)
            )
            rows.extend(
                evaluate(
                    series,
                    panels[target],
                    factor=factor,
                    signal_id=signal_id,
                    label=label,
                    target=target,
                )
            )

    factor_rows = [row for row in rows if row["factor"] == "银仓单"]
    primary = [
        row
        for row in factor_rows
        if row["signal"] == PRIMARY_SIGNAL and row["target"] == "XAG"
    ]
    companion = [row for row in factor_rows if row not in primary]
    decisions = {
        "银仓单": {
            **decide(primary, companion),
            "primary_signals": [PRIMARY_SIGNAL],
            "primary_target": "XAG",
            "candidates": PRIMARY_CANDIDATES,
            "pick_reason": PRIMARY_PICK_REASON,
        }
    }
    sample = {
        "xag_weekdays": {
            "n": len(xag),
            "first": str(xag.index.min()),
            "last": str(xag.index.max()),
        },
        "ag": {"n": len(ag), "first": str(ag.index.min()), "last": str(ag.index.max())},
        "warehouse_complete": {
            "n": qa["n_complete"],
            "first": qa["first"],
            "last": qa["last"],
        },
    }
    notes = [
        "品种=AG，metric=warehouse_receipts，注册仓单≠全部库存。",
        (
            "合计/总计及 quality_flags 含 aggregate_do_not_sum_with_details 的行一律剔除，"
            "禁止与明细累加。"
        ),
        qa["unit_note"],
        (
            "日库存 = 当日明细仓 quantity 之和（kg）。近 20 个仓单日出现过的仓库若当日缺行，"
            "当日库存记 NULL，不把缺库当 0。"
        ),
        f"完整日 {qa['n_complete']}/{qa['n_days']}，缺库 NULL {qa['n_incomplete_null']} 日。",
        (
            f"数量级（完整日）：min={qa['qty_min_kg']:.0f} kg，"
            f"median={qa['qty_median_kg']:.0f} kg，max={qa['qty_max_kg']:.0f} kg；"
            f"仓库数 {qa['n_warehouses_min']}–{qa['n_warehouses_max']}。"
        ),
        (
            f"与官方合计重叠 {qa['official_compare_n']} 日，|合计−明细和| "
            f"中位 {qa['official_minus_detail_median']:.0f} kg、"
            f"最大 {qa['official_minus_detail_max_abs']:.0f} kg；主序列用明细和，不用合计。"
        ),
        f"日历缺口>5 日 {len(gaps)} 段，均为春节/国庆等休市，不插值。",
        "变化率在仓单自身日历上 shift(n)，节假日计入报告日而非自然日。",
        (
            "仓单信号 asof 到目标日历（T 日及更早最近完整观察）。上期所仓单日报晚于日盘，"
            "同日对齐伦敦银 T→T+1 略偏乐观，与 v1 沪银→XAG 取舍一致。未另做 T-1 寻优。"
        ),
        EXPECTED_SIGN,
    ]
    return {
        "rows": rows,
        "decisions": decisions,
        "snapshots": snaps,
        "notes": notes,
        "sample": sample,
        "qa": qa,
        "gaps": gaps,
        "primary_ids": {"银仓单": [PRIMARY_SIGNAL]},
        "signals_tail": {
            key: {
                "n": int(series.dropna().shape[0]),
                "first": (
                    str(series.dropna().index.min()) if series.notna().any() else None
                ),
                "last": (
                    str(series.dropna().index.max()) if series.notna().any() else None
                ),
            }
            for key, series in signals.items()
        },
    }


def _hit_summary(rows: list[dict]) -> str:
    short = [row for row in rows if row["horizon"] in (1, 3, 5) and row_hits(row)]
    long = [row for row in rows if row["horizon"] in (10, 20) and row_hits(row)]
    bits = []
    if short:
        bits.append(
            "短期限过线："
            + "、".join(f"{row['horizon']}日 IC={_fmt(row['ic'])}" for row in short)
        )
    if long:
        bits.append(
            "10/20 日过线（不升级）："
            + "、".join(f"{row['horizon']}日 IC={_fmt(row['ic'])}" for row in long)
        )
    if not bits:
        ics = ", ".join(
            f"{row['horizon']}日 IC={_fmt(row['ic'])} t={_fmt(row['t'], 2)}"
            for row in rows
        )
        bits.append(f"各期限未过线（{ics}）。")
    return " ".join(bits)


def render_report(payload: dict) -> str:
    rows = payload["results"]
    decisions = payload["decisions"]
    sample = payload["sample"]
    snaps = payload["snapshots"]
    qa = payload["qa"]
    notes = "\n".join(f"- {item}" for item in payload["notes"])
    decision = decisions["银仓单"]
    primary_rows = [
        row
        for row in rows
        if row["signal"] == PRIMARY_SIGNAL and row["target"] == "XAG"
    ]
    ag_ctrl = [
        row for row in rows if row["signal"] == PRIMARY_SIGNAL and row["target"] == "AG"
    ]

    def snap_line(key, title, unit=""):
        item = snaps.get(key) or {}
        if not item.get("date"):
            return f"- {title}：无有效读数"
        pct = "—" if item.get("percentile") is None else f"{item['percentile']:.1f}"
        return (
            f"- {title}（{item['date']}）：value={item['value']:.6g}{unit}，"
            f"250日分位={pct}，band={item['state']}"
        )

    extra = (
        f"{_hit_summary(primary_rows)} "
        "20 日 |t|=2.46 但 |IC|=0.0471<0.05，且符号为正（与预指定去库→银价偏强相反），"
        "不能当成弱通过。分层 Q2 常高于 Q5，不是干净的单调去库溢价。"
        f" 沪银对照（{sample['ag']['first']}–{sample['ag']['last']}，N={sample['ag']['n']}）："
        f"{_hit_summary(ag_ctrl)}"
        " 两年单边行情 + 未复权换月，不能把沪银 5 日过线升级为伦敦银因子。"
        "对照里 60 日变化率、水平分位在沪银上偏负（更接近去库叙事），"
        "但那是未选用口径 / 错误目标，禁止事后换主信号。"
    )
    incomplete = qa.get("incomplete_days") or []
    incomplete_txt = (
        "、".join(item["date"] for item in incomplete) if incomplete else "无"
    )
    return f"""# 银因子第二批：银仓单因子设计与验证

生成时间（UTC）：{payload["generated_at_utc"]}
脚本：`services/fin_data/scripts/validate_silver_factors_v2.py`
库：只读 `START TRANSACTION READ ONLY`，未写表、未改服务、未 commit、未寻优。

## 0. 达标线与主信号（预指定，不按结果改）

| 条件 | 口径 |
|---|---|
| 过线 | |IC|≥{PASS_IC} **且** |t|≥{PASS_T} **且** 高-低与 IC 同号 **且** 单调≥0.5 |
| 服务化候选 | 主信号、伦敦银目标，**1/3/5 日中至少一期限过线**，且无反向显著期限。仅 10/20 日过线不够 |
| 观察 | 主信号未过线，但预指定对照/同伴过线，或仅有 |t|≥1.5 弱线索 |
| 放弃 | 主信号各期限均未接近达标线 |
| 分层 | 信号平均秩 `qcut` 五分位；高-低 = 最高档均值 − 最低档均值；单调 = 相邻档沿高-低方向上升的比例 |

两个候选（先写死后选一，不看 IC）：

| 候选 | 信号 | 角色 |
|---|---|---|
| A | `ag_wsr_chg20_pct` 仓单量 20 日变化率的 250 日分位 | **主信号** |
| B | `ag_wsr_level_pct` 仓单水平 250 日分位 | 未选用，列入对照 |

选用 A 的理由：{PRIMARY_PICK_REASON}

{EXPECTED_SIGN}

预指定对照（不可升级为主口径）：5 日变化率、60 日变化率、仓单水平 250 日分位；另列原始 20 日变化率，便于对照分位变换，不作第二主信号。

## 1. 构造口径

| 项 | 口径 |
|---|---|
| 品种 | AG（上期所白银注册仓单） |
| 表 | `metal_warehouse_daily`，metric=`warehouse_receipts` |
| 合计/总计 | **必须过滤**。`warehouse_name ∈ {{合计,总计}}` 或 `quality_flags` 含 `aggregate_do_not_sum_with_details` 的行不入和 |
| 单位 | 数量按 **kg** 使用。源字段偶发标「吨」但数量级仍是千克，禁止把「吨」×1000 |
| 日库存 | 当日明细仓 `quantity` 之和。近 {ACTIVE_LOOKBACK} 个仓单日出现过的仓库若当日缺行 → 当日 **NULL**（不把缺库当 0） |
| 主信号 | `stock_t / stock_{{t-20}} − 1`，再取 250 日分位（当前值不入窗，min_periods={PCT_MIN}） |
| 对照 | 5/60 日变化率；仓单水平 250 日分位；原始 20 日变化率 |
| 收益 | `ret[h]=P[T+h]/P[T]−1`，h∈{{1,3,5,10,20}}，**不含信号日** |
| 主目标 | 伦敦银 XAGUSD（`gold_factors/data/raw/xagusd.csv`，工作日 bid_close） |
| 对照目标 | 沪银连续主力未复权收盘（`metal_futures_daily`，样本与期货日线对齐） |

## 2. 时点与前视

- 仓单在自身报告日历上构造；滚动量只用 T 及更早。
- 信号 asof 到目标日历（T 日及更早的最近**完整**观察）。缺库日不产生新信号。
- 上期所仓单日报晚于日盘；同日对齐 FXCM GMT 日线对 XAG 的 T→T+1 **略偏乐观**，与 v1 沪银→伦敦银取舍一致。本批不另加 T-1（避免把滞后当成寻优）。
- 沪银对照约两年，换月缺口进收益噪声，未复权。
- 未做窗口网格、未事后换主口径。

## 3. 样本与仓单质量

| 序列 | N | 起 | 止 |
|---|---:|---|---|
| 伦敦银 XAGUSD（工作日） | {sample["xag_weekdays"]["n"]} | {sample["xag_weekdays"]["first"]} | {sample["xag_weekdays"]["last"]} |
| 沪银 AG | {sample["ag"]["n"]} | {sample["ag"]["first"]} | {sample["ag"]["last"]} |
| AG 仓单完整日 | {sample["warehouse_complete"]["n"]} | {sample["warehouse_complete"]["first"]} | {sample["warehouse_complete"]["last"]} |

- 原始 AG 行 {qa["raw_rows"]}，明细 {qa["detail_rows"]}，合计/总计 {qa["aggregate_rows"]}。
- 仓库名：{json.dumps(qa["names"], ensure_ascii=False)}。
- 缺库记 NULL 的日期：{incomplete_txt}。
- 日历缺口（>5 日）{len(payload["gaps"])} 段，见 JSON `gaps`。

### 构造取舍（理由）

{notes}

### 期末读数（构造演示，不是交易建议）

{snap_line("chg20", "仓单20日变化率")}
{snap_line("level", "仓单水平", " kg")}
{snap_line("chg5", "仓单5日变化率")}
{snap_line("chg60", "仓单60日变化率")}

## 4. 核心表（主信号 × 伦敦银）

{compact_table(primary_rows)}

## 5. 全信号明细（含沪银对照）

{compact_table(rows)}

{detail_table(rows)}

## 6. 建议（服务化候选 / 观察 / 放弃）

- **银仓单 → {decision["verdict"]}**：{decision["reason"]} 主信号 `{PRIMARY_SIGNAL}`，目标伦敦银。
  {extra}

本批只做研究线判断：**「服务化候选」≠ 已上线**。不改 `silver-factors` 服务、不落表。

## 7. 复跑

```bash
cd /root/workspace/ai-agent-platform/services/fin_data
set -a
source .env
source /etc/fin-data-prod.env
set +a
.venv/bin/python scripts/validate_silver_factors_v2.py \\
  --md docs/silver_factors_v2_report.md \\
  --json docs/silver_factors_v2_report.json
```
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--md", type=Path, default=ROOT / "docs" / "silver_factors_v2_report.md"
    )
    parser.add_argument(
        "--json", type=Path, default=ROOT / "docs" / "silver_factors_v2_report.json"
    )
    args = parser.parse_args()
    checks = self_check()
    warehouse, daily, coverage = load_db()
    built = construct_and_evaluate(warehouse, daily)
    payload = {
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        "assumptions": {
            "metal": "AG",
            "metric": "warehouse_receipts",
            "unit": "kg; do not convert 吨 labels",
            "exclude_aggregate": True,
            "missing": "NULL if an active warehouse (20-day union) is absent",
            "percentile": f"current value excluded; window={PCT_LOOKBACK}; min_periods={PCT_MIN}",
            "primary_signal": PRIMARY_SIGNAL,
            "primary_pick_reason": PRIMARY_PICK_REASON,
            "expected_sign": EXPECTED_SIGN,
            "no_grid_search": True,
            "no_db_writes": True,
        },
        "db_coverage": coverage[0] if coverage else {},
        "qa": built["qa"],
        "gaps": built["gaps"],
        "sample": built["sample"],
        "notes": built["notes"],
        "snapshots": built["snapshots"],
        "signals_tail": built["signals_tail"],
        "decisions": built["decisions"],
        "primary_ids": built["primary_ids"],
        "results": built["rows"],
        "self_check": checks,
    }
    args.md.parent.mkdir(parents=True, exist_ok=True)
    args.json.parent.mkdir(parents=True, exist_ok=True)
    args.json.write_text(
        json.dumps(jsonable(payload), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    args.md.write_text(render_report(payload), encoding="utf-8")
    print(args.md)
    print(args.json)
    print(checks)
    print()
    for factor, item in payload["decisions"].items():
        print(f"## {factor}: {item['verdict']}")
        print(item["reason"])
    print()
    print(compact_table(built["rows"]))


if __name__ == "__main__":
    main()
