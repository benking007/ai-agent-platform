"""Stage A: cached-only market-regime event study.

Run from services/invstbot: python3 -B scripts/research/backtest_regime_split.py
Only the two regime_split outputs are written. Missing cache fails closed.
Defaults freeze the previous study's signal dates and 2026-09-17 data cutoff.
"""

import argparse
import csv
import math
import statistics
import sys
import time
from collections import Counter
from datetime import date

import backtest_combo_filters as combo

base = combo.base
REGIMES = ("指数强", "指数弱")
EXTRA_FIELDS = [
    "regime",
    "index_close",
    "index_ma5",
    "index_ma20",
    "index_ma_state",
]


def load_cached(code, endpoint, start, end):
    """Reuse the original JSON loader, but never enter its download/write path."""
    entry = combo.read_json(combo.CACHE / f"{code}.json.gz")
    if (
        entry["version"] != 1
        or entry["ts_code"] != code
        or entry["endpoint"] != endpoint
        or entry["adjustment"] != "none"
        or base.parse_date(entry["start"]) > start
        or base.parse_date(entry["end"]) < end
    ):
        raise ValueError(f"incompatible or insufficient cache: {code}")
    bars = [
        b for b in entry["bars"] if start.isoformat() <= b["date"] <= end.isoformat()
    ]
    dates = [b["date"] for b in bars]
    if dates != sorted(set(dates)) or any(
        not math.isfinite(b[k]) or b[k] <= 0 for b in bars for k in ("open", "close")
    ):
        raise ValueError(f"invalid cached bars: {code}")
    return bars


def regime_by_date(bars):
    """Both MAs include T, with no observation after T; equality is weak."""
    result = {}
    for i in range(19, len(bars)):
        ma20 = statistics.fmean(b["close"] for b in bars[i - 19 : i + 1])
        ma5 = statistics.fmean(b["close"] for b in bars[i - 4 : i + 1])
        close = bars[i]["close"]
        result[bars[i]["date"]] = {
            "regime": REGIMES[0] if close > ma20 else REGIMES[1],
            "index_close": close,
            "index_ma5": ma5,
            "index_ma20": ma20,
            "index_ma_state": "MA5>MA20" if ma5 > ma20 else "MA5<=MA20",
        }
    return result


def select(samples, regime, group, month=None):
    return [
        s
        for s in samples
        if s["regime"] == regime
        and s[f"group_{group}"]
        and (month is None or s["signal_date"].startswith(month))
    ]


def pct(value):
    return "—" if value is None else f"{value:.4%}"


def wide_table(samples, months=(None,)):
    lines = [
        "每格：有效样本数 / 平均收益 / 中位收益 / 胜率 / 平均超额 / 超额胜率。",
        "",
        "| 月份 | 环境 | 期限 | A（单标签） | B（+中期上升） | C（三重） |",
        "|---|---|---|---|---|---|",
    ]
    for month in months:
        for regime in REGIMES:
            for horizon in (5, 10):
                cells = []
                for group in combo.GROUPS:
                    stats = base.summarize(
                        select(samples, regime, group, month), horizon
                    )
                    cells.append(" / ".join([str(stats[0]), *map(pct, stats[1:])]))
                lines.append(
                    f"| {month or '全部'} | {regime} | T+{horizon} | "
                    + " | ".join(cells)
                    + " |"
                )
    return lines


def ranking(samples, months):
    """Descriptive robustness: worst monthly excess across both horizons first."""
    rows = []
    for regime in REGIMES:
        for group in combo.GROUPS:
            ss = select(samples, regime, group)
            pooled = [base.summarize(ss, h) for h in (5, 10)]
            monthly = [
                base.summarize(select(samples, regime, group, m), h)
                for m in months
                for h in (5, 10)
            ]
            monthly = [x for x in monthly if x[0]]
            if not monthly:
                continue
            rows.append(
                {
                    "regime": regime,
                    "group": group,
                    "min_month_excess": min(x[4] for x in monthly),
                    "min_month_mean": min(x[1] for x in monthly),
                    "min_month_n": min(x[0] for x in monthly),
                    "positive": sum(x[4] > 0 for x in monthly),
                    "cells": len(monthly),
                    "min_median": min(x[2] for x in pooled),
                    "min_win": min(x[3] for x in pooled),
                }
            )
    return sorted(
        rows,
        key=lambda r: (r["min_month_excess"], r["min_median"], r["min_win"]),
        reverse=True,
    )


def verify_csv(path, samples, months):
    """Independent CSV arithmetic: no use of base.summarize or select."""
    with path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    if len(rows) != len(samples):
        raise AssertionError("CSV row count mismatch")
    checked = 0
    for month in [None, *months]:
        for regime in REGIMES:
            for group in combo.GROUPS:
                for horizon in (5, 10):
                    valid = [
                        r
                        for r in rows
                        if r["regime"] == regime
                        and r[f"group_{group}"] == "1"
                        and (month is None or r["signal_date"].startswith(month))
                        and r[f"ret{horizon}"] != ""
                    ]
                    n = len(valid)
                    expected = base.summarize(
                        select(samples, regime, group, month), horizon
                    )
                    if n != expected[0]:
                        raise AssertionError("CSV valid sample mismatch")
                    if n:
                        returns = sorted(float(r[f"ret{horizon}"]) for r in valid)
                        excess = [float(r[f"excess{horizon}"]) for r in valid]
                        actual = [
                            sum(returns) / n,
                            (returns[(n - 1) // 2] + returns[n // 2]) / 2,
                            len([x for x in returns if x > 0]) / n,
                            sum(excess) / n,
                            len([x for x in excess if x > 0]) / n,
                        ]
                        if not all(
                            math.isclose(a, b, rel_tol=1e-12, abs_tol=1e-12)
                            for a, b in zip(actual, expected[1:])
                        ):
                            raise AssertionError("CSV statistics mismatch")
                    checked += 1
    return checked


def conclusions(samples, months):
    lines = ["", "## 三问结论", ""]
    june = base.summarize(select(samples, "指数强", "C", "2026-06"), 5)
    july = base.summarize(select(samples, "指数强", "C", "2026-07"), 5)
    if june[0] and july[0]:
        lines.append(
            f"1. 6/7月反转：同为指数强，C的T+5均值仍从6月 {pct(june[1])} "
            f"变为7月 {pct(july[1])}（样本 {june[0]}/{july[0]}）。"
            "环境分组有区分度，但单一MA20强弱不足以解释反转，不能据此证明环境主导。"
        )
    else:
        lines.append("1. 当前区间缺少6/7月同环境C组对照，无法直接核验该反转。")
    best = ranking(samples, months)[0]
    lines.append(
        f"2. 按最差月期平均超额排序，{best['regime']}×{best['group']} 最稳；"
        f"最差月期超额 {pct(best['min_month_excess'])}，"
        f"最差月期绝对均值 {pct(best['min_month_mean'])}。"
        "这是相对稳定，不能解释为每月盈利。"
    )
    unstable = any(
        min(values) < 0 < max(values)
        for regime in REGIMES
        for group in ("B", "C")
        if (
            values := [
                stats[1]
                for m in months
                if (stats := base.summarize(select(samples, regime, group, m), 5))[0]
            ]
        )
    )
    lines.append(
        "3. 环境自适应两套逻辑："
        + (
            "同环境的趋势过滤组仍有跨月正负反转，支持继续研究条件差异，"
            "不足以确认‘强市趋势、弱市反转’是稳定可执行的两套逻辑。"
            if unstable
            else "仅凭本区间分组均值不足以确认稳定可执行的两套逻辑。"
        )
        + "应以独立时期或滚动样本外验证，并按信号日处理相关性。"
    )
    return lines


def report(args, samples, regimes, stock_count, coverage, checked, elapsed):
    months = sorted({s["signal_date"][:7] for s in samples})
    lines = [
        "# 阶段 A：大盘环境分组验证",
        "",
        f"信号：{args.start} ~ {args.end}；缓存：{args.fetch_start} ~ {args.as_of}。",
        f"股票 {stock_count} 只；信号 {len(samples)}；上游请求 0；计算与 CSV 核验耗时 {elapsed:.2f} 秒。",
        "",
        "A=下跌后首次红K；B=A+中期上升；C=B+近期偏强，三组嵌套。",
        "指数强=000985.CSI 收盘>MA20，指数弱=收盘≤MA20；MA 含 T，仅使用 T 及之前数据。",
        "附带 MA5>MA20 / MA5≤MA20 是均线相对状态，不是当日金叉/死叉事件。",
        "",
        "## 环境×组别",
        "",
        *wide_table(samples),
        "",
        "## 月度×环境分布",
        "",
        "| 月份 | 环境 | 指数交易日 | A总信号 | B总信号 | C总信号 |",
        "|---|---|---:|---:|---:|---:|",
    ]
    for month in months:
        for regime in REGIMES:
            days = sum(
                v["regime"] == regime
                and d.startswith(month)
                and args.start.isoformat() <= d <= args.end.isoformat()
                for d, v in regimes.items()
            )
            counts = [len(select(samples, regime, g, month)) for g in combo.GROUPS]
            lines.append(
                f"| {month} | {regime} | {days} | "
                + " | ".join(map(str, counts))
                + " |"
            )
    lines += ["", *wide_table(samples, months), "", "## 环境+组别稳定性排序", ""]
    lines += [
        "按各有样本月份×期限的最差平均超额降序，继而按两期限较低中位收益、较低胜率排序。",
        "这是样本内保守排序，无显著性或样本外最优含义；同时展示绝对收益尾部和最小样本。",
        "",
        "| 排名 | 组合 | 最差月期平均超额 | 最差月期平均收益 | 正超额月期数 | 最小月期样本 | 两期限较低中位收益 | 两期限较低胜率 |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for i, r in enumerate(ranking(samples, months), 1):
        lines.append(
            f"| {i} | {r['regime']}×{r['group']} | {pct(r['min_month_excess'])} | "
            f"{pct(r['min_month_mean'])} | {r['positive']}/{r['cells']} | "
            f"{r['min_month_n']} | {pct(r['min_median'])} | {pct(r['min_win'])} |"
        )
    lines += [
        "",
        "## 第二环境维度（附带）",
        "",
        "| MA状态/组别/期限 | 有效样本 | 平均收益 | 中位收益 | 胜率 | 平均超额 | 超额胜率 |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for state in ("MA5>MA20", "MA5<=MA20"):
        for group in combo.GROUPS:
            selected = [
                s
                for s in samples
                if s["index_ma_state"] == state and s[f"group_{group}"]
            ]
            for h in (5, 10):
                lines.append(
                    base.stats_row(
                        f"{state}/{group}/T+{h}", base.summarize(selected, h)
                    )
                )
    lines += [
        "",
        "## 核验与限制",
        "",
        f"- CSV 独立重算通过：{checked} 个环境×组别×月份/全期×期限单元，全部五项指标一致。",
        f"- 原信号覆盖计数：{dict(coverage)}；未到期收益留空，不填零。",
        "- 信号、趋势、收益与配对基准完全复用 backtest_combo_filters.evaluate。",
        "- 原信号阈值为 T 前20根均值（不含T）；前10根至少5根低于阈值，T收阳，T−1不满足自身组合。",
        "- B要求 close>MA60、MA20>MA60、MA60>20根前的MA60；C再要求 close>MA20、MA5>MA20、过去5根收益>0。",
        "- T收盘买入，按个股实际K线T+5/T+10收盘退出，指数按实际买卖日配对；未复权、未计费用。",
        "- 等权事件存在同股持有期重叠和同日相关性，股票池是冻结的运行时名单，非历史逐日成分。",
        "- 6月仅15日起，9月仅10日止；9月T+10大量未到期，月间有效样本不可直接当作完整月份比较。",
        "- 月份与环境高度重合，单一MA20阈值不能识别独立因果效应；保留同环境跨月对照。",
        "",
        "复跑：`python3 -B scripts/research/backtest_regime_split.py`（services/invstbot）。",
        "输出：`scripts/research/out/regime_split_summary.md`、`scripts/research/out/regime_split_samples.csv`。",
    ]
    lines += conclusions(samples, months)
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=base.parse_date, default=date(2026, 6, 15))
    parser.add_argument("--end", type=base.parse_date, default=date(2026, 9, 10))
    parser.add_argument("--fetch-start", type=base.parse_date, default=date(2026, 1, 1))
    parser.add_argument("--as-of", type=base.parse_date, default=date(2026, 9, 17))
    args = parser.parse_args()
    if not args.fetch_start <= args.start <= args.end <= args.as_of:
        parser.error("require fetch-start <= start <= end <= as-of")
    started = time.monotonic()
    stocks, _ = base.eligible_stocks(
        combo.read_json(combo.CACHE / "universe.json.gz")["items"]
    )
    bars = load_cached(
        "000985.CSI", "/api/v1/findata/index/quote/daily", args.fetch_start, args.as_of
    )
    regimes = regime_by_date(bars)
    benchmark = {b["date"]: b["close"] for b in bars}
    samples, coverage = [], Counter()
    print(f"Cached-only study: {len(stocks)} stocks", flush=True)
    for n, stock in enumerate(stocks, 1):
        bars = load_cached(
            stock["ts_code"],
            "/api/v1/sources/tushare_finance/stock-daily",
            args.fetch_start,
            args.as_of,
        )
        result, counts = combo.evaluate(
            stock, bars, benchmark, args.start.isoformat(), args.end.isoformat()
        )
        for sample in result:
            sample.update(regimes[sample["signal_date"]])
        samples.extend(result)
        coverage.update(counts)
        if n % 1000 == 0 or n == len(stocks):
            print(f"{n}/{len(stocks)}; {len(samples)} signals", flush=True)
    if not samples:
        raise ValueError("no signals")
    samples.sort(key=lambda s: (s["signal_date"], s["ts_code"]))
    csv_path = combo.OUT / "regime_split_samples.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=combo.FIELDS + EXTRA_FIELDS)
        writer.writeheader()
        writer.writerows(samples)
    months = sorted({s["signal_date"][:7] for s in samples})
    checked = verify_csv(csv_path, samples, months)
    output = report(
        args,
        samples,
        regimes,
        len(stocks),
        coverage,
        checked,
        time.monotonic() - started,
    )
    (combo.OUT / "regime_split_summary.md").write_text(output, encoding="utf-8")
    print(output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
