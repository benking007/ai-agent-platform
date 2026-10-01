#!/usr/bin/env python3
"""ETF 基础信息与日线行情本地化采集。

表结构由 ``migrations/`` 中的 SQL 管理，本脚本只负责调用 Tushare 和
写入已存在的表，不会在运行时执行 DDL。

用法（在 ``services/fin_data`` 下）：

    python3 crawl/crawl_etf.py --backfill  # 最近 1 年全市场
    python3 crawl/crawl_etf.py              # 按本地最新交易日做增量

默认增量同时刷新 ETF basic，把沪深京 ETF 身份 upsert 进
``core_instruments``（不降级缺席行，不把跟踪指数折进主表），并从
``etf_daily`` 的最新 ``trade_date`` 的下一天开始补到北京时间当天。
脚本可安全重复执行。``--no-apply-master`` 只写卫星表。
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import time
from collections.abc import Iterable
from datetime import date, datetime, timedelta, timezone
from typing import Any

try:  # 支持 ``python crawl/crawl_etf.py`` 与 ``import crawl.crawl_etf`` 两种方式
    import _repo_root  # type: ignore
except ModuleNotFoundError:  # pragma: no cover - 仅包导入路径需要
    from . import _repo_root  # type: ignore  # noqa: F401

from core.db import get_connection
from routes.tushare.routes_util import call as _tushare_call
from routes.tushare.routes_util import df_to_records as _df_to_records

LOGGER = logging.getLogger("crawl_etf")
BEIJING_TZ = timezone(timedelta(hours=8))
UPSERT_BATCH_SIZE = 500

ETF_BASIC_COLUMNS = (
    "ts_code",
    "name",
    "track_index",
    "fund_type",
    "list_date",
    "delist_date",
    "unit",
    "status",
    "cached_at",
)
ETF_DAILY_COLUMNS = (
    "ts_code",
    "trade_date",
    "open",
    "high",
    "low",
    "close",
    "pre_close",
    "change",
    "pct_chg",
    "vol",
    "amount",
    "cached_at",
)


def _now_cached_at() -> str:
    return datetime.now(BEIJING_TZ).strftime("%Y-%m-%d %H:%M:%S")


def _scalar(value: Any) -> Any:
    """Convert common pandas/numpy scalar wrappers to DB-friendly values."""
    if value is None:
        return None
    if type(value).__name__ in {"NAType", "NaTType"}:
        return None
    item = getattr(value, "item", None)
    if callable(item):
        try:
            value = item()
        except (TypeError, ValueError):
            pass
    if isinstance(value, float) and math.isnan(value):
        return None
    return value


def _text(value: Any) -> str | None:
    value = _scalar(value)
    if value is None:
        return None
    result = str(value).strip()
    return result or None


def _pick(row: dict[str, Any], *names: str) -> Any:
    for name in names:
        value = _scalar(row.get(name))
        if value is not None and value != "":
            return value
    return None


def _date_text(value: Any) -> str | None:
    value = _scalar(value)
    if value is None or value == "":
        return None
    if isinstance(value, (datetime, date)):
        return value.strftime("%Y%m%d")
    text = str(value).strip()
    digits = "".join(ch for ch in text if ch.isdigit())
    if len(digits) >= 8:
        return digits[:8]
    return text or None


def _records(items: Any) -> list[dict[str, Any]]:
    rows = _df_to_records(items)
    return [row for row in rows if isinstance(row, dict)]


def _normalize_etf_basic(row: dict[str, Any], cached_at: str) -> dict[str, Any] | None:
    ts_code = _text(row.get("ts_code"))
    if not ts_code:
        return None
    return {
        "ts_code": ts_code,
        "name": _text(_pick(row, "name", "extname", "csname", "cname", "etf_name")),
        "track_index": _text(_pick(row, "track_index", "index_code")),
        "fund_type": _text(row.get("fund_type")),
        "list_date": _date_text(row.get("list_date")),
        "delist_date": _date_text(row.get("delist_date")),
        "unit": _scalar(_pick(row, "unit", "trade_unit")),
        "status": _text(_pick(row, "status", "list_status")),
        "cached_at": cached_at,
    }


def _normalize_etf_daily(row: dict[str, Any], cached_at: str) -> dict[str, Any] | None:
    ts_code = _text(row.get("ts_code"))
    trade_date = _date_text(row.get("trade_date"))
    if not ts_code or not trade_date:
        return None
    return {
        "ts_code": ts_code,
        "trade_date": trade_date,
        "open": _scalar(row.get("open")),
        "high": _scalar(row.get("high")),
        "low": _scalar(row.get("low")),
        "close": _scalar(row.get("close")),
        "pre_close": _scalar(row.get("pre_close")),
        "change": _scalar(row.get("change")),
        "pct_chg": _scalar(row.get("pct_chg")),
        "vol": _scalar(row.get("vol")),
        "amount": _scalar(row.get("amount")),
        "cached_at": cached_at,
    }


def _upsert(
    table: str,
    columns: tuple[str, ...],
    key_columns: tuple[str, ...],
    rows: Iterable[dict[str, Any]],
    db_path: str | None = None,
) -> int:
    values = list(rows)
    if not values:
        return 0

    placeholders = ", ".join(["%s"] * len(columns))
    column_sql = ", ".join(columns)
    key_sql = ", ".join(key_columns)
    update_sql = ", ".join(
        f"{column}=excluded.{column}" for column in columns if column not in key_columns
    )
    sql = (
        f"INSERT INTO {table} ({column_sql}) VALUES ({placeholders}) "
        f"ON CONFLICT ({key_sql}) DO UPDATE SET {update_sql}"
    )

    conn = get_connection(db_path)
    try:
        cursor = conn.cursor()
        for start in range(0, len(values), UPSERT_BATCH_SIZE):
            chunk = values[start : start + UPSERT_BATCH_SIZE]
            cursor.executemany(
                sql, [tuple(row[column] for column in columns) for row in chunk]
            )
            conn.commit()
        return len(values)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def persist_etf_basic(items: Any, db_path: str | None = None) -> int:
    """幂等写入 ETF basic，返回有效 upsert 行数。"""
    cached_at = _now_cached_at()
    rows = (
        row
        for item in _records(items)
        if (row := _normalize_etf_basic(item, cached_at)) is not None
    )
    return _upsert("etf_basic", ETF_BASIC_COLUMNS, ("ts_code",), rows, db_path)


def persist_etf_daily(items: Any, db_path: str | None = None) -> int:
    """幂等写入 ETF 日线，按 (ts_code, trade_date) 覆盖更新。"""
    cached_at = _now_cached_at()
    rows = [
        row
        for item in _records(items)
        if (row := _normalize_etf_daily(item, cached_at)) is not None
    ]
    if not rows:
        return 0

    from sync.canonical_sink import write_canonical_rows

    conn = get_connection(db_path)
    try:
        cursor = conn.cursor()
        placeholders = ", ".join(["%s"] * len(ETF_DAILY_COLUMNS))
        column_sql = ", ".join(ETF_DAILY_COLUMNS)
        update_sql = ", ".join(
            f"{column}=excluded.{column}"
            for column in ETF_DAILY_COLUMNS
            if column not in ("ts_code", "trade_date")
        )
        sql = (
            f"INSERT INTO etf_daily ({column_sql}) VALUES ({placeholders}) "
            f"ON CONFLICT (ts_code, trade_date) DO UPDATE SET {update_sql}"
        )
        written = 0
        for start in range(0, len(rows), UPSERT_BATCH_SIZE):
            chunk = rows[start : start + UPSERT_BATCH_SIZE]
            cursor.executemany(
                sql, [tuple(row[column] for column in ETF_DAILY_COLUMNS) for row in chunk]
            )
            sink = write_canonical_rows(
                "etf_daily",
                chunk,
                conn=conn,
                mirror_table="etf_daily",
                lineage_source="tushare",
            )
            conn.commit()
            written += len(chunk)
            if sink.status not in {"ok", "partial"}:
                import logging

                logging.getLogger("fin-data.crawl.etf").warning(
                    "etf_daily canonical sink status=%s written=%d skipped=%d",
                    sink.status,
                    sink.written,
                    sink.skipped,
                )
        return written
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def fetch_etf_basic() -> list[dict[str, Any]]:
    return _records(_tushare_call("etf_basic"))


def fetch_etf_daily(start_date: str, end_date: str) -> list[dict[str, Any]]:
    """fund_daily 要求 ts_code 或 trade_date 至少一个：按交易日逐日拉全市场，合并返回。"""
    from core.trade_date import _is_open_trade_date

    merged: list[dict[str, Any]] = []
    cur = date(int(start_date[:4]), int(start_date[4:6]), int(start_date[6:8]))
    end = date(int(end_date[:4]), int(end_date[4:6]), int(end_date[6:8]))
    while cur <= end:
        if _is_open_trade_date(cur):
            compact = cur.strftime("%Y%m%d")
            rows = _records(_tushare_call("fund_daily", trade_date=compact))
            merged.extend(rows)
            time.sleep(0.25)  # 限频保护（Tushare 单日全市场调用）
        cur += timedelta(days=1)
    return merged


def latest_etf_trade_date(db_path: str | None = None) -> str | None:
    conn = get_connection(db_path)
    try:
        row = conn.execute(
            "SELECT MAX(trade_date) AS trade_date FROM etf_daily"
        ).fetchone()
        if not row:
            return None
        value = row["trade_date"] if isinstance(row, dict) else row[0]
        return _date_text(value)
    finally:
        conn.close()


def _yyyymmdd(value: date | datetime | str) -> str:
    result = _date_text(value)
    if result is None:
        raise ValueError(f"invalid date: {value!r}")
    return result


def _date_plus_one(value: str) -> str:
    parsed = date(int(value[:4]), int(value[4:6]), int(value[6:8]))
    return (parsed + timedelta(days=1)).strftime("%Y%m%d")


def _today_bj() -> date:
    return datetime.now(BEIJING_TZ).date()


def _apply_etf_master(basic: list[dict[str, Any]], db_path: str | None) -> dict[str, Any]:
    """把本轮 etf_basic 行 upsert 进主表。空列表不碰 core_instruments。"""
    from core.a_share_master import (
        apply_a_etf_master_plan,
        load_core_a_rows,
        plan_a_etf_master,
    )

    if not basic:
        return {
            "reconcile_applied": False,
            "reconcile_blocked": "empty_upstream",
            "stats": {
                "deleted": 0,
                "inserted": 0,
                "updated": 0,
                "reconcile_applied": False,
                "reconcile_blocked": "empty_upstream",
            },
        }
    conn = get_connection(db_path)
    try:
        cur = conn.cursor()
        plan = plan_a_etf_master(basic, load_core_a_rows(cur))
        stats = apply_a_etf_master_plan(cur, conn, plan)
    finally:
        conn.close()
    return {**plan, "stats": stats}


def _with_master(
    summary: dict[str, Any],
    basic: list[dict[str, Any]],
    db_path: str | None,
    *,
    apply_master: bool,
) -> dict[str, Any]:
    plan = _apply_etf_master(basic, db_path) if apply_master else None
    stats = dict((plan or {}).get("stats") or {})
    stats.setdefault("deleted", 0)
    summary["master"] = stats
    summary["deleted"] = 0
    summary["reconcile_applied"] = bool(plan and plan.get("reconcile_applied"))
    summary["reconcile_blocked"] = None if plan is None else plan.get("reconcile_blocked")
    return summary


def run_backfill(
    today: date | str | None = None,
    db_path: str | None = None,
    *,
    apply_master: bool = True,
) -> dict[str, Any]:
    """回刷最近 1 年 ETF basic 与全市场日线，并 upsert 主表身份。"""
    end = _yyyymmdd(today or _today_bj())
    end_date = date(int(end[:4]), int(end[4:6]), int(end[6:8]))
    start = (end_date - timedelta(days=365)).strftime("%Y%m%d")
    basic = fetch_etf_basic()
    daily = fetch_etf_daily(start, end)
    summary = {
        "mode": "backfill",
        "start_date": start,
        "end_date": end,
        "basic_fetched": len(basic),
        "basic_written": persist_etf_basic(basic, db_path),
        "daily_fetched": len(daily),
        "daily_written": persist_etf_daily(daily, db_path),
    }
    return _with_master(summary, basic, db_path, apply_master=apply_master)


def run_incremental(
    today: date | str | None = None,
    db_path: str | None = None,
    *,
    apply_master: bool = True,
) -> dict[str, Any]:
    """增量刷新 basic，upsert 主表身份，并补本地最新交易日之后至当天的日线。"""
    end = _yyyymmdd(today or _today_bj())
    basic = fetch_etf_basic()
    basic_written = persist_etf_basic(basic, db_path)
    latest = latest_etf_trade_date(db_path)
    start = _date_plus_one(latest) if latest else end
    daily: list[dict[str, Any]] = []
    if start <= end:
        daily = fetch_etf_daily(start, end)
        daily_written = persist_etf_daily(daily, db_path)
    else:
        daily_written = 0
    summary = {
        "mode": "incremental",
        "latest_before": latest,
        "start_date": start,
        "end_date": end,
        "basic_fetched": len(basic),
        "basic_written": basic_written,
        "daily_fetched": len(daily),
        "daily_written": daily_written,
    }
    return _with_master(summary, basic, db_path, apply_master=apply_master)


def run_etf(
    backfill: bool = False,
    db_path: str | None = None,
    *,
    apply_master: bool = True,
) -> dict[str, Any]:
    if backfill:
        return run_backfill(db_path=db_path, apply_master=apply_master)
    return run_incremental(db_path=db_path, apply_master=apply_master)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ETF basic/daily 本地化采集")
    parser.add_argument(
        "--backfill",
        action="store_true",
        help="回刷最近 1 年全市场 ETF 日线，并刷新 basic",
    )
    parser.add_argument(
        "--no-apply-master",
        dest="apply_master",
        action="store_false",
        help="只写 etf_basic/etf_daily，不改 core_instruments",
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help="可选数据库路径（测试/本地 SQLite；生产默认按 DB_TYPE 连接）",
    )
    parser.set_defaults(apply_master=True)
    args = parser.parse_args(argv)
    try:
        summary = run_etf(
            backfill=args.backfill,
            db_path=args.db_path,
            apply_master=args.apply_master,
        )
    except Exception as exc:
        LOGGER.exception("ETF crawl failed")
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps({"ok": True, **summary}, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
