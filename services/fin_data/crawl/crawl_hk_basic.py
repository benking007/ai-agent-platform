#!/usr/bin/env python3
"""港股基础信息本地化采集。

表结构由 ``migrations/`` 中的 SQL 管理；本脚本不会自动执行 DDL。

用法（在 ``services/fin_data`` 下）：

    python3 crawl/crawl_hk_basic.py --backfill  # 一次全量
    python3 crawl/crawl_hk_basic.py             # 每日增量刷新上市股票
"""

from __future__ import annotations

import argparse
import json
import logging
import math
from collections.abc import Iterable
from datetime import date, datetime, timedelta, timezone
from typing import Any

try:  # 支持 ``python crawl/crawl_hk_basic.py`` 与包导入两种方式
    import _repo_root  # type: ignore
except ModuleNotFoundError:  # pragma: no cover - 仅包导入路径需要
    from . import _repo_root  # type: ignore  # noqa: F401

from core.db import get_connection
from routes.tushare.routes_util import call as _tushare_call
from routes.tushare.routes_util import df_to_records as _df_to_records

LOGGER = logging.getLogger("crawl_hk_basic")
BEIJING_TZ = timezone(timedelta(hours=8))
UPSERT_BATCH_SIZE = 500

HK_BASIC_COLUMNS = (
    "ts_code",
    "name",
    "enname",
    "list_date",
    "delist_date",
    "list_status",
    "list_board",
    "market",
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


def _pick(row: dict[str, Any], *names: str) -> Any:
    for name in names:
        value = _scalar(row.get(name))
        if value is not None and value != "":
            return value
    return None


def _records(items: Any) -> list[dict[str, Any]]:
    rows = _df_to_records(items)
    return [row for row in rows if isinstance(row, dict)]


def _normalize_hk_basic(row: dict[str, Any], cached_at: str) -> dict[str, Any] | None:
    ts_code = _text(row.get("ts_code"))
    if not ts_code:
        return None
    return {
        "ts_code": ts_code,
        "name": _text(row.get("name")),
        "enname": _text(_pick(row, "enname", "english_name")),
        "list_date": _date_text(row.get("list_date")),
        "delist_date": _date_text(row.get("delist_date")),
        "list_status": _text(row.get("list_status")),
        "list_board": _text(_pick(row, "list_board", "board")),
        "market": _text(_pick(row, "market", "exchange")),
        "cached_at": cached_at,
    }


def _upsert(
    rows: Iterable[dict[str, Any]],
    db_path: str | None = None,
) -> int:
    values = list(rows)
    if not values:
        return 0
    placeholders = ", ".join(["%s"] * len(HK_BASIC_COLUMNS))
    columns = ", ".join(HK_BASIC_COLUMNS)
    update_sql = ", ".join(
        f"{column}=excluded.{column}"
        for column in HK_BASIC_COLUMNS
        if column != "ts_code"
    )
    sql = (
        f"INSERT INTO hk_basic ({columns}) VALUES ({placeholders}) "
        f"ON CONFLICT (ts_code) DO UPDATE SET {update_sql}"
    )
    conn = get_connection(db_path)
    try:
        cursor = conn.cursor()
        for start in range(0, len(values), UPSERT_BATCH_SIZE):
            chunk = values[start : start + UPSERT_BATCH_SIZE]
            cursor.executemany(
                sql,
                [tuple(row[column] for column in HK_BASIC_COLUMNS) for row in chunk],
            )
            conn.commit()
        return len(values)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def persist_hk_basic(items: Any, db_path: str | None = None) -> int:
    """幂等写入港股 basic，按 ts_code 覆盖更新。"""
    cached_at = _now_cached_at()
    rows = (
        row
        for item in _records(items)
        if (row := _normalize_hk_basic(item, cached_at)) is not None
    )
    return _upsert(rows, db_path)


def fetch_hk_basic(full: bool = False) -> list[dict[str, Any]]:
    """全量不传 list_status；增量请求当前上市股票以发现新上市标的。"""
    kwargs = {} if full else {"list_status": "L"}
    return _records(_tushare_call("hk_basic", **kwargs))


def run_full(db_path: str | None = None) -> dict[str, Any]:
    rows = fetch_hk_basic(full=True)
    return {
        "mode": "backfill",
        "fetched": len(rows),
        "written": persist_hk_basic(rows, db_path),
    }


def run_incremental(db_path: str | None = None) -> dict[str, Any]:
    rows = fetch_hk_basic(full=False)
    return {
        "mode": "incremental",
        "fetched": len(rows),
        "written": persist_hk_basic(rows, db_path),
    }


def run_hk_basic(full: bool = False, db_path: str | None = None) -> dict[str, Any]:
    return run_full(db_path) if full else run_incremental(db_path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="港股 basic 本地化采集")
    parser.add_argument(
        "--backfill",
        "--full",
        dest="full",
        action="store_true",
        help="拉取全部港股 basic（一次性回刷）",
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help="可选数据库路径（测试/本地 SQLite；生产默认按 DB_TYPE 连接）",
    )
    args = parser.parse_args(argv)
    try:
        summary = run_hk_basic(full=args.full, db_path=args.db_path)
    except Exception as exc:
        LOGGER.exception("HK basic crawl failed")
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps({"ok": True, **summary}, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
