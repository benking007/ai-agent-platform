#!/usr/bin/env python3
"""拉取日 K：tasksdk.kline，stdout 仅一行 JSON。"""

from __future__ import annotations

import argparse
import sys

from _common import add_common_args, emit, load_params, load_tasksdk, normalize_security


def main() -> int:
    parser = argparse.ArgumentParser(description="fetch kline via tasksdk")
    add_common_args(parser)
    args = parser.parse_args()
    params = load_params(args.param)
    symbol = str(params.get("symbol") or "000426.SZ")
    # 与 fetch_kline.json 的 maximum 一致；单条环境变量/内存都不该被 days 撑爆。
    days = max(1, min(int(params.get("days") or 60), 2000))
    print(
        f"fetch_kline task={args.task_id} date={args.date} symbol={symbol} dry={args.dry_run}",
        file=sys.stderr,
    )
    sdk = load_tasksdk()
    try:
        symbol, market = normalize_security(symbol, params.get("market"))
        rows = sdk.kline(symbol, market=market, days=days)
        if not isinstance(rows, list):
            rows = []
        emit(
            True,
            data={
                "symbol": symbol,
                "market": market,
                "kline": rows,
                "count": len(rows),
            },
        )
        return 0
    except Exception as exc:  # noqa: BLE001 - single-line script error protocol
        emit(False, error=str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
