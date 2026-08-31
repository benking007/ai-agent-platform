#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""穿透个股 + 行业代理指数盘前行情。stdout 单行 JSON。"""
from __future__ import annotations

import argparse
import sys

from _common import add_common_args, emit, load_params, load_snapshot, load_tasksdk


def _symbols_from_funds(funds: list) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for fund in funds:
        if not isinstance(fund, dict):
            continue
        for row in (fund.get("top10") or fund.get("holdings") or []):
            if not isinstance(row, dict):
                continue
            sym = row.get("symbol")
            if not sym:
                try:
                    from app.fund_estimate import to_stock_symbol

                    sym = to_stock_symbol(str(row.get("asset_code") or ""))
                except Exception:
                    sym = None
            if sym and sym not in seen:
                seen.add(sym)
                out.append(sym)
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description="fetch lookthrough market quotes")
    add_common_args(parser)
    args = parser.parse_args()
    params = load_params(args.param)
    snapshot = load_snapshot()
    funds = snapshot.get("funds") if isinstance(snapshot.get("funds"), list) else []
    symbols = _symbols_from_funds(funds)
    print(
        f"fetch_market_quotes task={args.task_id} date={args.date} n={len(symbols)}",
        file=sys.stderr,
    )
    sdk = load_tasksdk()
    quotes = []
    errors = []
    for symbol in symbols[:80]:
        try:
            item = sdk.quote(symbol, market="A")
            if isinstance(item, dict):
                item.setdefault("symbol", symbol)
                quotes.append(item)
        except Exception as exc:  # noqa: BLE001
            errors.append({"symbol": symbol, "error": str(exc)})

    industry_daily = []
    try:
        from app.fund_lookthrough import sw_index_map

        proxies = sw_index_map()
    except Exception:
        proxies = {}
    for industry, proxy in proxies.items():
        try:
            item = sdk.quote(proxy, market="A")
            if isinstance(item, dict):
                industry_daily.append(
                    {
                        "industry": industry,
                        "symbol": proxy,
                        "change_pct": item.get("change_percent") or item.get("pct"),
                        "last": item.get("last"),
                        "prev_close": item.get("prev_close"),
                    }
                )
        except Exception as exc:  # noqa: BLE001
            print(f"industry quote skip {industry}: {exc}", file=sys.stderr)

    emit(
        True,
        data={
            "quotes": quotes,
            "industry_daily": industry_daily,
            "errors": errors,
            "symbol": quotes[0]["symbol"] if quotes else params.get("symbol"),
        },
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
