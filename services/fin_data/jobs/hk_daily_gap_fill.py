"""Second-pass ``hk_daily`` fetch for listed names missing a bar.

The daily job still starts with one ``hk_daily(trade_date=)`` call. After that
write, names in ``hk_basic`` (``list_status='L'``) with no ``mirror_hk_daily``
row are requested one ``ts_code`` at a time for the same trade date.

An empty per-code response is recorded as upstream-empty (suspended or
zero-volume; this API does not distinguish them). A returned bar is written
through the same mirror/canonical upsert as the batch pull. Codes left uncalled
because of the per-run cap or time budget stay in ``not_attempted`` so a
quality mail can tell "confirmed no bar" from "not asked".

Defaults follow the documented full-run ceiling of 20 calls/minute
(``tushare-backfill-plan``), not the 10-call burst that reached ~220/minute.
The host-wide Tushare limiter still applies. ``HK_LISTED_*_BPS`` is unchanged.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from datetime import date
from typing import Any, Callable

from core.db_connection import get_connection

log = logging.getLogger("fin-data.jobs.hk_daily_gap_fill")

# 2026-10-06 只读缺口约 582（上市 2793，当日 bar 2211）。800 只盖住单日缺口并留余量。
DEFAULT_MAX_CODES = 800
# 800 只 × 3s = 2400s。582 只约 29 分钟，落在预算内。
DEFAULT_BUDGET_SECONDS = 2400.0
# 全量基准上限 20 次/分钟。0.3s 只在 6～10 次短突发里成功过，不作为默认。
DEFAULT_INTERVAL_SECONDS = 3.0
MIN_ENV_INTERVAL_SECONDS = 0.3
MAX_ERROR_STREAK = 5
SAMPLE_LIMIT = 20

Fetcher = Callable[[str, str], list[dict[str, Any]]]
Writer = Callable[[list[dict[str, Any]]], dict[str, Any]]
Sleeper = Callable[[float], None]
Clock = Callable[[], float]


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def gap_fill_enabled() -> bool:
    raw = os.environ.get("FIN_DATA_HK_DAILY_GAP_FILL", "1").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def trade_date_forms(value: str) -> tuple[str, str]:
    """Return ``(YYYY-MM-DD, YYYYMMDD)`` or raise ``ValueError``."""

    digits = str(value or "").strip().replace("-", "")
    if len(digits) != 8 or not digits.isdigit():
        raise ValueError(
            f"trade_date must be YYYYMMDD or YYYY-MM-DD, got {value!r}"
        )
    iso = f"{digits[:4]}-{digits[4:6]}-{digits[6:]}"
    date.fromisoformat(iso)
    return iso, digits


def _row_get(row: Any, key: str) -> Any:
    if not row:
        return None
    if hasattr(row, "get"):
        return row.get(key)
    return row[key]


def _probe_table(conn: Any, table: str) -> bool:
    cur = conn.cursor()
    try:
        cur.execute(f"SELECT 1 FROM `{table}` LIMIT 0")
        return True
    except Exception:  # noqa: BLE001 - missing table must not become a full scan
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001, S110
            pass
        return False


def load_listed_missing_codes(
    conn: Any, trade_date: str
) -> tuple[str | None, list[str]]:
    """Listed ``hk_basic`` codes with no mirror bar on ``trade_date``.

    The first element is a stop reason when the universe cannot be read.
    An empty list with reason ``None`` means every listed name already has a bar.
    """

    _iso, compact = trade_date_forms(trade_date)
    if not _probe_table(conn, "hk_basic"):
        return "hk_basic_unavailable", []
    if not _probe_table(conn, "mirror_hk_daily"):
        return "mirror_unavailable", []
    cur = conn.cursor()
    cur.execute(
        "SELECT DISTINCT TRIM(b.ts_code) AS ts_code FROM `hk_basic` b "
        "WHERE UPPER(TRIM(COALESCE(b.list_status,'')))='L' "
        "AND TRIM(COALESCE(b.ts_code,''))<>'' "
        "AND NOT EXISTS ("
        "SELECT 1 FROM `mirror_hk_daily` m "
        "WHERE m.ts_code=b.ts_code AND m.trade_date IN (%s, %s)"
        ") ORDER BY ts_code",
        (compact, _iso),
    )
    fetched = cur.fetchall()
    if not isinstance(fetched, (list, tuple)):
        return "mirror_unavailable", []
    codes: list[str] = []
    seen: set[str] = set()
    for row in fetched:
        code = str(_row_get(row, "ts_code") or "").strip()
        if not code or code in seen:
            continue
        seen.add(code)
        codes.append(code)
    return None, codes


def _bars_for_code(
    rows: list[dict[str, Any]] | None, ts_code: str, compact: str
) -> list[dict[str, Any]]:
    wanted = ts_code.strip().upper()
    matched: list[dict[str, Any]] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        code = str(row.get("ts_code") or "").strip().upper()
        day = str(row.get("trade_date") or "").replace("-", "").strip()
        if code == wanted and day == compact:
            item = dict(row)
            item["ts_code"] = ts_code.strip()
            item["trade_date"] = compact
            matched.append(item)
    return matched


def _default_fetch(ts_code: str, trade_date: str) -> list[dict[str, Any]]:
    from routes.tushare.routes_util import call as tushare_call
    from routes.tushare.routes_util import df_to_records

    frame = tushare_call("hk_daily", ts_code=ts_code, trade_date=trade_date)
    rows = df_to_records(frame)
    return rows if isinstance(rows, list) else []


def _default_writer(rows: list[dict[str, Any]]) -> dict[str, Any]:
    from data_mirror._cache import _upsert_mirror_result
    from data_mirror._schema import TABLE_COLS

    table, cols = TABLE_COLS["hk_daily"]
    projected = [{column: row.get(column) for column in cols} for row in rows]
    result = _upsert_mirror_result(table, cols, projected)
    return {
        "mirror_written": int(result.mirror_written),
        "canonical_written": int(result.canonical_written),
        "canonical_status": result.canonical_status,
    }


def _default_limiter_wait() -> float:
    from jobs.tushare_global_limiter import (
        DEFAULT_GLOBAL_RATE_PER_MIN,
        shared_tushare_limiter,
    )

    return float(shared_tushare_limiter(DEFAULT_GLOBAL_RATE_PER_MIN).wait())


def _default_on_rate_limit(ex: BaseException) -> None:
    from jobs.rate_limit import record_global_rate_limit

    record_global_rate_limit("hk_daily", 0, ex)


def _sample(codes: list[str]) -> list[str]:
    return list(codes[:SAMPLE_LIMIT])


def _base_report(
    *,
    iso: str,
    compact: str,
    dry_run: bool,
    enabled: bool,
    max_codes: int,
    budget_seconds: float,
    interval_seconds: float,
) -> dict[str, Any]:
    per_minute = (
        round(60.0 / interval_seconds, 2) if interval_seconds > 0 else None
    )
    return {
        "kind": "hk_daily_gap_fill",
        "trade_date": iso,
        "trade_date_compact": compact,
        "dry_run": dry_run,
        "enabled": enabled,
        "listed_missing_before": None,
        "planned": 0,
        "attempted": 0,
        "recovered": 0,
        "upstream_empty": 0,
        "errors": 0,
        "rate_limited": 0,
        "canonical_not_ok": 0,
        "still_missing": None,
        "not_attempted": None,
        "written_rows": 0,
        "stopped_reason": None,
        "max_codes": max_codes,
        "budget_seconds": budget_seconds,
        "interval_seconds": interval_seconds,
        "elapsed_seconds": 0.0,
        "estimated_seconds": 0.0,
        "missing_sample": [],
        "recovered_sample": [],
        "upstream_empty_sample": [],
        "error_sample": [],
        "throttle": {
            "interval_seconds": interval_seconds,
            "per_minute_ceiling": per_minute,
            "global_limiter": True,
            "policy": "hk_daily full-run ceiling 20/min; global limiter still applies",
        },
        "note": "",
    }


def _finalize(report: dict[str, Any], started: float, clock: Clock) -> dict[str, Any]:
    report["elapsed_seconds"] = round(max(0.0, clock() - started), 3)
    report["estimated_seconds"] = round(
        float(report["planned"]) * float(report["interval_seconds"]), 3
    )
    report["note"] = gap_fill_note(report)
    return report


def gap_fill_note(report: dict[str, Any]) -> str:
    """One line a quality mail can paste without interpreting raw counts."""

    reason = report.get("stopped_reason")
    if reason == "disabled":
        return "逐只补抓已关闭（FIN_DATA_HK_DAILY_GAP_FILL=0），本轮只保留整批 hk_daily。"
    if reason == "mirror_unavailable":
        return "未能读取 mirror_hk_daily，本轮不逐只补抓，避免把未知缺口打成全市场调用。"
    if reason == "hk_basic_unavailable":
        return "未能读取 hk_basic 上市清单，本轮不逐只补抓。"
    missing = report.get("listed_missing_before")
    if report.get("dry_run"):
        return (
            f"dry-run：上市缺 bar {missing} 只，计划补抓 {report.get('planned')} 只，"
            "不调用 Tushare、不写库。"
            f"按间隔 {report.get('interval_seconds')}s 估算约 "
            f"{report.get('estimated_seconds')}s（另受全局配额节流）。"
        )
    return (
        f"逐只补抓：尝试 {report.get('attempted')}，拿到 {report.get('recovered')}，"
        f"上游确认无数据 {report.get('upstream_empty')}（停牌或零成交，接口不区分），"
        f"调用失败 {report.get('errors')}，限频 {report.get('rate_limited')}，"
        f"仍缺 {report.get('still_missing')}（未打到 {report.get('not_attempted')}）。"
        f"停止原因 {reason}。"
        + (
            f" 其中 {report.get('canonical_not_ok')} 只 mirror 已写但 canonical 不是 ok。"
            if int(report.get("canonical_not_ok") or 0)
            else ""
        )
    )


def _resolve_limits(
    max_codes: int | None,
    budget_seconds: float | None,
    interval_seconds: float | None,
) -> tuple[int, float, float]:
    if max_codes is None:
        max_codes = _env_int(
            "FIN_DATA_HK_DAILY_GAP_FILL_MAX_CODES", DEFAULT_MAX_CODES
        )
    if budget_seconds is None:
        budget_seconds = _env_float(
            "FIN_DATA_HK_DAILY_GAP_FILL_BUDGET_SECONDS", DEFAULT_BUDGET_SECONDS
        )
    if interval_seconds is None:
        interval_seconds = max(
            MIN_ENV_INTERVAL_SECONDS,
            _env_float(
                "FIN_DATA_HK_DAILY_GAP_FILL_INTERVAL", DEFAULT_INTERVAL_SECONDS
            ),
        )
    return max(0, int(max_codes)), max(0.0, float(budget_seconds)), max(
        0.0, float(interval_seconds)
    )


def fill_hk_daily_listed_gaps(
    trade_date: str,
    *,
    dry_run: bool = False,
    force: bool = False,
    max_codes: int | None = None,
    budget_seconds: float | None = None,
    interval_seconds: float | None = None,
    connection: Any | None = None,
    connection_factory: Callable[[], Any] | None = None,
    fetcher: Fetcher | None = None,
    writer: Writer | None = None,
    sleeper: Sleeper | None = None,
    clock: Clock | None = None,
    limiter_wait: Callable[[], float] | None = None,
    on_rate_limit: Callable[[BaseException], None] | None = None,
) -> dict[str, Any]:
    """Fetch and write bars for listed codes missing ``trade_date``.

    ``force`` is for the operator CLI: it runs even when the nightly switch
    ``FIN_DATA_HK_DAILY_GAP_FILL`` is off. Dry-run reads the missing set and
    does not call Tushare or write.
    """

    iso, compact = trade_date_forms(trade_date)
    max_codes, budget_seconds, interval_seconds = _resolve_limits(
        max_codes, budget_seconds, interval_seconds
    )
    enabled = gap_fill_enabled()
    clock = clock or time.monotonic
    started = clock()
    report = _base_report(
        iso=iso,
        compact=compact,
        dry_run=dry_run,
        enabled=enabled,
        max_codes=max_codes,
        budget_seconds=budget_seconds,
        interval_seconds=interval_seconds,
    )
    if not enabled and not force:
        report["stopped_reason"] = "disabled"
        return _finalize(report, started, clock)

    owns_connection = connection is None
    conn = connection if connection is not None else (connection_factory or get_connection)()
    try:
        reason, codes = load_listed_missing_codes(conn, iso)
    finally:
        # 名单读完就还连接。后面的逐只请求可能要几十分钟，不能占着池里的连接。
        if owns_connection:
            conn.close()
    if reason:
        report["stopped_reason"] = reason
        return _finalize(report, started, clock)

    report["listed_missing_before"] = len(codes)
    report["missing_sample"] = _sample(codes)
    report["planned"] = min(len(codes), max_codes)
    report["still_missing"] = len(codes)
    report["not_attempted"] = len(codes)
    if dry_run:
        report["stopped_reason"] = "dry_run"
        return _finalize(report, started, clock)
    if not codes:
        report["stopped_reason"] = "complete"
        return _finalize(report, started, clock)

    fetch = fetcher or _default_fetch
    write = writer or _default_writer
    sleep = sleeper or time.sleep
    wait_global = limiter_wait or _default_limiter_wait
    note_rate_limit = on_rate_limit or _default_on_rate_limit
    from jobs.rate_limit import is_permanent, is_rate_limit

    last_at: float | None = None
    streak = 0
    stopped = "complete"
    recovered_sample: list[str] = []
    empty_sample: list[str] = []
    error_sample: list[str] = []

    def pace() -> None:
        nonlocal last_at
        now = clock()
        wait = (
            interval_seconds
            if last_at is None
            else max(0.0, interval_seconds - (now - last_at))
        )
        if wait > 0:
            sleep(wait)
        last_at = clock()
        wait_global()

    for code in codes:
        if report["attempted"] >= max_codes:
            stopped = "max_codes"
            break
        elapsed = clock() - started
        if elapsed >= budget_seconds or (
            report["attempted"] > 0 and elapsed + interval_seconds > budget_seconds
        ):
            stopped = "budget"
            break
        pace()
        report["attempted"] += 1
        try:
            rows = _bars_for_code(fetch(code, compact), code, compact)
        except Exception as ex:  # noqa: BLE001 - classify, then stop or continue
            message = f"{ex.__class__.__name__}: {ex}"[:300]
            if len(error_sample) < SAMPLE_LIMIT:
                error_sample.append(message)
            if is_rate_limit(ex):
                report["rate_limited"] += 1
                try:
                    note_rate_limit(ex)
                except Exception:  # noqa: BLE001 - downshift must not hide the stop
                    log.exception("hk_daily_gap_fill rate-limit hook failed")
                stopped = "rate_limit"
                break
            report["errors"] += 1
            if is_permanent(ex):
                stopped = "permanent"
                break
            streak += 1
            if streak >= MAX_ERROR_STREAK:
                stopped = "error_streak"
                break
            continue
        streak = 0
        if not rows:
            report["upstream_empty"] += 1
            if len(empty_sample) < SAMPLE_LIMIT:
                empty_sample.append(code)
            continue
        try:
            written = write(rows)
        except Exception as ex:  # noqa: BLE001 - stop before more upstream calls
            report["errors"] += 1
            if len(error_sample) < SAMPLE_LIMIT:
                error_sample.append(f"write {code}: {ex.__class__.__name__}: {ex}"[:300])
            stopped = "write_failed"
            break
        mirror_written = int((written or {}).get("mirror_written") or 0)
        if mirror_written <= 0:
            report["errors"] += 1
            if len(error_sample) < SAMPLE_LIMIT:
                error_sample.append(f"write {code}: mirror_written=0")
            stopped = "write_failed"
            break
        canonical_status = (written or {}).get("canonical_status")
        if canonical_status not in (None, "ok"):
            report["canonical_not_ok"] += 1
        report["recovered"] += 1
        report["written_rows"] += mirror_written
        if len(recovered_sample) < SAMPLE_LIMIT:
            recovered_sample.append(code)
        if report["attempted"] % 50 == 0:
            log.info(
                "hk_daily_gap_fill progress trade_date=%s attempted=%s recovered=%s "
                "upstream_empty=%s",
                iso,
                report["attempted"],
                report["recovered"],
                report["upstream_empty"],
            )

    report["stopped_reason"] = stopped
    report["recovered_sample"] = recovered_sample
    report["upstream_empty_sample"] = empty_sample
    report["error_sample"] = error_sample
    report["still_missing"] = len(codes) - int(report["recovered"])
    report["not_attempted"] = len(codes) - int(report["attempted"])
    return _finalize(report, started, clock)


def stamp_hk_gap_fill(integrity: dict[str, Any], report: dict[str, Any]) -> dict[str, Any]:
    """Copy catch-up counts onto hk_daily integrity checks for the quality mail."""

    brief = {
        "recovered": report.get("recovered"),
        "upstream_empty": report.get("upstream_empty"),
        "still_missing": report.get("still_missing"),
        "not_attempted": report.get("not_attempted"),
        "attempted": report.get("attempted"),
        "stopped_reason": report.get("stopped_reason"),
        "dry_run": report.get("dry_run"),
    }
    for item in integrity.get("checks") or []:
        if item.get("dataset") != "hk_daily":
            continue
        item["gap_fill_recovered"] = report.get("recovered")
        item["gap_fill_upstream_empty"] = report.get("upstream_empty")
        item["gap_fill_still_missing"] = report.get("still_missing")
        item["gap_fill_not_attempted"] = report.get("not_attempted")
        item["gap_fill_note"] = report.get("note")
        item["gap_fill"] = dict(brief)
    return integrity


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="对指定交易日补抓 hk_basic 上市但缺 bar 的港股日线"
    )
    parser.add_argument(
        "--trade-date",
        required=True,
        help="交易日，YYYYMMDD 或 YYYY-MM-DD，例如 2026-10-06",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只列出上市缺 bar 的数量和调用估算，不调 Tushare、不写库",
    )
    parser.add_argument("--max-codes", type=int, default=None)
    parser.add_argument("--budget-seconds", type=float, default=None)
    parser.add_argument("--interval-seconds", type=float, default=None)
    args = parser.parse_args(argv)
    report = fill_hk_daily_listed_gaps(
        args.trade_date,
        dry_run=args.dry_run,
        force=True,
        max_codes=args.max_codes,
        budget_seconds=args.budget_seconds,
        interval_seconds=args.interval_seconds,
    )
    print(report["note"], file=sys.stderr)
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    if report["stopped_reason"] in {"dry_run", "complete", "max_codes", "budget"}:
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
