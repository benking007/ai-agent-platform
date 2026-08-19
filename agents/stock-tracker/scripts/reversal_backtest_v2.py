#!/usr/bin/env python3
"""v2 backtest for reversal strategy.

Differences vs v1:
- Rule 6 uses computed single-quarter YoY (compute_quarterly_yoy)
- Reports 3 return measures: equal-weight / NAV / trimmed mean
- NAV measure simulates ¥100k pool with single-name cap (default 5%)
- Tracks v1 vs v2 signal diffs (which v1 hits did v2 drop, and vice versa)

Usage:
    python3 scripts/reversal_backtest_v2.py \
        --start 20251217 --end 20260520 --hold-days 20 \
        --max-mcap 1000000 --max-per-day 10 \
        --capital 100000 --per-name-cap 0.05 \
        --report-name reversal_backtest_v2_5mo.md
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from statistics import mean, median

THIS = Path(__file__).resolve().parent
sys.path.insert(0, str(THIS))
import reversal_lib as rl


def _screen_pre_fina(D, rows, db_index, basic, max_mcap):
    """Quick check: does this stock pass rules 1-5,7 (everything except fina)?
    Returns True if it would advance to the fina check.
    """
    if rl.is_excluded(basic, D):
        return False
    sig_idx = -1
    for i, r in enumerate(rows):
        if r.trade_date == D:
            sig_idx = i
            break
    if sig_idx < 119:
        return False
    db = db_index.get(basic["ts_code"])
    if db is None:
        return False
    total_mv = db.get("total_mv")
    if total_mv is None or total_mv >= max_mcap:
        return False
    vr = db.get("volume_ratio")
    if vr is None or vr >= 1.0:
        return False
    r2, r1, r0 = rows[sig_idx - 2], rows[sig_idx - 1], rows[sig_idx]
    if not (r0.close > r0.open and r1.close > r1.open and r2.close > r2.open):
        return False
    base_close = rows[sig_idx - 3].close
    if base_close <= 0:
        return False
    if (r0.close - base_close) / base_close >= 0.12:
        return False
    if r0.macd_dif is None or r0.macd_dea is None or r1.macd_dif is None or r1.macd_dea is None:
        return False
    if not (r1.macd_dif <= r1.macd_dea and r0.macd_dif > r0.macd_dea):
        return False
    last7 = rows[sig_idx - 6: sig_idx + 1]
    prior113 = rows[sig_idx - 119: sig_idx - 6]
    if not prior113:
        return False
    if min(r.low for r in last7) > min(r.low for r in prior113):
        return False
    return True


def parallel_prefetch_fina(ts_codes: list[str], max_workers: int = 8) -> None:
    """Prefetch income + fina_indicator for a batch of codes in parallel."""
    def _fetch_one(code: str) -> tuple[str, int, int]:
        n_inc = len(rl.fetch_income_history(code))
        n_ind = len(rl.fetch_fina_indicator(code))
        return code, n_inc, n_ind

    print(f"[prefetch] fetching fina for {len(ts_codes)} codes (parallel x{max_workers})...", file=sys.stderr)
    t0 = time.time()
    done = 0
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futs = {ex.submit(_fetch_one, c): c for c in ts_codes}
        for f in as_completed(futs):
            try:
                code, n_inc, n_ind = f.result()
            except Exception as e:
                print(f"  [prefetch] err {futs[f]}: {e}", file=sys.stderr)
            done += 1
            if done % 100 == 0:
                print(f"  [prefetch] {done}/{len(ts_codes)} done ({time.time()-t0:.0f}s)", file=sys.stderr)
    print(f"[prefetch] done in {time.time()-t0:.1f}s", file=sys.stderr)


def _trim_mean(values: list[float], trim_frac: float = 0.10) -> float:
    if not values:
        return 0.0
    vs = sorted(values)
    n = len(vs)
    k = int(n * trim_frac)
    trimmed = vs[k: n - k] if (n - 2 * k) > 0 else vs
    return sum(trimmed) / len(trimmed)


def _nav_simulate(trades: list[dict], capital: float, per_name_cap: float) -> tuple[list[dict], float, float]:
    """Simulate a ¥capital pool with single-name cap (e.g. 5%).

    Position sizing: per signal day, equal-weight across hits, but each position
    capped at per_name_cap * capital. If max_per_day hits is large enough, all hits
    get cap-limited (capital is divided). Otherwise per_position = capital / n_hits,
    capped at per_name_cap * current_nav.

    Returns (nav_curve, nav_final, max_drawdown).

    Note: signal days can overlap (D1 buys + D1+20 sells while D2 still buying).
    We track allocated capital across overlap. Simplification: at signal day D,
    we use available_cash to allocate up to N positions (where N <= max_per_day).
    Each new position takes min(available_cash / n_hits, per_name_cap * NAV).
    """
    # Sort trades by signal_date asc
    sorted_trades = sorted(trades, key=lambda t: t["signal_date"])
    # Group by signal date
    by_sig: dict[str, list[dict]] = {}
    for t in sorted_trades:
        by_sig.setdefault(t["signal_date"], []).append(t)
    sig_days = sorted(by_sig.keys())

    # Determine all event dates (signal buys + exits)
    events: dict[str, dict] = {}
    for d in sig_days:
        events.setdefault(d, {"buys": [], "sells": []})["buys"].extend(by_sig[d])
        for t in by_sig[d]:
            ed = t["exit_date"]
            events.setdefault(ed, {"buys": [], "sells": []})["sells"].append(t)
    all_dates = sorted(events.keys())

    cash = capital
    nav = capital
    open_positions: list[dict] = []  # each: {ts_code, exit_date, cost_basis, shares, position_value_at_buy}
    nav_curve = []
    peak = capital
    max_dd = 0.0

    for d in all_dates:
        ev = events[d]
        # Process sells first (cash freed for same-day buys)
        sells = ev.get("sells", [])
        for sell in sells:
            # find matching open position by signal_date + ts_code
            for op in open_positions[:]:
                if op["ts_code"] == sell["ts_code"] and op["signal_date"] == sell["signal_date"]:
                    proceeds = op["shares"] * sell["sell"]
                    cash += proceeds
                    open_positions.remove(op)
                    break

        # Process buys
        buys = ev.get("buys", [])
        if buys:
            n_hits = len(buys)
            # NAV before buy is cash + market value of open positions
            mtm = sum(op["shares"] * op["buy"] for op in open_positions)  # assume mark at cost during interim
            nav_now = cash + mtm
            per_pos_target = min(cash / n_hits, per_name_cap * nav_now)
            if per_pos_target <= 0:
                per_pos_target = 0
            for h in buys:
                if per_pos_target <= 0 or cash <= 0:
                    break
                actual = min(per_pos_target, cash)
                if h["buy"] <= 0:
                    continue
                shares = actual / h["buy"]
                cash -= actual
                open_positions.append({
                    "ts_code": h["ts_code"],
                    "signal_date": h["signal_date"],
                    "exit_date": h["exit_date"],
                    "buy": h["buy"],
                    "shares": shares,
                    "cost": actual,
                })

        # Mark-to-market NAV at end of date d using buy price (approx — we don't have intraday)
        # Use sell price for positions exiting today (already removed), buy price for held
        mtm = sum(op["shares"] * op["buy"] for op in open_positions)
        nav = cash + mtm
        nav_curve.append({"date": d, "nav": round(nav, 2), "cash": round(cash, 2), "n_open": len(open_positions)})
        if nav > peak:
            peak = nav
        dd = (nav - peak) / peak if peak > 0 else 0
        if dd < max_dd:
            max_dd = dd

    # Wind down: any remaining open positions valued at last buy (conservative)
    # Better: at end, mark them at last known sell price if exit date passed
    nav_final = nav
    return nav_curve, nav_final, max_dd


def screen_v1_for_compare(signal_date, series, db_index, basic_index, max_mcap):
    """Run v1 screen for comparison (uses netprofit_yoy cumulative)."""
    return rl.screen_signal_day(signal_date, series, db_index, basic_index, max_mcap)


def run(start: str, end: str, hold_days: int, max_mcap: float, max_per_day: int,
        capital: float, per_name_cap: float, observe_end: str | None = None) -> dict:
    t0 = time.time()
    cal_start, cal_end = rl.trade_calendar_span(start, end, hold_days)
    if not observe_end:
        observe_end = cal_end
    tcal_end = max(observe_end, cal_end)
    tcal_full = rl.trade_days(cal_start, tcal_end)
    tcal_signals = [d for d in tcal_full if start <= d <= end]
    print(f"[btv2] {len(tcal_signals)} signal days from {start} to {end}", file=sys.stderr)

    basic = rl.stock_basic_all()
    basic_index = {b["ts_code"]: b for b in basic}

    # ---- Build global series ONCE across full lookback period ----
    # earliest needed = (first signal - 119) -> use tcal_full from start_lookback to observe_end
    if tcal_signals:
        first_sig_idx = tcal_full.index(tcal_signals[0])
        lookback_start_idx = max(0, first_sig_idx - 119)
        global_dates = tcal_full[lookback_start_idx:]
    else:
        global_dates = tcal_full
    print(f"[btv2] building global series over {len(global_dates)} trade days...", file=sys.stderr)
    ts_build = time.time()
    global_series = rl.build_series_by_stock(global_dates)
    # Build per-stock index: ts_code -> dict[trade_date] -> idx in rows
    series_pos: dict[str, dict[str, int]] = {}
    for code, rows in global_series.items():
        series_pos[code] = {r.trade_date: i for i, r in enumerate(rows)}
    print(f"[btv2] series built in {time.time()-ts_build:.1f}s ({len(global_series)} codes)", file=sys.stderr)

    def slice_series_for(D: str) -> dict[str, list]:
        """Return per-code rows ending at D, going back 120 days (for one signal day)."""
        out = {}
        for code, rows in global_series.items():
            pos = series_pos[code].get(D)
            if pos is None:
                continue
            start = max(0, pos - 119)
            out[code] = rows[start: pos + 1]
        return out

    # ---- Prefetch fina/income for all candidate codes across all signal days (parallel) ----
    print(f"[btv2] scanning candidate codes across {len(tcal_signals)} signal days...", file=sys.stderr)
    ts_scan = time.time()
    candidate_codes: set[str] = set()
    for D in tcal_signals:
        try:
            db = rl.fetch_daily_basic_day(D)
        except Exception:
            continue
        db_index = {it["ts_code"]: it for it in db}
        sliced = slice_series_for(D)
        for code, rows in sliced.items():
            b = basic_index.get(code)
            if b is None:
                continue
            if _screen_pre_fina(D, rows, db_index, b, max_mcap):
                candidate_codes.add(code)
    print(f"[btv2] {len(candidate_codes)} candidate codes need fina ({time.time()-ts_scan:.1f}s scan)", file=sys.stderr)

    # Filter out codes whose fina+income are already fully cached
    def _needs_fetch(code: str) -> bool:
        inc_cache = rl.CACHE_DIR / f"inc_{code.replace('.','_')}_all.json"
        ind_cache = rl.CACHE_DIR / f"fina_{code.replace('.','_')}_all.json"
        return not (inc_cache.exists() and ind_cache.exists())

    to_fetch = sorted(c for c in candidate_codes if _needs_fetch(c))
    print(f"[btv2] {len(to_fetch)} codes need fetch (already cached: {len(candidate_codes)-len(to_fetch)})", file=sys.stderr)
    if to_fetch:
        parallel_prefetch_fina(to_fetch, max_workers=8)

    all_hits_v2: list[dict] = []
    v1_only_hits: list[dict] = []  # v1 found but v2 dropped
    v2_only_hits: list[dict] = []  # v2 found but v1 missed
    signals_per_day: dict[str, int] = {}
    v1_signals_per_day: dict[str, int] = {}
    data_missing_days: list[str] = []

    for sig_idx, D in enumerate(tcal_signals):
        try:
            series = slice_series_for(D)
            # Check we have enough lookback
            if not series:
                data_missing_days.append(D)
                continue
            db = rl.fetch_daily_basic_day(D)
            db_index = {it["ts_code"]: it for it in db}
            hits_v2 = rl.screen_signal_day_v2(D, series, db_index, basic_index, max_mcap)
            hits_v1 = screen_v1_for_compare(D, series, db_index, basic_index, max_mcap)
        except Exception as e:
            print(f"  [btv2] {D} error: {e}", file=sys.stderr)
            data_missing_days.append(D)
            continue

        signals_per_day[D] = len(hits_v2)
        v1_signals_per_day[D] = len(hits_v1)

        v1_codes = {h["ts_code"] for h in hits_v1}
        v2_codes = {h["ts_code"] for h in hits_v2}
        for h in hits_v1:
            if h["ts_code"] not in v2_codes:
                v1_only_hits.append({**h, "signal_date": D})
        for h in hits_v2:
            if h["ts_code"] not in v1_codes:
                v2_only_hits.append({**h, "signal_date": D})

        hits = hits_v2[:max_per_day]
        if not hits:
            continue

        try:
            d_idx_full = tcal_full.index(D)
        except ValueError:
            continue
        if d_idx_full + hold_days >= len(tcal_full):
            continue
        D_exit = tcal_full[d_idx_full + hold_days]
        exit_items = rl.fetch_factor_day(D_exit)
        exit_close_by_code = {it["ts_code"]: float(it["close"]) for it in exit_items if it.get("close") is not None}

        per_position = capital / len(hits)
        for h in hits:
            buy = h["close"]
            sell = exit_close_by_code.get(h["ts_code"])
            if sell is None or buy <= 0:
                continue
            shares = per_position / buy
            ret_pct = (sell - buy) / buy
            pnl = (sell - buy) * shares
            all_hits_v2.append({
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
                "q_revenue_yoy": h["q_revenue_yoy"],
                "fina_ann_date": h["fina_ann_date"],
                "fina_end_date": h["fina_end_date"],
                "fina_confidence": h["fina_confidence"],
            })

        if (sig_idx + 1) % 10 == 0 or sig_idx == len(tcal_signals) - 1:
            print(f"  [btv2] {sig_idx+1}/{len(tcal_signals)}  trades_so_far={len(all_hits_v2)} v1_only={len(v1_only_hits)} v2_only={len(v2_only_hits)}", file=sys.stderr)

    elapsed = time.time() - t0
    print(f"[btv2] done in {elapsed:.1f}s; {len(all_hits_v2)} v2 trades total", file=sys.stderr)

    # Aggregates
    rets = [h["ret_pct"] for h in all_hits_v2]
    pnls = [h["pnl"] for h in all_hits_v2]
    wins = sum(1 for r in rets if r > 0)
    losses = sum(1 for r in rets if r < 0)
    flats = len(rets) - wins - losses

    avg_ret = mean(rets) if rets else 0
    med_ret = median(rets) if rets else 0
    max_win = max(rets) if rets else 0
    max_loss = min(rets) if rets else 0

    # Trimmed mean (10% each side)
    trimmed_avg = _trim_mean(rets, 0.10)
    trimmed_wins = sum(1 for r in sorted(rets)[int(len(rets)*0.1): len(rets)-int(len(rets)*0.1)] if r > 0) if rets else 0
    trimmed_n = max(0, len(rets) - 2 * int(len(rets) * 0.1))
    trimmed_win_rate = trimmed_wins / trimmed_n if trimmed_n else 0

    # Equal-weight cumulative: sum of per-day-avg-ret (no overlap inflation)
    per_day_ret: dict[str, float] = {}
    per_day_n: dict[str, int] = {}
    for h in all_hits_v2:
        D = h["signal_date"]
        per_day_ret[D] = per_day_ret.get(D, 0.0) + h["ret_pct"]
        per_day_n[D] = per_day_n.get(D, 0) + 1
    daily_avg = {D: per_day_ret[D] / per_day_n[D] for D in per_day_ret}

    # Equal-weight NAV curve (each signal day compounds independently)
    ew_nav = 1.0
    ew_curve = []
    sorted_days_ew = sorted(daily_avg.keys())
    for D in sorted_days_ew:
        ew_nav *= (1.0 + daily_avg[D])
        ew_curve.append({"date": D, "nav": round(ew_nav, 4), "day_ret": round(daily_avg[D], 4)})
    ew_peak = 1.0
    ew_max_dd = 0.0
    for pt in ew_curve:
        if pt["nav"] > ew_peak:
            ew_peak = pt["nav"]
        dd = (pt["nav"] - ew_peak) / ew_peak
        if dd < ew_max_dd:
            ew_max_dd = dd

    # NAV-realistic simulation
    nav_curve, nav_final, nav_max_dd = _nav_simulate(all_hits_v2, capital, per_name_cap)

    # Market-cap bands
    bands = {"<30亿": [], "30-50亿": [], "50-100亿": []}
    for h in all_hits_v2:
        mv_yi = h["total_mv"] / 10000
        if mv_yi < 30:
            bands["<30亿"].append(h)
        elif mv_yi < 50:
            bands["30-50亿"].append(h)
        else:
            bands["50-100亿"].append(h)

    sorted_by_ret = sorted(all_hits_v2, key=lambda h: h["ret_pct"], reverse=True)

    # v1 vs v2 diff stats
    v1_only_codes = sorted({(h["signal_date"], h["ts_code"], h.get("name")) for h in v1_only_hits})
    v2_only_codes = sorted({(h["signal_date"], h["ts_code"], h.get("name")) for h in v2_only_hits})

    # Backfill v1-only with realized returns (to see if v2 filtered out winners or losers)
    def _backfill_returns(items: list[dict]) -> list[dict]:
        out = []
        for h in items:
            D = h["signal_date"]
            try:
                d_idx = tcal_full.index(D)
            except ValueError:
                continue
            if d_idx + hold_days >= len(tcal_full):
                continue
            D_exit = tcal_full[d_idx + hold_days]
            exit_items = rl.fetch_factor_day(D_exit)
            exit_close = {it["ts_code"]: float(it["close"]) for it in exit_items if it.get("close") is not None}
            sell = exit_close.get(h["ts_code"])
            buy = h.get("close")
            if sell is None or buy is None or buy <= 0:
                continue
            ret = (sell - buy) / buy
            out.append({"signal_date": D, "ts_code": h["ts_code"], "name": h.get("name"),
                       "buy": buy, "sell": sell, "ret_pct": round(ret, 4)})
        return out

    v1_only_realized = _backfill_returns(v1_only_hits)
    v2_only_realized = _backfill_returns(v2_only_hits)

    result = {
        "params": {
            "start": start, "end": end, "hold_days": hold_days,
            "max_mcap_wan": max_mcap, "max_per_day": max_per_day,
            "capital": capital, "per_name_cap": per_name_cap,
        },
        "signal_days_total": len(tcal_signals),
        "data_missing_days": data_missing_days,
        "trades_total": len(all_hits_v2),
        "v1_signal_total": sum(v1_signals_per_day.values()),
        "v2_signal_total": sum(signals_per_day.values()),
        "v1_only_count": len(v1_only_codes),
        "v2_only_count": len(v2_only_codes),
        "v1_only_realized": v1_only_realized,
        "v2_only_realized": v2_only_realized,
        "signals_per_day": signals_per_day,
        "v1_signals_per_day": v1_signals_per_day,
        # Equal-weight measure
        "equal_weight_avg_ret": round(avg_ret, 4),
        "equal_weight_median_ret": round(med_ret, 4),
        "equal_weight_win_rate": round(wins / len(rets), 4) if rets else 0,
        "win_count": wins, "loss_count": losses, "flat_count": flats,
        "ew_cum_return": round(ew_curve[-1]["nav"] - 1.0, 4) if ew_curve else 0,
        "ew_max_dd": round(ew_max_dd, 4),
        # Trimmed mean
        "trimmed_avg_ret": round(trimmed_avg, 4),
        "trimmed_win_rate": round(trimmed_win_rate, 4),
        "trimmed_n": trimmed_n,
        # NAV-realistic
        "nav_final": round(nav_final, 2),
        "nav_return": round((nav_final - capital) / capital, 4) if capital > 0 else 0,
        "nav_max_dd": round(nav_max_dd, 4),
        # raw
        "max_win": round(max_win, 4),
        "max_loss": round(max_loss, 4),
        "total_pnl": round(sum(pnls), 2),
        "ew_curve": ew_curve,
        "nav_curve_summary": [
            {"date": p["date"], "nav": p["nav"], "n_open": p["n_open"]}
            for i, p in enumerate(nav_curve)
            if i % max(1, len(nav_curve) // 80) == 0 or i == len(nav_curve) - 1
        ],
        "band_stats": {
            k: {
                "trades": len(v),
                "win_rate": round(sum(1 for h in v if h["ret_pct"] > 0) / len(v), 4) if v else 0,
                "avg_ret": round(mean([h["ret_pct"] for h in v]), 4) if v else 0,
            } for k, v in bands.items()
        },
        "top5_winners": sorted_by_ret[:5],
        "top5_losers": sorted_by_ret[-5:][::-1],
        "all_trades": all_hits_v2,
    }
    return result


def write_report(res: dict, out_path: Path) -> None:
    p = res["params"]
    lines: list[str] = []
    lines.append("# 超跌反转策略 v2 回测报告（5 个月）\n")
    lines.append(f"_生成时间: {time.strftime('%Y-%m-%d %H:%M:%S')}_\n")

    lines.append("## 1. 回测参数与版本\n")
    lines.append(f"- **版本**: v2（rule 6 升级为单季 YoY 双增）")
    lines.append(f"- 信号期: {p['start']} 至 {p['end']} ({res['signal_days_total']} 个交易日)")
    lines.append(f"- 持有期: 信号日收盘买入 → D+{p['hold_days']} 收盘卖出")
    lines.append(f"- 市值上限: {p['max_mcap_wan']/10000:.0f} 亿（万元 {p['max_mcap_wan']:.0f}）")
    lines.append(f"- 每日最多持仓: {p['max_per_day']} 只（按总市值升序）")
    lines.append(f"- 初始资金: ¥{p['capital']:,.0f}；单票仓位上限: {p['per_name_cap']*100:.0f}%\n")

    lines.append("## 2. 核心数字（三口径对照）\n")
    lines.append(f"- 总信号数（v2，剔除每日上限前）: {res['v2_signal_total']}")
    lines.append(f"- 总成交笔数（每笔 = 一只命中股 × 持有期）: {res['trades_total']}")
    lines.append(f"- 胜负平: {res['win_count']} / {res['loss_count']} / {res['flat_count']}\n")
    lines.append("| 口径 | 胜率 | 平均收益 | 累计 / NAV 收益 | 最大回撤 |")
    lines.append("|---|---|---|---|---|")
    lines.append(f"| **等权**（每笔等权） | {res['equal_weight_win_rate']*100:.1f}% | {res['equal_weight_avg_ret']*100:+.2f}% | NAV cum {res['ew_cum_return']*100:+.2f}% | {res['ew_max_dd']*100:.2f}% |")
    lines.append(f"| **NAV**（¥{p['capital']:,.0f} + 单票≤{p['per_name_cap']*100:.0f}%） | — | — | {res['nav_return']*100:+.2f}%（终值 ¥{res['nav_final']:,.0f}） | **{res['nav_max_dd']*100:.2f}%** |")
    lines.append(f"| **trimmed mean**（去掉 top/bottom 10%） | {res['trimmed_win_rate']*100:.1f}% | {res['trimmed_avg_ret']*100:+.2f}% | n={res['trimmed_n']} 票 | — |")
    lines.append("")
    lines.append("**决策口径**：看 **NAV** 不看等权。等权会被极端胜利拉爆（v1 的宝丽迪 +107% 一笔就把均值翻倍）。NAV 把单票仓位封顶在 5%，更接近真实资金占用。\n")

    lines.append("## 3. v1 vs v2 信号差异\n")
    lines.append(f"- v1 总信号: {res['v1_signal_total']} 票；v2 总信号: {res['v2_signal_total']} 票")
    lines.append(f"- **v1 命中但 v2 过滤掉**: {res['v1_only_count']} 票")
    lines.append(f"- **v2 命中但 v1 错过**: {res['v2_only_count']} 票\n")

    if res["v1_only_realized"]:
        avg = sum(r["ret_pct"] for r in res["v1_only_realized"]) / len(res["v1_only_realized"])
        wins_v1o = sum(1 for r in res["v1_only_realized"] if r["ret_pct"] > 0)
        lines.append(f"### v1-only（v2 过滤掉）的 D+{p['hold_days']} 实际表现\n")
        lines.append(f"- 总数: {len(res['v1_only_realized'])} 票")
        lines.append(f"- 胜率: {wins_v1o}/{len(res['v1_only_realized'])} = {wins_v1o/len(res['v1_only_realized'])*100:.1f}%")
        lines.append(f"- 平均收益: {avg*100:+.2f}%")
        if avg < 0:
            lines.append("- **结论**: v2 过滤掉的样本平均亏损，业绩字段升级有效")
        else:
            lines.append("- **结论**: v2 过滤掉的样本平均仍盈利，业绩字段升级丢了一些机会")
        lines.append("")
        lines.append("| 信号日 | 代码 | 名称 | 买入 | 卖出 | 收益% |")
        lines.append("|---|---|---|---|---|---|")
        for r in sorted(res["v1_only_realized"], key=lambda x: x["ret_pct"], reverse=True)[:10]:
            lines.append(f"| {r['signal_date']} | {r['ts_code']} | {r.get('name','-')} | {r['buy']} | {r['sell']} | {r['ret_pct']*100:+.2f}% |")
        lines.append("")

    if res["v2_only_realized"]:
        avg = sum(r["ret_pct"] for r in res["v2_only_realized"]) / len(res["v2_only_realized"])
        wins_v2o = sum(1 for r in res["v2_only_realized"] if r["ret_pct"] > 0)
        lines.append(f"### v2-only（v1 错过）的 D+{p['hold_days']} 实际表现\n")
        lines.append(f"- 总数: {len(res['v2_only_realized'])} 票")
        lines.append(f"- 胜率: {wins_v2o}/{len(res['v2_only_realized'])} = {wins_v2o/len(res['v2_only_realized'])*100:.1f}%")
        lines.append(f"- 平均收益: {avg*100:+.2f}%")
        lines.append("")
        lines.append("| 信号日 | 代码 | 名称 | 买入 | 卖出 | 收益% |")
        lines.append("|---|---|---|---|---|---|")
        for r in sorted(res["v2_only_realized"], key=lambda x: x["ret_pct"], reverse=True)[:10]:
            lines.append(f"| {r['signal_date']} | {r['ts_code']} | {r.get('name','-')} | {r['buy']} | {r['sell']} | {r['ret_pct']*100:+.2f}% |")
        lines.append("")

    lines.append("## 4. 跟 v1（60d）+ red-k 对照\n")
    lines.append("| 维度 | v1 (38 sigdays) | v2 (本期) | red-k 同期 |")
    lines.append("|---|---|---|---|")
    lines.append(f"| 信号期 | 20260324–20260520 (38d) | {p['start']}–{p['end']} ({res['signal_days_total']}d) | 同 v2 期间 |")
    lines.append(f"| 信号数 | 9 | {res['v2_signal_total']} | 持续暴露 |")
    lines.append(f"| 胜率（等权） | 55.6% | {res['equal_weight_win_rate']*100:.1f}% | — |")
    lines.append(f"| 平均收益（等权） | +16.07% | {res['equal_weight_avg_ret']*100:+.2f}% | — |")
    lines.append(f"| NAV 收益 | 等权 +16.07% | {res['nav_return']*100:+.2f}% | +1.51%（参考）|")
    lines.append("")

    lines.append("## 5. 每日命中数量分布（v2）\n")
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
        lines.append(f"- 单日峰值: {max(counts) if counts else 0}\n")

    lines.append("## 6. 市值带分布\n")
    lines.append("| 市值带 | 成交笔数 | 胜率 | 平均收益 |")
    lines.append("|---|---|---|---|")
    for k, v in res["band_stats"].items():
        lines.append(f"| {k} | {v['trades']} | {v['win_rate']*100:.1f}% | {v['avg_ret']*100:+.2f}% |")
    lines.append("")

    lines.append("## 7. Top 5 Winners（v2）\n")
    lines.append("| 信号日 | 卖出日 | 代码 | 名称 | 市值(亿) | Q利润 YoY | Q营收 YoY | 买入 | 卖出 | 收益% |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|")
    for h in res["top5_winners"]:
        lines.append(
            f"| {h['signal_date']} | {h['exit_date']} | {h['ts_code']} | {h['name']} | "
            f"{h['total_mv']/10000:.1f} | {h['q_profit_yoy']*100:+.1f}% | {h['q_revenue_yoy']*100:+.1f}% | "
            f"{h['buy']} | {h['sell']} | {h['ret_pct']*100:+.2f}% |"
        )
    lines.append("")

    lines.append("## 8. Top 5 Losers（v2）\n")
    lines.append("| 信号日 | 卖出日 | 代码 | 名称 | 市值(亿) | Q利润 YoY | Q营收 YoY | 买入 | 卖出 | 收益% |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|")
    for h in res["top5_losers"]:
        lines.append(
            f"| {h['signal_date']} | {h['exit_date']} | {h['ts_code']} | {h['name']} | "
            f"{h['total_mv']/10000:.1f} | {h['q_profit_yoy']*100:+.1f}% | {h['q_revenue_yoy']*100:+.1f}% | "
            f"{h['buy']} | {h['sell']} | {h['ret_pct']*100:+.2f}% |"
        )
    lines.append("")

    lines.append("## 9. NAV 曲线（每日等权口径，简化）\n")
    lines.append("| 信号日 | 日均收益 | 等权累计 NAV |")
    lines.append("|---|---|---|")
    for pt in res["ew_curve"][:80]:
        lines.append(f"| {pt['date']} | {pt['day_ret']*100:+.2f}% | {pt['nav']:.4f} |")
    if len(res["ew_curve"]) > 80:
        lines.append(f"| ... | （省略 {len(res['ew_curve'])-80} 行） | ... |")
    lines.append("")

    lines.append("## 10. 真实 NAV 曲线（¥100k 资金池，单票封顶 5%）\n")
    lines.append("| 日期 | NAV | 持仓数 |")
    lines.append("|---|---|---|")
    for pt in res["nav_curve_summary"]:
        lines.append(f"| {pt['date']} | ¥{pt['nav']:,.0f} | {pt['n_open']} |")
    lines.append("")

    if res["data_missing_days"]:
        lines.append("## 11. 跳过的数据缺失日\n")
        for d in res["data_missing_days"][:20]:
            lines.append(f"- {d}")
        if len(res["data_missing_days"]) > 20:
            lines.append(f"- ... 共 {len(res['data_missing_days'])} 天")
        lines.append("")

    out_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"[btv2] report written: {out_path}", file=sys.stderr)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default=None, help="Signal window start YYYYMMDD (default: data range or today-1y)")
    ap.add_argument("--end", default=None, help="Signal window end YYYYMMDD (default: last available trade day)")
    ap.add_argument("--hold-days", type=int, default=20)
    ap.add_argument("--max-mcap", type=float, default=1_000_000.0)
    ap.add_argument("--max-per-day", type=int, default=10)
    ap.add_argument("--capital", type=float, default=100_000.0)
    ap.add_argument("--per-name-cap", type=float, default=0.05)
    ap.add_argument("--observe-end", default=None, help="NAV observe end YYYYMMDD (default: end + hold buffer)")
    ap.add_argument("--report-name", default="reversal_backtest_v2_5mo.md")
    args = ap.parse_args()

    def_start, def_end = rl.default_signal_window()
    start = args.start or def_start
    end = args.end or def_end
    res = run(start, end, args.hold_days, args.max_mcap, args.max_per_day,
              args.capital, args.per_name_cap, args.observe_end)

    out_dir = Path("/root/workspace/ai-agent-platform/agents/stock-tracker/reports")
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = Path("/root/workspace/ai-agent-platform/agents/stock-tracker/data") / f"reversal_backtest_v2_{start}_{end}.json"
    json_path.write_text(json.dumps(res, ensure_ascii=False, indent=2))
    print(f"[btv2] raw json written: {json_path}", file=sys.stderr)

    md_path = out_dir / args.report_name
    write_report(res, md_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
