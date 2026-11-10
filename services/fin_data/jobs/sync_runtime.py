"""Persistent run, distributed lease, failure taxonomy, and Phase 2a handlers."""

from __future__ import annotations

import json
import logging
import os
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from typing import Any, Self
from zoneinfo import ZoneInfo

from core.db_connection import get_connection
from cron.child_process import run_child
from cron.exit_codes import EXIT_PARTIAL, EXIT_SKIPPED_CONFIG
from core.job_errors import RetryableJobError
from jobs.job_manager import JobContext, append_log, get_job, mark_done, mark_failed
from jobs.sync_definitions import (
    DEFINITIONS_BY_KEY,
    US_DAILY_EMPTY_RETRY_DELAY_SECONDS,
    get_sync_definition,
    validate_definition,
)
from jobs.sync_integrity import (
    US_DAILY_LOOKBACK_OPEN_DAYS,
    apply_hk_listed_coverage_policy,
    assess_us_daily_coverage,
    check_many,
    classify_hk_listed_coverage,
    count_hk_daily_listed_equity_expected,
    count_us_daily_listed_equity_expected,
    list_prior_us_open_dates,
    resolve_check_date,
    us_daily_equity_max_gap,
)

log = logging.getLogger("fin-data.jobs.sync_runtime")
BEIJING_TZ = timezone(timedelta(hours=8))
# 容忍新上市股票尚未映射进 core_instruments 的日增量。
CLOSED_LOOP_MAX_GAP = 50
MARKET_TIMEZONES: dict[str, str] = {
    "US": "America/New_York",
    "HK": "Asia/Hong_Kong",
}
MARKET_CLOSE_TIMES: dict[str, time] = {"US": time(16, 0), "HK": time(16, 0)}


def market_cutoff_date(market: str, *, now: datetime | None = None) -> str:
    """返回市场当地已过收盘时刻的最近日期，非交易日由交易日历继续回退。

    now 可注入带时区的时间；默认使用当前 UTC 时间，市场时区自动处理夏令时。
    """
    key = market.upper()
    current = now if now is not None else datetime.now(timezone.utc)
    local_now = current.astimezone(ZoneInfo(MARKET_TIMEZONES.get(key, "Asia/Shanghai")))
    cutoff = local_now.date()
    if local_now.time() < MARKET_CLOSE_TIMES.get(key, time(15, 0)):
        cutoff -= timedelta(days=1)
    return cutoff.isoformat()


class LeaseBusyError(RuntimeError):
    """Another process owns the logical concurrency key."""


class PartialSyncError(RuntimeError):
    """The writer returned but the acceptance gate found gaps."""


class UpstreamEmptyRetry(RetryableJobError):
    """A calendar trade day came back empty or incomplete and may fill in later.

    This is only for ``us_daily``. Weekends and holidays are not requested:
    the trade calendar resolves the cutoff to the last open day first. An
    empty page, or a page below the independent coverage bar, does not advance
    the watermark. The worker requeues until ``max_retry`` and then leaves the
    run failed. The class name stays on the ``upstream_empty`` retry path.
    """

    def __init__(self, message: str, *, retry_after_seconds: int) -> None:
        super().__init__(message)
        self.retry_after_seconds = max(0, int(retry_after_seconds))


@dataclass(frozen=True)
class SyncOutcome:
    status: str
    gap_count: int = 0
    summary: dict[str, Any] | None = None


def _now() -> datetime:
    return datetime.now(BEIJING_TZ).replace(tzinfo=None)


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def classify_failure(exc: BaseException) -> str:
    text = f"{exc.__class__.__name__}: {exc}".lower()
    if "empty" in text or "空响应" in text or "no rows" in text:
        return "upstream_empty"
    if (
        "频率超限" in str(exc)
        or "限频" in str(exc)
        or "rate limit" in text
        or "429" in text
    ):
        return "rate_limit"
    if "timeout" in text or "timed out" in text:
        return "timeout"
    if any(
        token in text
        for token in (
            "pymysql",
            "operationalerror",
            "integrityerror",
            "database",
            "sql",
        )
    ):
        return "db_error"
    if isinstance(exc, LeaseBusyError):
        return "concurrency"
    if isinstance(exc, PartialSyncError):
        return "data_gap"
    if any(
        token in text
        for token in ("mapping", "invalid", "parse", "quality", "gap_count")
    ):
        return "data_error"
    if isinstance(exc, (KeyError, ValueError)):
        return "config_error"
    return "unknown"


def _definition_params(definition: dict[str, Any], *, dry_run: bool) -> dict[str, Any]:
    return {
        "handler": "versioned_sync",
        "sync_definition_key": definition["definition_key"],
        "sync_definition_version": int(definition["version"]),
        "sync_definition_id": int(definition["id"]),
        "concurrency_key": definition["concurrency_key"],
        "dry_run": bool(dry_run),
    }


def create_sync_job(
    definition: dict[str, Any],
    *,
    trigger_kind: str,
    dry_run: bool,
    run_key: str,
    claimed: bool = False,
) -> dict[str, Any]:
    """Atomically create the ops job and its richer sync-run row."""

    now = _now()
    status = "running" if claimed else "pending"
    params = _definition_params(definition, dry_run=dry_run)
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO `ops_jobs` "
            "(`type`,`scope`,`status`,`progress`,`total`,`done`,`retry_count`,`max_retry`,"
            "`priority`,`cron_expr`,`params`,`started_at`,`heartbeat_at`) "
            "VALUES ('refresh','sync_definition',%s,0,1,0,0,%s,10,%s,%s,%s,%s)",
            (
                status,
                int((definition.get("retry_policy") or {}).get("max_attempts") or 3),
                definition.get("cron_expr"),
                _dumps(params),
                now if claimed else None,
                now if claimed else None,
            ),
        )
        job_id = int(cur.lastrowid)
        cur.execute(
            "INSERT INTO `ops_sync_runs` "
            "(`job_id`,`definition_id`,`definition_key`,`definition_version`,`run_key`,"
            "`dataset`,`market`,`concurrency_key`,`trigger_kind`,`status`,`dry_run`,`started_at`) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                job_id,
                int(definition["id"]),
                definition["definition_key"],
                int(definition["version"]),
                run_key,
                definition["dataset"],
                definition["market"],
                definition["concurrency_key"],
                trigger_kind,
                "running" if claimed else "pending",
                1 if dry_run else 0,
                now if claimed else None,
            ),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    append_log(
        job_id,
        "INFO",
        f"sync_run created definition={definition['definition_key']}@{definition['version']} "
        f"trigger={trigger_kind} dry_run={dry_run}",
    )
    job = get_job(job_id)
    if not job:
        raise RuntimeError(f"created ops job {job_id} is not readable")
    return job


def enqueue_definition(
    definition_key: str,
    version: int | None = None,
    *,
    trigger_kind: str = "schedule",
    dry_run: bool = False,
    run_key: str | None = None,
) -> dict[str, Any] | None:
    definition = get_sync_definition(definition_key, version)
    if not definition:
        raise KeyError(
            f"sync definition not found: {definition_key}@{version or 'current'}"
        )
    if trigger_kind == "schedule" and (
        not definition.get("enabled") or definition.get("activation_state") != "active"
    ):
        log.info(
            "skip inactive sync definition %s@%s", definition_key, definition["version"]
        )
        return None
    if run_key is None:
        run_key = f"{trigger_kind}:{_now():%Y%m%dT%H%M}"
        if trigger_kind != "schedule":
            run_key += f":{uuid.uuid4()}"
    try:
        return create_sync_job(
            definition,
            trigger_kind=trigger_kind,
            dry_run=dry_run,
            run_key=run_key,
        )
    except Exception as exc:
        if "duplicate" in str(exc).lower() or "1062" in str(exc):
            log.info("deduplicated sync run %s %s", definition_key, run_key)
            return None
        raise


def _set_run(
    job_id: int,
    status: str,
    *,
    gap_count: int = 0,
    error_class: str | None = None,
    error_message: str | None = None,
    summary: dict[str, Any] | None = None,
) -> None:
    now = _now()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "UPDATE `ops_sync_runs` SET status=%s,gap_count=%s,error_class=%s,"
            "error_message=%s,summary=%s,started_at=COALESCE(started_at,%s),"
            "finished_at=%s WHERE job_id=%s",
            (
                status,
                max(0, int(gap_count)),
                error_class,
                (error_message or "")[:4000] or None,
                _dumps(summary) if summary is not None else None,
                now,
                now if status in {"success", "failed", "partial", "skipped"} else None,
                int(job_id),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def record_worker_failure(job_id: int, exc: BaseException) -> None:
    """Best-effort terminal sync-run update for failures outside the adapter."""

    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT status FROM `ops_sync_runs` WHERE job_id=%s", (int(job_id),)
        )
        row = cur.fetchone()
    except Exception:  # noqa: BLE001 - the worker must preserve its original error
        return
    finally:
        conn.close()
    if not row or dict(row).get("status") in {"failed", "partial"}:
        return
    try:
        _set_run(
            job_id,
            "failed",
            error_class=classify_failure(exc),
            error_message=str(exc),
        )
    except Exception:
        log.exception("failed to update ops_sync_runs for job=%s", job_id)


def acquire_lease(concurrency_key: str, job_id: int, *, ttl_seconds: int = 300) -> str:
    from core.db_config import is_mysql

    token = str(uuid.uuid4())
    now = _now()
    expires = now + timedelta(seconds=max(30, int(ttl_seconds)))
    conn = get_connection()
    lease_sql = (
        "INSERT INTO `ops_job_leases` "
        "(`concurrency_key`,`owner_token`,`job_id`,`acquired_at`,`heartbeat_at`,`expires_at`) "
        "VALUES (%s,%s,%s,%s,%s,%s) "
        + (
            "ON DUPLICATE KEY UPDATE "
            "`owner_token`=IF(`expires_at`<=VALUES(`acquired_at`),VALUES(`owner_token`),`owner_token`),"
            "`job_id`=IF(`expires_at`<=VALUES(`acquired_at`),VALUES(`job_id`),`job_id`),"
            "`acquired_at`=IF(`expires_at`<=VALUES(`acquired_at`),VALUES(`acquired_at`),`acquired_at`),"
            "`heartbeat_at`=IF(`expires_at`<=VALUES(`acquired_at`),VALUES(`heartbeat_at`),`heartbeat_at`),"
            "`expires_at`=IF(`expires_at`<=VALUES(`acquired_at`),VALUES(`expires_at`),`expires_at`)"
            if is_mysql()
            else "ON CONFLICT(`concurrency_key`) DO UPDATE SET "
            "`owner_token`=CASE WHEN `expires_at`<=excluded.acquired_at THEN excluded.owner_token ELSE `owner_token` END,"
            "`job_id`=CASE WHEN `expires_at`<=excluded.acquired_at THEN excluded.job_id ELSE `job_id` END,"
            "`acquired_at`=CASE WHEN `expires_at`<=excluded.acquired_at THEN excluded.acquired_at ELSE `acquired_at` END,"
            "`heartbeat_at`=CASE WHEN `expires_at`<=excluded.acquired_at THEN excluded.heartbeat_at ELSE `heartbeat_at` END,"
            "`expires_at`=CASE WHEN `expires_at`<=excluded.acquired_at THEN excluded.expires_at ELSE `expires_at` END"
        )
    )
    try:
        cur = conn.cursor()
        cur.execute(
            lease_sql,
            (concurrency_key, token, int(job_id), now, now, expires),
        )
        cur.execute(
            "SELECT owner_token FROM `ops_job_leases` WHERE concurrency_key=%s",
            (concurrency_key,),
        )
        row = dict(cur.fetchone() or {})
        conn.commit()
        if row.get("owner_token") != token:
            raise LeaseBusyError(f"concurrency_key busy: {concurrency_key}")
        return token
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def heartbeat_lease(
    concurrency_key: str, owner_token: str, *, ttl_seconds: int = 300
) -> bool:
    now = _now()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "UPDATE `ops_job_leases` SET heartbeat_at=%s,expires_at=%s "
            "WHERE concurrency_key=%s AND owner_token=%s",
            (
                now,
                now + timedelta(seconds=max(30, int(ttl_seconds))),
                concurrency_key,
                owner_token,
            ),
        )
        conn.commit()
        return int(cur.rowcount or 0) == 1
    finally:
        conn.close()


def release_lease(concurrency_key: str, owner_token: str) -> None:
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "DELETE FROM `ops_job_leases` WHERE concurrency_key=%s AND owner_token=%s",
            (concurrency_key, owner_token),
        )
        conn.commit()
    finally:
        conn.close()


class LeaseGuard:
    def __init__(self, concurrency_key: str, job_id: int, ttl_seconds: int = 300):
        self.concurrency_key = concurrency_key
        self.job_id = job_id
        self.ttl_seconds = max(30, int(ttl_seconds))
        self.token: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def __enter__(self) -> Self:
        self.token = acquire_lease(
            self.concurrency_key,
            self.job_id,
            ttl_seconds=self.ttl_seconds,
        )
        self._thread = threading.Thread(
            target=self._heartbeat_loop,
            name=f"sync-lease-{self.job_id}",
            daemon=True,
        )
        self._thread.start()
        return self

    def _heartbeat_loop(self) -> None:
        interval = max(10, self.ttl_seconds // 3)
        while not self._stop.wait(interval):
            try:
                if not self.token or not heartbeat_lease(
                    self.concurrency_key,
                    self.token,
                    ttl_seconds=self.ttl_seconds,
                ):
                    log.error(
                        "lease heartbeat lost key=%s job=%s",
                        self.concurrency_key,
                        self.job_id,
                    )
                    return
            except Exception:
                log.exception(
                    "lease heartbeat failed key=%s job=%s",
                    self.concurrency_key,
                    self.job_id,
                )

    def __exit__(self, *_args: object) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2)
        if self.token:
            release_lease(self.concurrency_key, self.token)


def _datasets(definition: dict[str, Any]) -> list[str]:
    if definition["definition_key"] == "a_eod_bundle":
        return ["a_daily", "a_daily_basic", "adj_factor"]
    return [
        part.strip() for part in str(definition["dataset"]).split("+") if part.strip()
    ]


def _dry_run(definition: dict[str, Any]) -> SyncOutcome:
    code_definition = DEFINITIONS_BY_KEY.get(definition["definition_key"])
    errors = (
        ["definition is absent from code registry"]
        if code_definition is None
        else validate_definition(code_definition)
    )
    summary: dict[str, Any] = {
        "definition_valid": not errors,
        "validation_errors": errors,
        "activation_state": definition.get("activation_state"),
        "enabled": bool(definition.get("enabled")),
        "no_upstream_calls": True,
        "watermark_advanced": False,
    }
    if errors:
        return SyncOutcome("failed", summary=summary)
    readiness = (definition.get("params") or {}).get("readiness", "ready")
    if readiness != "ready":
        summary["integrity"] = {
            "status": "SKIP",
            "reason": (definition.get("params") or {}).get("blocker") or readiness,
        }
        return SyncOutcome("skipped", summary=summary)
    datasets = [
        item
        for item in _datasets(definition)
        if item in {"a_daily", "a_daily_basic", "adj_factor", "hk_daily", "us_daily"}
    ]
    if not datasets:
        summary["integrity"] = {
            "status": "SKIP",
            "reason": "definition validation only; dataset-specific completion probe runs after real crawl",
        }
        return SyncOutcome("skipped", summary=summary)
    integrity = check_many(datasets, definition["market"])
    summary["integrity"] = integrity
    gap_count = int(integrity.get("gap_count") or 0)
    if integrity["status"] == "FAIL":
        return SyncOutcome("partial", gap_count=gap_count, summary=summary)
    if integrity["status"] == "SKIP":
        return SyncOutcome("skipped", summary=summary)
    return SyncOutcome("success", summary=summary)


def _advance_all_watermarks(definition: dict[str, Any], trade_date: str) -> list[str]:
    from sync.watermark import advance_watermark, build_watermark_key

    target_by_dataset = {
        "a_daily": "market_daily_kline",
        "a_daily_basic": "market_daily_basic",
        "adj_factor": "market_adj_factor",
        "hk_daily": "market_daily_kline",
        "us_daily": "market_daily_kline",
    }
    advanced: list[str] = []
    conn = get_connection()
    try:
        for dataset in _datasets(definition):
            target = target_by_dataset.get(dataset)
            if not target:
                continue
            key = build_watermark_key(dataset, definition["market"], "ALL", "tushare")
            advance_watermark(
                conn,
                target=target,
                source="tushare",
                watermark_key=key,
                last_complete_date=trade_date,
            )
            advanced.append(key)
        conn.commit()
        return advanced
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _legacy_mirror_refresh(definition: dict[str, Any]) -> SyncOutcome:
    from data_mirror._cron import a_share_canonical_failures, pull_one_day_detailed

    params = definition.get("params") or {}
    sources = list(params.get("sources") or [])
    if not sources:
        raise ValueError("legacy_mirror_refresh requires params.sources")
    conn = get_connection()
    try:
        calendar = resolve_check_date(
            conn,
            definition["market"],
            requested=market_cutoff_date(definition["market"]),
        )
    finally:
        conn.close()
    if calendar["status"] != "READY" or not calendar.get("trade_date"):
        raise ValueError(f"authoritative calendar unavailable: {calendar}")
    trade_date = str(calendar["trade_date"])
    pulls = [
        pull_one_day_detailed(source, trade_date.replace("-", "")) for source in sources
    ]
    for item in pulls:
        if int(item.get("rows_received") or 0) <= 0:
            raise RuntimeError(
                f"upstream empty source={item.get('source')} trade_date={trade_date}"
            )
        if str(item.get("status") or "").startswith("fail"):
            raise RuntimeError(f"upstream failure: {item}")
    gap_fill = None
    if definition["market"] == "HK":
        # 日更先 tushare hk_daily(trade_date=) 一次全市场，不分页，也不按板块过滤。
        # 整批写入后，对 hk_basic 上市但 mirror 缺 bar 的代码再按 ts_code 补一轮。
        # nightly=True 把本轮压在 240 只 / 720 秒，环境变量只能再缩短，不能拉长。
        # 这条任务没有墙钟超时（租约靠心跳续），但占着 sync_definition，会挡住
        # 同时段的其它 versioned sync。22:40 K 线统计和 23:30 质检不走这把锁。
        # 完整性在补抓返回之后才统计。覆盖率 bps 不变。
        # Tushare 单只为空时再问东财/腾讯；确认无成交记 gap_no_trade，不改 78/74/90。
        # expected 仍是 hk_basic 上市股票，不能用本次上游行数，否则缺的名字永远 PASS。
        # 不把 Stooq 接进这条链路：导入脚本只读 hkex stocks，且不能写不复权 mirror。
        if "hk_daily" in sources:
            from jobs.hk_daily_gap_fill import (
                fill_hk_daily_listed_gaps,
                stamp_hk_gap_fill,
            )

            gap_fill = fill_hk_daily_listed_gaps(
                trade_date,
                connection_factory=get_connection,
                nightly=True,
                include_inactive=False,
            )
            log.info("hk_daily_gap_fill %s", gap_fill.get("note"))
        count_conn = get_connection()
        try:
            expected = count_hk_daily_listed_equity_expected(count_conn)
        finally:
            count_conn.close()
        upstream_rows = sum(int(p.get("rows_received") or 0) for p in pulls)
        if not expected:
            integrity = {
                "status": "FAIL",
                "gap_count": 1,
                "checks": [
                    {
                        **classify_hk_listed_coverage(expected, 0),
                        "dataset": "hk_daily",
                        "market": "HK",
                        "trade_date": trade_date,
                        "upstream_rows_received": upstream_rows,
                    }
                ],
            }
        else:
            integrity = apply_hk_listed_coverage_policy(
                check_many(
                    _datasets(definition),
                    definition["market"],
                    trade_date=trade_date,
                    expected_rows=expected,
                    max_gap=expected,
                    log_gap=False,
                )
            )
            for item in integrity.get("checks") or []:
                item["upstream_rows_received"] = upstream_rows
        if gap_fill is not None:
            stamp_hk_gap_fill(integrity, gap_fill)
    else:
        integrity = check_many(
            _datasets(definition), definition["market"], trade_date=trade_date
        )
    summary = {"trade_date": trade_date, "pulls": pulls, "integrity": integrity}
    if definition["market"] == "HK":
        summary["upstream_rows_received"] = sum(
            int(item.get("rows_received") or 0) for item in pulls
        )
        summary["listed_expected"] = expected
        if gap_fill is not None:
            summary["hk_daily_gap_fill"] = gap_fill
    gaps = int(integrity.get("gap_count") or 0)
    if definition["market"] != "HK" and gaps:
        return SyncOutcome("partial", gap_count=gaps, summary=summary)
    if integrity["status"] != "PASS":
        return SyncOutcome("partial", gap_count=gaps, summary=summary)
    # A 股：canonical 不是 ok 时不得记成功，也不得推进 ALL 水位。
    # 港股、美股仍按上面的 integrity 口径，不在这里加严。
    if str(definition.get("market") or "").upper() == "A":
        a_failures = a_share_canonical_failures(pulls)
        if a_failures:
            summary["a_share_canonical_ok"] = False
            summary["a_share_alert"] = (
                "canonical_status is not ok; A ALL watermark not advanced"
            )
            summary["a_share_failures"] = [
                {
                    "source": item.get("source"),
                    "trade_date": item.get("trade_date"),
                    "canonical_status": item.get("canonical_status"),
                    "status": item.get("status"),
                }
                for item in a_failures
            ]
            log.error(
                "alert=a_share_canonical status=not_ok market=A failures=%s "
                "watermark_advanced=0",
                summary["a_share_failures"],
            )
            return SyncOutcome(
                "partial",
                gap_count=max(gaps, len(a_failures)),
                summary=summary,
            )
    summary["watermarks_advanced"] = _advance_all_watermarks(definition, trade_date)
    return SyncOutcome("success", summary=summary)


def _us_daily_retry_delay_seconds(definition: dict[str, Any]) -> int:
    return int(
        (definition.get("retry_policy") or {}).get("delay_seconds")
        or US_DAILY_EMPTY_RETRY_DELAY_SECONDS
    )


def _repair_us_daily_lookback(trade_date: str) -> list[dict[str, Any]]:
    """Re-pull recent open days that are still under the coverage bar.

    Upsert is INSERT OR REPLACE / MySQL REPLACE. This does not delete rows
    that the short page omitted. A day with no independent baseline is left
    alone. A day that is still short after the refetch is alerted and does
    not, by itself, block today's watermark.
    """

    from data_mirror._cron import pull_one_day_detailed

    conn = get_connection()
    try:
        days = list_prior_us_open_dates(
            conn, trade_date, US_DAILY_LOOKBACK_OPEN_DAYS
        )
        pending: list[tuple[str, dict[str, Any]]] = []
        for day in reversed(days):
            verdict = assess_us_daily_coverage(conn, day)
            pending.append((day, verdict))
    finally:
        conn.close()

    repairs: list[dict[str, Any]] = []
    for day, before in pending:
        if before.get("status") == "PASS" or before.get("reason") in {
            "us_daily_baseline_unavailable",
            "us_daily_mirror_unreadable",
        }:
            repairs.append({"trade_date": day, "action": "skip", "before": before})
            continue
        report = pull_one_day_detailed(
            "us_daily", day.replace("-", ""), page_size=8000
        )
        conn = get_connection()
        try:
            after = assess_us_daily_coverage(
                conn,
                day,
                rows_received=int(report.get("rows_received") or 0),
            )
        finally:
            conn.close()
        item = {
            "trade_date": day,
            "action": "refetch",
            "before": before,
            "after": after,
            "report_status": report.get("status"),
            "rows_received": report.get("rows_received"),
        }
        repairs.append(item)
        if after.get("status") != "PASS":
            log.error(
                "alert=us_daily_lookback_short trade_date=%s baseline=%s "
                "baseline_date=%s rows=%s coverage=%s drop=%s status=%s",
                day,
                after.get("baseline_rows"),
                after.get("baseline_date"),
                after.get("actual_rows"),
                after.get("coverage"),
                after.get("drop"),
                report.get("status"),
            )
    return repairs


def _us_daily_incremental(definition: dict[str, Any]) -> SyncOutcome:
    """Synchronize one US trade date with paged all-market pulls.

    Fetch 8,000 rows per page until a short page, then write mirror/canonical.
    Coverage uses an earlier open day's stored row count (or listed us_basic
    when no mirror history exists), never today's just-written rows. Below
    95%, or a drop of more than 20% versus that baseline, raises
    ``UpstreamEmptyRetry`` and does not advance the watermark. Listed-equity
    ``expected_rows`` is the same baseline session. Recent open days that
    still fail the bar are re-fetched first.
    """

    from data_mirror._cron import pull_one_day_detailed

    conn = get_connection()
    try:
        calendar = resolve_check_date(
            conn,
            definition["market"],
            requested=market_cutoff_date(definition["market"]),
        )
    finally:
        conn.close()
    if calendar["status"] != "READY" or not calendar.get("trade_date"):
        raise ValueError(f"authoritative calendar unavailable: {calendar}")
    trade_date = str(calendar["trade_date"])
    lookback = _repair_us_daily_lookback(trade_date)
    report = pull_one_day_detailed(
        "us_daily", trade_date.replace("-", ""), page_size=8000
    )
    if str(report.get("status") or "").startswith("fail"):
        raise RuntimeError(f"upstream failure: {report}")
    received = int(report.get("rows_received") or 0)
    delay = _us_daily_retry_delay_seconds(definition)
    if received <= 0:
        # 日历已经把周末和休市日退回到上一个开市日。这里的空表是「该开市日
        # 还没有行」，不是把休市日记成成功。延迟重试耗尽后仍失败，不推进水位。
        raise UpstreamEmptyRetry(
            f"upstream empty source=us_daily trade_date={trade_date}",
            retry_after_seconds=delay,
        )
    conn = get_connection()
    try:
        coverage = assess_us_daily_coverage(
            conn, trade_date, rows_received=received
        )
        expected = count_us_daily_listed_equity_expected(conn, trade_date)
    finally:
        conn.close()
    if coverage.get("status") != "PASS":
        log.error(
            "alert=us_daily_coverage status=%s reason=%s trade_date=%s "
            "rows=%s baseline=%s baseline_date=%s baseline_source=%s "
            "coverage=%s drop=%s rows_received=%s watermark_advanced=0",
            coverage.get("status"),
            coverage.get("reason"),
            trade_date,
            coverage.get("actual_rows"),
            coverage.get("baseline_rows"),
            coverage.get("baseline_date"),
            coverage.get("baseline_source"),
            coverage.get("coverage"),
            coverage.get("drop"),
            received,
        )
        raise UpstreamEmptyRetry(
            "upstream incomplete source=us_daily "
            f"trade_date={trade_date} rows={coverage.get('actual_rows')} "
            f"baseline={coverage.get('baseline_rows')} "
            f"coverage={coverage.get('coverage')} reason={coverage.get('reason')}",
            retry_after_seconds=delay,
        )
    if coverage.get("upstream_short"):
        log.error(
            "alert=us_daily_rows_received_short trade_date=%s rows_received=%s "
            "stored_rows=%s baseline=%s",
            trade_date,
            received,
            coverage.get("actual_rows"),
            coverage.get("baseline_rows"),
        )
    if expected != received:
        log.info(
            "us_daily listed_equity expected_rows=%d rows_received=%d trade_date=%s",
            expected,
            received,
            trade_date,
        )
    max_gap = us_daily_equity_max_gap(expected, floor=CLOSED_LOOP_MAX_GAP)
    integrity = check_many(
        ["us_daily"],
        "US",
        trade_date=trade_date,
        expected_rows=expected,
        max_gap=max_gap,
    )
    gaps = int(integrity.get("gap_count") or 0)
    summary = {
        "trade_date": trade_date,
        "report": report,
        "integrity": integrity,
        "us_daily_coverage": coverage,
        "us_daily_lookback": lookback,
    }
    if integrity["status"] != "PASS":
        return SyncOutcome("partial", gap_count=gaps, summary=summary)
    summary["watermarks_advanced"] = _advance_all_watermarks(definition, trade_date)
    return SyncOutcome("success", summary=summary)


def _legacy_crawl(definition: dict[str, Any]) -> SyncOutcome:
    from cron.cron_store import SOURCE_COMMANDS

    params = definition.get("params") or {}
    source_id = str(params.get("source_id") or "")
    command = SOURCE_COMMANDS.get(source_id)
    if not command:
        raise ValueError(f"SOURCE_COMMANDS has no entry for {source_id}")
    timeout = int(params.get("timeout_seconds") or 1800)
    completed = run_child(
        command,
        cwd=os.path.dirname(os.path.dirname(__file__)),
        timeout=timeout,
    )
    if completed.returncode in (EXIT_SKIPPED_CONFIG, EXIT_PARTIAL):
        return SyncOutcome(
            "skipped" if completed.returncode == EXIT_SKIPPED_CONFIG else "partial",
            summary={
                "source_id": source_id,
                "exit_code": completed.returncode,
                "output_tail": ((completed.stdout or "") + (completed.stderr or ""))[-2000:],
                "watermark_advanced": False,
            },
        )
    if completed.returncode != 0:
        error = (completed.stderr or completed.stdout or "crawl failed")[-2000:]
        raise RuntimeError(f"crawl {source_id} exit={completed.returncode}: {error}")
    output = (completed.stdout or "").strip()
    if not output:
        raise RuntimeError(f"upstream empty crawl output source={source_id}")
    try:
        payload = json.loads(output.splitlines()[-1])
    except (TypeError, ValueError) as exc:
        raise RuntimeError(f"crawl {source_id} returned non-JSON summary") from exc
    fetched = _fetched_count(payload)
    if fetched <= 0:
        raise RuntimeError(f"upstream empty crawl payload source={source_id}")
    probes = _completion_probes(params.get("completion_probes") or [])
    complete_dates = [
        str(item["max_date"])[:10] for item in probes if item.get("max_date")
    ]
    if not complete_dates:
        raise RuntimeError(f"crawl completion probe empty source={source_id}")
    completion_date = min(complete_dates)
    watermark = _advance_event_watermark(
        definition, completion_date, probes[0]["table"]
    )
    return SyncOutcome(
        "success",
        summary={
            "source_id": source_id,
            "exit_code": completed.returncode,
            "fetched": fetched,
            "completion_probes": probes,
            "output_tail": output[-2000:],
            "watermark_advanced": watermark,
        },
    )


def _fetched_count(payload: Any) -> int:
    """合计 ``fetched`` 与 ``*_fetched``。其它计数字段不参与。

    目录类采集必须自己打出 ``fetched``（合格行数）。``qualified`` /
    ``etf_written`` 不是这个契约：两者相加会重复计数，``*_written`` 与
    ``written`` 表示写入而不是上游行数，故意忽略。
    """
    if isinstance(payload, dict):
        total = 0
        for key, value in payload.items():
            if key == "fetched" or key.endswith("_fetched"):
                try:
                    total += int(value or 0)
                except (TypeError, ValueError):
                    pass
            elif isinstance(value, (dict, list)):
                total += _fetched_count(value)
        return total
    if isinstance(payload, list):
        return sum(_fetched_count(item) for item in payload)
    return 0


def _completion_probes(specs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not specs:
        raise ValueError("legacy_crawl requires completion_probes before activation")
    conn = get_connection()
    try:
        cur = conn.cursor()
        output: list[dict[str, Any]] = []
        for spec in specs:
            table = str(spec.get("table") or "")
            column = str(spec.get("date_column") or "")
            if (
                not table.replace("_", "").isalnum()
                or not column.replace("_", "").isalnum()
            ):
                raise ValueError(f"invalid completion probe: {spec}")
            cur.execute(f"SELECT MAX(`{column}`) AS d FROM `{table}`")
            row = cur.fetchone() or {}
            value = row.get("d") if hasattr(row, "get") else row[0]
            output.append({"table": table, "date_column": column, "max_date": value})
        return output
    finally:
        conn.close()


def _advance_event_watermark(
    definition: dict[str, Any], completion_date: str, target: str
) -> str:
    from sync.watermark import advance_watermark, build_watermark_key

    source = str(
        (definition.get("source_policy") or {}).get("primary") or "existing_crawl"
    )
    key = build_watermark_key(
        str(definition["dataset"]), definition["market"], "ALL", source
    )
    conn = get_connection()
    try:
        advance_watermark(
            conn,
            target=target,
            source=source,
            watermark_key=key,
            last_complete_date=completion_date,
        )
        conn.commit()
        return key
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _conditional_repair(definition: dict[str, Any]) -> SyncOutcome:
    params = definition.get("params") or {}
    datasets = list(params.get("datasets") or [])
    integrity = check_many(
        datasets,
        definition["market"],
        sample_limit=int(params.get("max_symbols") or 100),
    )
    gaps = int(integrity.get("gap_count") or 0)
    if gaps == 0:
        return SyncOutcome(
            "success", summary={"integrity": integrity, "repair_jobs": []}
        )
    samples: dict[str, None] = {}
    trade_date = None
    for check in integrity.get("checks") or []:
        trade_date = trade_date or check.get("trade_date")
        for item in check.get("gap_sample") or []:
            if item.get("symbol"):
                samples[str(item["symbol"])] = None
    max_symbols = int(params.get("max_symbols") or 100)
    if not trade_date or not samples or gaps > max_symbols:
        return SyncOutcome(
            "partial",
            gap_count=gaps,
            summary={
                "integrity": integrity,
                "repair_jobs": [],
                "reason": "gap exceeds safe repair limit",
            },
        )
    from jobs.job_manager import create_job

    repair = create_job(
        "backfill",
        "daily_kline",
        {
            "start_date": trade_date,
            "end_date": trade_date,
            "ts_codes": list(samples),
            "markets": ["A"],
            "source": "phase2a_conditional_repair",
        },
    )
    return SyncOutcome(
        "partial",
        gap_count=gaps,
        summary={"integrity": integrity, "repair_jobs": [repair["id"]]},
    )


def run_phase2a_quality_gate(definition: dict[str, Any]) -> SyncOutcome:
    from quality.quality_store import has_alert_today, insert_alert, insert_result

    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT id,job_id,definition_key,gap_count FROM `ops_sync_runs` "
            "WHERE finished_at>=DATE_SUB(NOW(), INTERVAL 1 DAY) "
            "AND status='success' AND gap_count>0 ORDER BY id",
        )
        false_green = [dict(row) for row in cur.fetchall()]
        cur.execute(
            "INSERT INTO `ops_quality_checks` "
            "(`scope`,`name`,`check_type`,`rule`,`threshold`,`schedule`,`enabled`) "
            "VALUES ('phase2a.scheduler','daily_key_gate','sync_gate',%s,'0','30 23 * * *',0) "
            "ON DUPLICATE KEY UPDATE `schedule`=VALUES(`schedule`),`enabled`=0",
            (_dumps({"source": "ops_sync_runs+core_trade_calendar"}),),
        )
        cur.execute(
            "SELECT id FROM `ops_quality_checks` "
            "WHERE scope='phase2a.scheduler' AND name='daily_key_gate'",
        )
        check_id = int(cur.fetchone()["id"])
        conn.commit()
    finally:
        conn.close()
    integrity = check_many(["a_daily", "a_daily_basic", "adj_factor"], "A")
    gaps = int(integrity.get("gap_count") or 0)
    failed = bool(false_green) or integrity["status"] == "FAIL" or gaps > 0
    details = {"false_green_runs": false_green, "integrity": integrity}
    result_id = insert_result(
        check_id,
        "phase2a.scheduler",
        "fail" if failed else "pass",
        0.0 if failed else 100.0,
        details,
    )
    if failed and not has_alert_today(check_id, "phase2a.scheduler"):
        insert_alert(
            result_id,
            "error",
            f"alert=phase2a_quality_gate gap_count={gaps} false_green={len(false_green)}",
            channel="log+email",
            status="pending",
        )
    if failed:
        return SyncOutcome("partial", gap_count=gaps, summary=details)
    return SyncOutcome("success", summary=details)


def _execute_adapter(definition: dict[str, Any], dry_run: bool) -> SyncOutcome:
    if dry_run:
        return _dry_run(definition)
    adapter = str((definition.get("params") or {}).get("adapter") or "")
    if adapter == "legacy_mirror_refresh":
        return _legacy_mirror_refresh(definition)
    if adapter == "us_daily_incremental":
        return _us_daily_incremental(definition)
    if adapter == "legacy_crawl":
        return _legacy_crawl(definition)
    if adapter == "conditional_repair":
        return _conditional_repair(definition)
    if adapter == "quality_gate":
        return run_phase2a_quality_gate(definition)
    raise ValueError(f"definition adapter is not executable: {adapter}")


def versioned_sync(ctx: JobContext) -> str:
    params = dict(ctx.params())
    key = str(params.get("sync_definition_key") or "")
    version = int(params.get("sync_definition_version") or 0)
    definition = get_sync_definition(key, version)
    if not definition:
        raise KeyError(f"sync definition not found: {key}@{version}")
    dry_run = bool(params.get("dry_run"))
    _set_run(ctx.job_id, "running")
    ctx.step(
        "sync_definition", status="running", details={"key": key, "version": version}
    )
    try:
        with LeaseGuard(definition["concurrency_key"], ctx.job_id):
            outcome = _execute_adapter(definition, dry_run)
    except Exception as exc:
        error_class = classify_failure(exc)
        _set_run(
            ctx.job_id,
            "failed",
            error_class=error_class,
            error_message=str(exc),
            summary={"definition": f"{key}@{version}", "dry_run": dry_run},
        )
        ctx.log(
            f"alert=sync_phase2a status=failed definition={key}@{version} "
            f"error_class={error_class} error={str(exc)[:500]}",
            "ERROR",
        )
        raise
    summary = outcome.summary or {}
    terminal_error_class = None
    terminal_error_message = None
    if outcome.status == "partial" or outcome.gap_count > 0:
        terminal_error_class = "data_gap"
        terminal_error_message = f"integrity gate failed gap_count={outcome.gap_count}"
    elif outcome.status == "failed":
        terminal_error_class = "data_error"
        terminal_error_message = "adapter returned failed outcome"
    _set_run(
        ctx.job_id,
        outcome.status,
        gap_count=outcome.gap_count,
        error_class=terminal_error_class,
        error_message=terminal_error_message,
        summary=summary,
    )
    ctx.progress(
        done=1,
        total=1,
        cursor={"definition": key, "version": version, "outcome": outcome.status},
    )
    ctx.step(
        "sync_definition",
        status="done" if outcome.status in {"success", "skipped"} else "failed",
        progress=100,
        details={
            "status": outcome.status,
            "gap_count": outcome.gap_count,
            "summary": summary,
        },
    )
    if outcome.status in {"failed", "partial"} or outcome.gap_count > 0:
        ctx.log(
            f"alert=sync_phase2a status={outcome.status} definition={key}@{version} "
            f"gap_count={outcome.gap_count}",
            "WARN",
        )
        raise PartialSyncError(
            f"definition={key}@{version} status={outcome.status} gap_count={outcome.gap_count}"
        )
    ctx.log(
        f"sync_phase2a status={outcome.status} definition={key}@{version} "
        f"gap_count={outcome.gap_count} dry_run={dry_run}"
    )
    return "done"


def execute_manual_definition(
    definition_key: str, *, dry_run: bool = True
) -> dict[str, Any]:
    definition = get_sync_definition(definition_key)
    if not definition:
        raise KeyError(definition_key)
    run_key = f"manual:{_now():%Y%m%dT%H%M%S}:{uuid.uuid4()}"
    job = create_sync_job(
        definition,
        trigger_kind="manual",
        dry_run=dry_run,
        run_key=run_key,
        claimed=True,
    )
    ctx = JobContext(job)
    try:
        versioned_sync(ctx)
    except Exception as exc:  # noqa: BLE001 - persist any manual-run failure
        mark_failed(int(job["id"]), f"{classify_failure(exc)}: {exc}")
    else:
        mark_done(int(job["id"]))
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT * FROM `ops_sync_runs` WHERE job_id=%s", (int(job["id"]),))
        run = dict(cur.fetchone() or {})
        if run.get("summary") and not isinstance(run["summary"], dict):
            run["summary"] = json.loads(run["summary"])
        return run
    finally:
        conn.close()
