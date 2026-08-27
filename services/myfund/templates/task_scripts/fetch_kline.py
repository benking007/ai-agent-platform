#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""拉取日 K：tasksdk.kline，stdout 仅一行 JSON。"""
from __future__ import annotations

import argparse
import sys

from _common import add_common_args, emit, load_params, load_tasksdk


def main() -> int:
    parser = argparse.ArgumentParser(description="fetch kline via tasksdk")
    add_common_args(parser)
    args = parser.parse_args()
    params = load_params(args.param)
    symbol = str(params.get("symbol") or "000426.SZ")
    market = str(params.get("market") or "A")
    days = int(params.get("days") or 60)
    print(
        f"fetch_kline task={args.task_id} date={args.date} symbol={symbol} dry={args.dry_run}",
        file=sys.stderr,
    )
    sdk = load_tasksdk()
    try:
        rows = sdk.kline(symbol, market=market, days=days)
        if not isinstance(rows, list):
            rows = []
        emit(True, data={"symbol": symbol, "market": market, "kline": rows, "count": len(rows)})
        return 0
    except Exception as exc:
        emit(False, error=str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
