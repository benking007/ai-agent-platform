#!/usr/bin/env python3
"""红K持仓风控监听源：仅输出提醒，stdout 单行 JSON。"""

from __future__ import annotations

import argparse
import json
import os
from datetime import datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode
from urllib.request import urlopen

from _common import add_common_args, emit, load_params

THRESHOLDS = {
    "stop_loss_pct": (-5, -100, 0),
    "take_profit_half_pct": (10, 0, 10000),
    "take_profit_all_pct": (15, 0, 10000),
    "trailing_trigger_pct": (8, 0, 10000),
    "trailing_drawdown_pct": (3, 0, 10000),
}


def number(value, field: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{field} 必须为有效数值") from exc
    if not result.is_finite():
        raise ValueError(f"{field} 必须为有限数值")
    return result


def fetch_positions(strategy: str) -> list[dict]:
    base = (
        os.environ.get("MYFUND_FIN_DATA_BASE")
        or os.environ.get("FIN_DATA_BASE_URL")
        or "http://127.0.0.1:8000"
    ).rstrip("/")
    positions = []
    offset = 0
    while True:
        query = urlencode(
            {
                "strategy": strategy,
                # 当前 fin-data 路由使用 strategy_name，兼容设计中的 strategy。
                "strategy_name": strategy,
                "status": "open",
                "limit": 500,
                "offset": offset,
            }
        )
        with urlopen(
            f"{base}/api/v1/paper-trade/positions?{query}", timeout=20
        ) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        if not isinstance(payload, dict) or payload.get("ok") is False:
            raise ValueError("持仓接口返回失败或格式错误")
        items = payload.get("items")
        if not isinstance(items, list) or any(not isinstance(p, dict) for p in items):
            raise ValueError("持仓接口缺少有效 items 列表")
        positions.extend(
            p
            for p in items
            if p.get("status") == "open"
            and p.get("strategy_name", strategy) == strategy
        )
        offset += len(items)
        total = payload.get("total")
        if total is None or offset >= int(total):
            return positions
        if not items:
            raise ValueError("持仓接口分页不完整")


def evaluate(positions: list[dict], strategy: str, thresholds: dict) -> dict:
    rows, actions = [], []
    for position in positions:
        code = str(position.get("symbol") or "")
        if not code:
            raise ValueError("持仓缺少 symbol")

        values = {
            field: number(position.get(field), f"{code}.{field}")
            for field in (
                "latest_return_rate",
                "max_return_rate",
                "buy_price",
                "latest_price",
                "quantity",
            )
        }

        # Decimal 保留阈值边界；仅在输出时四舍五入，接口收益率为小数。
        return_pct = values["latest_return_rate"] * 100
        max_return_pct = values["max_return_rate"] * 100
        row = {
            "code": code,
            "name": str(position.get("stock_name") or code),
            "buy_price": float(round(values["buy_price"], 2)),
            "latest_price": float(round(values["latest_price"], 2)),
            "returnPct": float(round(return_pct, 2)),
        }
        rows.append(
            {
                **row,
                "quantity": float(round(values["quantity"], 2)),
                "maxReturnPct": float(round(max_return_pct, 2)),
            }
        )
        if return_pct <= thresholds["stop_loss_pct"]:
            rule, suggestion = "止损", "建议：止损离场"
        elif return_pct >= thresholds["take_profit_all_pct"]:
            rule, suggestion = "清仓止盈", "建议：清仓兑现"
        elif (
            max_return_pct >= thresholds["trailing_trigger_pct"]
            and return_pct <= max_return_pct - thresholds["trailing_drawdown_pct"]
        ):
            rule, suggestion = "移动止盈", "建议：回撤止盈，至少减半"
        elif return_pct >= thresholds["take_profit_half_pct"]:
            rule, suggestion = "止盈一半", "建议：止盈一半，锁定利润"
        else:
            continue
        actions.append({**row, "rule": rule, "suggestion": suggestion})

    return {
        "as_of": datetime.now().astimezone().isoformat(timespec="seconds"),
        "strategy": strategy,
        "checked_count": len(rows),
        "action_count": len(actions),
        "actions": actions,
        "positions": rows,
        # notify.template 按字段路径渲染，这两个别名供通知占位符使用。
        "checkedCount": len(rows),
        "count": len(actions),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Red-K position guard")
    add_common_args(parser)
    args = parser.parse_args()
    try:
        params = load_params(args.param)
        strategy = params.get("strategy", "redk-short-wave")
        if not isinstance(strategy, str) or not strategy.strip():
            raise ValueError("strategy 必须为非空字符串")
        strategy = strategy.strip()
        thresholds = {}
        for key, (default, minimum, maximum) in THRESHOLDS.items():
            threshold = number(params.get(key, default), key)
            if not minimum <= threshold <= maximum:
                raise ValueError(f"{key} 必须在 {minimum} 到 {maximum} 之间")
            thresholds[key] = threshold
        data = evaluate(fetch_positions(strategy), strategy, thresholds)
    except Exception as exc:  # noqa: BLE001 - single-line script error protocol
        emit(False, error=f"红K持仓风控失败: {exc}")
        return 1
    emit(True, data=data)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
