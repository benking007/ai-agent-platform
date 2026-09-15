#!/usr/bin/env python3
"""产业链快照：行情 + 资讯（及可选 industry/fundamentals），stdout 仅一行 JSON。"""

from __future__ import annotations

import argparse
import sys

from _common import add_common_args, emit, load_params, load_tasksdk, normalize_security


def main() -> int:
    parser = argparse.ArgumentParser(description="fetch industry snapshot via tasksdk")
    add_common_args(parser)
    args = parser.parse_args()
    params = load_params(args.param)
    symbol = str(params.get("symbol") or "000426.SZ")
    print(
        f"fetch_industry task={args.task_id} date={args.date} symbol={symbol} dry={args.dry_run}",
        file=sys.stderr,
    )
    sdk = load_tasksdk()
    try:
        symbol, market = normalize_security(symbol, params.get("market"))
        data = {"symbol": symbol, "market": market}
        industry_fn = getattr(sdk, "industry", None)
        if callable(industry_fn):
            data["industry"] = industry_fn(symbol, market=market)
        data["quote"] = sdk.quote(symbol, market=market)
        if isinstance(data["quote"], dict):
            for key in ("last", "pct", "change_percent"):
                if key in data["quote"] and key not in data:
                    data[key] = data["quote"][key]
            if "last" in data["quote"]:
                data["last"] = data["quote"]["last"]
        news_fn = getattr(sdk, "news", None)
        if callable(news_fn):
            data["news"] = news_fn(page_size=10)
        funda_fn = getattr(sdk, "fundamentals", None)
        if callable(funda_fn):
            try:
                data["fundamentals"] = funda_fn(symbol, market=market)
            except Exception as exc:  # noqa: BLE001 - single-line script error protocol
                print(f"fundamentals skip: {exc}", file=sys.stderr)
        emit(True, data=data)
        return 0
    except Exception as exc:  # noqa: BLE001 - single-line script error protocol
        emit(False, error=str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
