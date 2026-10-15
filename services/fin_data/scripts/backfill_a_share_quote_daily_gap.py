#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""定点回补少数 A 股日线：mirror 有、market_daily_kline 没有的上市个股行。

默认只读。真正写入必须同时带上：

    python3 scripts/backfill_a_share_quote_daily_gap.py
    python3 scripts/backfill_a_share_quote_daily_gap.py --apply --confirm BACKFILL_QUOTE_DAILY_GAP

默认范围是只读核对里仍缺的 7 只新上市代码、20260904..20260915。
不扫全历史。``--apply`` 只把这些键交给 ``write_canonical_rows``（upsert）。
不删除行，不改 mirror，不推进水位，不打开 ``a_eod_bundle``，不改调度。

``canonical_only`` 是旧 ``mirror_a_daily`` 的空洞（2026-05 前后每日只有几十到一百多行，
2026-10-08 之后 mirror cron 按设计停写）。主表多出来的行留着，不回补进 mirror，也不删除。
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import sys
from collections import Counter
from datetime import datetime
from typing import Any

_HERE = os.path.dirname(os.path.abspath(__file__))
_FINDATA_ROOT = os.path.dirname(_HERE)
if _FINDATA_ROOT not in sys.path:
    sys.path.insert(0, _FINDATA_ROOT)

from core.db import get_connection  # noqa: E402
from core.symbol_utils import a_share_listed_equity_sql  # noqa: E402
from sync.canonical_sink import write_canonical_rows  # noqa: E402

CONFIRM_TOKEN = "BACKFILL_QUOTE_DAILY_GAP"
MAX_SYMBOLS = 20
MAX_SPAN_DAYS = 31
_SYMBOL_RE_TEXT = r"^\d{6}\.(SH|SZ|BJ)$"

DEFAULT_SYMBOLS = (
    "920289.BJ",
    "603448.SH",
    "920269.BJ",
    "301699.SZ",
    "920268.BJ",
    "301689.SZ",
    "688801.SH",
)
DEFAULT_START = "20260904"
DEFAULT_END = "20260915"


def _load_daily_columns() -> list[str]:
    path = os.path.join(_FINDATA_ROOT, "data_mirror", "_schema.py")
    spec = importlib.util.spec_from_file_location("fin_data_quote_gap_schema", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载 {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return list(module.A_DAILY_COLS)


_A_DAILY_COLS = _load_daily_columns()


def parse_compact_date(token: str) -> str:
    compact = (token or "").strip().replace("-", "")
    if len(compact) != 8 or not compact.isdigit():
        raise ValueError(f"非法日期: {token!r}")
    datetime.strptime(compact, "%Y%m%d")
    return compact


def to_iso(compact: str) -> str:
    return f"{compact[:4]}-{compact[4:6]}-{compact[6:]}"


def span_days(start: str, end: str) -> int:
    start_dt = datetime.strptime(start, "%Y%m%d")
    end_dt = datetime.strptime(end, "%Y%m%d")
    return (end_dt - start_dt).days + 1


def parse_symbols(raw: str) -> list[str]:
    import re

    pattern = re.compile(_SYMBOL_RE_TEXT)
    parts = [part.strip().upper() for part in (raw or "").split(",") if part.strip()]
    bad = [part for part in parts if pattern.fullmatch(part) is None]
    if bad:
        raise ValueError(f"非法代码: {', '.join(bad)}；只接受 6 位数字加 .SH/.SZ/.BJ")
    seen: set[str] = set()
    ordered: list[str] = []
    for part in parts:
        if part not in seen:
            seen.add(part)
            ordered.append(part)
    return ordered


def resolve_scope(symbols: str, start: str, end: str) -> dict[str, Any]:
    """缺省时用那 7 只代码和 20260904..20260915。超出 20 只或 31 天直接拒绝。"""
    chosen = parse_symbols(symbols) if symbols else list(DEFAULT_SYMBOLS)
    start_compact = parse_compact_date(start) if start else DEFAULT_START
    end_compact = parse_compact_date(end) if end else DEFAULT_END
    if not chosen:
        raise ValueError("至少指定一个代码")
    if len(chosen) > MAX_SYMBOLS:
        raise ValueError(f"代码超过 {MAX_SYMBOLS} 只，本脚本不做全历史回补")
    if start_compact > end_compact:
        raise ValueError("start 必须 <= end")
    days = span_days(start_compact, end_compact)
    if days > MAX_SPAN_DAYS:
        raise ValueError(f"日期跨度 {days} 天，超过 {MAX_SPAN_DAYS} 天，本脚本不做全历史回补")
    return {"symbols": chosen, "start": start_compact, "end": end_compact, "span_days": days}


def _equity(alias: str = "i") -> str:
    return a_share_listed_equity_sql(alias)


def _placeholders(n: int) -> str:
    return ",".join(["?"] * n)


def _cell(row: Any, key: str, index: int) -> Any:
    if isinstance(row, dict) or hasattr(row, "keys"):
        return row[key]
    return row[index]


def _compact_from_db(value: Any) -> str:
    if hasattr(value, "strftime"):
        return value.strftime("%Y%m%d")
    return parse_compact_date(str(value)[:10])


def _fetch(conn: Any, sql: str, params: tuple) -> list[Any]:
    return list(conn.execute(sql, params).fetchall())


def load_mirror_rows(conn: Any, symbols: list[str], start: str, end: str) -> list[dict[str, Any]]:
    cols = ", ".join(f"m.`{col}`" for col in _A_DAILY_COLS)
    sql = (
        f"SELECT {cols}\n"
        "  FROM `mirror_a_daily` m\n"
        "  INNER JOIN `core_instruments` i ON i.symbol = m.ts_code\n"
        f" WHERE m.ts_code IN ({_placeholders(len(symbols))})\n"
        "   AND m.trade_date >= ? AND m.trade_date <= ?\n"
        f"   AND {_equity('i')}\n"
        " ORDER BY m.trade_date, m.ts_code"
    )
    rows = []
    for raw in _fetch(conn, sql, tuple([*symbols, start, end])):
        rows.append({col: _cell(raw, col, index) for index, col in enumerate(_A_DAILY_COLS)})
    return rows


def load_market_keys(conn: Any, symbols: list[str], start: str, end: str) -> set[tuple[str, str]]:
    sql = (
        "SELECT i.symbol AS ts_code, k.trade_date AS trade_date\n"
        "  FROM `market_daily_kline` k\n"
        "  INNER JOIN `core_instruments` i ON i.id = k.instrument_id\n"
        f" WHERE i.symbol IN ({_placeholders(len(symbols))})\n"
        "   AND k.trade_date >= ? AND k.trade_date <= ?\n"
        f"   AND {_equity('i')}"
    )
    keys: set[tuple[str, str]] = set()
    for raw in _fetch(conn, sql, tuple([*symbols, to_iso(start), to_iso(end)])):
        symbol = str(_cell(raw, "ts_code", 0))
        keys.add((symbol, _compact_from_db(_cell(raw, "trade_date", 1))))
    return keys


def count_outside(conn: Any, symbols: list[str], start: str, end: str) -> int:
    sql = (
        "SELECT COUNT(*) AS outside_n\n"
        "  FROM `mirror_a_daily` m\n"
        "  LEFT JOIN `core_instruments` i\n"
        f"    ON i.symbol = m.ts_code AND {_equity('i')}\n"
        f" WHERE m.ts_code IN ({_placeholders(len(symbols))})\n"
        "   AND m.trade_date >= ? AND m.trade_date <= ?\n"
        "   AND i.id IS NULL"
    )
    row = conn.execute(sql, tuple([*symbols, start, end])).fetchone()
    value = _cell(row, "outside_n", 0) if row is not None else 0
    return int(value or 0)


def _groups(pairs: list[tuple[str, str]]) -> list[dict[str, Any]]:
    counts = Counter(pairs)
    return [
        {"trade_date": to_iso(compact), "compact": compact, "ts_code": symbol, "rows": counts[(compact, symbol)]}
        for compact, symbol in sorted(counts)
    ]


def survey(conn: Any, symbols: list[str], start: str, end: str) -> dict[str, Any]:
    mirror_rows = load_mirror_rows(conn, symbols, start, end)
    market_keys = load_market_keys(conn, symbols, start, end)
    mirror_keys = {
        (str(row["ts_code"]), _compact_from_db(row["trade_date"])) for row in mirror_rows
    }
    missing = [
        row for row in mirror_rows
        if (str(row["ts_code"]), _compact_from_db(row["trade_date"])) not in market_keys
    ]
    missing_pairs = [
        (_compact_from_db(row["trade_date"]), str(row["ts_code"])) for row in missing
    ]
    canonical_pairs = [
        (compact, symbol) for symbol, compact in sorted(market_keys - mirror_keys)
    ]
    return {
        "missing_rows": missing,
        "missing_groups": _groups(missing_pairs),
        "missing": len(missing),
        "canonical_only_groups": _groups(canonical_pairs),
        "canonical_only": len(canonical_pairs),
        "outside_universe": count_outside(conn, symbols, start, end),
    }


def verification_sql(symbols: list[str], start: str, end: str) -> str:
    quoted = ", ".join(f"'{symbol}'" for symbol in symbols)
    return (
        "SELECT m.ts_code, COUNT(*) AS missing_rows\n"
        "FROM mirror_a_daily m\n"
        "INNER JOIN core_instruments i ON i.symbol = m.ts_code\n"
        "LEFT JOIN market_daily_kline k\n"
        "  ON k.instrument_id = i.id\n"
        " AND k.trade_date = STR_TO_DATE(m.trade_date, '%Y%m%d')\n"
        f"WHERE m.ts_code IN ({quoted})\n"
        f"  AND m.trade_date BETWEEN '{start}' AND '{end}'\n"
        "  AND k.instrument_id IS NULL\n"
        "GROUP BY m.ts_code;"
    )


def backfill(
    conn: Any,
    symbols: list[str],
    start: str,
    end: str,
    *,
    apply: bool,
) -> dict[str, Any]:
    before = survey(conn, symbols, start, end)
    written = 0
    skipped = 0
    status = "dry-run"
    error = None
    if apply:
        rows = before["missing_rows"]
        if rows:
            result = write_canonical_rows(
                "a_daily",
                rows,
                conn=conn,
                mirror_table="mirror_a_daily",
                lineage_source="tushare",
            )
            conn.commit()
            written = int(result.written)
            skipped = int(result.skipped)
            status = result.status
            error = result.error
        else:
            status = "ok"
        after = survey(conn, symbols, start, end)
    else:
        try:
            conn.rollback()
        except Exception:
            pass
        after = before
        status = "dry-run"
    sink_bad = apply and status != "ok"
    return {
        "apply": apply,
        "symbols": symbols,
        "start": start,
        "end": end,
        "before": _public_survey(before),
        "after": _public_survey(after),
        "written": written,
        "skipped": skipped,
        "sink_status": status,
        "sink_error": error,
        "missing": after["missing"],
        "canonical_only": after["canonical_only"],
        "outside_universe": after["outside_universe"],
        "closed": after["missing"] == 0 and not sink_bad,
        "watermark_advanced": False,
        "verification_sql": verification_sql(symbols, start, end),
    }


def _public_survey(report: dict[str, Any]) -> dict[str, Any]:
    return {
        "missing": report["missing"],
        "missing_groups": report["missing_groups"],
        "canonical_only": report["canonical_only"],
        "canonical_only_groups": report["canonical_only_groups"],
        "outside_universe": report["outside_universe"],
    }


def _print_report(summary: dict[str, Any]) -> None:
    label = "after" if summary["apply"] else "before"
    report = summary[label]
    for item in report["missing_groups"]:
        print(f"missing {item['trade_date']} {item['ts_code']} rows={item['rows']}")
    if not report["missing_groups"]:
        print("missing none")
    for item in report["canonical_only_groups"]:
        print(
            f"canonical_only {item['trade_date']} {item['ts_code']} rows={item['rows']} "
            "action=none"
        )
    print(
        "canonical_only 是旧 mirror_a_daily 的空洞，不是要删的主表行。"
        "不回补进 mirror，也不删除。"
    )
    print(
        f"summary apply={1 if summary['apply'] else 0} "
        f"missing={summary['missing']} canonical_only={summary['canonical_only']} "
        f"outside_universe={summary['outside_universe']} "
        f"written={summary['written']} skipped={summary['skipped']} "
        f"sink_status={summary['sink_status']} "
        f"closed={1 if summary['closed'] else 0} watermark_advanced=0"
    )
    if summary["sink_error"]:
        print(f"sink_error={summary['sink_error']}")
    print("verification_sql 期望回补后 0 行：")
    print(summary["verification_sql"])
    if not summary["apply"]:
        print(
            "dry-run：未写入。确认后执行 "
            "python3 scripts/backfill_a_share_quote_daily_gap.py "
            "--apply --confirm BACKFILL_QUOTE_DAILY_GAP"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="只读预览少数 A 股日线缺口；--apply 才 upsert 到 market_daily_kline"
    )
    parser.add_argument("--symbols", default="", help="逗号分隔。缺省为已核对的 7 只新上市代码")
    parser.add_argument("--start", default="", help="YYYYMMDD，含当日。缺省 20260904")
    parser.add_argument("--end", default="", help="YYYYMMDD，含当日。缺省 20260915")
    parser.add_argument(
        "--apply",
        action="store_true",
        help=f"upsert mirror 有、主表没有的上市个股行。必须同时 --confirm {CONFIRM_TOKEN}",
    )
    parser.add_argument("--confirm", default="", help="确认口令")
    args = parser.parse_args(argv)
    if args.apply and args.confirm != CONFIRM_TOKEN:
        print(
            f"拒绝写入：需要同时传入 --apply --confirm {CONFIRM_TOKEN}",
            file=sys.stderr,
        )
        print("不加 --apply 只会预览，不会改库。", file=sys.stderr)
        return 2
    try:
        scope = resolve_scope(args.symbols, args.start, args.end)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    conn = get_connection()
    try:
        summary = backfill(
            conn,
            scope["symbols"],
            scope["start"],
            scope["end"],
            apply=args.apply,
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
