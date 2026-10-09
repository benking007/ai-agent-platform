"""因子日更的交易日判断，以及写入已有的 ops_jobs / ops_sync_runs。

窗口因子和黄金因子都不在 APScheduler 里。运行记录写到 ops_sync_runs
（开始/结束/状态/行数或覆盖率/错误），并挂一条 type=factor 的 ops_jobs。
插入时状态就是 running，worker 只领取 pending，不会把这条记录再执行一遍。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from datetime import datetime
from typing import Any

from core._timeutil import BJ_TZ

RUN_DB_ENV = "FIN_DATA_FACTOR_RUN_DB"

JOBS: dict[str, dict[str, str]] = {
    "window_factors": {
        "definition_key": "factor.window_daily",
        "dataset": "window_factors",
        "scope": "window_factors",
    },
    "gold_factors": {
        "definition_key": "factor.gold_daily",
        "dataset": "gold_factors",
        "scope": "gold_factors",
    },
}

_SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS ops_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    type TEXT NOT NULL,
    scope TEXT,
    status TEXT NOT NULL,
    progress INTEGER NOT NULL DEFAULT 0,
    total INTEGER NOT NULL DEFAULT 0,
    done INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    retry_count INTEGER NOT NULL DEFAULT 0,
    max_retry INTEGER NOT NULL DEFAULT 0,
    priority INTEGER NOT NULL DEFAULT 0,
    params TEXT,
    started_at TEXT,
    finished_at TEXT,
    heartbeat_at TEXT
);
CREATE TABLE IF NOT EXISTS ops_sync_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL UNIQUE,
    definition_id INTEGER NOT NULL,
    definition_key TEXT NOT NULL,
    definition_version INTEGER NOT NULL,
    run_key TEXT NOT NULL,
    dataset TEXT NOT NULL,
    market TEXT NOT NULL,
    concurrency_key TEXT NOT NULL,
    trigger_kind TEXT NOT NULL,
    status TEXT NOT NULL,
    dry_run INTEGER NOT NULL DEFAULT 0,
    gap_count INTEGER NOT NULL DEFAULT 0,
    error_class TEXT,
    error_message TEXT,
    summary TEXT,
    started_at TEXT,
    finished_at TEXT
);
CREATE TABLE IF NOT EXISTS core_trade_calendar (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    market TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    is_trade_day INTEGER NOT NULL DEFAULT 0,
    holiday_name TEXT
);
"""


def compact_date(value: Any) -> str:
    digits = "".join(character for character in str(value or "") if character.isdigit())
    return digits[:8] if len(digits) >= 8 else ""


def _now_text() -> str:
    return datetime.now(BJ_TZ).strftime("%Y-%m-%d %H:%M:%S")


def _db_path(explicit: str | None = None) -> str | None:
    if explicit:
        return explicit
    raw = (os.environ.get(RUN_DB_ENV) or "").strip()
    return raw or None


def _connect(db_path: str | None):
    from core.db_connection import get_connection

    return get_connection(db_path)


def _ensure_sqlite(db_path: str) -> None:
    conn = _connect(db_path)
    try:
        conn.executescript(_SQLITE_SCHEMA)
        conn.commit()
    finally:
        conn.close()


def _cell(row: Any, key: str, index: int = 0) -> Any:
    if isinstance(row, dict):
        return row.get(key)
    try:
        return row[key]
    except Exception:
        return row[index]


def _open_flag(row: Any, key: str) -> bool:
    flag = _cell(row, key, 0)
    return str(flag) in {"1", "True", "true"}


def _trading_day_from_db(compact: str, db_path: str | None) -> bool | None:
    """先查 core_trade_calendar，没有结论再看遗留的 tushare_trade_cal。"""

    iso = f"{compact[:4]}-{compact[4:6]}-{compact[6:]}"
    conn = None
    try:
        conn = _connect(db_path)
        cur = conn.cursor()
        try:
            cur.execute(
                "SELECT is_trade_day FROM core_trade_calendar "
                "WHERE market IN ('SH', 'SSE') AND trade_date IN (%s, %s) "
                "LIMIT 1",
                (iso, compact),
            )
            row = cur.fetchone()
        except Exception:
            row = None
        if row is not None:
            return _open_flag(row, "is_trade_day")
        try:
            cur.execute(
                "SELECT is_open FROM tushare_trade_cal "
                "WHERE cal_date IN (%s, %s) LIMIT 1",
                (iso, compact),
            )
            legacy = cur.fetchone()
        except Exception:
            legacy = None
        if legacy is None:
            return None
        return _open_flag(legacy, "is_open")
    except Exception:
        return None
    finally:
        if conn is not None:
            conn.close()


def _records(value: Any) -> list[dict[str, Any]]:
    if value is None:
        return []
    if isinstance(value, list):
        return [dict(row) for row in value if isinstance(row, dict)]
    if isinstance(value, dict):
        items = value.get("items")
        if isinstance(items, list):
            return [dict(row) for row in items if isinstance(row, dict)]
    return []


def _trading_day_from_call(call_fn: Any, compact: str) -> bool | None:
    try:
        payload = call_fn(
            "trade_cal",
            exchange="SSE",
            start_date=compact,
            end_date=compact,
            fields="cal_date,is_open",
        )
    except Exception:
        return None
    rows = _records(payload)
    if not rows:
        return None
    matched = False
    for row in rows:
        cal = compact_date(row.get("cal_date"))
        if cal and cal != compact:
            continue
        matched = True
        if str(row.get("is_open", "0")) in {"1", "True", "true"}:
            return True
    return False if matched else None


def is_a_share_trading_day(
    value: Any,
    *,
    call_fn: Any = None,
    db_path: str | None = None,
) -> bool | None:
    """True/False 表示日历有结论；None 表示日历不可用，调用方应继续跑而不是当成休市。"""

    compact = compact_date(value)
    if len(compact) != 8:
        return None
    flag = _trading_day_from_db(compact, _db_path(db_path))
    if flag is not None:
        return flag
    if call_fn is None:
        return None
    return _trading_day_from_call(call_fn, compact)


def _summary(trade_date: str, *, row_count: Any = None, coverage: Any = None, error: str | None = None) -> str:
    return json.dumps(
        {
            "trade_date": trade_date,
            "row_count": row_count,
            "coverage": coverage,
            "error": error,
        },
        ensure_ascii=False,
        default=str,
    )


def start_factor_run(
    job: str,
    trade_date: str,
    *,
    db_path: str | None = None,
) -> int | None:
    """插入 running 记录。库不可用时返回 None，不打断因子任务本身。"""

    spec = JOBS.get(job)
    if spec is None:
        return None
    path = _db_path(db_path)
    if path:
        try:
            _ensure_sqlite(path)
        except Exception:
            return None
    now = _now_text()
    run_key = f"{spec['definition_key']}@1:{trade_date}:{uuid.uuid4().hex}"
    summary = _summary(trade_date)
    conn = None
    try:
        conn = _connect(path)
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO ops_jobs "
            "(type, scope, status, progress, total, done, retry_count, max_retry, "
            "priority, params, started_at, heartbeat_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                "factor",
                spec["scope"],
                "running",
                0,
                1,
                0,
                0,
                0,
                0,
                summary,
                now,
                now,
            ),
        )
        job_id = int(cur.lastrowid)
        cur.execute(
            "INSERT INTO ops_sync_runs "
            "(job_id, definition_id, definition_key, definition_version, run_key, "
            "dataset, market, concurrency_key, trigger_kind, status, dry_run, "
            "gap_count, summary, started_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                job_id,
                0,
                spec["definition_key"],
                1,
                run_key,
                spec["dataset"],
                "A",
                spec["definition_key"],
                "timer",
                "running",
                0,
                0,
                summary,
                now,
            ),
        )
        run_id = int(cur.lastrowid)
        conn.commit()
        return run_id
    except Exception:
        if conn is not None:
            try:
                conn.rollback()
            except Exception:
                pass
        return None
    finally:
        if conn is not None:
            conn.close()


def finish_factor_run(
    run_id: int | None,
    status: str,
    *,
    row_count: Any = None,
    coverage: Any = None,
    error: str | None = None,
    gap_count: int | None = None,
    db_path: str | None = None,
) -> None:
    if not run_id:
        return
    if status not in {"success", "failed", "skipped"}:
        status = "failed"
    job_status = "failed" if status == "failed" else "done"
    if gap_count is None:
        gap_count = 1 if status == "failed" else 0
    now = _now_text()
    path = _db_path(db_path)
    conn = None
    try:
        conn = _connect(path)
        cur = conn.cursor()
        cur.execute("SELECT job_id, summary FROM ops_sync_runs WHERE id = %s", (int(run_id),))
        row = cur.fetchone()
        if row is None:
            return
        job_id = int(_cell(row, "job_id", 0))
        previous = _cell(row, "summary", 1)
        trade_date = ""
        try:
            trade_date = str(json.loads(previous or "{}").get("trade_date") or "")
        except (TypeError, ValueError, json.JSONDecodeError):
            trade_date = ""
        summary = _summary(
            trade_date,
            row_count=row_count,
            coverage=coverage,
            error=error,
        )
        cur.execute(
            "UPDATE ops_sync_runs SET status = %s, gap_count = %s, error_class = %s, "
            "error_message = %s, summary = %s, finished_at = %s WHERE id = %s",
            (
                status,
                int(gap_count),
                status if status == "failed" else None,
                (error or "")[:2000] or None,
                summary,
                now,
                int(run_id),
            ),
        )
        cur.execute(
            "UPDATE ops_jobs SET status = %s, error = %s, finished_at = %s, "
            "done = %s, progress = %s WHERE id = %s",
            (
                job_status,
                (error or "")[:2000] or None,
                now,
                1 if status != "failed" else 0,
                100,
                job_id,
            ),
        )
        conn.commit()
    except Exception:
        if conn is not None:
            try:
                conn.rollback()
            except Exception:
                pass
    finally:
        if conn is not None:
            conn.close()


def _lazy_trade_cal(api_name: str, **kwargs: Any) -> Any:
    """日历表没有这一天时，用 Tushare trade_cal 补一刀。没有 token 就当未知。"""

    if api_name != "trade_cal":
        return None
    token = (os.environ.get("TUSHARE_TOKEN") or "").strip()
    if not token:
        return None
    try:
        import tushare as ts

        frame = ts.pro_api(token).trade_cal(
            exchange=kwargs.get("exchange") or "SSE",
            start_date=kwargs.get("start_date"),
            end_date=kwargs.get("end_date"),
            fields=kwargs.get("fields") or "cal_date,is_open",
        )
    except Exception:
        return None
    if hasattr(frame, "to_dict"):
        return frame.to_dict(orient="records")
    return frame


def _guard_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="因子任务：非交易日写 skipped 并退出 10")
    parser.add_argument("--job", required=True, choices=sorted(JOBS))
    parser.add_argument("--date", default=None)
    args = parser.parse_args(argv)
    trade_date = compact_date(args.date) or datetime.now(BJ_TZ).strftime("%Y%m%d")
    opened = is_a_share_trading_day(trade_date)
    if opened is None:
        opened = is_a_share_trading_day(trade_date, call_fn=_lazy_trade_cal)
    if opened is False:
        run_id = start_factor_run(args.job, trade_date)
        finish_factor_run(run_id, "skipped", row_count=0)
        print("skipped", file=sys.stderr)
        return 10
    run_id = start_factor_run(args.job, trade_date)
    print("" if run_id is None else run_id)
    return 0


def _finish_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="回写因子任务运行结果")
    parser.add_argument("--run-id", default="")
    parser.add_argument("--status", required=True)
    parser.add_argument("--row-count", default=None)
    parser.add_argument("--coverage", default=None)
    parser.add_argument("--error", default="")
    args = parser.parse_args(argv)
    raw_id = str(args.run_id or "").strip()
    run_id = int(raw_id) if raw_id.isdigit() else None
    row_count = None
    if args.row_count not in (None, ""):
        try:
            row_count = float(args.row_count)
        except ValueError:
            row_count = None
    coverage = None
    if args.coverage not in (None, ""):
        try:
            coverage = float(args.coverage)
        except ValueError:
            coverage = None
    finish_factor_run(
        run_id,
        args.status,
        row_count=row_count,
        coverage=coverage,
        error=args.error or None,
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] not in {"guard", "finish"}:
        print("usage: python -m factors.run_record guard|finish ...", file=sys.stderr)
        return 2
    command, rest = args[0], args[1:]
    if command == "guard":
        return _guard_main(rest)
    return _finish_main(rest)


if __name__ == "__main__":
    raise SystemExit(main())
