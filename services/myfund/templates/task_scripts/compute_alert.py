#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""估算预警：纯数值判定 + .alert_state.json 防抖状态机。"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timezone, timedelta

from _common import add_common_args, emit, load_params, load_snapshot

_CN = timezone(timedelta(hours=8))


def main() -> int:
    parser = argparse.ArgumentParser(description="compute fund estimate alert")
    add_common_args(parser)
    args = parser.parse_args()
    params = load_params(args.param)
    snapshot = load_snapshot()
    print(f"compute_alert task={args.task_id} date={args.date}", file=sys.stderr)
    try:
        from app.fund_lookthrough import (
            decide_alert,
            in_a_share_session,
            load_alert_state,
            port_weighted_estimate,
            save_alert_state,
        )
    except ImportError:
        from fund_lookthrough import (  # type: ignore
            decide_alert,
            in_a_share_session,
            load_alert_state,
            port_weighted_estimate,
            save_alert_state,
        )

    now = datetime.now(_CN)
    skip_session = bool(params.get("skip_session_check"))
    if not skip_session and not in_a_share_session(now):
        emit(True, data={"hit": False, "detail": "非交易时段，静默"})
        return 0

    funds = [f for f in (snapshot.get("funds") or []) if isinstance(f, dict)]
    weights = params.get("weights") if isinstance(params.get("weights"), list) else None
    port = port_weighted_estimate(funds, weights)
    port_th = float(params.get("port_threshold") or 1.5)
    fund_th = float(params.get("fund_threshold") or 2.0)
    cooldown = int(params.get("cooldown_minutes") or 120)

    port_pct = port.get("port_est_pct")
    triggers = []
    if port_pct is not None and abs(float(port_pct)) >= port_th:
        triggers.append(
            {
                "kind": "port",
                "name": "组合",
                "code": "",
                "est_change_pct": port_pct,
                "threshold": port_th,
            }
        )
    for fund in funds:
        pct = fund.get("est_change_pct")
        if pct is None:
            continue
        if abs(float(pct)) >= fund_th:
            triggers.append(
                {
                    "kind": "fund",
                    "name": fund.get("name") or "",
                    "code": fund.get("code") or "",
                    "est_change_pct": float(pct),
                    "threshold": fund_th,
                }
            )

    breached = bool(triggers)
    direction = None
    if breached:
        ref = float(port_pct) if port_pct is not None else float(triggers[0]["est_change_pct"])
        direction = "up" if ref >= 0 else "down"

    task_dir = os.environ.get("MYFUND_TASK_DIR") or ""
    state_path = os.path.join(task_dir, ".alert_state.json") if task_dir else ""
    state = load_alert_state(state_path) if state_path else {}
    should, new_state = decide_alert(now, direction, state, cooldown_minutes=cooldown)
    if state_path:
        save_alert_state(state_path, new_state)

    hit = bool(breached and should)
    detail = "未达阈值" if not breached else (
        "命中但冷却中" if not should else "估算预警触发"
    )
    emit(
        True,
        data={
            "hit": hit,
            "detail": detail,
            "direction": direction,
            "triggers": triggers if hit else [],
            "port_est_pct": port_pct,
            "port_threshold": port_th,
            "fund_threshold": fund_th,
            "port_estimate": port,
            "weight_mode": port.get("weight_mode") or "equal",
            "disclaimer": "净值估算仅供参考，实际涨跌幅以基金公司公布为准，不构成投资建议",
        },
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
