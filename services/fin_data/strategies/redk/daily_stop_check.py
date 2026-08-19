#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Daily take-profit, trailing-stop, and stop-loss checks for red-K positions."""

from __future__ import annotations

import argparse
import os
from typing import Any

try:
    from .common import (
        STRATEGY_NAME,
        api_failed,
        close_position,
        dispatch_markdown,
        fail,
        fetch_realtime_quotes,
        is_dry_run,
        log,
        normalize_code,
        normalize_return_rate,
        parse_float,
        parse_int,
        print_json,
        redk_open_positions,
        request_json,
    )
except ImportError:
    from common import (
        STRATEGY_NAME,
        api_failed,
        close_position,
        dispatch_markdown,
        fail,
        fetch_realtime_quotes,
        is_dry_run,
        log,
        normalize_code,
        normalize_return_rate,
        parse_float,
        parse_int,
        print_json,
        redk_open_positions,
        request_json,
    )


STOP_LOSS = -0.05
TP1 = 0.10
TP2 = 0.15
TRAIL_ARM = 0.08
TRAIL_DRAWDOWN = 0.03
TP1_MARKER = "redk_tp1_done"


def has_tp1_done(position: dict[str, Any]) -> bool:
    haystack = " ".join(
        str(position.get(key) or "") for key in ("remark", "close_reason")
    )
    return TP1_MARKER in haystack or "止盈1" in haystack


def action_label(action: str, reason: str) -> str:
    if action == "close_half":
        return "止盈50%半仓"
    if "止损" in reason:
        return "止损清仓"
    if "止盈2" in reason:
        return "止盈清仓"
    if "移动止盈" in reason:
        return "移动止盈"
    return action


def render_action_markdown(action: dict[str, Any]) -> str:
    reason = str(action.get("reason") or "")
    label = action_label(str(action.get("action") or ""), reason)
    latest_price = parse_float(action.get("latest_price"), 0.0) or 0.0
    return_pct = parse_float(action.get("return_pct"), 0.0) or 0.0
    remaining = action.get("remaining_quantity")
    remaining_text = str(remaining) if remaining is not None else "未知"
    return "\n".join(
        [
            f"# 红K短波策略：{label}",
            "",
            f"- 股票：{action.get('code') or ''} {action.get('name') or ''}",
            f"- 动作：{label}",
            f"- 触发价：{latest_price:.4f}",
            f"- 触发收益率：{return_pct:.2f}%",
            f"- 剩余持仓：{remaining_text} 股",
            f"- 原因：{reason}",
            f"- position_id：{action.get('position_id') or ''}",
            "",
        ]
    )


def refresh_positions(dry_run: bool) -> None:
    if dry_run:
        log("DRY-RUN skip POST /paper-trade/positions/refresh")
        return
    resp = request_json(
        "POST",
        "/api/v1/paper-trade/positions/refresh",
        params={"write_snapshot": "false"},
        admin=True,
        timeout=45,
    )
    if api_failed(resp) or not resp.get("ok"):
        log(f"position refresh failed; continuing with direct quotes: {resp}", "WARN")


def decide_action(position: dict[str, Any], latest_price: float) -> dict[str, Any]:
    buy_price = parse_float(position.get("buy_price"), 0.0) or 0.0
    quantity = parse_int(position.get("quantity"), 0)
    if buy_price <= 0 or quantity <= 0:
        return {"action": "skip", "reason": "bad_position", "return_rate": 0.0}

    ret = (latest_price - buy_price) / buy_price
    prev_max = normalize_return_rate(position.get("max_return_rate"))
    max_ret = max(prev_max, ret)

    if ret <= STOP_LOSS:
        return {
            "action": "close_all",
            "reason": f"止损: 浮亏 {ret * 100:.2f}% <= -5%",
            "return_rate": ret,
            "max_return_rate": max_ret,
        }
    if ret >= TP2:
        return {
            "action": "close_all",
            "reason": f"止盈2: 浮盈 {ret * 100:.2f}% >= 15%",
            "return_rate": ret,
            "max_return_rate": max_ret,
        }
    if max_ret >= TRAIL_ARM and (max_ret - ret) >= TRAIL_DRAWDOWN:
        return {
            "action": "close_all",
            "reason": f"移动止盈: 最高 {max_ret * 100:.2f}% 回撤至 {ret * 100:.2f}%",
            "return_rate": ret,
            "max_return_rate": max_ret,
        }
    if ret >= TP1 and not has_tp1_done(position):
        sell_qty = max(1, quantity // 2)
        return {
            "action": "close_half",
            "quantity": sell_qty,
            "reason": f"止盈1: 浮盈 {ret * 100:.2f}% >= 10% [{TP1_MARKER}]",
            "return_rate": ret,
            "max_return_rate": max_ret,
        }
    if max_ret >= TRAIL_ARM:
        return {
            "action": "hold",
            "reason": f"移动止盈已启动: 最高 {max_ret * 100:.2f}%, 当前 {ret * 100:.2f}%",
            "return_rate": ret,
            "max_return_rate": max_ret,
        }
    return {
        "action": "hold",
        "reason": f"未触发: 当前 {ret * 100:.2f}%",
        "return_rate": ret,
        "max_return_rate": max_ret,
    }


def run(args: argparse.Namespace) -> int:
    if args.base_url:
        os.environ["FIN_DATA_BASE_URL"] = args.base_url
    dry_run = is_dry_run(args.dry_run)
    log(f"daily stop check start strategy={STRATEGY_NAME} dry_run={dry_run}")

    refresh_positions(dry_run)
    positions = redk_open_positions()
    if not positions:
        summary = {"ok": True, "dry_run": dry_run, "positions": 0, "actions": []}
        print_json(summary)
        log("daily stop check done: no redk open positions")
        return 0

    quotes = fetch_realtime_quotes([str(p.get("symbol")) for p in positions])
    actions: list[dict[str, Any]] = []
    failed = 0

    for pos in positions:
        code = normalize_code(pos.get("symbol"))
        quote = quotes.get(code)
        if not quote:
            failed += 1
            log(f"skip position#{pos.get('id')} {code}: realtime quote unavailable", "WARN")
            actions.append({"position_id": pos.get("id"), "code": code, "action": "skip", "reason": "missing_quote"})
            continue

        price = float(quote["price"])
        decision = decide_action(pos, price)
        action = decision["action"]
        reason = decision["reason"]
        position_id = int(pos["id"])
        position_quantity = parse_int(pos.get("quantity"), 0)

        result: dict[str, Any] | None = None
        if action == "close_all":
            result = close_position(position_id, price, reason, dry_run=dry_run)
        elif action == "close_half":
            result = close_position(
                position_id,
                price,
                reason,
                quantity=int(decision["quantity"]),
                dry_run=dry_run,
            )
        else:
            log(f"hold position#{position_id} {code}: {reason}")

        if result is not None and not result.get("ok"):
            failed += 1
            log(f"{action} failed position#{position_id} {code}: {result}", "ERROR")

        sold_quantity = int(
            (result or {}).get("sell_quantity")
            or (position_quantity if action == "close_all" else decision.get("quantity") or 0)
        )
        remaining_quantity = (result or {}).get("remaining_quantity")
        if remaining_quantity is None:
            remaining_quantity = max(position_quantity - sold_quantity, 0)
        action_record = {
            "position_id": position_id,
            "code": code,
            "name": pos.get("stock_name"),
            "action": action,
            "reason": reason,
            "latest_price": price,
            "return_pct": round(float(decision.get("return_rate") or 0.0) * 100, 2),
            "max_return_pct": round(float(decision.get("max_return_rate") or 0.0) * 100, 2),
            "sell_quantity": sold_quantity,
            "remaining_quantity": int(remaining_quantity),
            "response": result,
        }

        notification: dict[str, Any] = {"ok": True, "skipped": True, "reason": "no_trade_action"}
        if result is not None and result.get("ok"):
            notification = dispatch_markdown(
                title=f"红K短波策略{action_label(action, reason)} {code}",
                content=render_action_markdown(action_record),
                event_key=f"action:{position_id}:{action}",
                report_name=f"redk-action-{position_id}-{action}.md",
                dry_run=dry_run,
            )
            action_record["notification"] = notification
            if not notification.get("ok"):
                failed += 1
                log(
                    f"{action} notification failed position#{position_id} {code}: {notification}",
                    "ERROR",
                )
        else:
            action_record["notification"] = notification

        actions.append(action_record)

    summary = {"ok": failed == 0, "dry_run": dry_run, "positions": len(positions), "failed": failed, "actions": actions}
    print_json(summary)
    log(f"daily stop check done positions={len(positions)} failed={failed}")
    return 0 if failed == 0 else 1


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="红K短波策略：每日止盈止损检查")
    parser.add_argument("--dry-run", action="store_true", help="只打印动作，不实际平仓")
    parser.add_argument("--base-url", default="", help="fin-data API base URL")
    return parser.parse_args()


def main() -> int:
    try:
        return run(parse_args())
    except Exception as exc:  # noqa: BLE001
        return fail(f"daily stop check crashed safely: {exc}")


if __name__ == "__main__":
    raise SystemExit(main())
