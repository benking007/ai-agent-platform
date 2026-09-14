#!/usr/bin/env python3
"""预热窗口类因子：按 --date 补齐瘦 bar 并落盘当日 6 因子。

同一脚本换 --date 即可回填历史日；不写死今天。本机不要跑真实 320 日 --bootstrap。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from factors.window_factors import algo_version
from factors.window_pipeline import (
    DEFAULT_LOOKBACK,
    WarmWindowError,
    warm_window_factors,
)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="预热窗口因子（瘦 bar + 6 因子落盘）")
    parser.add_argument(
        "--date",
        required=True,
        help="目标交易日 YYYYMMDD（回填换日期即可，不得省略）",
    )
    parser.add_argument(
        "--lookback",
        type=int,
        default=DEFAULT_LOOKBACK,
        help=f"回看开市日数，含目标日，默认 {DEFAULT_LOOKBACK}",
    )
    parser.add_argument(
        "--bootstrap",
        action="store_true",
        help="允许首次/缺口一次性补齐整个 lookback 窗口的瘦 bar",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="覆盖已有瘦 bar 与结果文件",
    )
    parser.add_argument(
        "--root",
        default=None,
        help="落盘根目录，默认 FIN_DATA_WINDOW_DIR 或 services/fin_data/data/window_factors",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    started = time.monotonic()
    try:
        payload = warm_window_factors(
            trade_date=args.date,
            lookback=args.lookback,
            bootstrap=args.bootstrap,
            force=args.force,
            root=args.root,
        )
    except WarmWindowError as exc:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        failure = {
            "ok": False,
            "error": exc.code,
            "message": exc.message,
            "date": args.date,
            "algo_version": algo_version,
            "lookback": args.lookback,
            "row_count": exc.payload.get("row_count", 0),
            "missing_count": exc.payload.get("missing_count", 0),
            "upstream_calls": exc.payload.get("upstream_calls", 0),
            "elapsed_ms": elapsed_ms,
            **{
                key: value
                for key, value in exc.payload.items()
                if key
                not in {
                    "row_count",
                    "missing_count",
                    "upstream_calls",
                }
            },
        }
        print(json.dumps(failure, ensure_ascii=False), file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 — CLI 顶层要结构化失败
        elapsed_ms = int((time.monotonic() - started) * 1000)
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": "warm_failed",
                    "message": str(exc),
                    "date": args.date,
                    "algo_version": algo_version,
                    "lookback": args.lookback,
                    "row_count": 0,
                    "missing_count": 0,
                    "upstream_calls": 0,
                    "elapsed_ms": elapsed_ms,
                },
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 1
    print(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
