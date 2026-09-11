#!/usr/bin/env python3
"""Build an auditable daily research panel; never silently adjust suspected splits."""

from __future__ import annotations

import hashlib
import json
import sys
import time

import numpy as np
import pandas as pd
from fetch_data import ROOT, atomic, now, write_json

LABELS = {
    "etf_share_size": "518880 份额/规模",
    "etf_daily": "518880 行情",
    "etf_nav": "518880 净值",
    "gld": "GLD 持仓",
    "au9999": "Au99.99",
    "xauusd": "伦敦金 XAUUSD",
}
FIELDS = {
    "etf_share_size": ["total_share", "total_size"],
    "etf_daily": [
        "open",
        "high",
        "low",
        "close",
        "pre_close",
        "pct_chg",
        "vol",
        "amount",
    ],
    "etf_nav": ["unit_nav", "accum_nav", "adj_nav", "net_asset"],
    "gld": ["tons", "change_tons"],
    "au9999": ["open", "high", "low", "close", "vol", "amount"],
    "xauusd": ["bid_close", "close"],
}
KEYS = {
    "etf_share_size": "total_share",
    "etf_daily": "close",
    "etf_nav": "unit_nav",
    "gld": "tons",
    "au9999": "close",
    "xauusd": "bid_close",
}


def load_raw(root=ROOT):
    KEYS["xauusd"] = "bid_close"
    frames, metadata, issues, stats = {}, {}, [], {}
    for name in LABELS:
        path = root / "data/raw" / f"{name}.csv"
        meta_path = path.with_suffix(".meta.json")
        meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
        metadata[name] = meta
        if not path.exists():
            issues.append(f"{name}: 原始文件不存在")
            frame = pd.DataFrame(index=pd.DatetimeIndex([], name="date"))
        else:
            frame = pd.read_csv(path, dtype=str).set_index("date")
            frame.index = pd.to_datetime(frame.index, errors="raise")
            if meta.get("sha256") != hashlib.sha256(path.read_bytes()).hexdigest():
                issues.append(f"{name}: raw SHA256 与元信息不符")
        duplicate_count = int(frame.index.duplicated().sum())
        invalid_dates = int(frame.index.isna().sum())
        stats[name] = {
            "raw_rows": len(frame),
            "duplicate_rows": duplicate_count,
            "invalid_dates": invalid_dates,
            "source_duplicate_rows": sum(
                r.get("source_duplicate_rows", 0) for r in meta.get("runs", [])
            ),
        }
        if duplicate_count or invalid_dates:
            issues.append(
                f"{name}: raw 存在重复日期 {duplicate_count} / 无效日期 {invalid_dates}；清洗保留最后一行，见报告"
            )
        frame = frame[
            ~frame.index.isna() & ~frame.index.duplicated(keep="last")
        ].sort_index()
        for column in FIELDS[name]:
            if column not in frame:
                frame[column] = np.nan
            original = frame[column]
            frame[column] = pd.to_numeric(original, errors="coerce")
            bad = int((original.notna() & frame[column].isna()).sum())
            if bad:
                issues.append(f"{name}.{column}: {bad} 个非数值已转缺失")
        if name == "xauusd" and not frame["bid_close"].notna().any():
            KEYS[name] = "close"
            issues.append("xauusd: bid_close 无有效值，使用 close")
        if meta.get("last_error"):
            issues.append(f"{name}: 采集错误 {meta['last_error']}")
        if not meta.get("history_complete"):
            issues.append(f"{name}: 全历史采集未确认完成")
        frames[name] = frame
    return frames, metadata, issues, stats


def foreign_align(frame, value_column, calendar, lag_days):
    """As-of join on *all* source dates before reindexing to A-share dates."""
    source = frame[[value_column]].rename(columns={value_column: "value"}).copy()
    source["source_date"] = source.index
    source["effective_date"] = source.index + pd.Timedelta(days=lag_days)
    source = source[np.isfinite(source["value"]) & source["value"].gt(0)]
    left = pd.DataFrame({"date": calendar})
    right = source.reset_index(drop=True).sort_values("effective_date")
    aligned = pd.merge_asof(
        left, right, left_on="date", right_on="effective_date", direction="backward"
    ).set_index("date")
    aligned["filled"] = aligned["value"].notna() & aligned["effective_date"].ne(
        aligned.index.to_series()
    )
    aligned["missing"] = aligned["value"].isna()
    aligned["age_days"] = (
        aligned.index.to_series() - aligned["effective_date"]
    ).dt.days
    return aligned


def detect_flags(frames):
    entries = []

    def add(name, mask, rule, values=None):
        for day in mask.index[mask.fillna(False)]:
            value = values.loc[day] if values is not None else None
            entries.append(
                {
                    "date": day.strftime("%Y-%m-%d"),
                    "series": name,
                    "rule": rule,
                    "value": float(value)
                    if value is not None and pd.notna(value)
                    else None,
                }
            )

    for name, frame in frames.items():
        key = KEYS[name]
        value = frame[key]
        add(
            name, ~np.isfinite(value) | value.le(0), "invalid_or_missing_primary", value
        )
        if name in ("etf_share_size", "etf_nav", "gld"):
            limit = 0.2 if name != "etf_nav" else 0.1
        else:
            limit = 0.1
        change = value.pct_change(fill_method=None)
        add(
            name,
            change.abs().gt(limit),
            "share_change_gt20pct"
            if name == "etf_share_size"
            else f"native_change_gt{int(limit * 100)}pct",
            change,
        )
        if {"low", "high", "close"}.issubset(frame.columns):
            bad = (
                frame["low"].gt(frame["high"])
                | frame["close"].lt(frame["low"])
                | frame["close"].gt(frame["high"])
            )
            add(name, bad, "invalid_ohlc")
    share = frames["etf_share_size"]
    implied = (share["total_size"] / share["total_share"]).where(
        share["total_share"].gt(0) & share["total_size"].gt(0)
    )
    add(
        "etf_share_size",
        share["total_size"].isna() | share["total_size"].le(0),
        "invalid_or_missing_size",
        share["total_size"],
    )
    implied_change = implied.pct_change(fill_method=None)
    add(
        "etf_share_size",
        implied_change.abs().gt(0.03),
        "implied_nav_jump_gt3pct",
        implied_change,
    )
    nav = frames["etf_nav"]["unit_nav"]
    au = frames["au9999"]["close"]
    # Gross ratios, not return/return (unstable when gold return is near zero).
    # Include pre-listing NAV dates, so initial unit conversions are not hidden.
    gold_on_nav_dates = au.reindex(nav.index)
    nav_gold_deviation = (nav / nav.shift()) / (
        gold_on_nav_dates / gold_on_nav_dates.shift()
    ) - 1
    add(
        "etf_nav",
        nav_gold_deviation.abs().gt(0.03),
        "nav_gold_gross_ratio_deviation_gt3pct",
        nav_gold_deviation,
    )
    gold_on_size_dates = au.reindex(implied.index)
    implied_gold_deviation = (implied / implied.shift()) / (
        gold_on_size_dates / gold_on_size_dates.shift()
    ) - 1
    add(
        "etf_share_size",
        implied_gold_deviation.abs().gt(0.03),
        "implied_nav_gold_deviation_gt3pct",
        implied_gold_deviation,
    )
    nav_discrepancy = implied / nav.reindex(implied.index) - 1
    add(
        "etf_share_size",
        nav_discrepancy.abs().gt(0.01),
        "implied_vs_published_nav_gt1pct",
        nav_discrepancy,
    )
    flags = pd.DataFrame(
        entries, columns=["date", "series", "rule", "value"]
    ).sort_values(["date", "series", "rule"])
    return flags, {
        "implied_nav": implied,
        "nav_gold_deviation": nav_gold_deviation,
        "implied_gold_deviation": implied_gold_deviation,
        "nav_discrepancy": nav_discrepancy,
    }


def build_panel(frames, flags, diagnostics):
    calendar = frames["etf_daily"].index
    if calendar.empty:
        raise ValueError("518880 行情为空，无法构造 A 股主日历")
    panel = pd.DataFrame(index=calendar)
    panel.index.name = "date"
    for name in ("etf_share_size", "etf_daily", "etf_nav", "au9999"):
        frame = frames[name]
        for column in FIELDS[name]:
            values = frame[column].reindex(calendar)
            if column not in ("pct_chg",):
                values = values.where(np.isfinite(values))
            if column in (
                "open",
                "high",
                "low",
                "close",
                "unit_nav",
                "accum_nav",
                "adj_nav",
                "total_size",
                "total_share",
            ):
                values = values.where(values.gt(0))
            panel[f"{name}_{column}"] = values
        panel[f"{name}_missing"] = panel[f"{name}_{KEYS[name]}"].isna()
        panel[f"{name}_filled"] = False  # domestic values are never forward-filled
    panel["etf_share_size_size_missing"] = panel["etf_share_size_total_size"].isna()
    if "ann_date" in frames["etf_nav"]:
        panel["etf_nav_ann_date"] = pd.to_datetime(
            frames["etf_nav"]["ann_date"], errors="coerce"
        ).reindex(calendar)
    for name, lag_days in (("xauusd", 1), ("gld", 1)):
        aligned = foreign_align(frames[name], KEYS[name], calendar, lag_days)
        for column in aligned:
            panel[f"{name}_{column}"] = aligned[column]
    for name, values in diagnostics.items():
        panel[name] = values.reindex(calendar)
    for name in LABELS:
        own_flags = flags.loc[flags["series"].eq(name)]
        dates = pd.to_datetime(own_flags["date"].unique())
        # Foreign flags follow the actual source row, including filled rows.
        source_dates = (
            panel[f"{name}_source_date"]
            if name in ("gld", "xauusd")
            else panel.index.to_series()
        )
        panel[f"{name}_flagged"] = source_dates.isin(dates)
    panel["suspected_conversion"] = panel["nav_gold_deviation"].abs().gt(0.03) | panel[
        "implied_gold_deviation"
    ].abs().gt(0.03)
    panel["share_jump"] = panel.index.isin(
        pd.to_datetime(flags.loc[flags["rule"].eq("share_change_gt20pct"), "date"])
    )
    for prefix, price in (
        ("etf", "etf_daily_close"),
        ("au9999", "au9999_close"),
        ("xauusd", "xauusd_value"),
    ):
        panel[f"{prefix}_return"] = panel[price].pct_change(fill_method=None)
    panel["any_flagged"] = panel[[f"{name}_flagged" for name in LABELS]].any(axis=1)
    missing_columns = [f"{name}_missing" for name in LABELS] + [
        "etf_share_size_size_missing"
    ]
    panel["complete_case"] = ~panel[missing_columns].any(axis=1)
    panel["research_usable"] = (
        panel["complete_case"]
        & ~panel["any_flagged"]
        & ~panel["gld_filled"]
        & ~panel["xauusd_filled"]
    )
    return panel


def anchor_checks(frames, metadata):
    checks = []
    for name, day, column, expected, tolerance in [
        ("etf_share_size", "2013-12-31", "total_share", 10234.08, 0.005),
        ("etf_share_size", "2026-09-09", "total_share", 1175504.08, 0.005),
        ("etf_share_size", "2026-09-09", "total_size", 10643013.9403, 0.00005),
        ("etf_nav", "2026-09-09", "unit_nav", 9.054, 0.0000005),
        ("etf_daily", "2026-09-09", "close", 9.041, 0.0000005),
    ]:
        frame = frames[name]
        actual = (
            frame.loc[pd.Timestamp(day), column]
            if pd.Timestamp(day) in frame.index
            else None
        )
        passed = (
            actual is not None
            and pd.notna(actual)
            and abs(float(actual) - expected) <= tolerance
        )
        checks.append(
            {
                "anchor": f"{LABELS[name]} {day} {column}",
                "expected": expected,
                "actual": float(actual)
                if actual is not None and pd.notna(actual)
                else None,
                "passed": bool(passed),
                "reason": f"绝对容差 {tolerance:g}"
                if actual is not None
                else "该日期缺失",
            }
        )
    gld = frames["gld"]
    db = metadata["gld"].get("source", {}).get("table_stats", {})
    db_count = db.get("n")
    checks.append(
        {
            "anchor": "GLD 行数约 5484 且与只读库快照一致",
            "expected": "5484 ± 1%；raw = 库 COUNT(*)",
            "actual": f"raw={len(gld)}, db={db_count}",
            "passed": bool(db_count == len(gld) and abs(len(gld) - 5484) <= 55),
            "reason": "库统计与拉取在同一只读事务；日后增长超过1%需更新历史锚点",
        }
    )
    first = gld.index.min().strftime("%Y-%m-%d") if not gld.empty else None
    checks.append(
        {
            "anchor": "GLD 起始日期",
            "expected": "2004-11-18",
            "actual": first,
            "passed": first == "2004-11-18" and str(db.get("first_date")) == first,
            "reason": "同时核对库 MIN(trade_date)",
        }
    )
    return checks


def longest_run(mask):
    maximum = current = 0
    for value in mask:
        current = current + 1 if value else 0
        maximum = max(maximum, current)
    return maximum


def make_report(frames, metadata, stats, issues, flags, panel, checks):
    calendar = panel.index
    lines = [
        "# 黄金因子研究：阶段 1 数据质量报告",
        "",
        f"生成时间：{now()}。主表 {len(panel)} 行，{calendar.min():%Y-%m-%d} 至 {calendar.max():%Y-%m-%d}。",
        "",
        "## 数据口径",
        "",
        "主索引仅为 518880 实际行情日期；不另造交易日，因此其自身日期缺口为 0 不代表独立交易所日历认证。缺口数按原始日期与主日历比较（填充前）；另列主字段缺失和海外时移后填充。",
        "份额单位万份、规模万元、规模/份额为元/份；净值及 ETF 价格元/份，Au99.99 元/克，伦敦金美元/金衡盎司，GLD 吨。不同币种/重量价格不直接相除。",
        f"伦敦金使用 {KEYS['xauusd']}，保留 GMT source_date，effective_date=source_date+1 个自然日；GLD 亦次日可用（保守假设，并非已核验发布时间）。在完整海外日期序列上向后 as-of 对齐，不使用未来值。",
        "filled 表示 effective_date 早于主表日期；正常时区移位不等于填充。age_days 为滞后自然日数；无首值时保持缺失，不后向填充。Au99.99 及国内份额/净值不填充。",
        "Au99.99 pct_change 已知异常，保留在 raw 中但不进入 clean；全部收益率由价格重算，缺失两端不计算。NAV、规模可能收盘后公告，本表为事后研究快照，research_usable 不等于盘中可交易，后续回测必须再按公告时间滞后。",
        "",
        "## 六序列概览",
        "",
        "| 序列 | 行数 | 起止日期 | 日期缺口数 | 主字段缺失数 | raw重复行 | 来源去重行 | 异常日期数 |",
        "|---|---:|---|---:|---:|---:|---:|---:|",
    ]
    missing_rows = []
    for name, frame in frames.items():
        key = KEYS[name]
        absent = ~calendar.isin(frame.index)
        bad = frame[key].reindex(calendar).isna() | frame[key].reindex(calendar).le(0)
        flag_count = int(flags.loc[flags["series"].eq(name), "date"].nunique())
        stat = stats[name]
        stat.update(
            {
                "label": LABELS[name],
                "rows": len(frame),
                "start": frame.index.min().strftime("%Y-%m-%d")
                if not frame.empty
                else None,
                "end": frame.index.max().strftime("%Y-%m-%d")
                if not frame.empty
                else None,
                "missing_dates": int(absent.sum()),
                "missing_primary": int(bad.sum()),
                "flagged_dates": flag_count,
                "flag_events": int(flags["series"].eq(name).sum()),
            }
        )
        lines.append(
            f"| {LABELS[name]} | {len(frame)} | {stat['start']}～{stat['end']} | {stat['missing_dates']} | {stat['missing_primary']} | {stat['duplicate_rows']} | {stat['source_duplicate_rows']} | {flag_count} |"
        )
        for day in calendar[absent]:
            missing_rows.append(
                {
                    "series": name,
                    "date": day.strftime("%Y-%m-%d"),
                    "kind": "raw_date_absent",
                }
            )
        for day in calendar[bad & ~absent]:
            missing_rows.append(
                {
                    "series": name,
                    "date": day.strftime("%Y-%m-%d"),
                    "kind": "raw_primary_invalid",
                }
            )
    lines.extend(
        [
            "",
            "异常日期数按每序列去重，包含原始全历史（不止主表区间）；阈值触发表示待核查，不直接判定为数据错误。来源去重行来自 meta 中每次采集记录，raw 重复行则在实际 CSV 上重新计算。",
            "",
            "## 字段完整性与海外对齐",
            "",
            "| 序列 | 字段 | 全历史空值数 | 主日历空值数 |",
            "|---|---|---:|---:|",
        ]
    )
    for name, frame in frames.items():
        for column in FIELDS[name]:
            if name == "xauusd" and column != KEYS[name]:
                continue
            lines.append(
                f"| {name} | {column} | {int(frame[column].isna().sum())} | {int(frame[column].reindex(calendar).isna().sum())} |"
            )
    lines.extend(
        [
            "",
            "| 海外序列 | 时移后填充行数 | 对齐后仍缺失 | 最大滞后自然日 |",
            "|---|---:|---:|---:|",
        ]
    )
    for name in ("xauusd", "gld"):
        lines.append(
            f"| {name} | {int(panel[f'{name}_filled'].sum())} | {int(panel[f'{name}_missing'].sum())} | {panel[f'{name}_age_days'].max()} |"
        )
    lines.extend(
        [
            "",
            f"主表 complete_case={int(panel['complete_case'].sum())}，research_usable={int(panel['research_usable'].sum())}。后者剔除主值/规模缺失、异常和海外填充行；不强制稀疏 net_asset 非空。",
            "",
            "## 锚点校验",
            "",
            "| 锚点 | 期望 | 实际 | 结果 | 说明 |",
            "|---|---|---|---|---|",
        ]
    )
    for check in checks:
        lines.append(
            f"| {check['anchor']} | {check['expected']} | {check['actual']} | {'通过' if check['passed'] else '不通过'} | {check['reason']} |"
        )
    lines.extend(
        [
            "",
            "## 2013—2015 连续性抽查",
            "",
            "对 2013-07-29 上市日起逐年检查全部主日历日期。大规模缺口定义：缺主字段比例 >5% 或连续缺失 ≥5 个主日历交易日；海外先按原始同日口径检查，休市差异不自动视为采集失败。",
            "",
            "| 年度 | 序列 | 主日历天数 | 主字段缺口 | 最长连续缺口 | 异常日期数 | 结论 |",
            "|---|---|---:|---:|---:|---:|---|",
        ]
    )
    for year in (2013, 2014, 2015):
        days = calendar[calendar.year == year]
        for name, frame in frames.items():
            value = frame[KEYS[name]].reindex(days)
            missing = value.isna() | value.le(0)
            longest = longest_run(missing)
            count = int(
                flags.loc[
                    flags["series"].eq(name) & flags["date"].str.startswith(str(year)),
                    "date",
                ].nunique()
            )
            large = bool(len(days) and (missing.mean() > 0.05 or longest >= 5))
            conclusion = "存在大规模缺口，需核查" if large else "无大规模缺口"
            if count:
                conclusion += "；有异常待核查"
            lines.append(
                f"| {year} | {LABELS[name]} | {len(days)} | {int(missing.sum())} | {longest} | {count} | {conclusion} |"
            )
    lines.extend(
        [
            "",
            "### 海外连续性的时区复核",
            "",
            "上表是原始同日缺口，不能用其判断 GMT 序列是否断档。下表同时给出 +1 日后仍无原始观测的天数、前值填充后缺口与最大年龄，以区分日期标签差异和真实长时间停更。",
            "",
            "| 年度 | 序列 | 时移后缺原始观测 | 填充后缺口 | 最大年龄（自然日） | 结论 |",
            "|---|---|---:|---:|---:|---|",
        ]
    )
    for year in (2013, 2014, 2015):
        days = calendar[calendar.year == year]
        for name in ("xauusd", "gld"):
            subset = panel.loc[days]
            effective = frames[name].index + pd.Timedelta(days=1)
            unfilled = int((~days.isin(effective)).sum())
            remaining = int(subset[f"{name}_missing"].sum())
            age = subset[f"{name}_age_days"].max()
            conclusion = (
                "对齐后无大规模断档；填充值保留标记"
                if remaining == 0 and age <= 3
                else "仍需核查断档"
            )
            lines.append(
                f"| {year} | {name} | {unfilled} | {remaining} | {age} | {conclusion} |"
            )
    share_days = frames["etf_share_size"].index
    extra_days = share_days[
        (share_days >= calendar.min())
        & (share_days <= calendar.max())
        & ~share_days.isin(calendar)
    ]
    lines.extend(
        [
            "",
            f"交叉检查：主表范围内份额有记录但行情无记录的日期共 {len(extra_days)} 个："
            + (", ".join(d.strftime("%Y-%m-%d") for d in extra_days) or "无")
            + "。",
            "",
            "## 跳变与折算检测规则",
            "",
            "1. 疑似折算：abs((NAV_t/NAV_prev)/(Au_t/Au_prev)-1)>3%。在完整净值日期序列上计算，Au 两端必须有原始同日值；不使用百分比收益相除。含上市前净值记录，缺任一端则不判定。",
            "2. 份额：abs(share_t/share_prev-1)>20%。",
            "3. 隐含单位净值=规模/份额；单日变化绝对值>3%及相对 Au 的增长倍数偏离>3%分别标记；与公布单位净值偏差>1%另标记。",
            "4. 补充核验：价格/净值单次变化>10%，GLD 持仓>20%，关键字段缺失/非正数、OHLC 顺序异常。以上均以相邻原始观测计算。",
            "5. 标记不自动折算或删除，保留原值、诊断值和布尔标记；flag value 是小数变动率（0.03=3%），不是百分点。",
            "",
            f"净值与 Au 可比较的相邻观测：{int(panel['nav_gold_deviation'].notna().sum())}/{len(panel)} 个主表日期；不可比较日期不会被标为通过。",
            "",
            "## 标记完整清单",
            "",
            "机器可读详表：anomaly_flags.csv；缺口日期详表：missing_dates.csv。",
            "",
            "| 日期 | 序列 | 规则 | 数值 |",
            "|---|---|---|---:|",
        ]
    )
    for row in flags.to_dict("records"):
        lines.append(
            f"| {row['date']} | {row['series']} | {row['rule']} | {row['value']} |"
        )
    if flags.empty:
        lines.append("| — | — | 无标记 | — |")
    lines.extend(["", "## 采集状态与限制", ""])
    lines.extend(
        [f"- {issue}" for issue in issues] or ["- 六序列采集成功，raw 校验和一致。"]
    )
    for name, meta in metadata.items():
        runs = meta.get("runs", [])
        requests = [request for run in runs for request in run.get("requests", [])]
        retries = sum(len(request.get("retries", [])) for request in requests)
        lines.append(
            f"- {name}: 请求 {len(requests)} 批，HTTP 重试 {retries} 次；日期范围完成标志={meta.get('history_complete', False)}。该标志仅代表请求覆盖，不代表源数据无缺口。"
        )
    run_log = ROOT / "data/fetch_runs.json"
    if run_log.exists():
        for run in json.loads(run_log.read_text()):
            for name, result in run["results"].items():
                if "error" in result:
                    resolved = (
                        "已恢复" if not metadata[name].get("last_error") else "未恢复"
                    )
                    lines.append(
                        f"- 历史采集失败（{resolved}）：{run['finished_at']} {name} {result['error']}。详见 data/fetch_runs.json。"
                    )
    lines.extend(
        [
            "- 不能仅凭数值跳变证明折算；2013 年初始单位净值与上市份额口径需后续核对基金公告。未获公告确认前不生成伪复权数据。",
            "- net_asset 是源接口稀疏披露字段；不以估算值填充。部分最新交易日规模可能延迟，fetch 下次会重试缺失核心字段。历史已有非空值的修订不自动覆盖，需明确删除目标 raw/meta 后重采。",
            "- GMT 只有日标签，次日可用是保守日级规则，无法还原精确日线结束与发布时刻。海外长时间停更会表现为较大 age_days，filled 行须按研究用途剔除。",
            "",
        ]
    )
    return "\n".join(lines), pd.DataFrame(
        missing_rows, columns=["series", "date", "kind"]
    )


def main():
    began = time.monotonic()
    frames, metadata, issues, stats = load_raw()
    clean = ROOT / "data/clean"
    clean.mkdir(parents=True, exist_ok=True)
    flags, diagnostics = detect_flags(frames)
    checks = anchor_checks(frames, metadata)
    try:
        panel = build_panel(frames, flags, diagnostics)
    except ValueError as exc:
        atomic(
            clean / "quality_report.md",
            "# 数据质量核验失败\n\n" + str(exc) + "\n\n" + "\n".join(issues),
        )
        print(str(exc))
        return 1
    report, missing = make_report(frames, metadata, stats, issues, flags, panel, checks)
    atomic(
        clean / "panel.csv", panel.to_csv(date_format="%Y-%m-%d", float_format="%.12g")
    )
    atomic(clean / "anomaly_flags.csv", flags.to_csv(index=False, float_format="%.12g"))
    atomic(clean / "missing_dates.csv", missing.to_csv(index=False))
    atomic(clean / "quality_report.md", report)
    elapsed = round(time.monotonic() - began, 3)
    summary = {
        "generated_at": now(),
        "elapsed_seconds": elapsed,
        "panel_rows": len(panel),
        "stats": stats,
        "anchors": checks,
        "issues": issues,
        "flag_events": len(flags),
        "panel_flagged_dates": int(panel["any_flagged"].sum()),
        "filled": {
            name: int(panel[f"{name}_filled"].sum()) for name in ("xauusd", "gld")
        },
    }
    write_json(clean / "quality_summary.json", summary)
    log_path = ROOT / "data/build_runs.json"
    logs = json.loads(log_path.read_text()) if log_path.exists() else []
    logs.append(
        {
            "finished_at": now(),
            "elapsed_seconds": elapsed,
            "panel_rows": len(panel),
            "anchor_passed": sum(c["passed"] for c in checks),
        }
    )
    write_json(log_path, logs)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"build elapsed: {elapsed:.3f}s")
    return int(bool(issues) or not all(c["passed"] for c in checks))


if __name__ == "__main__":
    sys.exit(main())
