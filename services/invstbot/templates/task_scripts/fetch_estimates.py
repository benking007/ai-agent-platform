#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""拉取自选基金净值估算。stdout 单行 JSON。"""
from __future__ import annotations

import argparse
import sys

from _common import add_common_args, emit, load_params, load_snapshot


def main() -> int:
    parser = argparse.ArgumentParser(description="fetch fund estimates")
    add_common_args(parser)
    args = parser.parse_args()
    params = load_params(args.param)
    snapshot = load_snapshot()
    print(
        f"fetch_estimates task={args.task_id} date={args.date} dry={args.dry_run}",
        file=sys.stderr,
    )
    try:
        from app.fund_lookthrough import estimate_sync, list_user_funds
    except ImportError:
        from fund_lookthrough import estimate_sync, list_user_funds  # type: ignore

    funds = snapshot.get("funds") if isinstance(snapshot.get("funds"), list) else []
    if not funds:
        funds = list_user_funds(params.get("user_id"))
    if args.dry_run:
        emit(True, data={"funds": funds, "dry_run": True})
        return 0
    profiles = []
    for item in funds:
        if isinstance(item, dict):
            code = str(item.get("code") or "")
            name = str(item.get("name") or "")
        else:
            code, name = str(item), ""
        if not code:
            continue
        est = estimate_sync(code)
        est.setdefault("code", code)
        if name and not est.get("name"):
            est["name"] = name
        profiles.append(est)
    emit(True, data={"funds": profiles, "count": len(profiles)})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
