#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""对账并定点回补 A 股上市个股日频：mirror 有、主表没有的键。

默认只读。真正写入必须同时带上：

    python3 scripts/reconcile_a_share_daily_gap.py --dates 20260929,20260924 --apply --confirm BACKFILL_LISTED_EQUITY

比较的是上市个股键，宇宙与 ``a_share_listed_equity_sql`` 一致（沪深京、个股、
非隔离、非指数）。ETF、指数、港股和未映射代码记入 ``outside_universe``，不回补。

``--apply`` 只把 mirror-only 行交给 ``sync.canonical_sink.write_canonical_rows``。
不另写 INSERT，不推进 ``ALL`` 水位，不改 ``core_instruments``，也不删行。

收口：每个请求日、每个数据集的 ``mirror_only`` 为 0。``market_only`` 只报告。

缺口从哪来（代码里核对过，不是假设）：

- #49 之前，未映射代码会让 incremental 整日不写主表。#49 之后已映射行会写入，
  但 ``incremental_window`` 只从游标或主表 ``MAX(trade_date)`` 往前走，更早的
  日期不会自动重放。所以 2026-09-29 / 09-24 这类中间日缺口会留下。
- 进程内 incremental 原先是 cron ``1-5``。本仓库 APScheduler ``0`` 是周一，
  所以周二至周六才跑，周一主表几乎只靠 21:00 sink。``a_eod_bundle`` 保持关闭。
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import sys
from datetime import datetime
from typing import Any

_HERE = os.path.dirname(os.path.abspath(__file__))
_FINDATA_ROOT = os.path.dirname(_HERE)
if _FINDATA_ROOT not in sys.path:
    sys.path.insert(0, _FINDATA_ROOT)

from core.db import get_connection  # noqa: E402
from core.symbol_utils import a_share_listed_equity_sql  # noqa: E402
from sync.canonical_sink import write_canonical_rows  # noqa: E402


def _load_mirror_columns() -> tuple[list[str], list[str], list[str]]:
    """直接加载 ``_schema.py``，避开 ``data_mirror`` 包初始化。"""
    path = os.path.join(_FINDATA_ROOT, "data_mirror", "_schema.py")
    spec = importlib.util.spec_from_file_location("fin_data_mirror_schema_cols", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载 {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return (
        list(module.A_DAILY_COLS),
        list(module.A_DAILY_BASIC_COLS),
        list(module.ADJ_FACTOR_COLS),
    )


_A_DAILY_COLS, _A_DAILY_BASIC_COLS, _ADJ_FACTOR_COLS = _load_mirror_columns()

CONFIRM_TOKEN = "BACKFILL_LISTED_EQUITY"
SQL_PATH = os.path.join(_HERE, "reconcile_a_share_daily_gap.sql")
SAMPLE_CAP = 20

# 表名只来自这张白名单。调用方不能把任意字符串拼进 SQL。
DATASETS: dict[str, dict[str, Any]] = {
    "a_daily": {
        "mirror": "mirror_a_daily",
        "market": "market_daily_kline",
        "columns": _A_DAILY_COLS,
    },
    "a_daily_basic": {
        "mirror": "mirror_a_daily_basic",
        "market": "market_daily_basic",
        "columns": _A_DAILY_BASIC_COLS,
    },
    "adj_factor": {
        "mirror": "mirror_adj_factor",
        "market": "market_adj_factor",
        "columns": _ADJ_FACTOR_COLS,
    },
}


def parse_compact_date(token: str) -> str:
    """接受 YYYYMMDD 或 YYYY-MM-DD，返回 YYYYMMDD。非法日期直接拒绝。"""
    compact = (token or "").strip().replace("-", "")
    if len(compact) != 8 or not compact.isdigit():
        raise ValueError(f"非法日期: {token!r}")
    datetime.strptime(compact, "%Y%m%d")
    return compact


def to_iso(compact: str) -> str:
    return f"{compact[:4]}-{compact[4:6]}-{compact[6:]}"


def parse_dataset_list(raw: str) -> list[str]:
    names = [part.strip() for part in (raw or "").split(",") if part.strip()]
    if not names:
        raise ValueError("至少指定一个数据集")
    unknown = [name for name in names if name not in DATASETS]
    if unknown:
        raise ValueError(
            f"未知数据集: {', '.join(unknown)}；可选 {', '.join(DATASETS)}"
        )
    # 保持调用顺序，去掉重复。
    seen: set[str] = set()
    ordered: list[str] = []
    for name in names:
        if name not in seen:
            seen.add(name)
            ordered.append(name)
    return ordered


def _equity(alias: str = "i") -> str:
    return a_share_listed_equity_sql(alias)


def _spec(dataset: str) -> dict[str, Any]:
    if dataset not in DATASETS:
        raise ValueError(f"未知数据集: {dataset}")
    return DATASETS[dataset]


def mirror_equity_counts_sql(dataset: str) -> str:
    """上市个股里，mirror 与主表的 matched / mirror_only。"""
    spec = _spec(dataset)
    return (
        "SELECT COALESCE(SUM(CASE WHEN k.instrument_id IS NOT NULL THEN 1 ELSE 0 END), 0) "
        "AS matched_n,\n"
        "       COALESCE(SUM(CASE WHEN k.instrument_id IS NULL THEN 1 ELSE 0 END), 0) "
        "AS mirror_only_n\n"
        f"  FROM `{spec['mirror']}` m\n"
        "  INNER JOIN `core_instruments` i ON i.symbol = m.ts_code\n"
        f"  LEFT JOIN `{spec['market']}` k\n"
        "    ON k.instrument_id = i.id AND k.trade_date = ?\n"
        " WHERE m.trade_date = ?\n"
        f"   AND {_equity('i')}"
    )


def market_only_count_sql(dataset: str) -> str:
    spec = _spec(dataset)
    return (
        "SELECT COUNT(*) AS market_only_n\n"
        f"  FROM `{spec['market']}` k\n"
        "  INNER JOIN `core_instruments` i ON i.id = k.instrument_id\n"
        f"  LEFT JOIN `{spec['mirror']}` m\n"
        "    ON m.ts_code = i.symbol AND m.trade_date = ?\n"
        " WHERE k.trade_date = ?\n"
        f"   AND {_equity('i')}\n"
        "   AND m.ts_code IS NULL"
    )


def outside_universe_count_sql(dataset: str) -> str:
    """mirror 当日有、但对不上上市个股宇宙的行。不回补。"""
    spec = _spec(dataset)
    return (
        "SELECT COUNT(*) AS outside_n\n"
        f"  FROM `{spec['mirror']}` m\n"
        "  LEFT JOIN `core_instruments` i\n"
        f"    ON i.symbol = m.ts_code AND {_equity('i')}\n"
        " WHERE m.trade_date = ?\n"
        "   AND i.id IS NULL"
    )


def mirror_only_rows_sql(dataset: str) -> str:
    spec = _spec(dataset)
    cols = ", ".join(f"m.`{col}`" for col in spec["columns"])
    return (
        f"SELECT {cols}\n"
        f"  FROM `{spec['mirror']}` m\n"
        "  INNER JOIN `core_instruments` i ON i.symbol = m.ts_code\n"
        f"  LEFT JOIN `{spec['market']}` k\n"
        "    ON k.instrument_id = i.id AND k.trade_date = ?\n"
        " WHERE m.trade_date = ?\n"
        f"   AND {_equity('i')}\n"
        "   AND k.instrument_id IS NULL\n"
        " ORDER BY m.ts_code"
    )


def mirror_dates_sql(dataset: str) -> str:
    spec = _spec(dataset)
    return (
        "SELECT DISTINCT m.trade_date AS compact\n"
        f"  FROM `{spec['mirror']}` m\n"
        "  INNER JOIN `core_instruments` i ON i.symbol = m.ts_code\n"
        " WHERE m.trade_date >= ? AND m.trade_date <= ?\n"
        f"   AND {_equity('i')}"
    )


def market_dates_sql(dataset: str) -> str:
    spec = _spec(dataset)
    return (
        "SELECT DISTINCT k.trade_date AS iso\n"
        f"  FROM `{spec['market']}` k\n"
        "  INNER JOIN `core_instruments` i ON i.id = k.instrument_id\n"
        " WHERE k.trade_date >= ? AND k.trade_date <= ?\n"
        f"   AND {_equity('i')}"
    )


def documented_reconcile_sql() -> str:
    """给人工只读审阅的 SQL。内容与脚本的计数条件一致，不含写入。"""
    equity = _equity("i")
    blocks = []
    for name, spec in DATASETS.items():
        blocks.append(
            f"-- {name}: `{spec['mirror']}` ↔ `{spec['market']}`\n"
            "SELECT COALESCE(SUM(CASE WHEN k.instrument_id IS NOT NULL THEN 1 ELSE 0 END), 0) "
            "AS matched_n,\n"
            "       COALESCE(SUM(CASE WHEN k.instrument_id IS NULL THEN 1 ELSE 0 END), 0) "
            "AS mirror_only_n\n"
            f"  FROM `{spec['mirror']}` m\n"
            "  INNER JOIN `core_instruments` i ON i.symbol = m.ts_code\n"
            f"  LEFT JOIN `{spec['market']}` k\n"
            "    ON k.instrument_id = i.id AND k.trade_date = @d_iso\n"
            " WHERE m.trade_date = @d_compact\n"
            f"   AND {equity};\n"
            "\n"
            "SELECT COUNT(*) AS market_only_n\n"
            f"  FROM `{spec['market']}` k\n"
            "  INNER JOIN `core_instruments` i ON i.id = k.instrument_id\n"
            f"  LEFT JOIN `{spec['mirror']}` m\n"
            "    ON m.ts_code = i.symbol AND m.trade_date = @d_compact\n"
            " WHERE k.trade_date = @d_iso\n"
            f"   AND {equity}\n"
            "   AND m.ts_code IS NULL;\n"
            "\n"
            "SELECT COUNT(*) AS outside_n\n"
            f"  FROM `{spec['mirror']}` m\n"
            "  LEFT JOIN `core_instruments` i\n"
            f"    ON i.symbol = m.ts_code AND {equity}\n"
            " WHERE m.trade_date = @d_compact\n"
            "   AND i.id IS NULL;"
        )
    body = "\n\n".join(blocks)
    return (
        "-- 只读。不会随部署自动执行，也不要手写 INSERT 回补。\n"
        "-- 上市个股键差：mirror（ts_code + trade_date YYYYMMDD）对主表（instrument_id + DATE）。\n"
        "-- 宇宙与 core.symbol_utils.a_share_listed_equity_sql 一致。\n"
        "-- 收口：目标日 mirror_only_n = 0。market_only_n 只看，不挡收口。\n"
        "-- outside_n 是 ETF / 未映射 / 非个股，不回补。\n"
        "-- 写入只走脚本，复用 write_canonical_rows：\n"
        "--   python3 scripts/reconcile_a_share_daily_gap.py --dates 20260929,20260924\n"
        "--   python3 scripts/reconcile_a_share_daily_gap.py --dates 20260929,20260924 "
        "--apply --confirm BACKFILL_LISTED_EQUITY\n"
        "-- 默认数据集是 a_daily。basic / adj 加上 "
        "--datasets a_daily,a_daily_basic,adj_factor。\n"
        "-- 不推进 ALL 水位，不修改 core_instruments。\n"
        "\n"
        "SET @d_iso = '2026-09-29';\n"
        "SET @d_compact = '20260929';\n"
        "\n"
        f"{body}\n"
    )


def _cell(row: Any, key: str, index: int) -> Any:
    if isinstance(row, dict) or hasattr(row, "keys"):
        return row[key]
    return row[index]


def _int_cell(row: Any, key: str, index: int) -> int:
    value = _cell(row, key, index)
    return int(value or 0)


def _one(conn: Any, sql: str, params: tuple) -> Any:
    cur = conn.execute(sql, params)
    return cur.fetchone()


def _iso_from_db(value: Any) -> str:
    if hasattr(value, "strftime"):
        return value.strftime("%Y-%m-%d")
    return to_iso(parse_compact_date(str(value)[:10]))


def discover_dates(conn: Any, datasets: list[str], start: str, end: str) -> list[str]:
    """区间内 mirror 或主表出现过的上市个股交易日，升序、去重。"""
    found: set[str] = set()
    start_iso, end_iso = to_iso(start), to_iso(end)
    for dataset in datasets:
        cur = conn.execute(mirror_dates_sql(dataset), (start, end))
        for row in cur.fetchall():
            found.add(parse_compact_date(str(_cell(row, "compact", 0))))
        cur = conn.execute(market_dates_sql(dataset), (start_iso, end_iso))
        for row in cur.fetchall():
            found.add(parse_compact_date(_iso_from_db(_cell(row, "iso", 0))))
    return sorted(found)


def count_day(conn: Any, dataset: str, compact: str, *, sample_limit: int = SAMPLE_CAP) -> dict[str, Any]:
    iso = to_iso(compact)
    matched_row = _one(conn, mirror_equity_counts_sql(dataset), (iso, compact))
    market_row = _one(conn, market_only_count_sql(dataset), (compact, iso))
    outside_row = _one(conn, outside_universe_count_sql(dataset), (compact,))
    matched = _int_cell(matched_row, "matched_n", 0)
    mirror_only = _int_cell(matched_row, "mirror_only_n", 1)
    report = {
        "dataset": dataset,
        "trade_date": iso,
        "compact": compact,
        "matched": matched,
        "mirror_only": mirror_only,
        "market_only": _int_cell(market_row, "market_only_n", 0),
        "outside_universe": _int_cell(outside_row, "outside_n", 0),
        "closed": mirror_only == 0,
        "samples": [],
    }
    if mirror_only and sample_limit > 0:
        cur = conn.execute(mirror_only_rows_sql(dataset), (iso, compact))
        cols = _spec(dataset)["columns"]
        samples = []
        for row in cur.fetchall():
            samples.append(str(_cell(row, cols[0], 0)))
            if len(samples) >= sample_limit:
                break
        report["samples"] = samples
    return report


def load_mirror_only_rows(conn: Any, dataset: str, compact: str) -> list[dict[str, Any]]:
    cols = _spec(dataset)["columns"]
    cur = conn.execute(mirror_only_rows_sql(dataset), (to_iso(compact), compact))
    rows = []
    for row in cur.fetchall():
        rows.append({col: _cell(row, col, index) for index, col in enumerate(cols)})
    return rows


def sink_mirror_only_rows(conn: Any, dataset: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """只走现有 canonical sink。调用方负责提交。不推进水位。"""
    if not rows:
        return {"status": "ok", "written": 0, "skipped": 0, "error": None}
    result = write_canonical_rows(
        dataset,
        rows,
        conn=conn,
        mirror_table=_spec(dataset)["mirror"],
        lineage_source="tushare",
    )
    return {
        "status": result.status,
        "written": int(result.written),
        "skipped": int(result.skipped),
        "error": result.error,
    }


def reconcile(
    conn: Any,
    datasets: list[str],
    dates: list[str],
    *,
    apply: bool,
    sample_limit: int = SAMPLE_CAP,
) -> dict[str, Any]:
    """先计数。``apply`` 时只回补 mirror-only，然后再数一次。"""
    before = [
        count_day(conn, dataset, compact, sample_limit=sample_limit)
        for dataset in datasets
        for compact in dates
    ]
    sinks: list[dict[str, Any]] = []
    if apply:
        for report in before:
            if report["mirror_only"] <= 0:
                continue
            rows = load_mirror_only_rows(conn, report["dataset"], report["compact"])
            outcome = sink_mirror_only_rows(conn, report["dataset"], rows)
            conn.commit()
            sinks.append(
                {
                    "dataset": report["dataset"],
                    "trade_date": report["trade_date"],
                    "attempted": len(rows),
                    **outcome,
                }
            )
        after = [
            count_day(conn, dataset, compact, sample_limit=sample_limit)
            for dataset in datasets
            for compact in dates
        ]
    else:
        try:
            conn.rollback()
        except Exception:
            pass
        after = before
    mirror_only = sum(item["mirror_only"] for item in after)
    sink_bad = any(item["status"] != "ok" for item in sinks)
    return {
        "apply": apply,
        "dates": [to_iso(item) for item in dates],
        "datasets": datasets,
        "before": before,
        "after": after,
        "sinks": sinks,
        "mirror_only": mirror_only,
        "closed": mirror_only == 0 and not sink_bad,
        "watermark_advanced": False,
    }


def _print_report(summary: dict[str, Any]) -> None:
    label = "after" if summary["apply"] else "before"
    for item in summary[label]:
        print(
            f"{item['dataset']} {item['trade_date']} "
            f"matched={item['matched']} mirror_only={item['mirror_only']} "
            f"market_only={item['market_only']} outside_universe={item['outside_universe']} "
            f"closed={1 if item['closed'] else 0}"
        )
        if item["samples"]:
            print("  mirror_only_sample=" + ",".join(item["samples"]))
    for item in summary["sinks"]:
        print(
            f"sink {item['dataset']} {item['trade_date']} "
            f"attempted={item['attempted']} written={item['written']} "
            f"skipped={item['skipped']} status={item['status']}"
        )
    print(
        f"summary apply={summary['apply']} closed={1 if summary['closed'] else 0} "
        f"mirror_only={summary['mirror_only']} watermark_advanced=0"
    )
    if not summary["apply"]:
        print(
            "dry-run：未写入。确认后执行 "
            "python3 scripts/reconcile_a_share_daily_gap.py "
            "--dates YYYYMMDD --apply --confirm BACKFILL_LISTED_EQUITY"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="只读对账 A 股上市个股日频键差；--apply 才把 mirror-only 行写入主表"
    )
    parser.add_argument(
        "--dates",
        default="",
        help="逗号分隔的交易日，YYYYMMDD 或 YYYY-MM-DD",
    )
    parser.add_argument("--start", default="", help="区间起，含当日")
    parser.add_argument("--end", default="", help="区间止，含当日")
    parser.add_argument(
        "--datasets",
        default="a_daily",
        help="逗号分隔：a_daily,a_daily_basic,adj_factor。默认只对 market_daily_kline",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="回补 mirror-only 行。必须同时传入 --confirm BACKFILL_LISTED_EQUITY",
    )
    parser.add_argument("--confirm", default="", help="确认口令")
    parser.add_argument(
        "--sample-limit",
        type=int,
        default=SAMPLE_CAP,
        help="每个缺口日最多打印多少个 ts_code",
    )
    args = parser.parse_args(argv)
    if args.apply and args.confirm != CONFIRM_TOKEN:
        print(
            "拒绝写入：需要同时传入 --apply --confirm BACKFILL_LISTED_EQUITY",
            file=sys.stderr,
        )
        print("不加 --apply 只会预览，不会改库。", file=sys.stderr)
        return 2
    try:
        datasets = parse_dataset_list(args.datasets)
        explicit = [
            parse_compact_date(part)
            for part in args.dates.split(",")
            if part.strip()
        ]
        start = parse_compact_date(args.start) if args.start else ""
        end = parse_compact_date(args.end) if args.end else ""
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if explicit and (start or end):
        print("日期列表和 --start/--end 只能用一种", file=sys.stderr)
        return 2
    if not explicit and not (start and end):
        print("需要 --dates，或同时给出 --start 和 --end", file=sys.stderr)
        return 2
    if start and end and start > end:
        print("start 必须 <= end", file=sys.stderr)
        return 2
    sample_limit = max(0, min(int(args.sample_limit), 200))

    conn = get_connection()
    try:
        dates = explicit or discover_dates(conn, datasets, start, end)
        if not dates:
            print(
                f"summary apply={args.apply} closed=1 mirror_only=0 "
                "watermark_advanced=0"
            )
            print("区间内没有上市个股日频键。")
            if not args.apply:
                try:
                    conn.rollback()
                except Exception:
                    pass
            return 0
        summary = reconcile(
            conn,
            datasets,
            dates,
            apply=args.apply,
            sample_limit=sample_limit,
        )
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        conn.close()
    _print_report(summary)
    if args.apply and not summary["closed"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
