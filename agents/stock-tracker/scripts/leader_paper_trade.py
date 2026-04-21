#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
龙头选股 → 模拟炒股 一键流水线。

流程：
1. 调 leader_pick.run_leader_pick() 获取当日 core + watch 池
2. 对 core 池标的调 paper_trade 创建模拟持仓（自动建仓）
3. 对已有持仓执行到期检查 / 止盈止损检查
4. 刷新全部持仓最新价
5. 输出 JSON 报告，写入 data/ 目录

与 paper_trade.py 的对接：
- strategy_name = "leader-pick"（区别于原有的 "low-position-pick"）
- signal dict 格式兼容 create_position()
- 建仓/平仓完全复用 paper_trade 的 position/trade/snapshot 体系
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone, timedelta
from typing import Optional

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from leader_pick import run_leader_pick, STRATEGY_NAME, STRATEGY_VERSION

BEIJING_TZ = timezone(timedelta(hours=8))

# 止盈止损参数（与 AGENT.md 一致）
TAKE_PROFIT_PCT = 10.0    # +10% 止盈
STOP_LOSS_PCT = -5.0      # -5% 止损
MAX_HOLDING_DAYS = 30     # 最大持有天数（到期自动平仓）
MAX_OPEN_POSITIONS = 5    # 最大同时持仓


def _now_iso() -> str:
    return datetime.now(BEIJING_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00")


def _today() -> str:
    return datetime.now(BEIJING_TZ).strftime("%Y-%m-%d")


def _create_strategy_run(trade_date: str, result: dict) -> int:
    """在 paper_strategy_runs 中记录一次 leader-pick 运行。"""
    from db import get_connection
    conn = get_connection()
    try:
        now = _now_iso()
        cur = conn.execute(
            """
            INSERT INTO paper_strategy_runs (
                strategy_name, strategy_version, run_time, trade_date, is_trade_day, status,
                core_count, watch_count, skipped_count, report_path, raw_result_json,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                STRATEGY_NAME,
                STRATEGY_VERSION,
                now,
                trade_date,
                1,
                "success",
                len(result.get("core", [])),
                len(result.get("watch", [])),
                0,
                None,
                json.dumps(result, ensure_ascii=False),
                now,
                now,
            ),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def _check_stop_conditions(pos: dict) -> Optional[str]:
    """
    检查止盈止损条件。返回触发原因或 None。
    """
    ret = float(pos.get("latest_return_rate") or 0) * 100
    if ret >= TAKE_PROFIT_PCT:
        return f"take_profit ({ret:.1f}% >= {TAKE_PROFIT_PCT}%)"
    if ret <= STOP_LOSS_PCT:
        return f"stop_loss ({ret:.1f}% <= {STOP_LOSS_PCT}%)"
    return None


def run_daily_pipeline(
    trade_date: Optional[str] = None,
    industry: Optional[str] = None,
    listing: str = "CN",
    dry_run: bool = False,
) -> dict:
    """
    每日流水线：选股 → 建仓 → 止盈止损 → 刷新持仓。

    Returns: { pick_result, bought, closed_stop, closed_due, refreshed, report_path }
    """
    from paper_trade import (
        create_position,
        get_open_position_by_symbol,
        get_stock_price,
        get_benchmark_price,
        refresh_open_positions,
        close_due_positions,
        record_signal,
        normalize_stock_code,
        BENCHMARK_SYMBOL,
    )
    from db import get_connection

    date_str = trade_date or _today()

    # 1) 选股
    pick = run_leader_pick(
        trade_date=date_str, industry=industry, listing=listing,
    )

    # 2) 记录运行
    run_id = _create_strategy_run(date_str, pick)

    # 3) 统计当前持仓数
    conn = get_connection()
    try:
        open_count = conn.execute(
            "SELECT count(*) FROM paper_positions WHERE status IN ('open','pending_sell') "
            "AND strategy_name=?",
            (STRATEGY_NAME,),
        ).fetchone()[0]
    finally:
        conn.close()

    # 4) 对 core 池标的建仓（不超过 MAX_OPEN_POSITIONS）
    bought: list[dict] = []
    skipped: list[dict] = []
    failed: list[dict] = []

    for signal in pick.get("core", []):
        if open_count >= MAX_OPEN_POSITIONS:
            skipped.append({"code": signal["code"], "reason": "max_positions_reached"})
            continue

        code = normalize_stock_code(signal["code"])
        existing = get_open_position_by_symbol(code)
        if existing:
            # 已持仓，累加信号计数
            record_signal(run_id, signal, "skipped_existing_position", position_id=existing["id"])
            conn = get_connection()
            try:
                conn.execute(
                    "UPDATE paper_positions SET signal_count = signal_count + 1, "
                    "last_signal_time = ?, updated_at = ? WHERE id = ?",
                    (_now_iso(), _now_iso(), existing["id"]),
                )
                conn.commit()
            finally:
                conn.close()
            skipped.append({"code": code, "reason": "existing_position"})
            continue

        price_result = get_stock_price(code)
        if not price_result.get("ok"):
            record_signal(run_id, signal, "ignored_no_price", remark=price_result.get("reason"))
            failed.append({"code": code, "reason": price_result.get("reason")})
            continue

        if dry_run:
            skipped.append({"code": code, "reason": "dry_run"})
            continue

        try:
            benchmark = get_benchmark_price(BENCHMARK_SYMBOL)
            # 适配 paper_trade.create_position 需要的 signal 格式
            pt_signal = {
                "code": signal["code"],
                "name": signal["name"],
                "pool_type": "core",
                "score": signal.get("score"),
            }
            # 临时修改全局策略名（create_position 使用模块级常量）
            import paper_trade as _pt
            orig_name, orig_ver = _pt.STRATEGY_NAME, _pt.STRATEGY_VERSION
            _pt.STRATEGY_NAME = STRATEGY_NAME
            _pt.STRATEGY_VERSION = STRATEGY_VERSION
            try:
                pos_id = create_position(
                    run_id, pt_signal, price_result,
                    benchmark if benchmark.get("ok") else None,
                )
            finally:
                _pt.STRATEGY_NAME = orig_name
                _pt.STRATEGY_VERSION = orig_ver

            bought.append({
                "code": code, "name": signal["name"],
                "price": price_result["price"], "position_id": pos_id,
                "score": signal.get("score"),
            })
            open_count += 1
        except Exception as e:
            record_signal(run_id, signal, "buy_failed", remark=str(e))
            failed.append({"code": code, "reason": str(e)})

    # 5) 止盈止损检查（对 leader-pick 策略的持仓）
    closed_stop: list[dict] = []
    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT * FROM paper_positions WHERE status='open' AND strategy_name=?",
            (STRATEGY_NAME,),
        ).fetchall()
    finally:
        conn.close()

    for pos in [dict(r) for r in rows]:
        # 先刷新价格
        price_result = get_stock_price(pos["symbol"])
        if price_result.get("ok"):
            buy_price = float(pos["buy_price"])
            sell_price = float(price_result["price"])
            ret_rate = (sell_price - buy_price) / buy_price if buy_price else 0
            conn = get_connection()
            try:
                conn.execute(
                    "UPDATE paper_positions SET latest_price=?, latest_return_rate=?, "
                    "max_return_rate=MAX(max_return_rate,?), min_return_rate=MIN(min_return_rate,?), "
                    "updated_at=? WHERE id=?",
                    (sell_price, ret_rate, ret_rate, ret_rate, _now_iso(), pos["id"]),
                )
                conn.commit()
                pos["latest_return_rate"] = ret_rate
                pos["latest_price"] = sell_price
            finally:
                conn.close()

        reason = _check_stop_conditions(pos)
        if reason and not dry_run:
            sell_price = float(pos.get("latest_price") or pos["buy_price"])
            buy_price = float(pos["buy_price"])
            ret_rate = (sell_price - buy_price) / buy_price if buy_price else 0
            buy_date = datetime.strptime(pos["buy_time"][:10], "%Y-%m-%d").date()
            today_date = datetime.strptime(date_str, "%Y-%m-%d").date()
            holding_days = (today_date - buy_date).days

            conn = get_connection()
            try:
                now = _now_iso()
                conn.execute(
                    """UPDATE paper_positions
                       SET sell_signal_time=?, sell_time=?, sell_price=?, sell_amount=?,
                           holding_days=?, latest_return_rate=?, status='closed',
                           close_reason=?, updated_at=?
                       WHERE id=?""",
                    (now, now, sell_price, sell_price * int(pos["quantity"]),
                     holding_days, ret_rate, reason, now, pos["id"]),
                )
                conn.execute(
                    """INSERT INTO paper_trades (
                        position_id, side, symbol, stock_name, trade_time, price,
                        quantity, amount, price_source, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (pos["id"], "sell", pos["symbol"], pos.get("stock_name"),
                     now, sell_price, int(pos["quantity"]),
                     sell_price * int(pos["quantity"]), "realtime", now),
                )
                conn.commit()
            finally:
                conn.close()
            closed_stop.append({
                "code": pos["symbol"], "name": pos.get("stock_name"),
                "reason": reason, "return_rate": round(ret_rate * 100, 2),
            })

    # 6) 到期自动平仓
    closed_due_result = close_due_positions(date_str)

    # 7) 刷新持仓
    refresh_result = refresh_open_positions(write_snapshot=True)

    # 8) 保存报告
    report = {
        "date": date_str,
        "strategy": STRATEGY_NAME,
        "version": STRATEGY_VERSION,
        "dry_run": dry_run,
        "pick_stats": pick.get("stats"),
        "core_picked": [{"code": c["code"], "name": c["name"], "score": c.get("score")} for c in pick.get("core", [])],
        "watch_picked": [{"code": c["code"], "name": c["name"], "score": c.get("score")} for c in pick.get("watch", [])],
        "bought": bought,
        "skipped": skipped,
        "failed": failed,
        "closed_stop": closed_stop,
        "closed_due": closed_due_result,
        "refresh": {
            "open_count": refresh_result.get("total"),
            "updated": refresh_result.get("updated"),
        },
    }

    data_dir = os.path.join(os.path.dirname(__file__), "..", "data")
    os.makedirs(data_dir, exist_ok=True)
    report_path = os.path.join(data_dir, f"leader_pick_{date_str}.json")
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    report["report_path"] = report_path

    return report


def main():
    import argparse
    ap = argparse.ArgumentParser(description="龙头选股 → 模拟炒股 每日流水线")
    ap.add_argument("--date", default=None)
    ap.add_argument("--industry", default=None)
    ap.add_argument("--listing", default="CN", choices=["CN", "HK"])
    ap.add_argument("--dry-run", action="store_true", help="不实际建仓/平仓")
    args = ap.parse_args()

    result = run_daily_pipeline(
        trade_date=args.date, industry=args.industry,
        listing=args.listing, dry_run=args.dry_run,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
