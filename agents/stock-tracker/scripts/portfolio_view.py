#!/usr/bin/env python3
"""Portfolio total view for stock-tracker reversal v2.

Pulls open / closed positions from fin-data paper-trade, overlays realtime prices
to bypass snapshot lag, and computes an aggregate "模拟仓状态总览".

Outputs:
  - data/portfolio_summary.json (always; for downstream consumers)
  - reports/portfolio-summary-{YYYY-MM-DD}.md (when --out md or --snapshot)

CLI:
  python3 scripts/portfolio_view.py
  python3 scripts/portfolio_view.py --strategy reversal --out json
  python3 scripts/portfolio_view.py --strategy reversal --out md --snapshot
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common import (  # noqa: E402
    project_root, query_fin_data, realtime_quotes, yyyy_mm_dd,
)

BEIJING_TZ = timezone(timedelta(hours=8))
DEFAULT_STRATEGY = "reversal"
DEFAULT_VERSION = "v2.0"
DEFAULT_INITIAL_CAPITAL = 100_000.0  # reversal v2 设计 NAV 起点
PLANNED_HOLD_DAYS = 20


# ---- Data fetch ----
def _fetch_positions(status: str) -> list[dict]:
    """Pull all positions of `status`; client-side filter happens later."""
    items: list[dict] = []
    offset = 0
    limit = 500
    while True:
        payload = query_fin_data(
            "/api/v1/paper-trade/positions",
            {"status": status, "limit": limit, "offset": offset},
        )
        batch = payload.get("items", []) if isinstance(payload, dict) else []
        items.extend(batch)
        if len(batch) < limit:
            break
        offset += limit
    return items


def _filter_strategy(items: list[dict], strategy: str, version: str | None) -> list[dict]:
    out = []
    for it in items:
        if it.get("strategy_name") != strategy:
            continue
        if version and it.get("strategy_version") != version:
            continue
        out.append(it)
    return out


def _parse_dt(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        return datetime.fromisoformat(s)
    except Exception:
        try:
            return datetime.strptime(s[:10], "%Y-%m-%d").replace(tzinfo=BEIJING_TZ)
        except Exception:
            return None


def _now_bj() -> datetime:
    return datetime.now(BEIJING_TZ)


# ---- Aggregation ----
def _enrich_open_with_realtime(opens: list[dict]) -> dict[str, dict]:
    symbols = [p.get("symbol") for p in opens if p.get("symbol")]
    quotes = realtime_quotes(symbols) if symbols else {}
    return quotes


def _build_open_rows(opens: list[dict], quotes: dict[str, dict]) -> list[dict]:
    rows = []
    today = _now_bj().date()
    for p in opens:
        sym = p.get("symbol")
        buy_price = float(p.get("buy_price") or 0)
        qty = float(p.get("quantity") or 0)
        cost = buy_price * qty
        latest = quotes.get(sym) or {}
        last = latest.get("last")
        if last is None:
            last = p.get("latest_price") or buy_price
        last = float(last) if last is not None else buy_price
        market_value = last * qty
        unrealized_pnl = market_value - cost
        ret_pct = ((last - buy_price) / buy_price * 100) if buy_price else 0.0

        buy_dt = _parse_dt(p.get("buy_time")) or _parse_dt(p.get("buy_signal_time"))
        buy_date = buy_dt.date() if buy_dt else None
        held_days = (today - buy_date).days if buy_date else None

        # Planned sell date is calendar-based, not trading-day strict
        planned_sell = _parse_dt(p.get("planned_sell_date"))
        planned_sell_date = planned_sell.date() if planned_sell else None
        days_to_exit = (planned_sell_date - today).days if planned_sell_date else None

        # 业绩状态: 红/黄/绿（基于 ret_pct + 距 T+20）
        if ret_pct >= 10:
            status = "🟢 浮盈 ≥10%"
        elif ret_pct >= 0:
            status = "🟢 正收益"
        elif ret_pct >= -8:
            status = "🟡 回踩区"  # v2 设计内可承受
        else:
            status = "🔴 深亏 >8%"

        rows.append({
            "position_id": p.get("id"),
            "symbol": sym,
            "name": p.get("stock_name"),
            "buy_date": buy_date.isoformat() if buy_date else None,
            "buy_price": buy_price,
            "last_price": last,
            "quantity": int(qty),
            "cost": round(cost, 2),
            "market_value": round(market_value, 2),
            "unrealized_pnl": round(unrealized_pnl, 2),
            "return_pct": round(ret_pct, 2),
            "held_days": held_days,
            "planned_sell_date": planned_sell_date.isoformat() if planned_sell_date else None,
            "days_to_exit": days_to_exit,
            "status": status,
            "quote_time": latest.get("time"),
            "quote_source": "tencent" if latest else "snapshot",
        })
    # Sort by symbol for deterministic output
    rows.sort(key=lambda r: r["symbol"] or "")
    return rows


def _summarize_closed(closed: list[dict]) -> dict:
    if not closed:
        return {
            "count": 0,
            "wins": 0,
            "losses": 0,
            "win_rate": None,
            "total_realized_pnl": 0.0,
            "avg_win_pct": None,
            "avg_loss_pct": None,
            "max_win_pct": None,
            "max_loss_pct": None,
            "max_win_pnl": None,
            "max_loss_pnl": None,
            "longest_hold_days": None,
            "profit_loss_ratio": None,
            "recent_5": [],
        }

    rows = []
    for p in closed:
        buy_price = float(p.get("buy_price") or 0)
        sell_price = float(p.get("sell_price") or 0)
        qty = float(p.get("quantity") or 0)
        cost = buy_price * qty
        proceeds = sell_price * qty
        realized_pnl = proceeds - cost
        ret_pct = ((sell_price - buy_price) / buy_price * 100) if buy_price else 0.0
        rows.append({
            "symbol": p.get("symbol"),
            "name": p.get("stock_name"),
            "buy_date": p.get("buy_time", "")[:10],
            "sell_date": p.get("sell_time", "")[:10],
            "buy_price": buy_price,
            "sell_price": sell_price,
            "quantity": int(qty),
            "cost": round(cost, 2),
            "proceeds": round(proceeds, 2),
            "realized_pnl": round(realized_pnl, 2),
            "return_pct": round(ret_pct, 2),
            "holding_days": p.get("holding_days"),
            "close_reason": p.get("close_reason"),
        })

    wins = [r for r in rows if r["realized_pnl"] > 0]
    losses = [r for r in rows if r["realized_pnl"] <= 0]
    total_pnl = sum(r["realized_pnl"] for r in rows)
    avg_win_pct = sum(r["return_pct"] for r in wins) / len(wins) if wins else None
    avg_loss_pct = sum(r["return_pct"] for r in losses) / len(losses) if losses else None
    profit_loss_ratio = (
        (avg_win_pct / abs(avg_loss_pct)) if (avg_win_pct and avg_loss_pct and avg_loss_pct != 0) else None
    )
    max_win = max(rows, key=lambda r: r["realized_pnl"]) if rows else None
    max_loss = min(rows, key=lambda r: r["realized_pnl"]) if rows else None
    longest = max((r["holding_days"] or 0) for r in rows) if rows else None

    rows_sorted = sorted(
        rows, key=lambda r: r.get("sell_date") or "", reverse=True
    )

    return {
        "count": len(rows),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(len(wins) / len(rows) * 100, 2) if rows else None,
        "total_realized_pnl": round(total_pnl, 2),
        "avg_win_pct": round(avg_win_pct, 2) if avg_win_pct is not None else None,
        "avg_loss_pct": round(avg_loss_pct, 2) if avg_loss_pct is not None else None,
        "max_win_pct": max_win["return_pct"] if max_win else None,
        "max_loss_pct": max_loss["return_pct"] if max_loss else None,
        "max_win_pnl": max_win["realized_pnl"] if max_win else None,
        "max_loss_pnl": max_loss["realized_pnl"] if max_loss else None,
        "longest_hold_days": longest,
        "profit_loss_ratio": round(profit_loss_ratio, 2) if profit_loss_ratio else None,
        "recent_5": rows_sorted[:5],
        "all": rows_sorted,
    }


def _first_trade_date(opens: list[dict], closed: list[dict]) -> str | None:
    dts = []
    for p in opens + closed:
        d = _parse_dt(p.get("buy_time"))
        if d:
            dts.append(d)
    if not dts:
        return None
    return min(dts).date().isoformat()


def compute_portfolio(strategy: str, version: str | None,
                     initial_capital: float) -> dict:
    opens_all = _fetch_positions("open")
    closed_all = _fetch_positions("closed")
    opens = _filter_strategy(opens_all, strategy, version)
    closed = _filter_strategy(closed_all, strategy, version)

    quotes = _enrich_open_with_realtime(opens)
    open_rows = _build_open_rows(opens, quotes)
    closed_summary = _summarize_closed(closed)

    # Position aggregate (现价口径)
    total_cost = sum(r["cost"] for r in open_rows)
    total_market_value = sum(r["market_value"] for r in open_rows)
    total_unrealized = sum(r["unrealized_pnl"] for r in open_rows)

    realized_pnl = closed_summary["total_realized_pnl"]
    cumulative_pnl = realized_pnl + total_unrealized

    # NAV：起始现金 + 累计实现 + 累计未实现
    cash_balance = initial_capital + realized_pnl - total_cost
    nav = cash_balance + total_market_value
    nav_return_pct = (nav - initial_capital) / initial_capital * 100 if initial_capital else 0

    # 累计投入 = sum(open cost) + sum(closed cost)
    invested_total = total_cost + sum(c["cost"] for c in closed_summary.get("all", []))

    # 累计运行天数（从最早一笔买入算）
    first_dt = _first_trade_date(opens, closed)
    if first_dt:
        run_days = (datetime.now(BEIJING_TZ).date() - datetime.strptime(first_dt, "%Y-%m-%d").date()).days
    else:
        run_days = 0

    # 累计胜率 / 盈亏比（全口径 — 包含已平仓）
    total_win_rate = closed_summary.get("win_rate")
    total_profit_loss_ratio = closed_summary.get("profit_loss_ratio")

    return {
        "meta": {
            "strategy": strategy,
            "version": version,
            "initial_capital": initial_capital,
            "run_days": run_days,
            "first_trade_date": first_dt,
            "generated_at": _now_bj().isoformat(),
            "planned_hold_days": PLANNED_HOLD_DAYS,
        },
        "nav": {
            "current_nav": round(nav, 2),
            "nav_return_pct": round(nav_return_pct, 4),
            "cash_balance": round(cash_balance, 2),
            "open_market_value": round(total_market_value, 2),
            "open_cost": round(total_cost, 2),
            "open_unrealized_pnl": round(total_unrealized, 2),
            "closed_realized_pnl": round(realized_pnl, 2),
            "cumulative_pnl": round(cumulative_pnl, 2),
        },
        "cost_view": {
            "invested_total": round(invested_total, 2),
            "realized_cumulative": round(realized_pnl, 2),
            "unrealized_cumulative": round(total_unrealized, 2),
            "total_return_pct": round(
                (cumulative_pnl / invested_total * 100) if invested_total else 0.0, 2
            ),
        },
        "performance": {
            "total_win_rate_pct": total_win_rate,
            "profit_loss_ratio": total_profit_loss_ratio,
            "avg_win_pct": closed_summary.get("avg_win_pct"),
            "avg_loss_pct": closed_summary.get("avg_loss_pct"),
        },
        "open_positions": {
            "count": len(open_rows),
            "nav_utilization_pct": round(total_market_value / nav * 100, 2) if nav else 0,
            "items": open_rows,
        },
        "closed_summary": closed_summary,
    }


# ---- Markdown rendering ----
def render_markdown(summary: dict) -> str:
    meta = summary["meta"]
    nav = summary["nav"]
    cv = summary["cost_view"]
    perf = summary["performance"]
    opens = summary["open_positions"]
    closed = summary["closed_summary"]

    def fmt_pct(x):
        return f"{x:+.2f}%" if isinstance(x, (int, float)) else "—"

    def fmt_money(x):
        return f"¥{x:,.2f}" if isinstance(x, (int, float)) else "—"

    lines = []
    lines.append(f"# Stock Tracker 持仓总视图 — {meta['strategy']} {meta.get('version') or ''}".rstrip())
    lines.append("")
    lines.append(f"**生成时间**: {meta['generated_at']}")
    lines.append(f"**策略首笔交易日**: {meta.get('first_trade_date') or '尚无交易'}  ｜  **累计运行天数**: {meta['run_days']}")
    lines.append(f"**资金池**: {fmt_money(meta['initial_capital'])}  ｜  **当前 NAV**: {fmt_money(nav['current_nav'])} ({fmt_pct(nav['nav_return_pct'])})")
    lines.append("")
    lines.append("## 一、资金 & PnL 总览")
    lines.append("")
    lines.append(f"- **现金余额**: {fmt_money(nav['cash_balance'])}")
    lines.append(f"- **持仓市值**: {fmt_money(nav['open_market_value'])} ｜ 成本 {fmt_money(nav['open_cost'])}")
    lines.append(f"- **累计已实现 PnL**: {fmt_money(nav['closed_realized_pnl'])}")
    lines.append(f"- **当前未实现 PnL**: {fmt_money(nav['open_unrealized_pnl'])}")
    lines.append(f"- **累计 PnL（含浮动）**: {fmt_money(nav['cumulative_pnl'])}")
    lines.append(f"- **累计胜率**: {(str(perf['total_win_rate_pct']) + '%') if perf['total_win_rate_pct'] is not None else '—'} ｜ **盈亏比**: {perf['profit_loss_ratio'] or '—'}")
    lines.append("")
    lines.append("## 二、当前持仓 (open)")
    lines.append("")
    if not opens["items"]:
        lines.append("_当前空仓_")
    else:
        lines.append(f"持仓 {opens['count']} 只 ｜ NAV 利用率 {opens['nav_utilization_pct']}%")
        lines.append("")
        lines.append("| 代码 | 名称 | 买入日 | 买入价 | 现价 | 股数 | 成本 | 浮盈 | 收益率 | 持有 | 距 T+20 | 状态 |")
        lines.append("|---|---|---|---|---|---|---|---|---|---|---|---|")
        for r in opens["items"]:
            lines.append(
                f"| {r['symbol']} | {r['name']} | {r['buy_date']} | {r['buy_price']:.2f} | "
                f"{r['last_price']:.2f} | {r['quantity']} | {r['cost']:.0f} | "
                f"{r['unrealized_pnl']:+.0f} | {fmt_pct(r['return_pct'])} | "
                f"{r['held_days']}d | {r['days_to_exit']}d | {r['status']} |"
            )
    lines.append("")
    lines.append("## 三、已平仓回顾 (closed)")
    lines.append("")
    if closed["count"] == 0:
        lines.append("_无已平仓记录_")
    else:
        lines.append(f"- 累计 **{closed['count']}** 笔（胜 {closed['wins']} / 负 {closed['losses']}）")
        lines.append(f"- 平均盈: {fmt_pct(closed['avg_win_pct'])} ｜ 平均亏: {fmt_pct(closed['avg_loss_pct'])}")
        lines.append(f"- 最大单笔盈: {fmt_pct(closed['max_win_pct'])} ({fmt_money(closed['max_win_pnl'])})")
        lines.append(f"- 最大单笔亏: {fmt_pct(closed['max_loss_pct'])} ({fmt_money(closed['max_loss_pnl'])})")
        lines.append(f"- 最长持有: {closed['longest_hold_days']}d")
        lines.append("")
        lines.append("### 近 5 笔平仓")
        lines.append("")
        lines.append("| 代码 | 名称 | 买入 | 卖出 | 持有 | 收益率 | PnL | 原因 |")
        lines.append("|---|---|---|---|---|---|---|---|")
        for r in closed["recent_5"]:
            reason = (r.get("close_reason") or "")[:40]
            lines.append(
                f"| {r['symbol']} | {r['name']} | {r['buy_date']} | {r['sell_date']} | "
                f"{r.get('holding_days') or '—'}d | {fmt_pct(r['return_pct'])} | "
                f"{r['realized_pnl']:+.0f} | {reason} |"
            )
    lines.append("")
    lines.append("## 四、投入成本视角")
    lines.append("")
    lines.append(f"- 累计投入: {fmt_money(cv['invested_total'])}")
    lines.append(f"- 累计已实现: {fmt_money(cv['realized_cumulative'])}")
    lines.append(f"- 累计未实现: {fmt_money(cv['unrealized_cumulative'])}")
    lines.append(f"- 总回报率（投入口径）: {fmt_pct(cv['total_return_pct'])}")
    lines.append("")
    return "\n".join(lines)


# ---- Main ----
def main() -> int:
    ap = argparse.ArgumentParser(description="stock-tracker portfolio total view")
    ap.add_argument("--strategy", default=DEFAULT_STRATEGY)
    ap.add_argument("--version", default=DEFAULT_VERSION,
                    help="strategy_version; pass empty string to skip filter")
    ap.add_argument("--capital", type=float, default=DEFAULT_INITIAL_CAPITAL,
                    help="initial NAV (reversal v2 = ¥100,000)")
    ap.add_argument("--out", choices=["json", "md", "both"], default="both")
    ap.add_argument("--snapshot", action="store_true",
                    help="also write reports/portfolio-summary-{date}.md as daily snapshot")
    args = ap.parse_args()

    version_filter = args.version or None
    print(f"[portfolio_view] strategy={args.strategy} version={version_filter} capital={args.capital}", flush=True)

    t0 = time.time()
    summary = compute_portfolio(args.strategy, version_filter, args.capital)
    elapsed = time.time() - t0
    print(f"[portfolio_view] computed in {elapsed:.1f}s — open={summary['open_positions']['count']} closed={summary['closed_summary']['count']}", flush=True)

    # JSON to data/
    data_dir = project_root() / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    json_path = data_dir / "portfolio_summary.json"
    json_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"[portfolio_view] wrote {json_path}", flush=True)

    # Markdown
    md = render_markdown(summary)
    if args.out in ("md", "both"):
        latest_md = data_dir / "portfolio_summary.md"
        latest_md.write_text(md, encoding="utf-8")
        print(f"[portfolio_view] wrote {latest_md}", flush=True)
    if args.snapshot:
        reports_dir = project_root() / "reports"
        reports_dir.mkdir(parents=True, exist_ok=True)
        snap_path = reports_dir / f"portfolio-summary-{yyyy_mm_dd()}.md"
        snap_path.write_text(md, encoding="utf-8")
        print(f"[portfolio_view] wrote daily snapshot {snap_path}", flush=True)

    # Print a compact ASCII-only status line for cron stdout (MySQL utf8mb3 chokes on emoji).
    # Full markdown is in the .md file; JSON summary is in portfolio_summary.json.
    nav = summary["nav"]
    perf = summary["performance"]
    opens = summary["open_positions"]
    closed = summary["closed_summary"]
    print(
        "[portfolio_view] DONE | "
        f"NAV={nav['current_nav']:.2f} ({nav['nav_return_pct']:+.2f}%) | "
        f"open={opens['count']} util={opens['nav_utilization_pct']:.1f}% | "
        f"closed={closed['count']} win_rate={perf['total_win_rate_pct']} pl_ratio={perf['profit_loss_ratio']}",
        flush=True,
    )

    if args.out == "json":
        # JSON is plain ASCII via ensure_ascii=True for cron-safe stdout
        print(json.dumps(summary, ensure_ascii=True, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
