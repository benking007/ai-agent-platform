"""Fail-closed Tushare adjustment-factor backfill for A/HK/US markets.

The module creates no schema and has no import-time side effects.  A-share
responses are fetched once per trade date and split into SZ/SH/BJ partitions.
HK full runs are fetched by trade date, while US (and HK samples) are fetched
by instrument for the whole requested window.  Mirror, canonical savepoint,
audit, and watermark writes share one short transaction.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from clients.tushare_client_pool import call as tushare_call
from core.db_config import require_mysql_production
from core.db_connection import get_connection
from core.job_errors import is_retryable_job_error
from jobs.tushare_global_limiter import GlobalAdaptiveLimiter
from sync.canonical_sink import restore_audit, snapshot_audit, write_canonical_rows
from sync.watermark import (
    advance_watermark,
    build_watermark_key,
    normalize_date,
    read_watermark,
)

SOURCE = "tushare"
TARGET = "market_adj_factor"
DEFAULT_START = "2025-09-02"
DEFAULT_END = "2026-09-02"
DEFAULT_RATE_PER_MIN = 100.0
DEFAULT_MICRO_SHARD_SIZE = 100
DEFAULT_DATE_SHARD_SIZE = 5
DEFAULT_RATE_LIMIT_RETRIES = 5
WRITE_CHUNK_SIZE = 500

A_MARKETS = ("SZ", "SH", "BJ")
ALL_MARKETS = (*A_MARKETS, "HK", "US")
PHASES = {
    "a_share": A_MARKETS,
    "hk": ("HK",),
    "us": ("US",),
}
PHASE_ORDER = tuple(PHASES)
ENDPOINTS = {
    "a_share": "adj_factor",
    "hk": "hk_adjfactor",
    "us": "us_adjfactor",
}
ROW_LIMITS = {
    "adj_factor": 6_000,
    "hk_adjfactor": 6_000,
    "us_adjfactor": 15_000,
}
DAILY_REFERENCE_ROW_LIMITS = {"daily": 6_000, "hk_daily": 6_000}
PILOT_CAPS = {"SZ": 3, "SH": 3, "BJ": 3, "HK": 3, "US": 20}
DRY_RUN_CAPS = {"SZ": 1, "SH": 1, "BJ": 1, "HK": 3, "US": 3}
SAMPLE_DATE_CAPS = {"dry-run": 1, "pilot": 3}
SAMPLE_CODES = {
    "HK": ("00700.HK", "00005.HK", "09988.HK"),
    "US": (
        "AAPL",
        "MSFT",
        "NVDA",
        "AMZN",
        "GOOGL",
        "META",
        "TSLA",
        "AVGO",
        "JPM",
        "WMT",
        "V",
        "MA",
        "XOM",
        "ORCL",
        "COST",
        "HD",
        "PG",
        "JNJ",
        "BAC",
        "AMD",
    ),
}

Logger = Callable[[str], None]
FetchCall = Callable[..., Any]
ConnectionFactory = Callable[[], Any]


class AdjFactorBackfillError(RuntimeError):
    """Base error for a shard that must not advance its watermark."""


class RateLimitError(AdjFactorBackfillError):
    """The upstream rate-limit retry budget was exhausted."""

    retryable = True


class MappingConflictError(AdjFactorBackfillError):
    """Duplicate upstream business keys disagree on the factor value."""


class BackfillControlYield(AdjFactorBackfillError):
    """Cooperative pause/cancel requested by a JobContext."""

    def __init__(self, status: str):
        super().__init__(status)
        self.status = status


@dataclass(frozen=True)
class Instrument:
    instrument_id: int
    symbol: str
    code: str
    market: str
    list_date: str | None = None
    delist_date: str | None = None

    @property
    def upstream_code(self) -> str:
        if self.market == "US":
            return self.code.upper()
        return self.symbol.upper()

    def active_on(self, trade_date: str) -> bool:
        value = normalize_date(trade_date)
        return (self.list_date is None or self.list_date <= value) and (
            self.delist_date is None or self.delist_date >= value
        )


@dataclass(frozen=True)
class AdjFactorRow:
    instrument_id: int
    ts_code: str
    trade_date: str
    adj_factor: float

    @property
    def trade_date_compact(self) -> str:
        return self.trade_date.replace("-", "")


@dataclass(frozen=True)
class WriteResult:
    mirror_upserts: int
    canonical_upserts: int
    mirror_new_keys: int
    canonical_new_keys: int
    replay_new_keys: int
    watermark_advanced: bool


@dataclass(frozen=True)
class PhaseShard:
    phase: str
    shard_no: int
    markets: tuple[str, ...]
    instruments: tuple[Instrument, ...]
    dates: tuple[str, ...] = ()
    advances_global_watermark: bool = True

    @property
    def shard_id(self) -> str:
        return f"{self.phase}-{self.shard_no:05d}"


@dataclass(frozen=True)
class PreparedRun:
    shards: tuple[PhaseShard, ...]
    instruments_by_market: Mapping[str, tuple[Instrument, ...]]
    effective_end_by_market: Mapping[str, str]
    universe_hash: str


class FixedIntervalLimiter:
    """Small deterministic limiter useful for mock tests and local callers."""

    def __init__(
        self,
        rate_per_min: float,
        *,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not math.isfinite(rate_per_min) or rate_per_min <= 0:
            raise ValueError("rate_per_min must be a finite positive number")
        self.rate_per_min = float(rate_per_min)
        self.interval_s = 60.0 / self.rate_per_min
        self._monotonic = monotonic
        self._sleep = sleep
        self._next_at: float | None = None

    def wait(self) -> float:
        now = self._monotonic()
        slept = 0.0
        if self._next_at is not None and now < self._next_at:
            slept = self._next_at - now
            self._sleep(slept)
            now = self._monotonic()
        self._next_at = max(now, self._next_at or now) + self.interval_s
        return slept


def _frame_to_records(value: Any) -> list[dict[str, Any]]:
    if value is None:
        return []
    if isinstance(value, list):
        source = value
    elif hasattr(value, "to_dict"):
        source = value.to_dict(orient="records")
    else:
        source = list(value)
    return [dict(row) for row in source if isinstance(row, Mapping)]


def _number(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _compact_date(value: str) -> str:
    return normalize_date(value).replace("-", "")


def _normalize_code(value: Any, market: str) -> str:
    code = str(value or "").strip().upper()
    if market == "US" and code.endswith(".US"):
        code = code[:-3]
    return code


def normalize_adj_factors(
    raw_rows: Sequence[Mapping[str, Any]],
    *,
    endpoint: str,
    instruments: Sequence[Instrument],
    start_date: str,
    end_date: str,
) -> tuple[list[AdjFactorRow], set[str]]:
    """Map endpoint rows and reject conflicting or malformed business values."""
    if endpoint not in ROW_LIMITS:
        raise ValueError(f"unsupported endpoint: {endpoint}")
    start_iso = normalize_date(start_date)
    end_iso = normalize_date(end_date)
    market = (
        "US"
        if endpoint == "us_adjfactor"
        else ("HK" if endpoint == "hk_adjfactor" else "A")
    )
    by_code = {
        _normalize_code(item.upstream_code, item.market): item for item in instruments
    }
    factor_column = "adj_factor" if endpoint == "adj_factor" else "cum_adjfactor"
    selected: dict[tuple[int, str], AdjFactorRow] = {}
    unknown: set[str] = set()
    for raw in raw_rows:
        raw_code = raw.get("ts_code") or raw.get("code")
        code = _normalize_code(raw_code, market)
        instrument = by_code.get(code)
        if instrument is None:
            if code:
                unknown.add(code)
            continue
        try:
            trade_date = normalize_date(raw.get("trade_date"))
        except ValueError as exc:
            raise AdjFactorBackfillError(
                f"{endpoint} {code}: invalid trade_date={raw.get('trade_date')!r}"
            ) from exc
        if trade_date < start_iso or trade_date > end_iso:
            continue
        factor = _number(raw.get(factor_column))
        if factor is None or factor <= 0:
            raise AdjFactorBackfillError(
                f"{endpoint} {code} {trade_date}: invalid {factor_column}="
                f"{raw.get(factor_column)!r}"
            )
        if (
            "close_price" in raw
            and raw.get("close_price") not in (None, "")
            and _number(raw.get("close_price")) is None
        ):
            raise AdjFactorBackfillError(
                f"{endpoint} {code} {trade_date}: invalid close_price"
            )
        row = AdjFactorRow(
            instrument_id=instrument.instrument_id,
            ts_code=instrument.upstream_code,
            trade_date=trade_date,
            adj_factor=factor,
        )
        key = (row.instrument_id, row.trade_date)
        previous = selected.get(key)
        if previous is not None and not math.isclose(
            previous.adj_factor, row.adj_factor, rel_tol=0.0, abs_tol=1e-12
        ):
            raise MappingConflictError(
                f"{endpoint} conflicting factor for {code} {trade_date}: "
                f"{previous.adj_factor} vs {row.adj_factor}"
            )
        selected[key] = row
    return sorted(
        selected.values(), key=lambda row: (row.trade_date, row.instrument_id)
    ), unknown


def _chunks(values: Sequence[Any], size: int) -> Iterable[Sequence[Any]]:
    for offset in range(0, len(values), size):
        yield values[offset : offset + size]


def _upsert_mirror_rows(
    conn: Any, rows: Sequence[AdjFactorRow], fetched_at: str
) -> None:
    mirror_sql = (
        "INSERT INTO `mirror_adj_factor` "
        "(`ts_code`,`trade_date`,`adj_factor`,`cached_at`) VALUES (%s,%s,%s,%s) "
        "ON CONFLICT(ts_code,trade_date) DO UPDATE SET "
        "`adj_factor`=excluded.adj_factor,`cached_at`=excluded.cached_at"
    )
    for chunk in _chunks(rows, WRITE_CHUNK_SIZE):
        conn.cursor().executemany(
            mirror_sql,
            [
                (row.ts_code, row.trade_date_compact, row.adj_factor, fetched_at)
                for row in chunk
            ],
        )


def _canonical_payload(rows: Sequence[AdjFactorRow]) -> list[dict[str, Any]]:
    return [
        {
            "instrument_id": row.instrument_id,
            "ts_code": row.ts_code,
            "trade_date": row.trade_date,
            "adj_factor": row.adj_factor,
        }
        for row in rows
    ]


def _count_keys(conn: Any, table: str, rows: Sequence[AdjFactorRow]) -> int:
    total = 0
    for chunk in _chunks(rows, WRITE_CHUNK_SIZE):
        if table == "mirror_adj_factor":
            clauses = " OR ".join("(ts_code=%s AND trade_date=%s)" for _ in chunk)
            params = [
                value
                for row in chunk
                for value in (row.ts_code, row.trade_date_compact)
            ]
        else:
            clauses = " OR ".join("(instrument_id=%s AND trade_date=%s)" for _ in chunk)
            params = [
                value for row in chunk for value in (row.instrument_id, row.trade_date)
            ]
        cur = conn.cursor()
        cur.execute(f"SELECT COUNT(*) AS n FROM `{table}` WHERE {clauses}", params)
        total += int(cur.fetchone()["n"])
    return total


def watermark_key(endpoint: str, market: str, instrument: str = "ALL") -> str:
    return build_watermark_key(endpoint, market, instrument, SOURCE)


def write_adj_factor_rows(
    rows: Sequence[AdjFactorRow],
    *,
    endpoint: str,
    market: str,
    covered_through: str,
    watermark_instrument: str = "ALL",
    advance_partition_watermark: bool = True,
    connection_factory: ConnectionFactory = get_connection,
    replay: bool = False,
) -> WriteResult:
    """Write mirror and canonical in one transaction.

    HK/US keep the previous rule: a canonical failure is audited, the mirror
    rows still commit, and the watermark does not advance.

    A-share markets (SH/SZ/BJ) do not. Canonical ``failed`` or ``partial``
    rolls the mirror rows back, does not advance the watermark, and raises.
    The failure audit is committed on its own so the payload can still be
    replayed. A batch is success only when ``market_adj_factor`` accepted it.
    """
    if not rows:
        raise ValueError("refusing to write an empty adjustment-factor batch")
    fetched_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")
    conn = connection_factory()
    try:
        before_mirror = _count_keys(conn, "mirror_adj_factor", rows)
        before_canonical = _count_keys(conn, "market_adj_factor", rows)
        try:
            _upsert_mirror_rows(conn, rows, fetched_at)
            sink_result = write_canonical_rows(
                "adj_factor",
                _canonical_payload(rows),
                conn=conn,
                connection_factory=connection_factory,
                mirror_table="mirror_adj_factor",
                lineage_source=SOURCE,
                fetched_at=fetched_at,
                quality_status="VERIFIED",
            )
            after_mirror = _count_keys(conn, "mirror_adj_factor", rows)
            after_canonical = _count_keys(conn, "market_adj_factor", rows)
            if after_mirror != len(rows):
                raise AdjFactorBackfillError(
                    "post-write key validation failed: "
                    f"mirror={after_mirror}/{len(rows)}"
                )
            canonical_complete = sink_result.ok and after_canonical == len(rows)
            if market.upper() in A_MARKETS and not sink_result.ok:
                err = AdjFactorBackfillError(
                    "a-share canonical "
                    f"status={sink_result.status} "
                    f"canonical={after_canonical}/{len(rows)}; "
                    "mirror not committed watermark_advanced=0"
                )
                err.audit_row = snapshot_audit(conn, sink_result.audit_id)
                raise err
            if sink_result.ok and not canonical_complete:
                raise AdjFactorBackfillError(
                    "post-write canonical key validation failed: "
                    f"canonical={after_canonical}/{len(rows)}"
                )
            watermark_advanced = advance_partition_watermark and canonical_complete
            if watermark_advanced:
                advance_watermark(
                    conn,
                    target=TARGET,
                    source=SOURCE,
                    watermark_key=watermark_key(endpoint, market, watermark_instrument),
                    last_complete_date=covered_through,
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        replay_new = 0
        if replay:
            _upsert_mirror_rows(conn, rows, fetched_at)
            replay_result = write_canonical_rows(
                "adj_factor",
                _canonical_payload(rows),
                conn=conn,
                connection_factory=connection_factory,
                mirror_table="mirror_adj_factor",
                lineage_source=SOURCE,
                fetched_at=fetched_at,
                quality_status="VERIFIED",
            )
            conn.commit()
            replay_new = (
                _count_keys(conn, "mirror_adj_factor", rows)
                + _count_keys(conn, "market_adj_factor", rows)
                - after_mirror
                - after_canonical
            )
            if replay_result.status == "failed":
                replay_new = 0
        return WriteResult(
            mirror_upserts=len(rows),
            canonical_upserts=sink_result.written,
            mirror_new_keys=after_mirror - before_mirror,
            canonical_new_keys=after_canonical - before_canonical,
            replay_new_keys=replay_new,
            watermark_advanced=watermark_advanced,
        )
    except Exception as exc:
        conn.rollback()
        audit_row = getattr(exc, "audit_row", None)
        if audit_row:
            try:
                restore_audit(conn, audit_row)
                conn.commit()
            except Exception:
                conn.rollback()
        raise
    finally:
        conn.close()


def _is_rate_limit_error(exc: BaseException) -> bool:
    message = str(exc).lower()
    return any(
        marker in message
        for marker in (
            "429",
            "频率",
            "限流",
            "rate limit",
            "too many request",
            "每分钟",
        )
    )


def _retry_after_seconds(exc: BaseException) -> float | None:
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if not headers:
        return None
    raw = headers.get("Retry-After") or headers.get("retry-after")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if value >= 0 else None


def fetch_endpoint(
    endpoint: str,
    *,
    params: Mapping[str, Any],
    limiter: FixedIntervalLimiter | GlobalAdaptiveLimiter,
    fetch_call: FetchCall = tushare_call,
    rate_limit_retries: int = DEFAULT_RATE_LIMIT_RETRIES,
    on_limiter_event: Callable[[dict[str, Any]], None] | None = None,
    on_attempt: Callable[[], None] | None = None,
) -> tuple[list[dict[str, Any]], float]:
    attempt = 0
    while True:
        limiter.wait()
        if isinstance(limiter, GlobalAdaptiveLimiter) and on_limiter_event:
            for event in limiter.drain_events():
                on_limiter_event(event)
        started = time.monotonic()
        if on_attempt:
            on_attempt()
        try:
            value = fetch_call(endpoint, ttl=0, **dict(params))
        except Exception as exc:
            if not _is_rate_limit_error(exc):
                raise
            if not isinstance(limiter, GlobalAdaptiveLimiter) or attempt >= max(
                0, rate_limit_retries
            ):
                raise RateLimitError(
                    f"{endpoint}: rate limit retries exhausted: {exc}"
                ) from exc
            event = limiter.on_rate_limit(
                endpoint=endpoint,
                attempt=attempt,
                error=exc,
                retry_after_s=_retry_after_seconds(exc),
            )
            if on_limiter_event:
                on_limiter_event(event)
            limiter.sleep_backoff(float(event["backoff_s"]))
            attempt += 1
            continue
        return _frame_to_records(value), time.monotonic() - started


def _new_report(phase: str, dry_run: bool) -> dict[str, Any]:
    return {
        "phase": phase,
        "dry_run": dry_run,
        "api_calls": 0,
        "api_success": 0,
        "api_latency_ms_total": 0.0,
        "raw_rows": 0,
        "coverage_reference_rows": 0,
        "mirror_upserts": 0,
        "canonical_upserts": 0,
        "mirror_new_keys": 0,
        "canonical_new_keys": 0,
        "replay_new_keys": 0,
        "watermarks_advanced": 0,
        "skipped_complete": 0,
        "expected_empty": 0,
        "unknown_codes": 0,
        "known_gaps": [],
        "failures": [],
        "batches": [],
        "rate_limit_events": [],
        "yielded": None,
    }


def _finalize_report(report: dict[str, Any]) -> dict[str, Any]:
    successes = int(report["api_success"])
    report["avg_api_latency_ms"] = (
        round(float(report.pop("api_latency_ms_total")) / successes, 1)
        if successes
        else None
    )
    report.pop("api_latency_ms_total", None)
    report["failure_count"] = len(report["failures"])
    return report


def _record_failure(
    report: dict[str, Any],
    *,
    market: str,
    endpoint: str,
    key: str,
    kind: str,
    exc: BaseException,
) -> None:
    report["failures"].append(
        {
            "market": market,
            "endpoint": endpoint,
            "key": key,
            "kind": kind,
            "error": str(exc)[:500],
            "retryable": is_retryable_job_error(exc),
            "watermark_advanced": False,
        }
    )


def _accumulate_write(report: dict[str, Any], result: WriteResult) -> None:
    report["mirror_upserts"] += result.mirror_upserts
    report["canonical_upserts"] += result.canonical_upserts
    report["mirror_new_keys"] += result.mirror_new_keys
    report["canonical_new_keys"] += result.canonical_new_keys
    report["replay_new_keys"] += result.replay_new_keys
    report["watermarks_advanced"] += int(result.watermark_advanced)


def _read_partition_watermark(
    *,
    endpoint: str,
    market: str,
    instrument: str,
    connection_factory: ConnectionFactory,
) -> str | None:
    conn = connection_factory()
    try:
        return read_watermark(
            conn,
            target=TARGET,
            source=SOURCE,
            watermark_key=watermark_key(endpoint, market, instrument),
        )
    except Exception:  # noqa: BLE001 - missing legacy watermark is resumable
        conn.rollback()
        return None
    finally:
        conn.close()


def _fetch_for_report(
    report: dict[str, Any],
    endpoint: str,
    params: Mapping[str, Any],
    *,
    limiter: FixedIntervalLimiter | GlobalAdaptiveLimiter,
    fetch_call: FetchCall,
    rate_limit_retries: int,
    log: Logger | None,
    row_limit: int | None = None,
    row_counter: str = "raw_rows",
) -> list[dict[str, Any]]:
    def record_event(event: dict[str, Any]) -> None:
        report["rate_limit_events"].append(event)
        if log and event.get("kind") == "rate_limit_downshift":
            log(
                f"[rate-downshift] {endpoint} "
                f"{event['old_rate_per_min']:.0f}→{event['new_rate_per_min']:.0f}/min "
                f"backoff={event['backoff_s']:.0f}s"
            )

    def record_attempt() -> None:
        report["api_calls"] += 1

    rows, elapsed = fetch_endpoint(
        endpoint,
        params=params,
        limiter=limiter,
        fetch_call=fetch_call,
        rate_limit_retries=rate_limit_retries,
        on_limiter_event=record_event,
        on_attempt=record_attempt,
    )
    report["api_success"] += 1
    report["api_latency_ms_total"] += elapsed * 1000
    report[row_counter] += len(rows)
    limit = row_limit if row_limit is not None else ROW_LIMITS[endpoint]
    if len(rows) >= limit:
        raise AdjFactorBackfillError(
            f"suspected truncation: rows={len(rows)} limit={limit}"
        )
    if not rows:
        raise AdjFactorBackfillError("empty response")
    return rows


def _complete_daily_partition(
    *,
    report: dict[str, Any],
    endpoint: str,
    market: str,
    trade_date: str,
    raw_rows: Sequence[Mapping[str, Any]],
    instruments: Sequence[Instrument],
    limiter: FixedIntervalLimiter | GlobalAdaptiveLimiter,
    fetch_call: FetchCall,
    rate_limit_retries: int,
    log: Logger | None,
    traded_codes: set[str] | None = None,
) -> list[AdjFactorRow]:
    expected = [item for item in instruments if item.active_on(trade_date)]
    if not expected:
        raise AdjFactorBackfillError(f"no active {market} instruments on {trade_date}")
    rows, unknown = normalize_adj_factors(
        raw_rows,
        endpoint=endpoint,
        instruments=expected,
        start_date=trade_date,
        end_date=trade_date,
    )
    report["unknown_codes"] += len(unknown)
    by_instrument = {row.instrument_id: row for row in rows}
    missing = [item for item in expected if item.instrument_id not in by_instrument]
    legal_empty: list[Instrument] = []
    if traded_codes is not None:
        legal_empty = [
            item
            for item in missing
            if _normalize_code(item.upstream_code, item.market) not in traded_codes
        ]
        if legal_empty:
            codes = sorted(item.upstream_code for item in legal_empty)
            report["expected_empty"] += len(codes)
            report["known_gaps"].append(
                {
                    "market": market,
                    "trade_date": trade_date,
                    "reason": "no_daily_bar",
                    "codes": codes,
                    "count": len(codes),
                }
            )
        legal_empty_ids = {item.instrument_id for item in legal_empty}
        missing = [
            item for item in missing if item.instrument_id not in legal_empty_ids
        ]
    for instrument in missing:
        compact = _compact_date(trade_date)
        try:
            hole_rows = _fetch_for_report(
                report,
                endpoint,
                {
                    "ts_code": instrument.upstream_code,
                    "start_date": compact,
                    "end_date": compact,
                },
                limiter=limiter,
                fetch_call=fetch_call,
                rate_limit_retries=rate_limit_retries,
                log=log,
            )
        except AdjFactorBackfillError as exc:
            raise AdjFactorBackfillError(
                f"coverage hole remains for {instrument.upstream_code} "
                f"{trade_date}: {exc}"
            ) from exc
        normalized, hole_unknown = normalize_adj_factors(
            hole_rows,
            endpoint=endpoint,
            instruments=(instrument,),
            start_date=trade_date,
            end_date=trade_date,
        )
        report["unknown_codes"] += len(hole_unknown)
        if len(normalized) != 1:
            raise AdjFactorBackfillError(
                f"coverage hole remains for {instrument.upstream_code} {trade_date}"
            )
        by_instrument[instrument.instrument_id] = normalized[0]
    required_count = len(expected) - len(legal_empty)
    if len(by_instrument) != required_count:
        raise AdjFactorBackfillError(
            f"coverage validation failed: got={len(by_instrument)} "
            f"expected={required_count} expected_empty={len(legal_empty)}"
        )
    return sorted(by_instrument.values(), key=lambda row: row.instrument_id)


def run_a_share_dates(
    dates: Sequence[str],
    instruments_by_market: Mapping[str, Sequence[Instrument]],
    *,
    dry_run: bool,
    advance_global_watermarks: bool = True,
    replay: bool = False,
    limiter: FixedIntervalLimiter | GlobalAdaptiveLimiter | None = None,
    rate_per_min: float = DEFAULT_RATE_PER_MIN,
    fetch_call: FetchCall = tushare_call,
    connection_factory: ConnectionFactory = get_connection,
    rate_limit_retries: int = DEFAULT_RATE_LIMIT_RETRIES,
    resume_from_watermarks: bool = True,
    should_yield: Callable[[], str | None] | None = None,
    heartbeat: Callable[[], None] | None = None,
    log: Logger | None = print,
) -> dict[str, Any]:
    """Fetch each A-share date once, then validate/write SZ→SH→BJ."""
    endpoint = "adj_factor"
    report = _new_report("a_share", dry_run)
    limiter = limiter or GlobalAdaptiveLimiter(rate_per_min=rate_per_min)
    ordered_markets = tuple(
        market for market in A_MARKETS if instruments_by_market.get(market)
    )
    watermarks = {
        market: (
            _read_partition_watermark(
                endpoint=endpoint,
                market=market,
                instrument="ALL",
                connection_factory=connection_factory,
            )
            if resume_from_watermarks and not dry_run and advance_global_watermarks
            else None
        )
        for market in ordered_markets
    }
    blocked: set[str] = set()
    for raw_date in dates:
        trade_date = normalize_date(raw_date)
        status = should_yield() if should_yield else None
        if status:
            report["yielded"] = status
            return _finalize_report(report)
        pending = [
            market
            for market in ordered_markets
            if market not in blocked
            and (watermarks[market] is None or watermarks[market] < trade_date)
        ]
        report["skipped_complete"] += len(ordered_markets) - len(pending) - len(blocked)
        if not pending:
            continue
        try:
            raw_rows = _fetch_for_report(
                report,
                endpoint,
                {"trade_date": _compact_date(trade_date)},
                limiter=limiter,
                fetch_call=fetch_call,
                rate_limit_retries=rate_limit_retries,
                log=log,
            )
        except BackfillControlYield as exc:
            report["yielded"] = exc.status
            return _finalize_report(report)
        except Exception as exc:  # noqa: BLE001 - fail every shared partition
            for market in pending:
                _record_failure(
                    report,
                    market=market,
                    endpoint=endpoint,
                    key=trade_date,
                    kind="shared_fetch_empty_truncated_or_rate_limit",
                    exc=exc,
                )
                blocked.add(market)
            if log:
                log(f"[no-watermark] A {trade_date}: {exc}")
            continue
        raw_codes = {
            _normalize_code(row.get("ts_code") or row.get("code"), "A")
            for row in raw_rows
            if row.get("ts_code") or row.get("code")
        }
        reference_markets = [
            market
            for market in pending
            if any(
                instrument.active_on(trade_date)
                and _normalize_code(instrument.upstream_code, market) not in raw_codes
                for instrument in instruments_by_market[market]
            )
        ]
        traded_codes: set[str] | None = None
        if reference_markets:
            try:
                daily_rows = _fetch_for_report(
                    report,
                    "daily",
                    {"trade_date": _compact_date(trade_date)},
                    limiter=limiter,
                    fetch_call=fetch_call,
                    rate_limit_retries=rate_limit_retries,
                    log=log,
                    row_limit=DAILY_REFERENCE_ROW_LIMITS["daily"],
                    row_counter="coverage_reference_rows",
                )
                traded_codes = {
                    _normalize_code(row.get("ts_code") or row.get("code"), "A")
                    for row in daily_rows
                    if row.get("ts_code") or row.get("code")
                }
            except BackfillControlYield as exc:
                report["yielded"] = exc.status
                return _finalize_report(report)
            except Exception as exc:  # noqa: BLE001 - reference must be complete
                for market in reference_markets:
                    _record_failure(
                        report,
                        market=market,
                        endpoint="daily",
                        key=trade_date,
                        kind="coverage_reference_failed",
                        exc=exc,
                    )
                    blocked.add(market)
                if log:
                    log(f"[no-watermark] A daily reference {trade_date}: {exc}")
        for market in pending:  # required deterministic partition order
            if market in blocked:
                continue
            try:
                partition_raw = [
                    row
                    for row in raw_rows
                    if _normalize_code(
                        row.get("ts_code") or row.get("code"), "A"
                    ).endswith(f".{market}")
                ]
                rows = _complete_daily_partition(
                    report=report,
                    endpoint=endpoint,
                    market=market,
                    trade_date=trade_date,
                    raw_rows=partition_raw,
                    instruments=instruments_by_market[market],
                    limiter=limiter,
                    fetch_call=fetch_call,
                    rate_limit_retries=rate_limit_retries,
                    log=log,
                    traded_codes=traded_codes,
                )
                if dry_run:
                    report["mirror_upserts"] += len(rows)
                    report["canonical_upserts"] += len(rows)
                else:
                    result = write_adj_factor_rows(
                        rows,
                        endpoint=endpoint,
                        market=market,
                        covered_through=trade_date,
                        advance_partition_watermark=advance_global_watermarks,
                        connection_factory=connection_factory,
                        replay=replay,
                    )
                    _accumulate_write(report, result)
                report["batches"].append(
                    {"market": market, "trade_date": trade_date, "rows": len(rows)}
                )
                if log:
                    prefix = "dry-run" if dry_run else "written"
                    log(f"[{prefix}] {market} {trade_date}: rows={len(rows)}")
            except BackfillControlYield as exc:
                report["yielded"] = exc.status
                return _finalize_report(report)
            except Exception as exc:  # noqa: BLE001 - isolate market partitions
                kind = "mapping_coverage_or_write"
                if isinstance(exc, RateLimitError):
                    kind = "rate_limit"
                elif "truncation" in str(exc):
                    kind = "truncated"
                _record_failure(
                    report,
                    market=market,
                    endpoint=endpoint,
                    key=trade_date,
                    kind=kind,
                    exc=exc,
                )
                blocked.add(market)
                if log:
                    log(f"[failed-no-watermark] {market} {trade_date}: {exc}")
        if heartbeat:
            heartbeat()
    return _finalize_report(report)


def run_hk_dates(
    dates: Sequence[str],
    instruments: Sequence[Instrument],
    *,
    dry_run: bool,
    replay: bool = False,
    limiter: FixedIntervalLimiter | GlobalAdaptiveLimiter | None = None,
    rate_per_min: float = DEFAULT_RATE_PER_MIN,
    fetch_call: FetchCall = tushare_call,
    connection_factory: ConnectionFactory = get_connection,
    rate_limit_retries: int = DEFAULT_RATE_LIMIT_RETRIES,
    resume_from_watermarks: bool = True,
    should_yield: Callable[[], str | None] | None = None,
    heartbeat: Callable[[], None] | None = None,
    log: Logger | None = print,
) -> dict[str, Any]:
    endpoint = "hk_adjfactor"
    report = _new_report("hk", dry_run)
    limiter = limiter or GlobalAdaptiveLimiter(rate_per_min=rate_per_min)
    current_watermark = (
        _read_partition_watermark(
            endpoint=endpoint,
            market="HK",
            instrument="ALL",
            connection_factory=connection_factory,
        )
        if resume_from_watermarks and not dry_run
        else None
    )
    for raw_date in dates:
        trade_date = normalize_date(raw_date)
        if current_watermark is not None and current_watermark >= trade_date:
            report["skipped_complete"] += 1
            continue
        status = should_yield() if should_yield else None
        if status:
            report["yielded"] = status
            return _finalize_report(report)
        try:
            raw_rows = _fetch_for_report(
                report,
                endpoint,
                {"trade_date": _compact_date(trade_date)},
                limiter=limiter,
                fetch_call=fetch_call,
                rate_limit_retries=rate_limit_retries,
                log=log,
            )
            raw_codes = {
                _normalize_code(row.get("ts_code") or row.get("code"), "HK")
                for row in raw_rows
                if row.get("ts_code") or row.get("code")
            }
            needs_reference = any(
                instrument.active_on(trade_date)
                and _normalize_code(instrument.upstream_code, "HK") not in raw_codes
                for instrument in instruments
            )
            traded_codes: set[str] | None = None
            if needs_reference:
                try:
                    daily_rows = _fetch_for_report(
                        report,
                        "hk_daily",
                        {"trade_date": _compact_date(trade_date)},
                        limiter=limiter,
                        fetch_call=fetch_call,
                        rate_limit_retries=rate_limit_retries,
                        log=log,
                        row_limit=DAILY_REFERENCE_ROW_LIMITS["hk_daily"],
                        row_counter="coverage_reference_rows",
                    )
                except BackfillControlYield:
                    raise
                except Exception as exc:  # noqa: BLE001 - reference must be complete
                    _record_failure(
                        report,
                        market="HK",
                        endpoint="hk_daily",
                        key=trade_date,
                        kind="coverage_reference_failed",
                        exc=exc,
                    )
                    if log:
                        log(f"[no-watermark] HK daily reference {trade_date}: {exc}")
                    break
                traded_codes = {
                    _normalize_code(row.get("ts_code") or row.get("code"), "HK")
                    for row in daily_rows
                    if row.get("ts_code") or row.get("code")
                }
            rows = _complete_daily_partition(
                report=report,
                endpoint=endpoint,
                market="HK",
                trade_date=trade_date,
                raw_rows=raw_rows,
                instruments=instruments,
                limiter=limiter,
                fetch_call=fetch_call,
                rate_limit_retries=rate_limit_retries,
                log=log,
                traded_codes=traded_codes,
            )
            if dry_run:
                report["mirror_upserts"] += len(rows)
                report["canonical_upserts"] += len(rows)
            else:
                result = write_adj_factor_rows(
                    rows,
                    endpoint=endpoint,
                    market="HK",
                    covered_through=trade_date,
                    connection_factory=connection_factory,
                    replay=replay,
                )
                _accumulate_write(report, result)
                current_watermark = trade_date
            report["batches"].append(
                {"market": "HK", "trade_date": trade_date, "rows": len(rows)}
            )
        except BackfillControlYield as exc:
            report["yielded"] = exc.status
            return _finalize_report(report)
        except Exception as exc:  # noqa: BLE001 - fail closed at this date
            kind = (
                "rate_limit"
                if isinstance(exc, RateLimitError)
                else (
                    "truncated"
                    if "truncation" in str(exc)
                    else "empty_mapping_coverage_or_write"
                )
            )
            _record_failure(
                report,
                market="HK",
                endpoint=endpoint,
                key=trade_date,
                kind=kind,
                exc=exc,
            )
            if log:
                log(f"[failed-no-watermark] HK {trade_date}: {exc}")
            break  # never leap a date watermark over a failed day
        finally:
            if heartbeat:
                heartbeat()
    return _finalize_report(report)


def run_symbol_ranges(
    instruments: Sequence[Instrument],
    *,
    endpoint: str,
    start_date: str,
    end_date: str,
    dry_run: bool,
    advance_instrument_watermarks: bool,
    replay: bool = False,
    limiter: FixedIntervalLimiter | GlobalAdaptiveLimiter | None = None,
    rate_per_min: float = DEFAULT_RATE_PER_MIN,
    fetch_call: FetchCall = tushare_call,
    connection_factory: ConnectionFactory = get_connection,
    rate_limit_retries: int = DEFAULT_RATE_LIMIT_RETRIES,
    resume_from_watermarks: bool = True,
    should_yield: Callable[[], str | None] | None = None,
    heartbeat: Callable[[], None] | None = None,
    log: Logger | None = print,
) -> dict[str, Any]:
    if endpoint not in {"hk_adjfactor", "us_adjfactor"}:
        raise ValueError("symbol-range adapter supports HK/US only")
    start_iso = normalize_date(start_date)
    end_iso = normalize_date(end_date)
    phase = "hk" if endpoint == "hk_adjfactor" else "us"
    market = phase.upper()
    report = _new_report(phase, dry_run)
    limiter = limiter or GlobalAdaptiveLimiter(rate_per_min=rate_per_min)
    for instrument in instruments:
        status = should_yield() if should_yield else None
        if status:
            report["yielded"] = status
            return _finalize_report(report)
        wm_instrument = instrument.upstream_code if market == "US" else "ALL"
        existing = None
        if resume_from_watermarks and not dry_run and advance_instrument_watermarks:
            existing = _read_partition_watermark(
                endpoint=endpoint,
                market=market,
                instrument=wm_instrument,
                connection_factory=connection_factory,
            )
        if existing is not None and existing >= end_iso:
            report["skipped_complete"] += 1
            continue
        try:
            raw_rows = _fetch_for_report(
                report,
                endpoint,
                {
                    "ts_code": instrument.upstream_code,
                    "start_date": _compact_date(start_iso),
                    "end_date": _compact_date(end_iso),
                },
                limiter=limiter,
                fetch_call=fetch_call,
                rate_limit_retries=rate_limit_retries,
                log=log,
            )
            rows, unknown = normalize_adj_factors(
                raw_rows,
                endpoint=endpoint,
                instruments=(instrument,),
                start_date=start_iso,
                end_date=end_iso,
            )
            report["unknown_codes"] += len(unknown)
            if not rows:
                raise AdjFactorBackfillError("no valid in-window rows")
            if dry_run:
                report["mirror_upserts"] += len(rows)
                report["canonical_upserts"] += len(rows)
            else:
                result = write_adj_factor_rows(
                    rows,
                    endpoint=endpoint,
                    market=market,
                    covered_through=end_iso,
                    watermark_instrument=wm_instrument,
                    advance_partition_watermark=advance_instrument_watermarks,
                    connection_factory=connection_factory,
                    replay=replay,
                )
                _accumulate_write(report, result)
            report["batches"].append(
                {
                    "market": market,
                    "symbol": instrument.upstream_code,
                    "rows": len(rows),
                    "watermark": advance_instrument_watermarks and not dry_run,
                }
            )
            if log:
                prefix = "dry-run" if dry_run else "written"
                log(f"[{prefix}] {market} {instrument.upstream_code}: rows={len(rows)}")
        except BackfillControlYield as exc:
            report["yielded"] = exc.status
            return _finalize_report(report)
        except Exception as exc:  # noqa: BLE001 - isolate instrument shards
            kind = (
                "rate_limit"
                if isinstance(exc, RateLimitError)
                else (
                    "truncated"
                    if "truncation" in str(exc)
                    else "empty_mapping_or_write"
                )
            )
            _record_failure(
                report,
                market=market,
                endpoint=endpoint,
                key=instrument.upstream_code,
                kind=kind,
                exc=exc,
            )
            if log:
                log(f"[failed-no-watermark] {market} {instrument.upstream_code}: {exc}")
        finally:
            if heartbeat:
                heartbeat()
    return _finalize_report(report)


def load_instruments(
    *,
    market: str,
    codes: Sequence[str] | None = None,
    limit: int | None = None,
    connection_factory: ConnectionFactory = get_connection,
) -> list[Instrument]:
    normalized_market = market.upper()
    if normalized_market not in ALL_MARKETS:
        raise ValueError(f"unsupported market: {market}")
    conn = connection_factory()
    try:
        cur = conn.cursor()
        from core.us_product_master import (
            GOVERNANCE_EXCLUSION_SQL,
            execute_fetch,
        )

        loaded = execute_fetch(
            cur,
            conn,
            "SELECT id,symbol,code,market,list_date,delist_date "
            "FROM core_instruments "
            "WHERE market=%s AND COALESCE(is_index,0)=0 "
            "AND (market NOT IN ('SZ','SH','BJ','HK') OR list_status='L')"
            f"{GOVERNANCE_EXCLUSION_SQL} ORDER BY id",
            (normalized_market,),
        )
        available = [
            Instrument(
                instrument_id=int(row["id"]),
                symbol=str(row["symbol"]),
                code=str(row["code"]),
                market=str(row["market"]).upper(),
                list_date=(
                    normalize_date(row["list_date"]) if row["list_date"] else None
                ),
                delist_date=(
                    normalize_date(row["delist_date"]) if row["delist_date"] else None
                ),
            )
            for row in loaded
        ]
    finally:
        conn.rollback()
        conn.close()
    if codes is None:
        return available[:limit] if limit is not None else available
    by_code: dict[str, Instrument] = {}
    for item in available:
        by_code[item.symbol.upper()] = item
        by_code[item.code.upper()] = item
        by_code[item.upstream_code.upper()] = item
    requested = [str(code).strip().upper() for code in codes if str(code).strip()]
    missing = [code for code in requested if code not in by_code]
    if missing:
        raise ValueError(
            f"codes missing from core_instruments {normalized_market}: {missing}"
        )
    selected = [by_code[code] for code in requested]
    return selected[:limit] if limit is not None else selected


def _completed_session_candidate(market: str, now: datetime | None = None) -> str:
    """Return a conservative local-market date whose close has completed."""
    if market == "US":
        zone = ZoneInfo("America/New_York")
        current = now.astimezone(zone) if now else datetime.now(zone)
        cutoff = 16 * 60 + 30
    else:
        zone = ZoneInfo("Asia/Shanghai")
        current = now.astimezone(zone) if now else datetime.now(zone)
        cutoff = 15 * 60 + 30 if market in A_MARKETS else 16 * 60 + 30
    candidate = current.date()
    if current.hour * 60 + current.minute < cutoff:
        candidate -= timedelta(days=1)
    return candidate.isoformat()


def load_trade_dates(
    *,
    market: str,
    start_date: str,
    end_date: str,
    connection_factory: ConnectionFactory = get_connection,
    now: datetime | None = None,
    limiter: FixedIntervalLimiter | GlobalAdaptiveLimiter | None = None,
    fetch_call: FetchCall = tushare_call,
) -> list[str]:
    """Resolve the requested endpoint to already-closed calendar sessions."""
    start_iso = normalize_date(start_date)
    requested_end = normalize_date(end_date)
    candidate = _completed_session_candidate(market, now=now)
    effective_ceiling = min(requested_end, candidate)
    if effective_ceiling < start_iso:
        raise AdjFactorBackfillError(
            f"no already-closed session for {market} in {start_iso}..{requested_end}"
        )
    calendar_market = "SH" if market in A_MARKETS else market
    conn = connection_factory()
    try:
        dates: list[str] = []
        try:
            cur = conn.cursor()
            cur.execute(
                "SELECT trade_date FROM core_trade_calendar "
                "WHERE market=%s AND is_trade_day=1 "
                "AND trade_date BETWEEN %s AND %s ORDER BY trade_date",
                (calendar_market, start_iso, effective_ceiling),
            )
            dates = [normalize_date(row["trade_date"]) for row in cur.fetchall()]
        except Exception:  # noqa: BLE001 - fall through to source calendars
            conn.rollback()
        if not dates and market in A_MARKETS:
            try:
                cur = conn.cursor()
                cur.execute(
                    "SELECT cal_date FROM tushare_trade_cal WHERE is_open=1 "
                    "AND cal_date BETWEEN %s AND %s ORDER BY cal_date",
                    (_compact_date(start_iso), _compact_date(effective_ceiling)),
                )
                dates = sorted(
                    {normalize_date(row["cal_date"]) for row in cur.fetchall()}
                )
            except Exception:  # noqa: BLE001 - optional legacy calendar fallback
                conn.rollback()
        if not dates:
            calendar_endpoint = {
                "HK": "hk_tradecal",
                "US": "us_tradecal",
            }.get(market, "trade_cal")
            calendar_limiter = limiter or GlobalAdaptiveLimiter(
                rate_per_min=DEFAULT_RATE_PER_MIN
            )
            raw_rows, _ = fetch_endpoint(
                calendar_endpoint,
                params={
                    "start_date": _compact_date(start_iso),
                    "end_date": _compact_date(effective_ceiling),
                    "is_open": "1",
                },
                limiter=calendar_limiter,
                fetch_call=fetch_call,
            )
            source_dates: set[str] = set()
            for row in raw_rows:
                if str(row.get("is_open", "1")) not in {"1", "True", "true"}:
                    continue
                source_date = normalize_date(
                    row.get("cal_date") or row.get("trade_date")
                )
                if start_iso <= source_date <= effective_ceiling:
                    source_dates.add(source_date)
            dates = sorted(source_dates)
        if not dates:
            raise AdjFactorBackfillError(
                f"no closed trade-calendar dates for {market} "
                f"in {start_iso}..{effective_ceiling}"
            )
        return dates
    finally:
        conn.close()


def _split_codes(raw: str | Sequence[str] | None) -> tuple[str, ...] | None:
    if raw is None:
        return None
    values = raw.split(",") if isinstance(raw, str) else raw
    return tuple(str(value).strip().upper() for value in values if str(value).strip())


def prepare_run(
    *,
    mode: str,
    phases: Sequence[str],
    markets: Sequence[str],
    start_date: str,
    end_date: str,
    micro_shard_size: int = DEFAULT_MICRO_SHARD_SIZE,
    date_shard_size: int = DEFAULT_DATE_SHARD_SIZE,
    codes_by_market: Mapping[str, Sequence[str] | None] | None = None,
    limits_by_market: Mapping[str, int | None] | None = None,
    connection_factory: ConnectionFactory = get_connection,
    limiter: FixedIntervalLimiter | GlobalAdaptiveLimiter | None = None,
    fetch_call: FetchCall = tushare_call,
) -> PreparedRun:
    if mode not in {"dry-run", "pilot", "full"}:
        raise ValueError("mode must be dry-run, pilot, or full")
    if micro_shard_size <= 0 or date_shard_size <= 0:
        raise ValueError("shard sizes must be positive")
    unknown_phases = [phase for phase in phases if phase not in PHASES]
    if unknown_phases:
        raise ValueError(f"unknown phases: {unknown_phases}")
    selected_markets = tuple(dict.fromkeys(market.upper() for market in markets))
    if not selected_markets or any(
        market not in ALL_MARKETS for market in selected_markets
    ):
        raise ValueError("markets must contain only SZ,SH,BJ,HK,US")
    required = {market for phase in phases for market in PHASES[phase]}
    selected_required = required.intersection(selected_markets)
    if not selected_required:
        raise ValueError("selected phases and markets do not overlap")
    codes_by_market = codes_by_market or {}
    limits_by_market = limits_by_market or {}
    instruments_by_market: dict[str, tuple[Instrument, ...]] = {}
    full_flags: dict[str, bool] = {}
    caps = DRY_RUN_CAPS if mode == "dry-run" else PILOT_CAPS
    for market in ALL_MARKETS:
        if market not in selected_required:
            continue
        codes = codes_by_market.get(market)
        limit = limits_by_market.get(market)
        if mode != "full" and codes is None and market in SAMPLE_CODES:
            codes = SAMPLE_CODES[market][: caps[market]]
        if mode != "full" and codes is None and limit is None:
            limit = caps[market]
        if mode != "full" and limit is not None and limit > caps[market]:
            raise ValueError(f"{mode} safety cap is {market}<={caps[market]}")
        instruments = load_instruments(
            market=market,
            codes=codes,
            limit=limit,
            connection_factory=connection_factory,
        )
        if mode != "full" and len(instruments) > caps[market]:
            raise ValueError(f"{mode} safety cap is {market}<={caps[market]}")
        if not instruments:
            raise AdjFactorBackfillError(
                f"empty core_instruments universe for {market}"
            )
        instruments_by_market[market] = tuple(instruments)
        full_flags[market] = mode == "full" and codes is None and limit is None

    effective_end_by_market: dict[str, str] = {}
    phase_dates: dict[str, tuple[str, ...]] = {}
    for phase in phases:
        phase_markets = [
            market for market in PHASES[phase] if market in instruments_by_market
        ]
        if not phase_markets:
            continue
        calendar_market = phase_markets[0]
        dates = load_trade_dates(
            market=calendar_market,
            start_date=start_date,
            end_date=end_date,
            connection_factory=connection_factory,
            limiter=limiter,
            fetch_call=fetch_call,
        )
        if mode in SAMPLE_DATE_CAPS and phase == "a_share":
            dates = dates[-SAMPLE_DATE_CAPS[mode] :]
        phase_dates[phase] = tuple(dates)
        for market in phase_markets:
            effective_end_by_market[market] = dates[-1]

    shards: list[PhaseShard] = []
    for phase in phases:
        phase_markets = tuple(
            market for market in PHASES[phase] if market in instruments_by_market
        )
        if not phase_markets:
            continue
        phase_instruments = tuple(
            item for market in phase_markets for item in instruments_by_market[market]
        )
        if phase == "a_share" or (phase == "hk" and full_flags.get("HK", False)):
            for shard_no, dates in enumerate(
                _chunks(phase_dates[phase], date_shard_size)
            ):
                shards.append(
                    PhaseShard(
                        phase=phase,
                        shard_no=shard_no,
                        markets=phase_markets,
                        instruments=phase_instruments,
                        dates=tuple(dates),
                        advances_global_watermark=all(
                            full_flags.get(market, False) for market in phase_markets
                        ),
                    )
                )
        else:
            for shard_no, instruments in enumerate(
                _chunks(phase_instruments, micro_shard_size)
            ):
                shards.append(
                    PhaseShard(
                        phase=phase,
                        shard_no=shard_no,
                        markets=phase_markets,
                        instruments=tuple(instruments),
                        advances_global_watermark=phase == "us",
                    )
                )
    hash_payload = {
        "start": normalize_date(start_date),
        "end": normalize_date(end_date),
        "effective_end": effective_end_by_market,
        "instruments": [
            [item.instrument_id, item.market, item.upstream_code]
            for market in ALL_MARKETS
            for item in instruments_by_market.get(market, ())
        ],
    }
    universe_hash = hashlib.sha256(
        json.dumps(hash_payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return PreparedRun(
        shards=tuple(shards),
        instruments_by_market=instruments_by_market,
        effective_end_by_market=effective_end_by_market,
        universe_hash=universe_hash,
    )


def run_prepared_shard(
    prepared: PreparedRun,
    shard: PhaseShard,
    *,
    mode: str,
    start_date: str,
    limiter: FixedIntervalLimiter | GlobalAdaptiveLimiter,
    replay: bool = False,
    fetch_call: FetchCall = tushare_call,
    connection_factory: ConnectionFactory = get_connection,
    rate_limit_retries: int = DEFAULT_RATE_LIMIT_RETRIES,
    should_yield: Callable[[], str | None] | None = None,
    heartbeat: Callable[[], None] | None = None,
    log: Logger | None = print,
) -> dict[str, Any]:
    dry_run = mode == "dry-run"
    if shard.phase == "a_share":
        return run_a_share_dates(
            shard.dates,
            {
                market: prepared.instruments_by_market[market]
                for market in shard.markets
            },
            dry_run=dry_run,
            advance_global_watermarks=shard.advances_global_watermark,
            replay=replay,
            limiter=limiter,
            fetch_call=fetch_call,
            connection_factory=connection_factory,
            rate_limit_retries=rate_limit_retries,
            should_yield=should_yield,
            heartbeat=heartbeat,
            log=log,
        )
    endpoint = ENDPOINTS[shard.phase]
    end_date = prepared.effective_end_by_market[shard.markets[0]]
    if shard.phase == "hk" and shard.dates:
        return run_hk_dates(
            shard.dates,
            shard.instruments,
            dry_run=dry_run,
            replay=replay,
            limiter=limiter,
            fetch_call=fetch_call,
            connection_factory=connection_factory,
            rate_limit_retries=rate_limit_retries,
            should_yield=should_yield,
            heartbeat=heartbeat,
            log=log,
        )
    return run_symbol_ranges(
        shard.instruments,
        endpoint=endpoint,
        start_date=start_date,
        end_date=end_date,
        dry_run=dry_run,
        advance_instrument_watermarks=shard.advances_global_watermark,
        replay=replay,
        limiter=limiter,
        fetch_call=fetch_call,
        connection_factory=connection_factory,
        rate_limit_retries=rate_limit_retries,
        should_yield=should_yield,
        heartbeat=heartbeat,
        log=log,
    )


def summarize_reports(
    reports: Sequence[Mapping[str, Any]],
    *,
    run_id: str,
    mode: str,
    prepared: PreparedRun,
) -> dict[str, Any]:
    numeric_fields = (
        "api_calls",
        "api_success",
        "raw_rows",
        "coverage_reference_rows",
        "mirror_upserts",
        "canonical_upserts",
        "mirror_new_keys",
        "canonical_new_keys",
        "replay_new_keys",
        "watermarks_advanced",
        "skipped_complete",
        "expected_empty",
        "unknown_codes",
        "failure_count",
    )
    summary: dict[str, Any] = {
        "run_id": run_id,
        "mode": mode,
        "universe_hash": prepared.universe_hash,
        "effective_end_by_market": dict(prepared.effective_end_by_market),
        "shards": len(reports),
        "failures": [],
        "known_gaps": [],
        "rate_limit_events": [],
    }
    for field in numeric_fields:
        summary[field] = sum(int(report.get(field) or 0) for report in reports)
    for report in reports:
        summary["failures"].extend(report.get("failures") or [])
        summary["known_gaps"].extend(report.get("known_gaps") or [])
        summary["rate_limit_events"].extend(report.get("rate_limit_events") or [])
    summary["status"] = "success" if not summary["failures"] else "partial"
    return summary


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("dry-run", "pilot", "full"), required=True)
    parser.add_argument("--phase", choices=("all", *PHASE_ORDER), default="all")
    parser.add_argument("--markets", default=",".join(ALL_MARKETS))
    parser.add_argument("--start", default=DEFAULT_START)
    parser.add_argument("--end", default=DEFAULT_END)
    parser.add_argument("--rate-per-min", type=float, default=DEFAULT_RATE_PER_MIN)
    parser.add_argument(
        "--micro-shard-size", type=int, default=DEFAULT_MICRO_SHARD_SIZE
    )
    parser.add_argument("--date-shard-size", type=int, default=DEFAULT_DATE_SHARD_SIZE)
    for market in ALL_MARKETS:
        parser.add_argument(f"--{market.lower()}-limit", type=int)
        parser.add_argument(f"--symbols-{market.lower()}")
    parser.add_argument("--idempotency-replay", action="store_true")
    parser.add_argument("--confirm-production-write", choices=("PILOT", "FULL"))
    parser.add_argument("--run-id")
    parser.add_argument("--report-json")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    require_mysql_production("sync.adj_factor_backfill")
    if args.mode == "pilot" and args.confirm_production_write != "PILOT":
        raise SystemExit("pilot requires --confirm-production-write PILOT")
    if args.mode == "full" and args.confirm_production_write != "FULL":
        raise SystemExit("full requires --confirm-production-write FULL")
    phases = PHASE_ORDER if args.phase == "all" else (args.phase,)
    markets = tuple(
        value.strip().upper() for value in args.markets.split(",") if value.strip()
    )
    codes_by_market = {
        market: _split_codes(getattr(args, f"symbols_{market.lower()}"))
        for market in ALL_MARKETS
    }
    limits_by_market = {
        market: getattr(args, f"{market.lower()}_limit") for market in ALL_MARKETS
    }
    limiter = GlobalAdaptiveLimiter(rate_per_min=args.rate_per_min)
    prepared = prepare_run(
        mode=args.mode,
        phases=phases,
        markets=markets,
        start_date=args.start,
        end_date=args.end,
        micro_shard_size=args.micro_shard_size,
        date_shard_size=args.date_shard_size,
        codes_by_market=codes_by_market,
        limits_by_market=limits_by_market,
        limiter=limiter,
    )
    run_id = args.run_id or datetime.now(timezone.utc).strftime(
        "tushare-adj-factor-%Y%m%dT%H%M%SZ"
    )
    reports: list[dict[str, Any]] = []
    for shard in prepared.shards:
        report = run_prepared_shard(
            prepared,
            shard,
            mode=args.mode,
            start_date=args.start,
            limiter=limiter,
            replay=args.idempotency_replay,
        )
        reports.append(report)
        if report["failure_count"] or report.get("yielded"):
            break
    summary = summarize_reports(
        reports, run_id=run_id, mode=args.mode, prepared=prepared
    )
    encoded = json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True)
    if args.report_json:
        path = Path(args.report_json)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(encoded + "\n", encoding="utf-8")
    print(encoded)
    return 0 if summary["status"] == "success" else 1


if __name__ == "__main__":
    raise SystemExit(main())
