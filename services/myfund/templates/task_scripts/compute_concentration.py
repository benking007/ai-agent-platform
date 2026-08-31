#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""穿仓集中度：单基金 top10 + 组合 HHI + CR5。"""
from __future__ import annotations

import argparse
import sys

from _common import add_common_args, emit, load_params, load_snapshot


def main() -> int:
    parser = argparse.ArgumentParser(description="compute fund concentration")
    add_common_args(parser)
    args = parser.parse_args()
    params = load_params(args.param)
    snapshot = load_snapshot()
    funds = [f for f in (snapshot.get("funds") or []) if isinstance(f, dict)]
    print(f"compute_concentration task={args.task_id} date={args.date} n={len(funds)}", file=sys.stderr)
    try:
        from app.fund_lookthrough import concentration
    except ImportError:
        from fund_lookthrough import concentration  # type: ignore

    weights = params.get("weights") if isinstance(params.get("weights"), list) else None
    conc = concentration(funds, weights)
    emit(
        True,
        data={
            "concentration": conc.get("funds") or [],
            "port_hhi": conc.get("port_hhi"),
            "cr5": conc.get("cr5"),
            "cr10": conc.get("cr10"),
            "industry_count": conc.get("industry_count"),
        },
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
