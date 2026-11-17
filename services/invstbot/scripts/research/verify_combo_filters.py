"""Independently recompute every aggregate from CSV; no backtest imports.

Run after backtest_combo_filters.py. Also reports paired date-block bootstrap
intervals for C versus A (exploratory, not out-of-sample proof).
"""

import csv
import gzip
import json
import math
import random
from collections import defaultdict
from pathlib import Path

OUT = Path(__file__).resolve().parent / "out"
MARKER = "## CSV 独立核验与稳定性检验"


def stats(rows, horizon):
    valid = [r for r in rows if r[f"ret{horizon}"] != ""]
    n = len(valid)
    if not n:
        return [0, None, None, None, None, None]
    returns = sorted(float(r[f"ret{horizon}"]) for r in valid)
    excess = [float(r[f"excess{horizon}"]) for r in valid]
    median = returns[n // 2] if n % 2 else (returns[n // 2 - 1] + returns[n // 2]) / 2
    return [
        n,
        math.fsum(returns) / n,
        median,
        sum(x > 0 for x in returns) / n,
        math.fsum(excess) / n,
        sum(x > 0 for x in excess) / n,
    ]


def check_rows(rows):
    keys = set()
    for row in rows:
        key = (row["ts_code"], row["signal_date"])
        assert key not in keys, key
        keys.add(key)
        a, b, c = [int(row[f"group_{g}"]) for g in "ABC"]
        assert a == 1 and 0 <= c <= b <= a, key
        assert b == int(row["medium_up"]), key
        assert c == b * int(row["recent_strong"]), key
        assert row["groups"] == ("A|B|C" if c else "A|B" if b else "A"), key
        close = float(row["close"])
        if row["ma60_lag20"]:
            assert int(row["trend_history_ok"]) == 1, key
            expected_b = (
                close > float(row["ma60"])
                and float(row["ma20"]) > float(row["ma60"])
                and float(row["ma60"]) > float(row["ma60_lag20"])
            )
            assert b == int(expected_b), key
        else:
            assert b == 0 and row["trend_history_ok"] == "0", key
        expected_recent = (
            close > float(row["ma20"])
            and float(row["ma5"]) > float(row["ma20"])
            and float(row["past_ret5"]) > 0
        )
        assert int(row["recent_strong"]) == int(expected_recent), key
        for h in (5, 10):
            values = [row[f"{prefix}{h}"] for prefix in ("ret", "bench", "excess")]
            assert all(x == "" for x in values) or all(x != "" for x in values), key
            if values[0] != "":
                ret, bench, excess = map(float, values)
                assert all(math.isfinite(x) for x in (ret, bench, excess)), key
                assert math.isclose(ret - bench, excess, abs_tol=1e-12), key


def check_cached_prices(rows):
    """Rebuild indicators and exact-date outcomes from persisted source bars."""
    by_stock = defaultdict(list)
    for row in rows:
        by_stock[row["ts_code"]].append(row)
    with gzip.open(OUT / "kline_cache/manifest.json.gz", "rt") as handle:
        meta = json.load(handle)
    with gzip.open(OUT / "kline_cache/000985.CSI.json.gz", "rt") as handle:
        benchmark = {b["date"]: b["close"] for b in json.load(handle)["bars"]}
    for code, signals in by_stock.items():
        with gzip.open(OUT / f"kline_cache/{code}.json.gz", "rt") as handle:
            cache = json.load(handle)
        bars = [b for b in cache["bars"] if meta["start"] <= b["date"] <= meta["end"]]
        indices = {b["date"]: i for i, b in enumerate(bars)}
        closes = [b["close"] for b in bars]

        def condition(i, closes=closes, bars=bars):
            threshold = math.fsum(closes[i - 20 : i]) / 20
            return (
                sum(x < threshold for x in closes[i - 10 : i]) >= 5
                and closes[i] > bars[i]["open"]
            )

        for row in signals:
            i = indices[row["signal_date"]]
            key = (code, row["signal_date"])
            assert i >= 21 and condition(i) and not condition(i - 1), key
            assert float(row["close"]) == closes[i], key
            for field, window, lag in (
                ("ma5", 5, 0),
                ("ma20", 20, 0),
                ("ma60", 60, 0),
                ("ma60_lag20", 60, 20),
            ):
                stop = i + 1 - lag
                if stop < window:
                    assert row[field] == "", (key, field)
                else:
                    expected = math.fsum(closes[stop - window : stop]) / window
                    assert math.isclose(float(row[field]), expected, abs_tol=1e-12), (
                        key,
                        field,
                    )
            assert math.isclose(
                float(row["past_ret5"]), closes[i] / closes[i - 5] - 1, abs_tol=1e-12
            ), key
            for h in (5, 10):
                if row[f"ret{h}"] == "":
                    assert (
                        i + h >= len(bars)
                        or row["signal_date"] not in benchmark
                        or bars[i + h]["date"] not in benchmark
                    ), key
                    continue
                exit_day = bars[i + h]["date"]
                expected_ret = closes[i + h] / closes[i] - 1
                expected_bench = benchmark[exit_day] / benchmark[row["signal_date"]] - 1
                assert math.isclose(
                    float(row[f"ret{h}"]), expected_ret, abs_tol=1e-12
                ), key
                assert math.isclose(
                    float(row[f"bench{h}"]), expected_bench, abs_tol=1e-12
                ), key


def quantile(values, p):
    ordered = sorted(values)
    pos = (len(ordered) - 1) * p
    lo = int(pos)
    return ordered[lo] + (ordered[min(lo + 1, len(ordered) - 1)] - ordered[lo]) * (
        pos - lo
    )


def block_intervals(rows, horizon, replicates=5000, block=10):
    """Resample shared circular 10-date blocks, retaining cross-stock dependence."""
    dates = sorted({r["signal_date"] for r in rows})
    buckets = {day: [[0, 0, 0.0], [0, 0, 0.0]] for day in dates}
    for row in rows:
        if row[f"ret{horizon}"] == "":
            continue
        for j, group in enumerate(("A", "C")):
            if row[f"group_{group}"] == "1":
                bucket = buckets[row["signal_date"]][j]
                bucket[0] += 1
                bucket[1] += float(row[f"ret{horizon}"]) > 0
                bucket[2] += float(row[f"excess{horizon}"])
    rng = random.Random(20260917 + horizon)
    draws = defaultdict(list)
    n = len(dates)
    for _ in range(replicates):
        indices = []
        while len(indices) < n:
            start = rng.randrange(n)
            indices.extend((start + k) % n for k in range(block))
        totals = [[0, 0, 0.0], [0, 0, 0.0]]
        for i in indices[:n]:
            for j in (0, 1):
                for k in (0, 1, 2):
                    totals[j][k] += buckets[dates[i]][j][k]
        a, c = totals
        if a[0] and c[0]:
            draws["C_win"].append(c[1] / c[0])
            draws["win_C_minus_A"].append(c[1] / c[0] - a[1] / a[0])
            draws["excess_C_minus_A"].append(c[2] / c[0] - a[2] / a[0])
    return {
        key: [quantile(values, 0.025), quantile(values, 0.975)]
        for key, values in draws.items()
    }


def main():
    with (OUT / "combo_filters_samples.csv").open(
        encoding="utf-8", newline=""
    ) as handle:
        rows = list(csv.DictReader(handle))
    check_rows(rows)
    check_cached_prices(rows)
    summary_path = OUT / "combo_filters_summary.md"
    report = summary_path.read_text(encoding="utf-8").split(MARKER)[0].rstrip()
    markdown_rows = {}
    for line in report.splitlines():
        if line.startswith("| "):
            cells = [x.strip() for x in line.strip("|").split("|")]
            markdown_rows[cells[0]] = cells[1:]
    results, funnels = {}, {}
    months = [None] + sorted({r["signal_date"][:7] for r in rows})
    for month in months:
        counts = []
        for group in "ABC":
            selected = [
                r
                for r in rows
                if r[f"group_{group}"] == "1"
                and (month is None or r["signal_date"].startswith(month))
            ]
            counts.append(len(selected))
            for horizon in (5, 10):
                label = f"{month + ' ' if month else ''}{group} T+{horizon}"
                result = stats(selected, horizon)
                expected = [str(len(selected)), str(result[0])] + [
                    "—" if v is None else f"{v:.4%}" for v in result[1:]
                ]
                assert markdown_rows[label] == expected, (
                    label,
                    markdown_rows[label],
                    expected,
                )
                results[label] = {"total": len(selected), "stats": result}
        a, b, c = counts
        label = month or "全部"
        expected = [str(x) for x in (a, b, c, a - b, b - c)] + [
            f"{c / a:.4%}" if a else "—"
        ]
        assert markdown_rows[label] == expected, (label, expected)
        funnels[label] = counts
    # Compare existing phase-one output without importing its calculations.
    baseline_path = OUT / "first_redk_samples.csv"
    baseline_note = "未提供阶段 1 CSV。"
    if baseline_path.exists():
        with baseline_path.open(encoding="utf-8", newline="") as handle:
            baseline = {
                (r["ts_code"], r["signal_date"]): r for r in csv.DictReader(handle)
            }
        current = {(r["ts_code"], r["signal_date"]): r for r in rows}
        common = baseline.keys() & current.keys()
        changed = sum(
            any(
                baseline[k][f"{field}{h}"] != current[k][f"{field}{h}"]
                for field in ("ret", "bench", "excess")
                for h in (5, 10)
            )
            for k in common
        )
        baseline_note = f"阶段 1 对照：共有 {len(common)} 个相同信号键，新增 {len(current.keys() - baseline.keys())}，缺少 {len(baseline.keys() - current.keys())}；共有信号中收益字段变化 {changed} 个（扩展行情截止日时可因到期而变化）。"
    intervals = {f"T+{h}": block_intervals(rows, h) for h in (5, 10)}
    lines = [
        MARKER,
        "",
        f"核验通过：{len(rows)} 行 CSV、{len(results)} 行全量/月度统计、{len(funnels)} 行漏斗均与汇总一致；组别嵌套、筛选不等式、收益/基准/超额配对及空值一致。另从缓存原始日线独立重建全部信号的均线、首次红K和有效期收益。",
        "",
        baseline_note,
        "",
        "按信号日期整体保留横截面，以连续 10 个信号交易日为圆形块，同步重采样 A/C 5,000 次；固定随机种子。以下为探索性 95% 百分位区间，不能替代样本外验证。",
        "",
        "| 期限 | C 胜率区间 | C−A 胜率差（百分点） | C−A 平均超额差（百分点） |",
        "|---|---:|---:|---:|",
    ]
    for horizon, result in intervals.items():
        cells = []
        for key in ("C_win", "win_C_minus_A", "excess_C_minus_A"):
            if key not in result:
                cells.append("—")
                continue
            left, right = result[key]
            cells.append(
                f"[{left * 100:.4f}, {right * 100:.4f}]"
                + ("%" if key == "C_win" else "")
            )
        lines.append(f"| {horizon} | " + " | ".join(cells) + " |")
    lines += [
        "",
        "差值区间包含 0 时不能认定提升显著；本样本仅覆盖约三个月，块长度选择也会影响区间。",
        "复核命令：`python3 scripts/research/verify_combo_filters.py`。",
    ]
    text = "\n".join(lines) + "\n"
    summary_path.write_text(report + "\n\n" + text, encoding="utf-8")
    (OUT / "combo_filters_verification.json").write_text(
        json.dumps(
            {
                "rows": len(rows),
                "results": results,
                "funnels": funnels,
                "intervals": intervals,
                "baseline": baseline_note,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(text)


if __name__ == "__main__":
    main()
