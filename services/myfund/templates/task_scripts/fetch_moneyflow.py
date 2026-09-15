#!/usr/bin/env python3
"""拉取资金流：tasksdk.money_flow，stdout 仅一行 JSON。"""

from __future__ import annotations

import argparse
import sys

from _common import add_common_args, emit, load_params, load_tasksdk, normalize_security


def main() -> int:
    parser = argparse.ArgumentParser(description="fetch money flow via tasksdk")
    add_common_args(parser)
    args = parser.parse_args()
    params = load_params(args.param)
    symbol = str(params.get("symbol") or "000426.SZ")
    print(
        f"fetch_moneyflow task={args.task_id} date={args.date} symbol={symbol} dry={args.dry_run}",
        file=sys.stderr,
    )
    sdk = load_tasksdk()
    try:
        symbol, market = normalize_security(symbol, params.get("market"))
        fn = getattr(sdk, "money_flow", None) or getattr(sdk, "moneyflow", None)
        if fn is None:
            raise RuntimeError("tasksdk.money_flow 不可用")
        try:
            data = fn(symbol, market=market)
        except TypeError:
            data = fn(symbol)
        if not isinstance(data, dict):
            data = {"value": data, "symbol": symbol}
        emit(True, data=data)
        return 0
    except Exception as exc:  # noqa: BLE001 - single-line script error protocol
        emit(False, error=str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
