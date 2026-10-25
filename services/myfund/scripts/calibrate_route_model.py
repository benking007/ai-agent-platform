#!/usr/bin/env python3
"""从 accepted route_example 计算温度 / 可靠性，并可选写入 route_model_release。

不训练新模型，也不引入额外 ML 依赖。样本少于 MIN_CALIBRATION_SAMPLES（默认 30）
时默认不写 release；``--force`` 可写下 gated 记录供管线联调。

用法（在 services/myfund 下）:

    .venv/bin/python scripts/calibrate_route_model.py
    .venv/bin/python scripts/calibrate_route_model.py --force --activate
    .venv/bin/python scripts/calibrate_route_model.py --export /tmp/route_train.jsonl
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.mybot_route_calibrate import (  # noqa: E402
    MIN_CALIBRATION_SAMPLES,
    calibrate_and_release,
    compute_calibration_metrics,
    export_route_train_set,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--min-samples",
        type=int,
        default=MIN_CALIBRATION_SAMPLES,
        help=f"min scored accepted examples (default {MIN_CALIBRATION_SAMPLES})",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="persist a gated release even when sample volume is too small",
    )
    parser.add_argument(
        "--activate",
        action="store_true",
        help="mark the new release active (ignored when gated unless --force)",
    )
    parser.add_argument(
        "--mark-used",
        action="store_true",
        help="set accepted examples to used_in_train after a non-gated release",
    )
    parser.add_argument(
        "--export",
        metavar="PATH",
        help="write the accepted train set as JSONL and exit without persisting",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print metrics only; do not write route_model_release",
    )
    args = parser.parse_args()

    if args.export:
        rows = export_route_train_set()
        path = Path(args.export)
        path.write_text(
            "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
            encoding="utf-8",
        )
        print(json.dumps({"exported": len(rows), "path": str(path)}, ensure_ascii=False))
        return 0

    if args.dry_run:
        metrics = compute_calibration_metrics(min_samples=args.min_samples)
        print(json.dumps(metrics, ensure_ascii=False, indent=2))
        return 0

    result = calibrate_and_release(
        min_samples=args.min_samples,
        force=args.force,
        activate=args.activate,
        mark_used=args.mark_used,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") or result.get("gated") else 1


if __name__ == "__main__":
    raise SystemExit(main())
