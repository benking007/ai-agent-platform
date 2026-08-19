#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
⚠️ DEPRECATED 2026-05-01 ⚠️
================================================================
本脚本（leader-pick v1.0）已退役。已被 fin-data/red_k_pick.py 取代。

退役原因：
  - 方向判断有效（4/24 锂电预警 4/29 兑现）但 in_low_position: 0
    门槛卡死所有推荐为 watch 而非 core
  - industry_leaders 模块依赖问题持续 4 天无产出
  - 与 low-position-pick v4.0 共同导致连续 17 个交易日核心池 0 命中

cron 任务 stock_tracker_leader_pick (id=10) 已 enabled=0。
代码保留仅作历史参考（行业龙头池数据迁移到 red_k_pick 的"行业 tier 加分"）。
================================================================

龙头选股 → 模拟炒股 一键流水线。

架构定位：
  本脚本是"数据准备层"，由 fin-data cron 在每日 15:25 执行（早于 Agent 的 15:30）。
  脚本只负责：
    1. 从 industry_leaders 龙头池选股
    2. 将选股结果写入 data/leader_pick_{date}.json（供 Agent 读取）
    3. 可选：自动建仓到 paper_positions（当 auto_trade=True）
  脚本不修改 context.md —— context.md 的更新权归 Agent（deepseek-reasoner）。

  Agent 在 15:30 被 OpenClaw cron 唤醒后，会：
    1. 读 context.md 恢复状态
    2. 读 data/leader_pick_{date}.json 获取龙头选股结果
    3. 综合 low-position-pick + leader-pick 两套结果做决策
    4. 更新 context.md / reports / sessions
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
    auto_trade: bool = False,
) -> dict:
    """
    每日流水线（数据准备层）。

    auto_trade=False（默认）：
      - 仅选股 + 输出 JSON，不建仓不平仓
      - Agent 在 15:30 会话中读取 JSON，自行决定是否建仓
    auto_trade=True：
      - 选股 + 自动建仓 core 池 + 止盈止损自动执行 + 到期平仓 + 刷新
      - 适用于纯自动化跑法（无 Agent 干预）
    """
    from paper_trade import (
        create_position,
        get_open_position_by_symbol,
        count_open_positions,
        get_stock_price,
        get_benchmark_price,
        refresh_open_positions,
        close_due_positions,
        record_signal,
        normalize_stock_code,
        BENCHMARK_SYMBOL,
    )

    date_str = trade_date or _today()

    # 1) 选股
    pick = run_leader_pick(
        trade_date=date_str, industry=industry, listing=listing,
    )

    # 2) 记录运行
    run_id = _create_strategy_run(date_str, pick)

    # 3) 持仓快照（无论是否 auto_trade 都输出当前状态供 Agent 参考）
    own_open = count_open_positions(strategy_name=STRATEGY_NAME)
    total_open = count_open_positions()

    # 4) 获取 leader-pick 持仓最新状态
    from db import get_connection
    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT id, symbol, stock_name, buy_price, latest_price, latest_return_rate, "
            "buy_time, planned_sell_date, status, strategy_name "
            "FROM paper_positions WHERE status IN ('open','pending_sell') AND strategy_name=?",
            (STRATEGY_NAME,),
        ).fetchall()
        leader_positions = [dict(r) for r in rows]
    finally:
        conn.close()

    # 5) 止盈止损检查（输出建议，auto_trade 时自动执行）
    stop_suggestions: list[dict] = []
    for pos in leader_positions:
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
            finally:
                conn.close()
            pos["latest_price"] = sell_price
            pos["latest_return_rate"] = ret_rate

        reason = _check_stop_conditions(pos)
        if reason:
            stop_suggestions.append({
                "id": pos["id"], "code": pos["symbol"],
                "name": pos.get("stock_name"),
                "reason": reason,
                "return_pct": round(float(pos.get("latest_return_rate") or 0) * 100, 2),
                "buy_price": pos["buy_price"],
                "latest_price": pos.get("latest_price"),
            })

    # 6) auto_trade 模式下实际执行
    bought: list[dict] = []
    skipped: list[dict] = []
    failed: list[dict] = []
    closed_stop: list[dict] = []

    if auto_trade and not dry_run:
        open_count = own_open
        for signal in pick.get("core", []):
            if open_count >= MAX_OPEN_POSITIONS:
                skipped.append({"code": signal["code"], "reason": "max_positions_reached"})
                continue
            if total_open >= MAX_OPEN_POSITIONS:
                skipped.append({"code": signal["code"], "reason": "total_positions_reached"})
                continue

            code = normalize_stock_code(signal["code"])
            existing = get_open_position_by_symbol(code, strategy_name=STRATEGY_NAME)
            if existing:
                record_signal(run_id, signal, "skipped_existing_position", position_id=existing["id"])
                skipped.append({"code": code, "reason": "existing_position"})
                continue

            price_result = get_stock_price(code)
            if not price_result.get("ok"):
                record_signal(run_id, signal, "ignored_no_price", remark=price_result.get("reason"))
                failed.append({"code": code, "reason": price_result.get("reason")})
                continue

            try:
                benchmark = get_benchmark_price(BENCHMARK_SYMBOL)
                pt_signal = {"code": signal["code"], "name": signal["name"],
                             "pool_type": "core", "score": signal.get("score")}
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
                bought.append({"code": code, "name": signal["name"],
                               "price": price_result["price"], "position_id": pos_id})
                open_count += 1; total_open += 1
            except Exception as e:
                failed.append({"code": code, "reason": str(e)})

        # 自动止盈止损
        for sg in stop_suggestions:
            pos_id = sg["id"]
            sell_price = float(sg.get("latest_price") or 0)
            buy_price = float(sg.get("buy_price") or 0)
            ret_rate = (sell_price - buy_price) / buy_price if buy_price else 0
            conn = get_connection()
            try:
                now = _now_iso()
                conn.execute(
                    "UPDATE paper_positions SET sell_time=?, sell_price=?, status='closed', "
                    "close_reason=?, latest_return_rate=?, updated_at=? WHERE id=?",
                    (now, sell_price, sg["reason"], ret_rate, now, pos_id),
                )
                # 写死 100 股：脚本已 DEPRECATED（2026-05-01），勿用于实盘。
                # 保留原成交口径以免改历史回放；未按持仓数量动态计算。
                conn.execute(
                    "INSERT INTO paper_trades (position_id, side, symbol, stock_name, trade_time, "
                    "price, quantity, amount, price_source, created_at) "
                    "VALUES (?, 'sell', ?, ?, ?, ?, 100, ?, 'realtime', ?)",
                    (pos_id, sg["code"], sg.get("name"), now, sell_price, sell_price*100, now),
                )
                conn.commit()
            finally:
                conn.close()
            closed_stop.append(sg)

        close_due_positions(date_str, strategy_name=STRATEGY_NAME)
        refresh_open_positions(write_snapshot=True)

    # 7) 保存报告（核心输出文件，Agent 会读取）
    report = {
        "date": date_str,
        "strategy": STRATEGY_NAME,
        "version": STRATEGY_VERSION,
        "mode": "auto_trade" if auto_trade else "suggest_only",
        "dry_run": dry_run,
        "pick_stats": pick.get("stats"),
        "core_picked": [{"code": c["code"], "name": c["name"], "score": c.get("score"),
                         "tier": c.get("tier"), "change_pct": c.get("change_pct"),
                         "industries": [i.get("name") or i.get("code") for i in c.get("industries", [])]}
                        for c in pick.get("core", [])],
        "watch_picked": [{"code": c["code"], "name": c["name"], "score": c.get("score"),
                          "tier": c.get("tier"), "change_pct": c.get("change_pct")}
                         for c in pick.get("watch", [])],
        "positions": {
            "leader_pick_open": own_open,
            "all_strategies_open": total_open,
            "leader_pick_positions": [
                {"code": p["symbol"], "name": p.get("stock_name"),
                 "buy_price": p["buy_price"], "latest_price": p.get("latest_price"),
                 "return_pct": round(float(p.get("latest_return_rate") or 0) * 100, 2),
                 "buy_time": p.get("buy_time")}
                for p in leader_positions
            ],
        },
        "stop_suggestions": stop_suggestions,
        "auto_trade_result": {
            "bought": bought, "skipped": skipped, "failed": failed,
            "closed_stop": closed_stop,
        } if auto_trade else None,
    }

    data_dir = os.path.join(os.path.dirname(__file__), "..", "data")
    os.makedirs(data_dir, exist_ok=True)
    report_path = os.path.join(data_dir, f"leader_pick-{date_str}.json")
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
    ap.add_argument("--auto-trade", action="store_true",
                    help="全自动模式：自动建仓+止盈止损（默认仅输出 JSON 供 Agent 决策）")
    args = ap.parse_args()

    result = run_daily_pipeline(
        trade_date=args.date, industry=args.industry,
        listing=args.listing, dry_run=args.dry_run,
        auto_trade=args.auto_trade,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
