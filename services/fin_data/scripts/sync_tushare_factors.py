#!/usr/bin/env python3
"""幂等同步 Tushare 202+ 因子全量目录到本地 JSON。

用法（在 services/fin_data 下）：
  ./.venv/bin/python3 scripts/sync_tushare_factors.py
  ./.venv/bin/python3 scripts/sync_tushare_factors.py --output /tmp/catalog.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter

_HERE = os.path.dirname(os.path.abspath(__file__))
_FINDATA_ROOT = os.path.dirname(_HERE)
if _FINDATA_ROOT not in sys.path:
    sys.path.insert(0, _FINDATA_ROOT)

from factors.service import (
    FACTOR_CATALOG_PATH,
    FactorCatalog,
    FactorError,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="同步 Tushare 量化因子目录")
    parser.add_argument(
        "--output",
        default=str(FACTOR_CATALOG_PATH),
        help="目录 JSON 输出路径",
    )
    args = parser.parse_args(argv)
    try:
        snapshot = FactorCatalog(args.output).refresh()
    except FactorError as exc:
        print(
            json.dumps(
                {"ok": False, "code": exc.code, "message": exc.message},
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 1
    types = Counter(item["factor_type"] for item in snapshot.items)
    print(
        json.dumps(
            {
                "ok": True,
                "output": os.path.abspath(args.output),
                "as_of": snapshot.synced_at,
                "count": len(snapshot.items),
                "factor_types": dict(sorted(types.items())),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
