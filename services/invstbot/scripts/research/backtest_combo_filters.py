"""Phase 2, cached read-only event study. Run from services/invstbot.

python3 scripts/research/backtest_combo_filters.py
Only GET requests; all artifacts stay under scripts/research/out.
CSV returns are fractions; blank outcomes are unavailable, never zero.
"""

import argparse
import csv
import gzip
import json
import statistics
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import backtest_first_redk as base

OUT = Path(__file__).resolve().parent / "out"
CACHE = OUT / "kline_cache"
GROUPS = {"A": "全部首次红K", "B": "+中期上升", "C": "+中期上升+近期偏强"}
FIELDS = base.FIELDS + [
    "market",
    "industry",
    "group_A",
    "group_B",
    "group_C",
    "groups",
    "trend_history_ok",
    "medium_up",
    "recent_strong",
    "ma5",
    "ma20",
    "ma60",
    "ma60_lag20",
    "past_ret5",
]


def read_json(path):
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path, data):
    """Atomic shard writes preserve completed downloads after interruption."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with gzip.open(temporary, "wt", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, separators=(",", ":"))
    temporary.replace(path)


def missing_ranges(start, end, covered_start, covered_end):
    if covered_start is None:
        return [(start, end)]
    ranges = []
    if start < covered_start:
        ranges.append((start, covered_start - timedelta(days=1)))
    if end > covered_end:
        ranges.append((covered_end + timedelta(days=1), end))
    return ranges


def cached_bars(code, endpoint, start, end, cache=CACHE):
    path = cache / f"{code}.json.gz"
    entry = read_json(path) if path.exists() else None
    if entry and (entry["version"] != 1 or entry["endpoint"] != endpoint):
        raise ValueError(f"incompatible cache: {path}")
    old_start = base.parse_date(entry["start"]) if entry else None
    old_end = base.parse_date(entry["end"]) if entry else None
    ranges = missing_ranges(start, end, old_start, old_end)
    merged = {bar["date"]: bar for bar in entry["bars"]} if entry else {}
    for left, right in ranges:
        items = base.get_items(
            endpoint,
            ts_code=code,
            start_date=left.strftime("%Y%m%d"),
            end_date=right.strftime("%Y%m%d"),
        )
        normalized = base.normalize_bars(items, code, left, right)
        # Preserve original OHLCV/amount columns for later research stages.
        original = {base.parse_date(str(x["trade_date"])).isoformat(): x for x in items}
        merged.update({b["date"]: {**original[b["date"]], **b} for b in normalized})
    bars = sorted(merged.values(), key=lambda b: b["date"])
    if ranges:
        entry = {
            "version": 1,
            "ts_code": code,
            "endpoint": endpoint,
            "adjustment": "none",
            "start": min(start, old_start or start).isoformat(),
            "end": max(end, old_end or end).isoformat(),
            "fetched_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
            "bars": bars,
        }
        write_json(path, entry)
    return [b for b in bars if start.isoformat() <= b["date"] <= end.isoformat()], len(
        ranges
    )


def trend_values(bars, index):
    """All MAs include T; 5-day return is close(T)/close(T-5)-1."""

    def ma(window, lag=0):
        stop = index + 1 - lag
        if stop < window:
            return None
        return statistics.fmean(b["close"] for b in bars[stop - window : stop])

    ma5, ma20, ma60, lag60 = ma(5), ma(20), ma(60), ma(60, 20)
    close = bars[index]["close"]
    past_ret5 = close / bars[index - 5]["close"] - 1 if index >= 5 else None
    enough = lag60 is not None
    medium = enough and close > ma60 and ma20 > ma60 and ma60 > lag60
    recent = ma20 is not None and close > ma20 and ma5 > ma20 and past_ret5 > 0
    return {
        "trend_history_ok": int(enough),
        "medium_up": int(medium),
        "recent_strong": int(recent),
        "ma5": ma5,
        "ma20": ma20,
        "ma60": ma60,
        "ma60_lag20": lag60,
        "past_ret5": past_ret5,
    }


def evaluate(stock, bars, benchmark, start, end):
    samples, counts = base.evaluate(stock, bars, benchmark, start, end)
    indices = {b["date"]: i for i, b in enumerate(bars)}
    for sample in samples:
        values = trend_values(bars, indices[sample["signal_date"]])
        medium, recent = values["medium_up"], values["recent_strong"]
        sample.update(values)
        sample.update(
            market=stock.get("market", "未知"),
            industry=stock.get("industry", "未知"),
            group_A=1,
            group_B=medium,
            group_C=int(medium and recent),
            groups="A|B|C" if medium and recent else "A|B" if medium else "A",
        )
        counts["trend_history_insufficient"] += not values["trend_history_ok"]
    return samples, counts


def subset(samples, group, month=None):
    return [
        s
        for s in samples
        if s[f"group_{group}"] and (month is None or s["signal_date"].startswith(month))
    ]


def table(samples, monthly=False):
    lines = [
        "| 月份/组别/期限 | 总信号 | 有效样本 | 平均收益 | 中位收益 | 胜率 | 平均超额 | 超额胜率 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    months = sorted({s["signal_date"][:7] for s in samples}) if monthly else [None]
    for month in months:
        for group in GROUPS:
            selected = subset(samples, group, month)
            for horizon in (5, 10):
                label = f"{month + ' ' if month else ''}{group} T+{horizon}"
                row = base.stats_row(label, base.summarize(selected, horizon))
                lines.append(
                    row.replace(f"| {label} |", f"| {label} | {len(selected)} |", 1)
                )
    return lines


def render_report(args, samples, meta, excluded, coverage, failures):
    lines = [
        "# 下跌后首次红K + 趋势过滤：阶段 2",
        "",
        (
            f"信号区间：{args.start} ~ {args.end}；日线：{args.fetch_start} ~ {args.as_of}；"
            f"基准最新日：{meta['benchmark_last']}。"
        ),
        "A=全部首次红K；B=A+中期上升；C=B+近期偏强（嵌套组，一个信号只写一行 CSV）。",
        "",
        "## 三组对照表",
        "",
        *table(samples),
        "",
        "## 月度对照",
        "",
        *table(samples, monthly=True),
        "",
        "## 淘汰漏斗",
        "",
        "| 月份 | A | B | C | A→B 淘汰 | B→C 淘汰 | C/A 保留率 |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    months = [None] + sorted({s["signal_date"][:7] for s in samples})
    for month in months:
        a, b, c = [len(subset(samples, g, month)) for g in GROUPS]
        retained = f"{c / a:.4%}" if a else "—"
        lines.append(
            f"| {month or '全部'} | {a} | {b} | {c} | {a - b} | {b - c} | {retained} |"
        )
    lines += [
        "",
        "## 板块分布（信号数）",
        "",
        "| 板块 | A | B | C |",
        "|---|---:|---:|---:|",
    ]
    for market in sorted({s["market"] or "未知" for s in samples}):
        counts = [
            sum((s["market"] or "未知") == market for s in subset(samples, g))
            for g in GROUPS
        ]
        lines.append(f"| {market} | " + " | ".join(map(str, counts)) + " |")
    lines += [
        "",
        "## 缓存说明",
        "",
        f"- 路径：`{CACHE}`；逐股票 gzip JSON（保留原始 OHLCV 字段）+ `manifest.json.gz`。",
        (
            "- 分片记录成功请求的日期覆盖区间、抓取时间、未复权标记；原子写入可断点续跑。"
            "复跑只补区间左右缺口或缺失分片，已有区间不重新下载。"
        ),
        (
            "- 股票基本信息及筛选名单首次下载后冻结在 `universe.json.gz`，保证复跑一致；"
            "这是运行时股票池，非历史逐日成分。缓存不自动追溯上游历史修订。"
        ),
        (
            f"- 元信息：原始股票 {meta['raw_stock_count']}，排除 {dict(excluded)}；"
            f"合格股票 {meta['eligible_stock_count']}，本次 {meta['selected_stock_count']}；"
            f"缓存股票分片 {meta['cached_stock_count']}。"
        ),
        (
            f"- 本轮日线区间请求数（含基准，不含重试）：{meta['range_requests']}；"
            f"股票日线缓存命中 {meta['cache_hits']}；失败 {len(failures)}。"
        ),
        f"- 个股最新日分布：{meta['last_dates']}；覆盖统计：{dict(coverage)}。",
        "",
        "## 计算与覆盖口径",
        "",
        (
            "- 信号直接复用阶段 1：T 前 20 根收盘均值（不含 T）为固定阈值，"
            "T 前 10 根至少 5 根低于该阈值，T 收阳，且 T−1 不满足其自身同一组合。"
        ),
        (
            "- 中期上升：close(T)>MA60(T)，MA20(T)>MA60(T)，MA60(T)>MA60(T−20)。"
            "近期偏强：close(T)>MA20(T)，MA5(T)>MA20(T)，close(T)/close(T−5)−1>0。"
            "趋势 MA 均包含当日，需至少 80 根历史 K 线；不足者保留 A，不能进入 B/C。"
        ),
        (
            "- 全 A 剔除名称含 ST、2026 年新上市股票；中证全指 000985.CSI。"
            "T 收盘买入，个股实际 K 线 T+5/T+10 收盘卖出，基准严格匹配买卖日期。"
        ),
        (
            "- 未复权、未计交易费用；等权事件样本，允许同股持有期重叠，非独立交易组合。"
            "每期限仅用个股与基准完整配对样本；收益/超额严格>0 才算胜。"
            "未到期数据留空，不补零。"
        ),
        (
            "- 月度按信号月份；6 月从 15 日起、9 月截至 10 日，T+10 存在尚未到期样本。"
            "组间存在包含关系、同日市场共振与持有期重叠，描述性改善不等于统计显著。"
        ),
        "",
        "## 结论",
        "",
    ]
    a, c = [base.summarize(subset(samples, g), 5) for g in ("A", "C")]
    if a[0] and c[0]:
        lines.append(
            f"三重条件 T+5 胜率 {c[3]:.4%}，相对 A 变化 {(c[3] - a[3]) * 100:+.4f} 个百分点，"
            f"{'达到' if c[3] >= 0.55 else '未达到'} 55% 门槛；"
            f"平均超额 {c[4]:.4%}（相对 A {(c[4] - a[4]) * 100:+.4f} 个百分点）。"
        )
    else:
        lines.append("无有效 A/C T+5 样本，不能判断。")
    if failures:
        lines += ["", "覆盖不完整，以下失败不能视作无信号："]
        lines.extend(f"- {code}: {error}" for code, error in failures)
    lines += [
        "",
        f"运行时间：{meta['run_at']}；耗时 {meta['elapsed']:.2f} 秒。",
        "复跑：`python3 scripts/research/backtest_combo_filters.py`（services/invstbot）。",
        "CSV：`out/combo_filters_samples.csv`；收益字段为小数（0.01=1%）。",
    ]
    return "\n".join(lines) + "\n"


def main():
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    completed_day = now.date() if now.hour >= 15 else now.date() - timedelta(days=1)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=base.parse_date, default=date(2026, 6, 15))
    parser.add_argument("--end", type=base.parse_date, default=date(2026, 9, 10))
    parser.add_argument("--fetch-start", type=base.parse_date, default=date(2026, 1, 1))
    parser.add_argument("--as-of", type=base.parse_date, default=completed_day)
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args()
    if (
        not args.fetch_start <= args.start <= args.end <= args.as_of <= completed_day
        or args.limit < 0
    ):
        parser.error(
            "require fetch-start <= start <= end <= as-of <= completed day; limit >= 0"
        )
    started = time.monotonic()
    CACHE.mkdir(parents=True, exist_ok=True)
    universe_path = CACHE / "universe.json.gz"
    if universe_path.exists():
        raw_stocks = read_json(universe_path)["items"]
    else:
        raw_stocks = base.get_items("/api/v1/findata/stock/basic", limit=6000)
        if len(raw_stocks) >= 6000:
            raise RuntimeError("stock list hit 6000 limit")
        write_json(universe_path, {"fetched_at": now.isoformat(), "items": raw_stocks})
    stocks, excluded = base.eligible_stocks(raw_stocks)
    selected = stocks[: args.limit] if args.limit else stocks
    if not selected:
        raise RuntimeError("empty eligible universe")
    benchmark_bars, range_requests = cached_bars(
        "000985.CSI",
        "/api/v1/findata/index/quote/daily",
        args.fetch_start,
        args.as_of,
    )
    if not benchmark_bars:
        raise RuntimeError("empty benchmark")
    benchmark = {b["date"]: b["close"] for b in benchmark_bars}
    samples, coverage, last_dates, failures = [], Counter(), Counter(), []
    cache_hits = 0

    def process(stock):
        bars, requests = cached_bars(
            stock["ts_code"],
            "/api/v1/sources/tushare_finance/stock-daily",
            args.fetch_start,
            args.as_of,
        )
        result, counts = evaluate(
            stock, bars, benchmark, args.start.isoformat(), args.end.isoformat()
        )
        return result, counts, bars[-1]["date"] if bars else "无数据", requests

    print(
        f"Processing {len(selected)} stocks; 16 workers; global 0.15s pacing; cache={CACHE}",
        flush=True,
    )
    with ThreadPoolExecutor(max_workers=16) as executor:
        futures = {executor.submit(process, stock): stock for stock in selected}
        for completed, future in enumerate(as_completed(futures), 1):
            try:
                result, counts, last, requests = future.result()
                samples.extend(result)
                coverage.update(counts)
                last_dates[last] += 1
                range_requests += requests
                cache_hits += requests == 0
            except (RuntimeError, ValueError, KeyError, TypeError, OSError) as exc:
                failures.append((futures[future]["ts_code"], str(exc)))
            if completed % 250 == 0 or completed == len(selected):
                print(
                    f"{completed}/{len(selected)}; signals={len(samples)}; failures={len(failures)}; "
                    f"cache_hits={cache_hits}; {time.monotonic() - started:.1f}s",
                    flush=True,
                )
    samples.sort(key=lambda s: (s["signal_date"], s["ts_code"]))
    with (OUT / "combo_filters_samples.csv").open(
        "w", newline="", encoding="utf-8"
    ) as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(samples)
    meta = {
        "version": 1,
        "run_at": now.isoformat(),
        "start": args.fetch_start.isoformat(),
        "end": args.as_of.isoformat(),
        "raw_stock_count": len(raw_stocks),
        "eligible_stock_count": len(stocks),
        "selected_stock_count": len(selected),
        "cached_stock_count": sum(
            (CACHE / f"{s['ts_code']}.json.gz").exists() for s in stocks
        ),
        "benchmark_last": benchmark_bars[-1]["date"],
        "last_dates": dict(sorted(last_dates.items())),
        "cache_hits": cache_hits,
        "range_requests": range_requests,
        "failures": failures,
        "elapsed": time.monotonic() - started,
    }
    write_json(CACHE / "manifest.json.gz", meta)
    report = render_report(args, samples, meta, excluded, coverage, failures)
    (OUT / "combo_filters_summary.md").write_text(report, encoding="utf-8")
    print(report, flush=True)
    return 2 if failures or not samples else 0


if __name__ == "__main__":
    sys.exit(main())
