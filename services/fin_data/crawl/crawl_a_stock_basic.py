#!/usr/bin/env python3
"""A 股 stock_basic 本地化采集，并按计划回写 core_instruments。

表结构由 ``migrations/20261001_a_stock_basic.sql`` 管理。本脚本不执行 DDL，
也不删除主数据。旧表 ``tushare_a_stock_basic`` 不在这条链路上。

Tushare ``stock_basic`` 省略 ``list_status`` 时默认只返回上市（L）。
``--backfill`` 分别请求 L、D、P。默认增量只请求 L。
``--refresh-statuses`` 真实刷新 L/D/P 镜像及返回行的主档状态，不降级缺席行。

用法（在 ``services/fin_data`` 下）：

    python3 crawl/crawl_a_stock_basic.py                 # 工作日增量：上市清单回写
    python3 crawl/crawl_a_stock_basic.py --apply-only    # 用本地镜像对账，不降级
    python3 crawl/crawl_a_stock_basic.py --backfill      # L+D+P，上市行数够才降级
    python3 crawl/crawl_a_stock_basic.py --refresh-statuses  # L+D+P，只回写，不降级
    python3 crawl/crawl_a_stock_basic.py --no-apply-master

每日任务使用 ``--refresh-statuses``，维护暂停/退市状态而不降级 core-only。
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import time
from collections.abc import Callable, Iterable
from datetime import date, datetime, timedelta, timezone
from typing import Any

try:
    import _repo_root  # type: ignore
except ModuleNotFoundError:  # pragma: no cover
    from . import _repo_root  # type: ignore  # noqa: F401

from core.db import get_connection
from routes.tushare.routes_util import call as _tushare_call
from routes.tushare.routes_util import df_to_records as _df_to_records

LOGGER = logging.getLogger("crawl_a_stock_basic")
BEIJING_TZ = timezone(timedelta(hours=8))
UPSERT_BATCH_SIZE = 500
# 与 hk_basic 一样，相邻上市状态之间留出余量，避免触发上游频控。
STATUS_FETCH_SLEEP_S = 61
StatusFetcher = Callable[[str], list[dict[str, Any]]]

A_STOCK_BASIC_COLUMNS = (
    "ts_code",
    "name",
    "enname",
    "exchange",
    "list_board",
    "industry",
    "list_status",
    "list_date",
    "delist_date",
    "cached_at",
)


def _now_cached_at() -> str:
    return datetime.now(BEIJING_TZ).strftime("%Y-%m-%d %H:%M:%S")


def _scalar(value: Any) -> Any:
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


def _records(items: Any) -> list[dict[str, Any]]:
    rows = _df_to_records(items)
    return [row for row in rows if isinstance(row, dict)]


def _normalize_row(row: dict[str, Any], cached_at: str) -> dict[str, Any] | None:
    from core.a_share_master import normalize_a_equity_row

    record = normalize_a_equity_row(row)
    if record is None:
        return None
    return {
        "ts_code": record["ts_code"],
        "name": record.get("name"),
        "enname": record.get("enname"),
        "exchange": _text(row.get("exchange")) or record.get("exchange"),
        "list_board": record.get("list_board"),
        "industry": record.get("industry"),
        "list_status": record.get("list_status"),
        "list_date": _date_text(record.get("list_date")),
        "delist_date": _date_text(record.get("delist_date")),
        "cached_at": cached_at,
    }


def _upsert(rows: Iterable[dict[str, Any]], db_path: str | None = None) -> int:
    values = list(rows)
    if not values:
        return 0
    placeholders = ", ".join(["%s"] * len(A_STOCK_BASIC_COLUMNS))
    columns = ", ".join(A_STOCK_BASIC_COLUMNS)
    update_sql = ", ".join(
        f"{column}=excluded.{column}" for column in A_STOCK_BASIC_COLUMNS if column != "ts_code"
    )
    sql = (
        f"INSERT INTO a_stock_basic ({columns}) VALUES ({placeholders}) "
        f"ON CONFLICT (ts_code) DO UPDATE SET {update_sql}"
    )
    conn = get_connection(db_path)
    try:
        cursor = conn.cursor()
        for start in range(0, len(values), UPSERT_BATCH_SIZE):
            chunk = values[start : start + UPSERT_BATCH_SIZE]
            cursor.executemany(
                sql,
                [tuple(row[column] for column in A_STOCK_BASIC_COLUMNS) for row in chunk],
            )
            conn.commit()
        return len(values)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def persist_a_stock_basic(items: Any, db_path: str | None = None) -> int:
    """幂等写入 a_stock_basic。industry 只留在镜像，不进主表。"""
    cached_at = _now_cached_at()
    rows = (
        row
        for item in _records(items)
        if (row := _normalize_row(item, cached_at)) is not None
    )
    return _upsert(rows, db_path)


def fetch_a_stock_basic_status(list_status: str) -> list[dict[str, Any]]:
    """按上市状态拉全市场。不省略 list_status，避免默认只给 L 却被当成全量。"""
    status = (list_status or "L").strip().upper()
    return _records(_tushare_call("stock_basic", exchange="", list_status=status))


def _stamp_status(row: dict[str, Any], list_status: str) -> dict[str, Any]:
    if _text(row.get("list_status")):
        return row
    stamped = dict(row)
    stamped["list_status"] = list_status
    return stamped


def collect_a_stock_basic(
    statuses: Iterable[str],
    *,
    fetcher: StatusFetcher,
    status_sleep_s: float = 0,
    strict_status: bool = False,
) -> tuple[list[dict[str, Any]], list[str]]:
    """按状态顺序拉取并去重。先出现的状态保留，避免 D 覆盖同一代码的 L。"""
    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    covered: list[str] = []
    for index, status in enumerate(statuses):
        token = status.strip().upper()
        if index and status_sleep_s > 0:
            LOGGER.info("stock_basic sleep %.0fs before list_status=%s", status_sleep_s, token)
            time.sleep(status_sleep_s)
        chunk = list(fetcher(token) or [])
        covered.append(token)
        for item in chunk:
            if not isinstance(item, dict):
                continue
            stamped = _stamp_status(item, token)
            if strict_status and (_text(stamped.get("list_status")) or "").upper() != token:
                # A successful HTTP response is not a valid status observation.
                # Abort before persistence; never replace old identity with NULL
                # or a status that contradicts the requested upstream bucket.
                raise ValueError(f"stock_basic invalid status in requested {token} bucket")
            key = _text(stamped.get("ts_code")) or _text(stamped.get("symbol")) or ""
            key = key.upper()
            if not key or key in seen:
                continue
            seen.add(key)
            merged.append(stamped)
    return merged, covered


def _apply_master(
    db_path: str | None,
    basic_rows: list[dict[str, Any]],
    *,
    statuses_covered: list[str],
    min_listed_rows: int,
    allow_reconcile: bool = True,
) -> dict[str, Any]:
    from core.a_share_master import (
        apply_a_equity_master_plan,
        load_core_a_rows,
        plan_a_equity_master,
    )

    conn = get_connection(db_path)
    try:
        cur = conn.cursor()
        core_rows = load_core_a_rows(cur)
        plan = plan_a_equity_master(
            basic_rows,
            core_rows,
            statuses_covered=statuses_covered,
            min_listed_rows=min_listed_rows,
            allow_reconcile=allow_reconcile,
        )
        if not basic_rows:
            stats = dict(plan["stats"])
            stats["deleted"] = 0
            return {
                **plan,
                "reconcile_applied": False,
                "reconcile_blocked": "empty_upstream",
                "stats": {**stats, "reconcile_applied": False, "reconcile_blocked": "empty_upstream"},
            }
        stats = apply_a_equity_master_plan(cur, conn, plan)
    finally:
        conn.close()
    return {**plan, "stats": stats}


def _summary_from_plan(
    *,
    mode: str,
    fetched: int,
    written: int,
    statuses: list[str],
    plan: dict[str, Any] | None,
) -> dict[str, Any]:
    stats = dict((plan or {}).get("stats") or {})
    stats.setdefault("deleted", 0)
    return {
        # apply-only deliberately performs no mirror write. Fetch modes must
        # actually persist at least one normalized row, not just receive a
        # nonempty malformed upstream payload and make cron report success.
        "ok": fetched > 0 and (mode == "apply-only" or written > 0),
        "mode": mode,
        "fetched": fetched,
        "written": written,
        "statuses_covered": statuses,
        "reconcile_applied": bool(plan and plan.get("reconcile_applied")),
        "reconcile_blocked": None if plan is None else plan.get("reconcile_blocked"),
        "master": stats,
        "deleted": 0,
    }


def run_apply_only(db_path: str | None = None, *, min_listed_rows: int = 4000) -> dict[str, Any]:
    """不访问 Tushare。用当前镜像做上市范围对账，不降级 core-only。"""
    from core.a_share_master import (
        DEFAULT_MIN_A_LISTED_ROWS,
        apply_a_equity_master_plan,
        load_a_stock_basic_mirror,
        load_core_a_rows,
        plan_a_equity_master,
    )

    floor = DEFAULT_MIN_A_LISTED_ROWS if min_listed_rows is None else min_listed_rows
    conn = get_connection(db_path)
    try:
        cur = conn.cursor()
        mirror = load_a_stock_basic_mirror(cur)
        core_rows = load_core_a_rows(cur)
        plan = plan_a_equity_master(
            mirror,
            core_rows,
            statuses_covered=("L",),
            min_listed_rows=floor,
        )
        stats = apply_a_equity_master_plan(cur, conn, plan) if mirror else dict(plan["stats"])
        if not mirror:
            conn.rollback()
    finally:
        conn.close()
    return _summary_from_plan(
        mode="apply-only",
        fetched=len(mirror),
        written=0,
        statuses=["L"],
        plan={**plan, "stats": stats},
    )


def run_full(
    db_path: str | None = None,
    *,
    apply_master: bool = True,
    fetcher: StatusFetcher | None = None,
    status_sleep_s: float | None = None,
    min_listed_rows: int = 4000,
) -> dict[str, Any]:
    from core.a_share_master import DEFAULT_MIN_A_LISTED_ROWS

    sleep_s = STATUS_FETCH_SLEEP_S if status_sleep_s is None else status_sleep_s
    fetch = fetcher or fetch_a_stock_basic_status
    rows, covered = collect_a_stock_basic(
        ("L", "D", "P"),
        fetcher=fetch,
        status_sleep_s=0 if fetcher is not None and status_sleep_s is None else sleep_s,
    )
    written = persist_a_stock_basic(rows, db_path) if rows else 0
    plan = None
    if apply_master and rows:
        plan = _apply_master(
            db_path,
            rows,
            statuses_covered=covered,
            min_listed_rows=min_listed_rows or DEFAULT_MIN_A_LISTED_ROWS,
        )
    elif apply_master:
        plan = {
            "reconcile_applied": False,
            "reconcile_blocked": "empty_upstream",
            "stats": {"deleted": 0, "reconcile_applied": False, "reconcile_blocked": "empty_upstream"},
        }
    return _summary_from_plan(
        mode="backfill",
        fetched=len(rows),
        written=written,
        statuses=covered,
        plan=plan,
    )


def run_incremental(
    db_path: str | None = None,
    *,
    apply_master: bool = True,
    fetcher: StatusFetcher | None = None,
    min_listed_rows: int = 4000,
) -> dict[str, Any]:
    fetch = fetcher or fetch_a_stock_basic_status
    rows, covered = collect_a_stock_basic(("L",), fetcher=fetch, status_sleep_s=0)
    written = persist_a_stock_basic(rows, db_path) if rows else 0
    plan = None
    if apply_master and rows:
        plan = _apply_master(
            db_path,
            rows,
            statuses_covered=covered,
            min_listed_rows=min_listed_rows,
        )
    elif apply_master:
        plan = {
            "reconcile_applied": False,
            "reconcile_blocked": "empty_upstream",
            "stats": {"deleted": 0, "reconcile_applied": False, "reconcile_blocked": "empty_upstream"},
        }
    return _summary_from_plan(
        mode="incremental",
        fetched=len(rows),
        written=written,
        statuses=covered,
        plan=plan,
    )


def run_refresh_statuses(
    db_path: str | None = None,
    *,
    apply_master: bool = True,
    fetcher: StatusFetcher | None = None,
    status_sleep_s: float | None = None,
    min_listed_rows: int = 4000,
) -> dict[str, Any]:
    """Refresh actual L/D/P rows without demoting absent core-only stocks.

    Fetch every status before any write. A failed request must not make old
    cached rows appear fresh; an absent row keeps its original timestamp.
    Empty D/P buckets are legitimate, and are never synthesized or stamped.
    """
    sleep_s = STATUS_FETCH_SLEEP_S if status_sleep_s is None else status_sleep_s
    rows, covered = collect_a_stock_basic(
        ("L", "D", "P"),
        fetcher=fetcher or fetch_a_stock_basic_status,
        status_sleep_s=0 if fetcher is not None and status_sleep_s is None else sleep_s,
        strict_status=True,
    )
    written = persist_a_stock_basic(rows, db_path) if rows else 0
    plan = None
    if apply_master and rows:
        plan = _apply_master(
            db_path, rows, statuses_covered=covered,
            min_listed_rows=min_listed_rows, allow_reconcile=False,
        )
    elif apply_master:
        plan = {
            "reconcile_applied": False,
            "reconcile_blocked": "empty_upstream",
            "stats": {"deleted": 0, "reconcile_applied": False, "reconcile_blocked": "empty_upstream"},
        }
    return _summary_from_plan(
        mode="refresh-statuses", fetched=len(rows), written=written,
        statuses=covered, plan=plan,
    )


def run_a_stock_basic(
    full: bool = False,
    db_path: str | None = None,
    *,
    apply_master: bool = True,
    apply_only: bool = False,
    refresh_statuses: bool = False,
    fetcher: StatusFetcher | None = None,
    status_sleep_s: float | None = None,
    min_listed_rows: int = 4000,
) -> dict[str, Any]:
    if refresh_statuses and (full or apply_only):
        raise ValueError("refresh_statuses cannot be combined with full or apply_only")
    if refresh_statuses:
        return run_refresh_statuses(
            db_path, apply_master=apply_master, fetcher=fetcher,
            status_sleep_s=status_sleep_s, min_listed_rows=min_listed_rows,
        )
    if apply_only:
        return run_apply_only(db_path, min_listed_rows=min_listed_rows)
    if full:
        return run_full(
            db_path,
            apply_master=apply_master,
            fetcher=fetcher,
            status_sleep_s=status_sleep_s,
            min_listed_rows=min_listed_rows,
        )
    return run_incremental(
        db_path,
        apply_master=apply_master,
        fetcher=fetcher,
        min_listed_rows=min_listed_rows,
    )


def main(argv: list[str] | None = None) -> int:
    from core.a_share_master import DEFAULT_MIN_A_LISTED_ROWS

    parser = argparse.ArgumentParser(description="A 股 stock_basic 本地化采集并回写产品档案")
    parser.add_argument(
        "--backfill",
        "--full",
        dest="full",
        action="store_true",
        help="分别拉取 L/D/P。上市行数达到门槛时才把快照里没有的股票降为 unclassified",
    )
    parser.add_argument(
        "--refresh-statuses",
        action="store_true",
        help="分别拉取 L/D/P 并刷新实际返回行的状态；不降级缺席的 core-only 股票",
    )
    parser.add_argument(
        "--apply-only",
        action="store_true",
        help="不访问 Tushare，用本地 a_stock_basic 对账。不降级 core-only",
    )
    parser.add_argument(
        "--no-apply-master",
        dest="apply_master",
        action="store_false",
        help="只写 a_stock_basic，不改 core_instruments",
    )
    parser.add_argument("--db-path", default=None, help="SQLite 路径。生产不要从 agent 调用")
    parser.add_argument(
        "--min-listed",
        type=int,
        default=DEFAULT_MIN_A_LISTED_ROWS,
        help="L 行数低于此值时，--backfill 不降级 core-only",
    )
    parser.add_argument(
        "--status-sleep",
        type=float,
        default=None,
        help=f"--backfill / --refresh-statuses 相邻状态请求的间隔秒数，默认 {STATUS_FETCH_SLEEP_S}",
    )
    parser.set_defaults(apply_master=True)
    args = parser.parse_args(argv)
    if args.refresh_statuses and (args.full or args.apply_only):
        parser.error("--refresh-statuses 不能与 --backfill/--full 或 --apply-only 同时使用")
    try:
        summary = run_a_stock_basic(
            full=args.full,
            db_path=args.db_path,
            apply_master=args.apply_master,
            apply_only=args.apply_only,
            refresh_statuses=args.refresh_statuses,
            status_sleep_s=args.status_sleep,
            min_listed_rows=args.min_listed,
        )
    except Exception as exc:
        LOGGER.exception("A-share stock_basic crawl failed")
        print(json.dumps({"ok": False, "fetched": 0, "deleted": 0, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(summary, ensure_ascii=False, default=str))
    if not summary.get("ok"):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
