"""Read-only first-red-candle event study; standard library only.

Run from services/invstbot:
    python3 scripts/research/backtest_first_redk.py
    python3 scripts/research/backtest_first_redk.py --start 20260615 --end 20260910

Returns in CSV are decimal fractions (0.01 = 1%). Blank means unavailable,
never zero. Each horizon uses its own paired stock/benchmark observations.
"""

import argparse
import csv
import json
import math
import statistics
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
from pathlib import Path
from threading import Lock
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

BASE_URL = "http://127.0.0.1:8000"
OUT = Path(__file__).resolve().parent / "out"
REQUEST_LOCK = Lock()
NEXT_REQUEST = 0.0
# Tushare daily is capped at 500/minute. Leave headroom for other local clients.
REQUEST_INTERVAL = 0.15
FIELDS = [
    "ts_code",
    "name",
    "signal_date",
    "close",
    "ret5",
    "ret10",
    "bench5",
    "bench10",
    "excess5",
    "excess10",
]


def parse_date(value):
    return date.fromisoformat(value)


def get_items(path, **params):
    """GET only, 10-second socket timeout, initial attempt plus two retries."""
    url = f"{BASE_URL}{path}?{urlencode(params)}"
    for attempt in range(3):
        try:
            pace_request()
            request = Request(url, method="GET")
            with urlopen(request, timeout=10) as response:
                payload = json.load(response)
            if not isinstance(payload, dict) or not isinstance(
                payload.get("items"), list
            ):
                raise TypeError("API response has no items list")
            if payload.get("count", len(payload["items"])) != len(payload["items"]):
                raise ValueError("API count/items mismatch; possible truncation")
            return payload["items"]
        except (URLError, OSError, ValueError, TypeError) as exc:
            if attempt == 2:
                raise RuntimeError(f"{path} {params}: {exc}") from exc
            time.sleep(0.25 * (2**attempt))
    raise AssertionError("unreachable")


def pace_request():
    global NEXT_REQUEST
    with REQUEST_LOCK:
        delay = NEXT_REQUEST - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        NEXT_REQUEST = time.monotonic() + REQUEST_INTERVAL


def normalize_bars(items, code, start, end):
    """Reject malformed series instead of deleting bars and shifting T+n."""
    bars = []
    seen = set()
    for item in items:
        if item.get("ts_code") != code:
            raise ValueError(f"unexpected ts_code for {code}")
        day = parse_date(str(item["trade_date"]))
        if not start <= day <= end or day in seen:
            raise ValueError(f"duplicate or out-of-range date: {day}")
        seen.add(day)
        opening, close = float(item["open"]), float(item["close"])
        if not all(math.isfinite(p) and p > 0 for p in (opening, close)):
            raise ValueError(f"invalid price: {day}")
        bars.append({"date": day.isoformat(), "open": opening, "close": close})
    return sorted(bars, key=lambda bar: bar["date"])


def eligible_stocks(items):
    stocks, excluded, seen = [], Counter(), set()
    for item in items:
        code = item.get("ts_code", "")
        if code in seen:
            raise ValueError(f"duplicate stock: {code}")
        seen.add(code)
        if code.endswith(".SH"):
            is_a = code.startswith(("600", "601", "603", "605", "688", "689"))
        elif code.endswith(".SZ"):
            is_a = code.startswith(("000", "001", "002", "003", "300", "301"))
        else:
            is_a = code.endswith(".BJ")
        if not is_a:
            excluded["非A股"] += 1
        elif "ST" in item.get("name", "").upper():
            excluded["ST"] += 1
        else:
            try:
                listed = parse_date(str(item.get("list_date", "")))
            except ValueError:
                excluded["上市日期缺失"] += 1
                continue
            if listed > date(2026, 1, 1):
                excluded["2026年新上市"] += 1
            else:
                stocks.append(item)
    return sorted(stocks, key=lambda stock: stock["ts_code"]), excluded


def combined_condition(bars, index):
    if index < 20:
        return False
    # One fixed, strictly lagged MA20 threshold for all ten preceding closes.
    threshold = statistics.fmean(bar["close"] for bar in bars[index - 20 : index])
    below = sum(bar["close"] < threshold for bar in bars[index - 10 : index])
    return below >= 5 and bars[index]["close"] > bars[index]["open"]


def evaluate(stock, bars, benchmark, start, end):
    samples, coverage = [], Counter()
    for index, bar in enumerate(bars):
        if not start <= bar["date"] <= end:
            continue
        if index < 21:  # Need full history for both T and T-1.
            coverage["insufficient_signal_days"] += 1
            continue
        coverage["eligible_signal_days"] += 1
        if not combined_condition(bars, index) or combined_condition(bars, index - 1):
            continue
        sample = dict.fromkeys(FIELDS)
        sample.update(
            ts_code=stock["ts_code"],
            name=stock["name"],
            signal_date=bar["date"],
            close=bar["close"],
        )
        for horizon in (5, 10):
            if index + horizon >= len(bars):
                coverage[f"pending{horizon}"] += 1
                continue
            exit_bar = bars[index + horizon]
            entry_bench = benchmark.get(bar["date"])
            exit_bench = benchmark.get(exit_bar["date"])
            # Exact entry/exit dates, including stock-specific suspension gaps.
            if entry_bench is None or exit_bench is None:
                coverage[f"missing_benchmark{horizon}"] += 1
                continue
            ret = exit_bar["close"] / bar["close"] - 1
            bench = exit_bench / entry_bench - 1
            sample[f"ret{horizon}"] = ret
            sample[f"bench{horizon}"] = bench
            sample[f"excess{horizon}"] = ret - bench
        samples.append(sample)
    return samples, coverage


def summarize(samples, horizon):
    valid = [s for s in samples if s[f"ret{horizon}"] is not None]
    if not valid:
        return [0, None, None, None, None, None]
    returns = [s[f"ret{horizon}"] for s in valid]
    excess = [s[f"excess{horizon}"] for s in valid]
    return [
        len(valid),
        statistics.fmean(returns),
        statistics.median(returns),
        sum(r > 0 for r in returns) / len(valid),
        statistics.fmean(excess),
        sum(r > 0 for r in excess) / len(valid),
    ]


def stats_row(label, stats):
    cells = [label, str(stats[0])]
    cells.extend("—" if v is None else f"{v:.4%}" for v in stats[1:])
    return "| " + " | ".join(cells) + " |"


def render_report(args, stocks, selected, excluded, coverage, samples, failures, meta):
    lines = [
        "# 下跌后首次红K：阶段 1 全 A 股回测",
        "",
        f"- 信号区间：{args.start} ~ {args.end}（含首尾）。",
        (
            "- 16 线程；GET 超时 10 秒、失败重试 2 次；请求间隔至少 0.15 秒"
            "（约 400 次/分钟，避开上游 500 次/分钟限频）。"
        ),
        (
            f"- 运行时间：{meta['run_at']}；行情请求区间："
            f"{meta['fetch_start']} ~ {meta['fetch_end']}。"
        ),
        (
            f"- 基准最新收盘日：{meta['benchmark_last']}；"
            f"个股最新收盘日分布：{dict(sorted(meta['last_dates'].items()))}。"
        ),
        (
            "- MA20(T) = T 之前 20 根实际 K 线收盘均值；T 前 10 根收盘低于该固定"
            "阈值的数量 ≥5，且 T 收盘>开盘；T−1 不满足其自身的同一组合。"
            "仅排除连续组合，不增加整段去重或创新低条件。"
        ),
        (
            "- T 收盘买入，按个股实际 K 线序列取 T+5/T+10 收盘卖出；"
            "中证全指收益严格匹配该个股的实际买卖日期。"
        ),
        (
            "- 按用户指定 stock-daily 原始未复权价格计算，与设计文档通用前复权"
            "约定不同；除权除息会影响结果。未计交易成本，假设可按收盘成交。"
        ),
        (
            "- 每个信号等权；允许同股持有期重叠。各期限仅统计个股和基准配对"
            "完整的样本；胜率=收益>0，超额胜率=超额>0，零收益不算胜。"
        ),
        (
            "- 尚无 T+n 的信号保留在 CSV，相关字段为空，不填零、不外推；"
            "缺计算窗口的信号日剔除。CSV 收益使用小数（0.01=1%）。"
        ),
        "- 股票列表为运行时在市名单/名称，非历史逐日成分，存在存续及名称筛选偏差。",
        (
            f"- 原始股票 {meta['raw_count']} 只，过滤后 {len(stocks)} 只，"
            f"本次请求 {len(selected)} 只（limit={args.limit or '全量'}）；"
            f"过滤分布：{dict(excluded)}。"
        ),
        (
            f"- 请求/校验失败 {len(failures)} 只；无可计算信号日 "
            f"{coverage['no_eligible_stocks']} 只；历史不足的候选日 "
            f"{coverage['insufficient_signal_days']} 个。"
        ),
        (
            f"- 总信号 {len(samples)} 个，覆盖 {len({s['ts_code'] for s in samples})} 只股票；"
            f"未取得后续 K 线：T+5 {coverage['pending5']}，T+10 {coverage['pending10']}；"
            f"基准缺失：T+5 {coverage['missing_benchmark5']}，"
            f"T+10 {coverage['missing_benchmark10']}。"
        ),
        f"- 股票范围（本次请求）：{dict(Counter(s.get('market', '未知') for s in selected))}。",
        "",
        "## 汇总",
        "",
        "| 期限 | 可评估样本数 | 平均收益 | 中位收益 | 胜率 | 平均超额 | 超额胜率 |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for horizon in (5, 10):
        lines.append(stats_row(f"T+{horizon}", summarize(samples, horizon)))
    lines += [
        "",
        "## 按信号月份分布",
        "",
        "| 月份/期限 | 可评估样本数 | 平均收益 | 中位收益 | 胜率 | 平均超额 | 超额胜率 |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    months = sorted({s["signal_date"][:7] for s in samples})
    for month in months:
        subset = [s for s in samples if s["signal_date"].startswith(month)]
        for horizon in (5, 10):
            lines.append(stats_row(f"{month} T+{horizon}", summarize(subset, horizon)))
    lines += [
        "",
        f"各月总信号（含未到期）：{dict(sorted(Counter(s['signal_date'][:7] for s in samples).items()))}。",
        "",
    ]
    stats = summarize(samples, 5)
    if stats[0]:
        passed = stats[4] > 0.01 and stats[3] > 0.5
        lines.append(
            f"判定：{'达到' if passed else '未达到'}设计文档阶段 1 标准"
            f"（T+5 平均超额 {stats[4]:.4%}，要求>1%；"
            f"胜率 {stats[3]:.4%}，要求>50%）；"
            "仅为本区间事件样本检验，不是独立交易组合收益。"
        )
    else:
        lines.append("判定：没有可评估 T+5 样本，无法判断。")
    if failures:
        lines += ["", "## 请求/校验失败（本次覆盖不完整）", ""]
        lines.extend(f"- {code}: {error}" for code, error in sorted(failures))
    lines += [
        "",
        f"运行耗时（拉数、计算及 CSV 写出）：{meta['elapsed']:.2f} 秒。",
        f"明细：`{OUT / 'first_redk_samples.csv'}`",
        "",
        "复跑：`python3 scripts/research/backtest_first_redk.py "
        f"--start {args.start} --end {args.end}"
        + (f" --limit {args.limit}" if args.limit else "")
        + "`（工作目录 services/invstbot；会更新 out/ 中两份结果）。",
    ]
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=parse_date, default=date(2026, 6, 15))
    parser.add_argument("--end", type=parse_date, default=date(2026, 9, 10))
    parser.add_argument("--limit", type=int, default=0, help="0=all eligible stocks")
    args = parser.parse_args()
    if args.start > args.end or args.limit < 0:
        parser.error("require start <= end and limit >= 0")
    started = time.monotonic()
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    # Do not treat today's intraday bar as a completed daily close.
    fetch_end = now.date() if now.hour >= 15 else now.date() - timedelta(days=1)
    fetch_start = args.start - timedelta(days=120)
    if args.start > fetch_end:
        parser.error("signal start is later than the latest possible completed close")
    raw_stocks = get_items("/api/v1/findata/stock/basic", limit=6000)
    if len(raw_stocks) >= 6000:
        raise RuntimeError("stock list reached limit=6000; completeness not guaranteed")
    stocks, excluded = eligible_stocks(raw_stocks)
    selected = stocks[: args.limit] if args.limit else stocks
    if not selected:
        raise RuntimeError("empty eligible stock universe")
    benchmark_bars = normalize_bars(
        get_items(
            "/api/v1/findata/index/quote/daily",
            ts_code="000985.CSI",
            start_date=fetch_start.strftime("%Y%m%d"),
            end_date=fetch_end.strftime("%Y%m%d"),
        ),
        "000985.CSI",
        fetch_start,
        fetch_end,
    )
    if not benchmark_bars:
        raise RuntimeError("empty benchmark series")
    benchmark = {bar["date"]: bar["close"] for bar in benchmark_bars}
    samples, failures, coverage, last_dates = [], [], Counter(), Counter()

    def process(stock):
        bars = normalize_bars(
            get_items(
                "/api/v1/sources/tushare_finance/stock-daily",
                ts_code=stock["ts_code"],
                start_date=fetch_start.strftime("%Y%m%d"),
                end_date=fetch_end.strftime("%Y%m%d"),
            ),
            stock["ts_code"],
            fetch_start,
            fetch_end,
        )
        result, counts = evaluate(
            stock, bars, benchmark, args.start.isoformat(), args.end.isoformat()
        )
        return result, counts, bars[-1]["date"] if bars else "无数据"

    print(f"Fetching {len(selected)} stocks with 16 workers...", flush=True)
    with ThreadPoolExecutor(max_workers=16) as executor:
        futures = {executor.submit(process, stock): stock for stock in selected}
        for completed, future in enumerate(as_completed(futures), 1):
            stock = futures[future]
            try:
                result, counts, last_date = future.result()
                samples.extend(result)
                coverage.update(counts)
                coverage["no_eligible_stocks"] += not counts["eligible_signal_days"]
                last_dates[last_date] += 1
            except (RuntimeError, ValueError, KeyError, TypeError) as exc:
                failures.append((stock["ts_code"], str(exc)))
            if completed % 250 == 0 or completed == len(selected):
                print(
                    f"{completed}/{len(selected)} stocks; {len(samples)} signals; "
                    f"{len(failures)} failures; {time.monotonic() - started:.1f}s",
                    flush=True,
                )
    samples.sort(key=lambda s: (s["signal_date"], s["ts_code"]))
    OUT.mkdir(parents=True, exist_ok=True)
    with (OUT / "first_redk_samples.csv").open(
        "w", newline="", encoding="utf-8"
    ) as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(samples)
    meta = {
        "run_at": now.isoformat(timespec="seconds"),
        "fetch_start": fetch_start,
        "fetch_end": fetch_end,
        "benchmark_last": benchmark_bars[-1]["date"],
        "last_dates": last_dates,
        "raw_count": len(raw_stocks),
        "elapsed": time.monotonic() - started,
    }
    report = render_report(
        args, stocks, selected, excluded, coverage, samples, failures, meta
    )
    (OUT / "first_redk_summary.md").write_text(report, encoding="utf-8")
    print(report, flush=True)
    return 2 if failures or not samples else 0


if __name__ == "__main__":
    sys.exit(main())
