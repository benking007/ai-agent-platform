#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""多标的行情 + 资讯：供定时研报，stdout 仅一行 JSON。"""
from __future__ import annotations

import argparse
import sys

from _common import add_common_args, emit, load_params, load_tasksdk


def _symbols(params: dict) -> list[str]:
    raw = params.get("symbols")
    out: list[str] = []
    if isinstance(raw, list):
        out = [str(s).strip() for s in raw if str(s).strip()]
    elif isinstance(raw, str) and raw.strip():
        out = [p.strip() for p in raw.split(",") if p.strip()]
    symbol = str(params.get("symbol") or "").strip()
    if symbol and symbol not in out:
        out.insert(0, symbol)
    return out or ["000426.SZ"]


def main() -> int:
    parser = argparse.ArgumentParser(description="fetch multi quotes via tasksdk")
    add_common_args(parser)
    args = parser.parse_args()
    params = load_params(args.param)
    symbols = _symbols(params)
    market = str(params.get("market") or "A")
    print(
        f"fetch_multi task={args.task_id} date={args.date} n={len(symbols)} dry={args.dry_run}",
        file=sys.stderr,
    )
    sdk = load_tasksdk()
    try:
        quotes = []
        errors = []
        for symbol in symbols:
            try:
                item = sdk.quote(symbol, market=market)
                if not isinstance(item, dict):
                    item = {"value": item, "symbol": symbol}
                item.setdefault("symbol", symbol)
                quotes.append(item)
            except Exception as exc:
                errors.append({"symbol": symbol, "error": str(exc)})
        news = {}
        news_fn = getattr(sdk, "news", None)
        if callable(news_fn):
            try:
                news = news_fn(page_size=20)
            except Exception as exc:
                print(f"news skip: {exc}", file=sys.stderr)
        if not quotes and errors:
            emit(False, error=str(errors[0].get("error") or "fetch_multi 失败"))
            return 1
        first = quotes[0] if quotes else {}
        data = {
            "quotes": quotes,
            "news": news,
            "errors": errors,
            "symbol": first.get("symbol") or symbols[0],
            "last": first.get("last"),
        }
        emit(True, data=data)
        return 0
    except Exception as exc:
        emit(False, error=str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
