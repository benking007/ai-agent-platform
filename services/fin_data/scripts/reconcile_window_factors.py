#!/usr/bin/env python3
"""对账窗口因子：基准 values 与重算结果逐股逐因子比较。

macd_golden_cross_days 必须完全相等；其余 5 个允许 1e-12 相对误差。
缺失（None/null）位置必须一致。
"""

from __future__ import annotations

import argparse
import gzip
import json
import math
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from factors.window_factors import WINDOW_FACTOR_KEYS

MACD_KEY = "macd_golden_cross_days"
DEFAULT_REL = 1e-12


def _load_values(path: Path) -> dict[str, Any]:
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict):
        raise TypeError(f"values 根节点必须是对象：{path}")
    items = payload.get("items") or {}
    if not isinstance(items, dict):
        raise TypeError(f"values.items 必须是对象：{path}")
    return payload


def _is_missing(value: Any) -> bool:
    if value is None:
        return True
    return isinstance(value, float) and not math.isfinite(value)


def _rel_err(left: float, right: float) -> float:
    denom = max(abs(left), abs(right), 1e-18)
    return abs(left - right) / denom


def reconcile_items(
    baseline_items: dict[str, Any],
    actual_items: dict[str, Any],
    *,
    rel: float = DEFAULT_REL,
) -> dict[str, Any]:
    base_codes = set(baseline_items)
    act_codes = set(actual_items)
    only_base = sorted(base_codes - act_codes)
    only_act = sorted(act_codes - base_codes)
    common = sorted(base_codes & act_codes)

    macd_mismatch: list[dict[str, Any]] = []
    rel_mismatch: list[dict[str, Any]] = []
    missing_mismatch: list[dict[str, Any]] = []
    compared = 0
    missing_agree = 0
    macd_equal = 0
    rel_ok = 0

    for code in common:
        base_row = baseline_items[code]
        act_row = actual_items[code]
        if not isinstance(base_row, dict) or not isinstance(act_row, dict):
            missing_mismatch.append(
                {"ts_code": code, "factor": "*", "reason": "row_not_object"}
            )
            continue
        for key in WINDOW_FACTOR_KEYS:
            compared += 1
            left = base_row.get(key)
            right = act_row.get(key)
            left_miss = _is_missing(left)
            right_miss = _is_missing(right)
            if left_miss or right_miss:
                if left_miss and right_miss:
                    missing_agree += 1
                else:
                    missing_mismatch.append(
                        {
                            "ts_code": code,
                            "factor": key,
                            "baseline": left,
                            "actual": right,
                        }
                    )
                continue
            left_f = float(left)
            right_f = float(right)
            if key == MACD_KEY:
                if left_f == right_f:
                    macd_equal += 1
                else:
                    macd_mismatch.append(
                        {
                            "ts_code": code,
                            "factor": key,
                            "baseline": left_f,
                            "actual": right_f,
                        }
                    )
                continue
            err = _rel_err(left_f, right_f)
            if err <= rel:
                rel_ok += 1
            else:
                rel_mismatch.append(
                    {
                        "ts_code": code,
                        "factor": key,
                        "baseline": left_f,
                        "actual": right_f,
                        "rel_err": err,
                    }
                )

    ok = (
        not only_base
        and not only_act
        and not macd_mismatch
        and not rel_mismatch
        and not missing_mismatch
    )
    return {
        "ok": ok,
        "rel_tol": rel,
        "baseline_rows": len(baseline_items),
        "actual_rows": len(actual_items),
        "common_rows": len(common),
        "only_baseline": only_base[:20],
        "only_actual": only_act[:20],
        "only_baseline_count": len(only_base),
        "only_actual_count": len(only_act),
        "compared_cells": compared,
        "macd_equal": macd_equal,
        "macd_mismatch_count": len(macd_mismatch),
        "macd_mismatch_samples": macd_mismatch[:10],
        "rel_ok": rel_ok,
        "rel_mismatch_count": len(rel_mismatch),
        "rel_mismatch_samples": rel_mismatch[:10],
        "missing_agree": missing_agree,
        "missing_mismatch_count": len(missing_mismatch),
        "missing_mismatch_samples": missing_mismatch[:10],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="对账窗口因子 values")
    parser.add_argument("--baseline", required=True, help="基准 values json.gz")
    parser.add_argument("--actual", required=True, help="重算 values json.gz")
    parser.add_argument("--rel", type=float, default=DEFAULT_REL, help="相对误差上限")
    args = parser.parse_args(argv)
    baseline = _load_values(Path(args.baseline))
    actual = _load_values(Path(args.actual))
    report = reconcile_items(
        baseline.get("items") or {},
        actual.get("items") or {},
        rel=args.rel,
    )
    report["baseline_path"] = str(Path(args.baseline))
    report["actual_path"] = str(Path(args.actual))
    report["baseline_date"] = baseline.get("date")
    report["actual_date"] = actual.get("date")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
