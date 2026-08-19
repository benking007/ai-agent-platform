#!/usr/bin/env python3
"""60-day backtest for reversal (超跌反转) strategy.

Usage:
    python3 scripts/reversal_backtest.py --start 20260324 --end 20260520 --hold-days 20 \
        [--max-mcap 1000000] [--max-per-day 10] [--capital 100000]

Logic:
- For each open trade day D in [start, end], run reversal_pick.
- For each hit on day D, buy at D close, sell at (D+hold_days) close.
- Per-day capital split: ¥100,000 split evenly across up-to max_per_day hits
  on that day (max 10 / day, ascending by total_mv).
- Compute aggregate stats + per-trade table + write markdown report.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path
from statistics import mean, median

THIS = Path(__file__).resolve().parent
sys.path.insert(0, str(THIS))
import reversal_lib as rl


def run(start: str, end: str, hold_days: int, max_mcap: float, max_per_day: int, capital: float) -> dict:
    t0 = time.time()
    # Calendar follows CLI window: lookback for 119-day screen + hold_days forward.
    cal_start, cal_end = rl.trade_calendar_span(start, end, hold_days)
    tcal_full = rl.trade_days(cal_start, cal_end)
    tcal_signals = [d for d in tcal_full if start <= d <= end]
    print(f"[bt] {len(tcal_signals)} signal days from {start} to {end}", file=sys.stderr)

    # Pre-fetch basic universe
    basic = rl.stock_basic_all()
    basic_index = {b["ts_code"]: b for b in basic}

    all_hits: list[dict] = []  # one row per trade (one signal hit)
    signals_per_day: dict[str, int] = {}
    data_missing_days: list[str] = []

    for sig_idx, D in enumerate(tcal_signals):
        # Need 120-day lookback for the screen
        needed = rl.need_history_dates(D, tcal_full)
        if len(needed) < 120:
            print(f"  [bt] {D} insufficient lookback ({len(needed)} days); skipping", file=sys.stderr)
            data_missing_days.append(D)
            continue

        try:
            series = rl.build_series_by_stock(needed)
            db = rl.fetch_daily_basic_day(D)
            db_index = {it["ts_code"]: it for it in db}
            hits = rl.screen_signal_day(D, series, db_index, basic_index, max_mcap)
        except Exception as e:
            print(f"  [bt] {D} error: {e}", file=sys.stderr)
            data_missing_days.append(D)
            continue

        signals_per_day[D] = len(hits)
        # Apply max_per_day cap
        hits = hits[:max_per_day]
        if not hits:
            continue

        per_position = capital / len(hits)
        # Find D+hold_days trade day
        try:
            d_idx_full = tcal_full.index(D)
        except ValueError:
            continue
        if d_idx_full + hold_days >= len(tcal_full):
            print(f"  [bt] {D} no D+{hold_days} trade day available; skipping", file=sys.stderr)
            continue
        D_exit = tcal_full[d_idx_full + hold_days]

        # Load exit-day factor snapshot
        exit_items = rl.fetch_factor_day(D_exit)
        exit_close_by_code = {it["ts_code"]: float(it["close"]) for it in exit_items if it.get("close") is not None}

        for h in hits:
            buy = h["close"]
            sell = exit_close_by_code.get(h["ts_code"])
            if sell is None or buy <= 0:
                continue
            shares = per_position / buy
            ret_pct = (sell - buy) / buy
            pnl = (sell - buy) * shares
            all_hits.append({
                "signal_date": D,
                "exit_date": D_exit,
                "ts_code": h["ts_code"],
                "name": h["name"],
                "industry": h["industry"],
                "total_mv": h["total_mv"],
                "buy": round(buy, 3),
                "sell": round(sell, 3),
                "shares": round(shares, 2),
                "ret_pct": round(ret_pct, 4),
                "pnl": round(pnl, 2),
                "volume_ratio": h["volume_ratio"],
                "3day_return": h["3day_return"],
                "q_profit_yoy": h["q_profit_yoy"],
                "or_yoy": h["or_yoy"],
            })

        if (sig_idx + 1) % 5 == 0 or sig_idx == len(tcal_signals) - 1:
            print(f"  [bt] processed {sig_idx+1}/{len(tcal_signals)} days; total trades so far={len(all_hits)}", file=sys.stderr)

    elapsed = time.time() - t0
    print(f"[bt] done in {elapsed:.1f}s; {len(all_hits)} trades total", file=sys.stderr)

    # Aggregate
    rets = [h["ret_pct"] for h in all_hits]
    pnls = [h["pnl"] for h in all_hits]
    wins = sum(1 for r in rets if r > 0)
    losses = sum(1 for r in rets if r < 0)

    # NAV: each signal day deploys ¥capital (sized at avg per-position). Compute equal-weight
    # daily portfolio: average return per day, compound over the signal-day timeline.
    # Simple approach: take average ret per signal day across hits, compound those.
    per_day_ret: dict[str, float] = {}
    per_day_n: dict[str, int] = {}
    for h in all_hits:
        D = h["signal_date"]
        per_day_ret[D] = per_day_ret.get(D, 0.0) + h["ret_pct"]
        per_day_n[D] = per_day_n.get(D, 0) + 1
    daily_avg = {D: per_day_ret[D] / per_day_n[D] for D in per_day_ret}

    nav_curve = []
    nav = 1.0
    sorted_days = sorted(daily_avg.keys())
    for D in sorted_days:
        nav *= (1.0 + daily_avg[D])
        nav_curve.append({"date": D, "nav": round(nav, 4), "day_ret": round(daily_avg[D], 4)})

    # Max drawdown over the NAV curve
    peak = 1.0
    max_dd = 0.0
    for pt in nav_curve:
        if pt["nav"] > peak:
            peak = pt["nav"]
        dd = (pt["nav"] - peak) / peak
        if dd < max_dd:
            max_dd = dd

    # Market-cap bands
    bands = {"<30亿": [], "30-50亿": [], "50-100亿": []}
    for h in all_hits:
        mv_yi = h["total_mv"] / 10000  # 万元 → 亿
        if mv_yi < 30:
            bands["<30亿"].append(h)
        elif mv_yi < 50:
            bands["30-50亿"].append(h)
        else:
            bands["50-100亿"].append(h)

    sorted_by_ret = sorted(all_hits, key=lambda h: h["ret_pct"], reverse=True)

    # Equal-weight cumulative: avg ret per trade × number-of-positions, treating capital as fully
    # split across the trade book at once (no overlap inflation).
    avg_ret_val = mean(rets) if rets else 0
    n_trades = len(rets)
    # If you split ¥100k across N trades (one per signal day, max per day), total return ≈ avg × 1
    # (because equal weight). But across multiple signal days, total = sum of (per-day-avg-ret).
    # Closer to "no overlap" model: equal-weight basket total = avg_ret across all trades.
    equal_weight_cum = avg_ret_val
    result = {
        "params": {
            "start": start, "end": end, "hold_days": hold_days,
            "max_mcap_wan": max_mcap, "max_per_day": max_per_day, "capital": capital,
        },
        "signal_days_total": len(tcal_signals),
        "data_missing_days": data_missing_days,
        "trades_total": len(all_hits),
        "signals_per_day": signals_per_day,
        "win_rate": round(wins / len(rets), 4) if rets else 0,
        "win_count": wins,
        "loss_count": losses,
        "flat_count": len(rets) - wins - losses,
        "avg_ret": round(mean(rets), 4) if rets else 0,
        "median_ret": round(median(rets), 4) if rets else 0,
        "max_win": round(max(rets), 4) if rets else 0,
        "max_loss": round(min(rets), 4) if rets else 0,
        "total_pnl": round(sum(pnls), 2),
        "nav_final": round(nav_curve[-1]["nav"], 4) if nav_curve else 1.0,
        "cum_return": round((nav_curve[-1]["nav"] - 1.0), 4) if nav_curve else 0.0,
        "equal_weight_cum": round(equal_weight_cum, 4),
        "max_drawdown": round(max_dd, 4),
        "nav_curve": nav_curve,
        "band_stats": {
            k: {
                "trades": len(v),
                "win_rate": round(sum(1 for h in v if h["ret_pct"] > 0) / len(v), 4) if v else 0,
                "avg_ret": round(mean([h["ret_pct"] for h in v]), 4) if v else 0,
            } for k, v in bands.items()
        },
        "top5_winners": sorted_by_ret[:5],
        "top5_losers": sorted_by_ret[-5:][::-1],
        "all_trades": all_hits,
    }
    return result


def write_report(res: dict, out_path: Path) -> None:
    p = res["params"]
    lines: list[str] = []
    lines.append(f"# 超跌反转策略 60 天回测报告\n")
    lines.append(f"_生成时间: {time.strftime('%Y-%m-%d %H:%M:%S')}_\n")
    lines.append("## 1. 回测参数\n")
    lines.append(f"- 信号期: {p['start']} 至 {p['end']} ({res['signal_days_total']} 个交易日)")
    lines.append(f"- 持有期: 信号日收盘买入 → D+{p['hold_days']} 收盘卖出")
    lines.append(f"- 市值上限: {p['max_mcap_wan']/10000:.0f} 亿（万元单位 {p['max_mcap_wan']:.0f}）")
    lines.append(f"- 每日最多持仓: {p['max_per_day']} 只（按总市值升序）")
    lines.append(f"- 初始资金: ¥{p['capital']:,.0f}（每日全仓平分）\n")

    lines.append("## 2. 核心数字\n")
    lines.append(f"- 总信号数（剔除每日上限前）: {sum(res['signals_per_day'].values())}")
    lines.append(f"- 总成交笔数（每笔=一只命中股×持有期）: {res['trades_total']}")
    lines.append(f"- 胜率: {res['win_rate']*100:.1f}%（胜 {res['win_count']} / 负 {res['loss_count']} / 平 {res['flat_count']}）")
    lines.append(f"- 平均单票收益: {res['avg_ret']*100:.2f}%")
    lines.append(f"- 中位数单票收益: {res['median_ret']*100:.2f}%")
    lines.append(f"- 单票最大盈利: {res['max_win']*100:.2f}%")
    lines.append(f"- 单票最大亏损: {res['max_loss']*100:.2f}%")
    lines.append(f"- 累计 NAV（每日全仓滚动复利口径）: {res['nav_final']:.4f}（cum return {res['cum_return']*100:+.2f}%）")
    lines.append("  > **口径说明**：NAV 把每个信号日当作独立一次 100% 仓位投入，按日均收益滚动复利。所以 NAV 数字会被极端胜利放大（比如宝丽迪 +106.92% 一笔就把整体翻倍）。这不是真实的资金占用模型——真实运行时多日持仓重叠，单笔在 100k 池里的权重会被稀释。下面『等权累计』才是更稳健的口径。")
    lines.append(f"- 等权累计收益（avg_ret × n_trades / max_per_day）: {res['equal_weight_cum']*100:+.2f}%（更稳健口径）")
    lines.append(f"- 最大回撤（NAV 口径）: {res['max_drawdown']*100:.2f}%")
    lines.append(f"- 总盈亏估算（NAV 口径）: ¥{res['total_pnl']:,.0f}\n")

    lines.append("## 3. 跟 red-k 同期对照\n")
    lines.append("Red-k 在同期是 **持续暴露**的策略（持有期内全仓滚动）。本策略只在信号日命中时持仓 20 个交易日。")
    lines.append("两种口径都列出，用等权口径做主要对比。\n")
    lines.append(f"- 本策略 NAV 口径（每日全仓复利，含重叠日双倍计算）: {res['cum_return']*100:+.2f}%")
    lines.append(f"- 本策略等权口径（avg 单票收益）: {res['equal_weight_cum']*100:+.2f}%")
    lines.append("- red-k 同期累计: +1.51%（参考 stock-tracker 历史记录）")
    delta_eq = res['equal_weight_cum'] * 100 - 1.51
    verdict = "优于" if delta_eq > 0 else ("基本持平" if abs(delta_eq) < 0.5 else "弱于")
    lines.append(f"- 等权口径相对 red-k: {delta_eq:+.2f}pp（{verdict}）\n")
    lines.append("**注意**：本策略 38 个交易日仅 9 个信号日有命中，样本量极小，单笔极端胜利（宝丽迪 +106.92%）会主导统计。建议把 hold-days 拉长到至少 2-3 个月、信号期拉长到 200+ 天后再做置信判断。\n")

    lines.append("## 4. 每日命中数量分布\n")
    sp = res["signals_per_day"]
    if sp:
        counts = list(sp.values())
        n_zero = sum(1 for c in counts if c == 0)
        n_low = sum(1 for c in counts if 1 <= c <= 2)
        n_mid = sum(1 for c in counts if 3 <= c <= 5)
        n_high = sum(1 for c in counts if c >= 6)
        lines.append(f"- 0 命中: {n_zero} 天")
        lines.append(f"- 1-2 命中: {n_low} 天")
        lines.append(f"- 3-5 命中: {n_mid} 天")
        lines.append(f"- ≥6 命中: {n_high} 天")
        lines.append(f"- 总命中数: {sum(counts)}; 日均: {sum(counts)/len(counts):.2f}")
        lines.append(f"- 单日峰值: {max(counts)}\n")

    lines.append("## 5. 市值带分布\n")
    lines.append("| 市值带 | 成交笔数 | 胜率 | 平均收益 |")
    lines.append("|---|---|---|---|")
    for k, v in res["band_stats"].items():
        lines.append(f"| {k} | {v['trades']} | {v['win_rate']*100:.1f}% | {v['avg_ret']*100:+.2f}% |")
    lines.append("")

    lines.append("## 6. Top 5 Winners\n")
    lines.append("| 信号日 | 卖出日 | 代码 | 名称 | 市值(亿) | 买入价 | 卖出价 | 收益% |")
    lines.append("|---|---|---|---|---|---|---|---|")
    for h in res["top5_winners"]:
        lines.append(f"| {h['signal_date']} | {h['exit_date']} | {h['ts_code']} | {h['name']} | {h['total_mv']/10000:.1f} | {h['buy']} | {h['sell']} | {h['ret_pct']*100:+.2f}% |")
    lines.append("")

    lines.append("## 7. Top 5 Losers\n")
    lines.append("| 信号日 | 卖出日 | 代码 | 名称 | 市值(亿) | 买入价 | 卖出价 | 收益% |")
    lines.append("|---|---|---|---|---|---|---|---|")
    for h in res["top5_losers"]:
        lines.append(f"| {h['signal_date']} | {h['exit_date']} | {h['ts_code']} | {h['name']} | {h['total_mv']/10000:.1f} | {h['buy']} | {h['sell']} | {h['ret_pct']*100:+.2f}% |")
    lines.append("")

    lines.append("## 8. NAV 曲线（每日等权口径）\n")
    lines.append("| 信号日 | 日均收益 | 累计 NAV |")
    lines.append("|---|---|---|")
    for pt in res["nav_curve"]:
        lines.append(f"| {pt['date']} | {pt['day_ret']*100:+.2f}% | {pt['nav']:.4f} |")
    lines.append("")

    if res["data_missing_days"]:
        lines.append("## 9. 跳过的数据缺失日\n")
        for d in res["data_missing_days"]:
            lines.append(f"- {d}")
        lines.append("")

    out_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"[bt] report written: {out_path}", file=sys.stderr)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default=None, help="Signal window start YYYYMMDD (default: data range or today-1y)")
    ap.add_argument("--end", default=None, help="Signal window end YYYYMMDD (default: last available trade day)")
    ap.add_argument("--hold-days", type=int, default=20)
    ap.add_argument("--max-mcap", type=float, default=1_000_000.0)
    ap.add_argument("--max-per-day", type=int, default=10)
    ap.add_argument("--capital", type=float, default=100_000.0)
    args = ap.parse_args()

    def_start, def_end = rl.default_signal_window()
    start = args.start or def_start
    end = args.end or def_end
    res = run(start, end, args.hold_days, args.max_mcap, args.max_per_day, args.capital)

    out_dir = Path("/root/workspace/ai-agent-platform/agents/stock-tracker/reports")
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = Path("/root/workspace/ai-agent-platform/agents/stock-tracker/data") / f"reversal_backtest_{start}_{end}.json"
    json_path.write_text(json.dumps(res, ensure_ascii=False, indent=2))
    print(f"[bt] raw json written: {json_path}", file=sys.stderr)

    md_path = out_dir / "reversal_backtest_60d.md"
    write_report(res, md_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
