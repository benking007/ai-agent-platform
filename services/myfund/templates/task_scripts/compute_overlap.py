#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""穿仓重叠矩阵 + 共持个股。"""
from __future__ import annotations

import argparse
import sys

from _common import add_common_args, emit, load_params, load_snapshot


def main() -> int:
    parser = argparse.ArgumentParser(description="compute fund overlap matrix")
    add_common_args(parser)
    args = parser.parse_args()
    params = load_params(args.param)
    snapshot = load_snapshot()
    funds = [f for f in (snapshot.get("funds") or []) if isinstance(f, dict)]
    print(f"compute_overlap task={args.task_id} date={args.date} n={len(funds)}", file=sys.stderr)
    try:
        from app.fund_lookthrough import overlap_matrix, stock_exposure
    except ImportError:
        from fund_lookthrough import overlap_matrix, stock_exposure  # type: ignore

    weights = params.get("weights") if isinstance(params.get("weights"), list) else None
    matrix = overlap_matrix(funds)
    if len(funds) > 10:
        matrix = matrix[:45]
    shared = [s for s in stock_exposure(funds, weights) if int(s.get("fund_count") or 0) >= 2]
    emit(
        True,
        data={
            "overlap_matrix": matrix,
            "shared_stocks": shared[:40],
            "truncated": len(funds) > 10,
        },
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
