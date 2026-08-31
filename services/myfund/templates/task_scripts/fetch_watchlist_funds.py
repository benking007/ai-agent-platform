#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""读取 params.user_id 对应的自选基金列表。stdout 单行 JSON。"""
from __future__ import annotations

import argparse
import sys

from _common import add_common_args, emit, load_params


def main() -> int:
    parser = argparse.ArgumentParser(description="fetch watchlist funds")
    add_common_args(parser)
    args = parser.parse_args()
    params = load_params(args.param)
    user_id = params.get("user_id")
    print(
        f"fetch_watchlist_funds task={args.task_id} date={args.date} user={user_id} dry={args.dry_run}",
        file=sys.stderr,
    )
    if args.dry_run:
        emit(True, data={"funds": [], "dry_run": True})
        return 0
    try:
        from app.fund_lookthrough import list_user_funds
    except ImportError:
        from fund_lookthrough import list_user_funds  # type: ignore

    funds = list_user_funds(user_id)
    emit(True, data={"funds": funds, "count": len(funds)})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
