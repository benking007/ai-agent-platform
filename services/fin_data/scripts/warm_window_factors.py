#!/usr/bin/env python3
"""预热窗口类因子：单日补齐瘦 bar 并落盘 6 因子，或一次性区间回填。

``--force`` 只重算 values，不影响已有瘦 bar。
``--bootstrap`` 才允许在 bar 大面积缺失时自动全量拉取。
区间模式：``--backfill-from`` + ``--backfill-to``，同一进程内 bar 只加载一次。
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
from factors.run_record import (
    compact_date,
    finish_factor_run,
    is_a_share_trading_day,
    start_factor_run,
)
from factors.window_pipeline import (
    DEFAULT_LOOKBACK,
    WarmWindowError,
    backfill_window_factors,
    load_listed_a_share_codes,
    warm_window_factors,
)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="预热窗口因子（瘦 bar + 6 因子落盘）")
    parser.add_argument(
        "--date",
        default=None,
        help="单日目标交易日 YYYYMMDD（与 --backfill-from/--backfill-to 互斥）",
    )
    parser.add_argument(
        "--backfill-from",
        dest="backfill_from",
        default=None,
        help="区间回填起始日 YYYYMMDD（含；需同时给 --backfill-to）",
    )
    parser.add_argument(
        "--backfill-to",
        dest="backfill_to",
        default=None,
        help="区间回填结束日 YYYYMMDD（含；需同时给 --backfill-from）",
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
        help="忽略已有 values，重算当日/区间因子值；不影响已有瘦 bar",
    )
    parser.add_argument(
        "--refresh-basis",
        dest="refresh_basis",
        action="store_true",
        help="重拉尚未按不复权价×复权因子落盘的瘦 bar（旧 qfq 文件）",
    )
    parser.add_argument(
        "--min-bar-rows",
        dest="min_bar_rows",
        type=int,
        default=None,
        help="瘦 bar 行数下限；默认 FIN_DATA_WINDOW_MIN_BAR_ROWS 或 4000。低于阈值拒绝写入",
    )
    parser.add_argument(
        "--root",
        default=None,
        help="落盘根目录，默认 FIN_DATA_WINDOW_DIR 或 services/fin_data/data/window_factors",
    )
    return parser


def _progress(event: dict) -> None:
    print(json.dumps(event, ensure_ascii=False), file=sys.stderr, flush=True)


def _failure_payload(
    *,
    code: str,
    message: str,
    args: argparse.Namespace,
    elapsed_ms: int,
    extra: dict | None = None,
) -> dict:
    date_label = args.date
    if not date_label and args.backfill_from and args.backfill_to:
        date_label = f"{args.backfill_from}-{args.backfill_to}"
    payload = extra or {}
    return {
        "ok": False,
        "error": code,
        "message": message,
        "date": date_label,
        "algo_version": algo_version,
        "lookback": args.lookback,
        "row_count": payload.get("row_count", 0),
        "missing_count": payload.get("missing_count", 0),
        "upstream_calls": payload.get("upstream_calls", 0),
        "elapsed_ms": elapsed_ms,
        **{
            key: value
            for key, value in payload.items()
            if key
            not in {
                "row_count",
                "missing_count",
                "upstream_calls",
            }
        },
    }


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    started = time.monotonic()
    has_date = bool(args.date)
    has_from = bool(args.backfill_from)
    has_to = bool(args.backfill_to)
    run_id: int | None = None
    try:
        if has_date and (has_from or has_to):
            raise WarmWindowError(
                "invalid_parameters",
                "--date 与 --backfill-from/--backfill-to 不能同时使用",
            )
        if has_from != has_to:
            raise WarmWindowError(
                "invalid_parameters",
                "区间回填必须同时提供 --backfill-from 与 --backfill-to",
            )
        if not has_date and not has_from:
            raise WarmWindowError(
                "invalid_parameters",
                "必须提供 --date，或同时提供 --backfill-from 与 --backfill-to",
            )
        run_label = args.date or f"{args.backfill_from}-{args.backfill_to}"
        if not has_from and is_a_share_trading_day(args.date) is False:
            run_id = start_factor_run("window_factors", compact_date(args.date))
            finish_factor_run(run_id, "skipped", row_count=0)
            print(
                json.dumps(
                    {
                        "ok": True,
                        "status": "skipped",
                        "reason": "not_a_trading_day",
                        "date": compact_date(args.date),
                    },
                    ensure_ascii=False,
                )
            )
            return 0
        run_id = start_factor_run("window_factors", compact_date(run_label) or run_label)
        listed_codes = load_listed_a_share_codes()
        if has_from:
            payload = backfill_window_factors(
                start_date=args.backfill_from,
                end_date=args.backfill_to,
                lookback=args.lookback,
                bootstrap=args.bootstrap,
                force=args.force,
                root=args.root,
                progress_fn=_progress,
                listed_codes=listed_codes,
                min_bar_rows=args.min_bar_rows,
                refresh_basis=args.refresh_basis,
            )
        else:
            payload = warm_window_factors(
                trade_date=args.date,
                lookback=args.lookback,
                bootstrap=args.bootstrap,
                force=args.force,
                root=args.root,
                listed_codes=listed_codes,
                min_bar_rows=args.min_bar_rows,
                refresh_basis=args.refresh_basis,
            )
    except WarmWindowError as exc:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        if exc.code == "not_a_trading_day" and not has_from:
            finish_factor_run(run_id, "skipped", error=exc.message)
            print(
                json.dumps(
                    {
                        "ok": True,
                        "status": "skipped",
                        "reason": "not_a_trading_day",
                        "date": args.date,
                    },
                    ensure_ascii=False,
                )
            )
            return 0
        finish_factor_run(run_id, "failed", error=exc.message)
        print(
            json.dumps(
                _failure_payload(
                    code=exc.code,
                    message=exc.message,
                    args=args,
                    elapsed_ms=elapsed_ms,
                    extra=exc.payload,
                ),
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 1
    except Exception as exc:  # noqa: BLE001 — CLI 顶层要结构化失败
        elapsed_ms = int((time.monotonic() - started) * 1000)
        finish_factor_run(run_id, "failed", error=str(exc))
        print(
            json.dumps(
                _failure_payload(
                    code="warm_failed",
                    message=str(exc),
                    args=args,
                    elapsed_ms=elapsed_ms,
                ),
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 1
    finish_factor_run(
        run_id,
        "success",
        row_count=payload.get("row_count"),
        coverage=payload.get("coverage"),
        gap_count=int(payload.get("missing_count") or 0),
    )
    print(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
