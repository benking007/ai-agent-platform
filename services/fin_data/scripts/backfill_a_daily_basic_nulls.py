#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 2026-10-08 起 A 股 market_daily_basic 的空列从 Tushare daily_basic 补回。

默认只读，打印开市日和个股空值计数，不打上游、不写库。真正写入必须同时带上：

    python3 scripts/backfill_a_daily_basic_nulls.py
    python3 scripts/backfill_a_daily_basic_nulls.py --apply --confirm BACKFILL_A_DAILY_BASIC_NULLS

窗口默认是 20261008 到不晚于今天（Asia/Shanghai）的最近开市日，日期来自
``core_trade_calendar``（market=SH）。每个开市日调用一次 Tushare
``daily_basic(trade_date=)``，经 canonical sink 写入 ``market_daily_basic``。

不读 ``mirror_a_daily_basic``。那张表在这段窗口里是稀疏的，不能当全市场来源。
不写 mirror，不推进水位，不打开 ``a_eod_bundle``，不改任何读开关。
"""
from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime
from typing import Any, Callable
from zoneinfo import ZoneInfo

from core.db_connection import execute_schema, get_connection
from core.symbol_utils import a_share_listed_equity_sql
from sync.canonical_sink import SHADOW_WRITE_AUDIT_DDL, write_canonical_rows

CONFIRM_TOKEN = "BACKFILL_A_DAILY_BASIC_NULLS"
DEFAULT_START = "20261008"
MAX_SPAN_DAYS = 120
# Tushare daily_basic 单次上限。打满就停，避免把截断日写进主表。
TRUNCATION_ROW_CAP = 6000
# 与 data_mirror A_DAILY_BASIC_COLS 相同的 Tushare 字段合同。只用来投影上游行，
# 不查询 mirror 表。
DAILY_BASIC_FIELDS = (
    "ts_code",
    "trade_date",
    "close",
    "turnover_rate",
    "turnover_rate_f",
    "volume_ratio",
    "pe",
    "pe_ttm",
    "pb",
    "ps",
    "ps_ttm",
    "dv_ratio",
    "dv_ttm",
    "total_share",
    "float_share",
    "free_share",
    "total_mv",
    "circ_mv",
)
NULL_COLUMNS = ("close", "ps_ttm", "turnover_rate_f", "source")
FetchDailyBasic = Callable[[str], list[dict[str, Any]]]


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


def shanghai_today() -> str:
    return datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d")


def _cell(row: Any, key: str, index: int) -> Any:
    if isinstance(row, dict) or hasattr(row, "keys"):
        return row[key]
    return row[index]


def _compact_from_db(value: Any) -> str:
    if hasattr(value, "strftime"):
        return value.strftime("%Y%m%d")
    return parse_compact_date(str(value)[:10])


def _int(value: Any) -> int:
    if value is None:
        return 0
    return int(value)


def list_open_dates(conn: Any, start_iso: str, end_iso: str) -> list[str]:
    """沪市开市日。主日历为空时才看旧 tushare_trade_cal，不用自然日凑。"""
    rows = conn.execute(
        "SELECT trade_date FROM `core_trade_calendar` "
        "WHERE market=%s AND is_trade_day=1 "
        "AND trade_date BETWEEN %s AND %s ORDER BY trade_date ASC",
        ("SH", start_iso, end_iso),
    ).fetchall()
    if not rows:
        try:
            rows = conn.execute(
                "SELECT cal_date AS trade_date FROM tushare_trade_cal "
                "WHERE is_open=1 AND cal_date BETWEEN %s AND %s "
                "ORDER BY cal_date ASC",
                (start_iso, end_iso),
            ).fetchall()
        except Exception as exc:  # noqa: BLE001 - 旧表不存在就当没有日历
            message = str(exc).lower()
            if "no such table" in message or "doesn't exist" in message or "does not exist" in message:
                rows = []
            else:
                raise
    seen: set[str] = set()
    dates: list[str] = []
    for row in rows:
        compact = _compact_from_db(_cell(row, "trade_date", 0))
        if compact not in seen:
            seen.add(compact)
            dates.append(compact)
    return dates


def resolve_open_dates(
    conn: Any,
    *,
    start: str = "",
    end: str = "",
    asof: str = "",
) -> dict[str, Any]:
    """默认 20261008 .. 最近开市日。早于缺口日、或跨度超过 120 天，直接拒绝。"""
    start_compact = parse_compact_date(start) if start else DEFAULT_START
    asof_compact = parse_compact_date(asof) if asof else shanghai_today()
    if start_compact < DEFAULT_START:
        raise ValueError(
            f"start {start_compact} 早于 {DEFAULT_START}；本脚本只补国庆后的空列，不做全历史"
        )
    if end:
        end_compact = parse_compact_date(end)
        if end_compact > asof_compact:
            raise ValueError(f"end {end_compact} 晚于 asof {asof_compact}")
    else:
        end_compact = asof_compact
    if start_compact > end_compact:
        raise ValueError("start 必须 <= end")
    days = span_days(start_compact, end_compact)
    if days > MAX_SPAN_DAYS:
        raise ValueError(f"日期跨度 {days} 天，超过 {MAX_SPAN_DAYS} 天")
    dates = list_open_dates(conn, to_iso(start_compact), to_iso(end_compact))
    if not dates:
        raise ValueError(
            f"{to_iso(start_compact)}..{to_iso(end_compact)} 没有开市日；"
            "请确认 core_trade_calendar"
        )
    return {
        "start": dates[0],
        "end": dates[-1],
        "dates": dates,
        "span_days": span_days(dates[0], dates[-1]),
        "asof": asof_compact,
    }


def survey(conn: Any, dates: list[str]) -> dict[str, Any]:
    """数上市个股在窗口里的空 close / ps_ttm / turnover_rate_f / source。"""
    if not dates:
        raise ValueError("没有开市日")
    equity = a_share_listed_equity_sql("i")
    rows = conn.execute(
        "SELECT b.trade_date AS trade_date, COUNT(*) AS equity_rows, "
        "SUM(CASE WHEN b.`close` IS NULL THEN 1 ELSE 0 END) AS close_null, "
        "SUM(CASE WHEN b.ps_ttm IS NULL THEN 1 ELSE 0 END) AS ps_ttm_null, "
        "SUM(CASE WHEN b.turnover_rate_f IS NULL THEN 1 ELSE 0 END) AS turnover_rate_f_null, "
        "SUM(CASE WHEN b.`source` IS NULL THEN 1 ELSE 0 END) AS source_null "
        "FROM `market_daily_basic` b "
        "INNER JOIN `core_instruments` i ON i.id = b.instrument_id "
        "WHERE b.trade_date >= %s AND b.trade_date <= %s "
        f"AND {equity} "
        "GROUP BY b.trade_date",
        (to_iso(dates[0]), to_iso(dates[-1])),
    ).fetchall()
    by_compact: dict[str, dict[str, int]] = {}
    for row in rows:
        compact = _compact_from_db(_cell(row, "trade_date", 0))
        by_compact[compact] = {
            "equity_rows": _int(_cell(row, "equity_rows", 1)),
            "close_null": _int(_cell(row, "close_null", 2)),
            "ps_ttm_null": _int(_cell(row, "ps_ttm_null", 3)),
            "turnover_rate_f_null": _int(_cell(row, "turnover_rate_f_null", 4)),
            "source_null": _int(_cell(row, "source_null", 5)),
        }
    by_date = []
    totals = {name: 0 for name in ("equity_rows", *NULL_COLUMNS)}
    for compact in dates:
        item = by_compact.get(
            compact,
            {
                "equity_rows": 0,
                "close_null": 0,
                "ps_ttm_null": 0,
                "turnover_rate_f_null": 0,
                "source_null": 0,
            },
        )
        by_date.append({"trade_date": to_iso(compact), "compact": compact, **item})
        totals["equity_rows"] += item["equity_rows"]
        for name in NULL_COLUMNS:
            totals[name] += item[f"{name}_null"]
    return {
        "trade_date_count": len(dates),
        "equity_rows": totals["equity_rows"],
        "nulls": {name: totals[name] for name in NULL_COLUMNS},
        "by_date": by_date,
        "source": "tushare.daily_basic",
        "mirror_used": False,
    }


def project_daily_basic(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    projected = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        projected.append({name: row.get(name) for name in DAILY_BASIC_FIELDS})
    return projected


def fetch_tushare_daily_basic(trade_date: str) -> list[dict[str, Any]]:
    """全市场单日。不经过 mirror，也不读请求路径上的 canonical 写入开关。"""
    from clients.tushare_client_pool import call as tushare_call
    from jobs.handlers import df_to_records

    frame = tushare_call("daily_basic", ttl=0, trade_date=trade_date)
    records = df_to_records(frame)
    return [row for row in records if isinstance(row, dict)]


def apply_trade_dates(
    conn: Any,
    dates: list[str],
    fetch: FetchDailyBasic,
    *,
    sleep_s: float = 0.0,
) -> dict[str, Any]:
    """按开市日 upsert。空响应或疑似 6000 行截断时停，不写该日。"""
    # 在当前连接上补审计表。不要走 ensure_canonical_sink_schema：它会关掉传入的连接。
    execute_schema(conn, SHADOW_WRITE_AUDIT_DDL)
    days = []
    written = 0
    skipped = 0
    received = 0
    stopped = None
    for index, compact in enumerate(dates):
        raw_rows = fetch(compact)
        rows = project_daily_basic(raw_rows)
        received += len(rows)
        if not rows:
            stopped = {"trade_date": to_iso(compact), "reason": "empty"}
            break
        if len(rows) >= TRUNCATION_ROW_CAP:
            stopped = {
                "trade_date": to_iso(compact),
                "reason": "truncated",
                "received": len(rows),
            }
            break
        result = write_canonical_rows(
            "a_daily_basic",
            rows,
            conn=conn,
            lineage_source="tushare",
            quality_status="UNVERIFIED",
        )
        # sink 自己吞掉了异常。失败时保存点已回滚，提交审计后停止。
        conn.commit()
        day = {
            "trade_date": to_iso(compact),
            "received": len(rows),
            "written": result.written,
            "skipped": result.skipped,
            "status": result.status,
        }
        days.append(day)
        written += result.written
        skipped += result.skipped
        if result.status == "failed" or result.written == 0:
            stopped = {
                "trade_date": to_iso(compact),
                "reason": result.status,
                "error": result.error,
            }
            break
        if sleep_s > 0 and index + 1 < len(dates):
            time.sleep(sleep_s)
    return {
        "days": days,
        "received": received,
        "written": written,
        "skipped": skipped,
        "stopped": stopped,
        "mirror_used": False,
        "watermark_advanced": False,
    }


def _print_survey(report: dict[str, Any], *, apply: bool) -> None:
    nulls = report["nulls"]
    print(
        f"summary mode={'apply' if apply else 'dry-run'} "
        f"open_days={report['trade_date_count']} "
        f"equity_rows={report['equity_rows']} "
        f"close_null={nulls['close']} ps_ttm_null={nulls['ps_ttm']} "
        f"turnover_rate_f_null={nulls['turnover_rate_f']} "
        f"source_null={nulls['source']} "
        f"upstream={report['source']} mirror_used=0"
    )
    for item in report["by_date"]:
        print(
            f"date {item['trade_date']} equity_rows={item['equity_rows']} "
            f"close_null={item['close_null']} ps_ttm_null={item['ps_ttm_null']} "
            f"turnover_rate_f_null={item['turnover_rate_f_null']} "
            f"source_null={item['source_null']}"
        )


def _print_apply(result: dict[str, Any]) -> None:
    for day in result["days"]:
        print(
            f"upsert {day['trade_date']} received={day['received']} "
            f"written={day['written']} skipped={day['skipped']} status={day['status']}"
        )
    stopped = result["stopped"]
    if stopped:
        print(
            "stopped "
            f"trade_date={stopped.get('trade_date')} reason={stopped.get('reason')} "
            f"error={stopped.get('error') or ''}"
        )
    print(
        f"apply received={result['received']} written={result['written']} "
        f"skipped={result['skipped']} mirror_used=0 watermark_advanced=0"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="只读预览 2026-10-08 起 daily_basic 空列；--apply 才从 Tushare 写入主表"
    )
    parser.add_argument("--start", default="", help="YYYYMMDD，含当日。缺省 20261008")
    parser.add_argument("--end", default="", help="YYYYMMDD，含当日。缺省为最近开市日")
    parser.add_argument("--asof", default="", help="覆盖“今天”，YYYYMMDD。测试用")
    parser.add_argument("--sleep", type=float, default=0.3, help="每个开市日写入后的间隔秒数")
    parser.add_argument(
        "--apply",
        action="store_true",
        help=f"从 Tushare daily_basic 写入 market_daily_basic。必须同时 --confirm {CONFIRM_TOKEN}",
    )
    parser.add_argument("--confirm", default="", help="确认口令")
    args = parser.parse_args(argv)
    if args.apply and args.confirm != CONFIRM_TOKEN:
        print(
            f"拒绝写入：需要同时传入 --apply --confirm {CONFIRM_TOKEN}",
            file=sys.stderr,
        )
        print("不加 --apply 只会预览，不会打 Tushare，也不会改库。", file=sys.stderr)
        return 2
    conn = get_connection()
    try:
        try:
            window = resolve_open_dates(conn, start=args.start, end=args.end, asof=args.asof)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        before = survey(conn, window["dates"])
        _print_survey(before, apply=False)
        if not args.apply:
            print(
                "dry-run：未写入。确认后执行 "
                "python3 scripts/backfill_a_daily_basic_nulls.py "
                "--apply --confirm BACKFILL_A_DAILY_BASIC_NULLS"
            )
            return 0
        result = apply_trade_dates(
            conn,
            window["dates"],
            fetch_tushare_daily_basic,
            sleep_s=args.sleep,
        )
        _print_apply(result)
        after = survey(conn, window["dates"])
        _print_survey(after, apply=True)
        if result["stopped"]:
            return 1
        return 0
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
