#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""风格漂移：宣称行业/主题 vs 实际持仓。缺数据则 unable。"""
from __future__ import annotations

import argparse
import sys

from _common import add_common_args, emit, load_snapshot


def main() -> int:
    parser = argparse.ArgumentParser(description="compute fund style drift")
    add_common_args(parser)
    args = parser.parse_args()
    snapshot = load_snapshot()
    funds = [f for f in (snapshot.get("funds") or []) if isinstance(f, dict)]
    print(f"compute_style_drift task={args.task_id} date={args.date} n={len(funds)}", file=sys.stderr)
    try:
        from app.fund_lookthrough import style_drift
    except ImportError:
        from fund_lookthrough import style_drift  # type: ignore

    emit(True, data={"style_drift": style_drift(funds)})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
