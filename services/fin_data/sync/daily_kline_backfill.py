"""Fail-closed, Tushare-only HK/US daily-kline backfill.

HK is fetched once per closed trading day for the whole market and committed
one day at a time.  US is fetched once per instrument for the requested
window and committed one instrument at a time.  Mirror writes remain primary;
canonical writes use the shared savepoint/audit sink before a watermark moves.
This module never falls back to Yahoo or Google.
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
from jobs.tushare_global_limiter import GlobalAdaptiveLimiter
from sync.canonical_sink import write_canonical_rows
from sync.watermark import (
    advance_watermark,
    build_watermark_key,
    normalize_date,
    read_watermark,
)

SOURCE = "tushare"
TARGET = "market_daily_kline"
DEFAULT_START = "2025-09-02"
DEFAULT_END = "2026-09-02"
DEFAULT_RATE_PER_MIN = 100.0
DEFAULT_MICRO_SHARD_SIZE = 100
DEFAULT_DATE_SHARD_SIZE = 5
DEFAULT_RATE_LIMIT_RETRIES = 5
WRITE_CHUNK_SIZE = 500

MARKETS = ("HK", "US")
PHASE_ORDER = ("hk", "us")
PHASE_MARKET = {"hk": "HK", "us": "US"}
ENDPOINTS = {"hk": "hk_daily", "us": "us_daily"}
ROW_LIMITS = {"hk_daily": 5_000, "us_daily": 6_000}
US_MODE_CAPS = {"dry-run": 3, "pilot": 20}
HK_DATE_CAPS = {"dry-run": 1, "pilot": 2}
US_SAMPLE_CODES = (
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
)

Logger = Callable[[str], None]
FetchCall = Callable[..., Any]
ConnectionFactory = Callable[[], Any]


class DailyKlineBackfillError(RuntimeError):
    """A partition cannot be proven complete and must not advance watermark."""


class RateLimitError(DailyKlineBackfillError):
    """The shared limiter exhausted its bounded retry budget."""

    retryable = True


class MappingConflictError(DailyKlineBackfillError):
    """An upstream code is unknown or duplicate business keys disagree."""


class BackfillControlYield(DailyKlineBackfillError):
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
    list_status: str | None = None
    list_date: str | None = None
    delist_date: str | None = None

    @property
    def upstream_code(self) -> str:
        if self.market == "US":
            return self.code.upper().removesuffix(".US")
        return self.symbol.upper()

    def active_on(self, trade_date: str) -> bool:
        value = normalize_date(trade_date)
        return (self.list_date is None or self.list_date <= value) and (
            self.delist_date is None or self.delist_date >= value
        )

    def active_during(self, start_date: str, end_date: str) -> bool:
        start_iso = normalize_date(start_date)
        end_iso = normalize_date(end_date)
        return (self.list_date is None or self.list_date <= end_iso) and (
            self.delist_date is None or self.delist_date >= start_iso
        )


@dataclass(frozen=True)
class DailyKlineRow:
    instrument_id: int
    ts_code: str
    trade_date: str
    open: float | None
    high: float | None
    low: float | None
    close: float
    pre_close: float | None
    change: float | None
    pct_chg: float | None
    vol: float | None
    amount: float | None
    vwap: float | None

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
    instruments: tuple[Instrument, ...]
    dates: tuple[str, ...] = ()
    advances_global_watermark: bool = True

    @property
    def market(self) -> str:
        return PHASE_MARKET[self.phase]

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
    """Deterministic no-burst limiter for tests and small local callers."""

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
        rows = value
    elif hasattr(value, "to_dict"):
        rows = value.to_dict(orient="records")
    else:
        rows = list(value)
    return [dict(row) for row in rows if isinstance(row, Mapping)]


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
    if market == "US":
        code = code.removesuffix(".US")
    return code


def _same_row(left: DailyKlineRow, right: DailyKlineRow) -> bool:
    for name in (
        "open",
        "high",
        "low",
        "close",
        "pre_close",
        "change",
        "pct_chg",
        "vol",
        "amount",
        "vwap",
    ):
        lhs = getattr(left, name)
        rhs = getattr(right, name)
        if lhs is None or rhs is None:
            if lhs is not rhs:
                return False
        elif not math.isclose(lhs, rhs, rel_tol=0.0, abs_tol=1e-12):
            return False
    return True


def normalize_daily_rows(
    raw_rows: Sequence[Mapping[str, Any]],
    *,
    endpoint: str,
    instruments: Sequence[Instrument],
    start_date: str,
    end_date: str,
) -> tuple[list[DailyKlineRow], set[str], list[tuple[str, str]]]:
    """Map Tushare rows through the frozen core_instruments universe."""
    if endpoint not in ROW_LIMITS:
        raise ValueError(f"unsupported endpoint: {endpoint}")
    market = "HK" if endpoint == "hk_daily" else "US"
    start_iso = normalize_date(start_date)
    end_iso = normalize_date(end_date)
    by_code = {
        _normalize_code(instrument.upstream_code, market): instrument
        for instrument in instruments
    }
    selected: dict[tuple[int, str], DailyKlineRow] = {}
    unknown: set[str] = set()
    no_valid_close: list[tuple[str, str]] = []
    for raw in raw_rows:
        code = _normalize_code(raw.get("ts_code") or raw.get("code"), market)
        instrument = by_code.get(code)
        if instrument is None:
            if code:
                unknown.add(code)
            continue
        try:
            trade_date = normalize_date(raw.get("trade_date"))
        except ValueError as exc:
            raise DailyKlineBackfillError(
                f"{endpoint} {code}: invalid trade_date={raw.get('trade_date')!r}"
            ) from exc
        if trade_date < start_iso or trade_date > end_iso:
            continue
        vol = _number(raw.get("vol"))
        amount = _number(raw.get("amount"))
        close = _number(raw.get("close"))
        if close is None or close <= 0:
            if endpoint == "us_daily" and vol == 0 and amount == 0:
                no_valid_close.append((code, trade_date))
                continue
            raise DailyKlineBackfillError(
                f"{endpoint} {code} {trade_date}: invalid close={raw.get('close')!r}"
            )
        open_price = _number(raw.get("open"))
        high = _number(raw.get("high"))
        low = _number(raw.get("low"))
        if vol is not None and vol < 0:
            raise DailyKlineBackfillError(
                f"{endpoint} {code} {trade_date}: negative vol"
            )
        if amount is not None and amount < 0:
            raise DailyKlineBackfillError(
                f"{endpoint} {code} {trade_date}: negative amount"
            )
        pct_value = raw.get("pct_chg") if market == "HK" else raw.get("pct_change")
        row = DailyKlineRow(
            instrument_id=instrument.instrument_id,
            ts_code=instrument.upstream_code,
            trade_date=trade_date,
            open=open_price,
            high=high,
            low=low,
            close=close,
            pre_close=_number(raw.get("pre_close")),
            change=_number(raw.get("change")),
            pct_chg=_number(pct_value),
            vol=vol,
            amount=amount,
            vwap=_number(raw.get("vwap")) if market == "US" else None,
        )
        key = (row.instrument_id, row.trade_date)
        previous = selected.get(key)
        if previous is not None and not _same_row(previous, row):
            raise MappingConflictError(
                f"{endpoint} conflicting row for {code} {trade_date}"
            )
        selected[key] = row
    valid_keys = {
        (_normalize_code(row.ts_code, market), row.trade_date)
        for row in selected.values()
    }
    no_valid_close = list(
        dict.fromkeys(gap for gap in no_valid_close if gap not in valid_keys)
    )
    return (
        sorted(selected.values(), key=lambda row: (row.trade_date, row.instrument_id)),
        unknown,
        no_valid_close,
    )


def _chunks(values: Sequence[Any], size: int) -> Iterable[Sequence[Any]]:
    for offset in range(0, len(values), size):
        yield values[offset : offset + size]


_HK_MIRROR_UPSERT = (
    "INSERT INTO `mirror_hk_daily` "
    "(`ts_code`,`trade_date`,`open`,`high`,`low`,`close`,`pre_close`,`change`,"
    "`pct_chg`,`vol`,`amount`,`cached_at`) "
    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
    "ON CONFLICT(ts_code,trade_date) DO UPDATE SET "
    "`open`=excluded.open,`high`=excluded.high,`low`=excluded.low,"
    "`close`=excluded.close,`pre_close`=excluded.pre_close,"
    "`change`=excluded.change,`pct_chg`=excluded.pct_chg,`vol`=excluded.vol,"
    "`amount`=excluded.amount,`cached_at`=excluded.cached_at"
)

_US_MIRROR_UPSERT = (
    "INSERT INTO `mirror_us_daily` "
    "(`ts_code`,`trade_date`,`close`,`open`,`high`,`low`,`pre_close`,"
    "`pct_change`,`vol`,`amount`,`vwap`,`source`,`fetched_at`,`as_of`,`cached_at`) "
    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
    "ON CONFLICT(ts_code,trade_date) DO UPDATE SET "
    "`close`=excluded.close,`open`=excluded.open,`high`=excluded.high,"
    "`low`=excluded.low,`pre_close`=excluded.pre_close,"
    "`pct_change`=excluded.pct_change,`vol`=excluded.vol,"
    "`amount`=excluded.amount,`vwap`=excluded.vwap,`source`=excluded.source,"
    "`fetched_at`=excluded.fetched_at,`as_of`=excluded.as_of,"
    "`cached_at`=excluded.cached_at"
)


def _upsert_mirror_rows(
    conn: Any,
    rows: Sequence[DailyKlineRow],
    *,
    market: str,
    fetched_at: str,
    as_of: str,
) -> None:
    for chunk in _chunks(rows, WRITE_CHUNK_SIZE):
        if market == "HK":
            conn.cursor().executemany(
                _HK_MIRROR_UPSERT,
                [
                    (
                        row.ts_code,
                        row.trade_date_compact,
                        row.open,
                        row.high,
                        row.low,
                        row.close,
                        row.pre_close,
                        row.change,
                        row.pct_chg,
                        row.vol,
                        row.amount,
                        fetched_at,
                    )
                    for row in chunk
                ],
            )
        else:
            conn.cursor().executemany(
                _US_MIRROR_UPSERT,
                [
                    (
                        row.ts_code,
                        row.trade_date_compact,
                        row.close,
                        row.open,
                        row.high,
                        row.low,
                        row.pre_close,
                        row.pct_chg,
                        row.vol,
                        row.amount,
                        row.vwap,
                        SOURCE,
                        fetched_at,
                        as_of,
                        fetched_at,
                    )
                    for row in chunk
                ],
            )


def _canonical_payload(rows: Sequence[DailyKlineRow]) -> list[dict[str, Any]]:
    return [
        {
            "instrument_id": row.instrument_id,
            "ts_code": row.ts_code,
            "trade_date": row.trade_date,
            "open": row.open,
            "high": row.high,
            "low": row.low,
            "close": row.close,
            "pre_close": row.pre_close,
            "change": row.change,
            "pct_chg": row.pct_chg,
            "vol": row.vol,
            "amount": row.amount,
            "vwap": row.vwap,
        }
        for row in rows
    ]


def _count_keys(
    conn: Any, table: str, rows: Sequence[DailyKlineRow], *, market: str
) -> int:
    total = 0
    for chunk in _chunks(rows, WRITE_CHUNK_SIZE):
        if table == "market_daily_kline":
            clauses = " OR ".join("(instrument_id=%s AND trade_date=%s)" for _ in chunk)
            params = [
                value for row in chunk for value in (row.instrument_id, row.trade_date)
            ]
        else:
            clauses = " OR ".join("(ts_code=%s AND trade_date=%s)" for _ in chunk)
            params = [
                value
                for row in chunk
                for value in (row.ts_code, row.trade_date_compact)
            ]
        cur = conn.cursor()
        cur.execute(f"SELECT COUNT(*) AS n FROM `{table}` WHERE {clauses}", params)
        total += int(cur.fetchone()["n"])
    return total


def watermark_key(endpoint: str, market: str, instrument: str = "ALL") -> str:
    return build_watermark_key(endpoint, market, instrument, SOURCE)


def write_daily_rows(
    rows: Sequence[DailyKlineRow],
    *,
    endpoint: str,
    market: str,
    covered_through: str,
    watermark_instrument: str = "ALL",
    advance_partition_watermark: bool = True,
    connection_factory: ConnectionFactory = get_connection,
    replay: bool = False,
) -> WriteResult:
    """Write mirror first; canonical failure is audited and does not roll it back."""
    if not rows:
        raise ValueError("refusing to write an empty daily-kline batch")
    normalized_market = market.upper()
    if ENDPOINTS[normalized_market.lower()] != endpoint:
        raise ValueError(f"endpoint {endpoint} does not match market {market}")
    mirror_table = f"mirror_{normalized_market.lower()}_daily"
    source_key = f"{normalized_market.lower()}_daily"
    as_of = normalize_date(covered_through)
    fetched_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")
    conn = connection_factory()
    try:
        before_mirror = _count_keys(conn, mirror_table, rows, market=normalized_market)
        before_canonical = _count_keys(conn, TARGET, rows, market=normalized_market)
        try:
            _upsert_mirror_rows(
                conn,
                rows,
                market=normalized_market,
                fetched_at=fetched_at,
                as_of=as_of,
            )
            sink_result = write_canonical_rows(
                source_key,
                _canonical_payload(rows),
                conn=conn,
                connection_factory=connection_factory,
                mirror_table=mirror_table,
                lineage_source=SOURCE,
                fetched_at=fetched_at,
                quality_status="VERIFIED",
            )
            after_mirror = _count_keys(
                conn, mirror_table, rows, market=normalized_market
            )
            after_canonical = _count_keys(conn, TARGET, rows, market=normalized_market)
            if after_mirror != len(rows):
                raise DailyKlineBackfillError(
                    "post-write key validation failed: "
                    f"mirror={after_mirror}/{len(rows)}"
                )
            canonical_complete = sink_result.ok and after_canonical == len(rows)
            if sink_result.ok and not canonical_complete:
                raise DailyKlineBackfillError(
                    "post-write canonical key validation failed: "
                    f"canonical={after_canonical}/{len(rows)}"
                )
            watermark_advanced = advance_partition_watermark and canonical_complete
            if watermark_advanced:
                advance_watermark(
                    conn,
                    target=TARGET,
                    source=SOURCE,
                    watermark_key=watermark_key(
                        endpoint, normalized_market, watermark_instrument
                    ),
                    last_complete_date=as_of,
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        replay_new = 0
        if replay:
            _upsert_mirror_rows(
                conn,
                rows,
                market=normalized_market,
                fetched_at=fetched_at,
                as_of=as_of,
            )
            replay_result = write_canonical_rows(
                source_key,
                _canonical_payload(rows),
                conn=conn,
                connection_factory=connection_factory,
                mirror_table=mirror_table,
                lineage_source=SOURCE,
                fetched_at=fetched_at,
                quality_status="VERIFIED",
            )
            conn.commit()
            replay_new = (
                _count_keys(conn, mirror_table, rows, market=normalized_market)
                + _count_keys(conn, TARGET, rows, market=normalized_market)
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
        "mirror_upserts": 0,
        "canonical_upserts": 0,
        "mirror_new_keys": 0,
        "canonical_new_keys": 0,
        "replay_new_keys": 0,
        "watermarks_advanced": 0,
        "skipped_complete": 0,
        "expected_empty": 0,
        "permanent_unsupported": 0,
        "unknown_codes": 0,
        "known_gap_count": 0,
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
    report["retryable_failure_count"] = sum(
        int(bool(item.get("retryable"))) for item in report["failures"]
    )
    return report


def _record_failure(
    report: dict[str, Any],
    *,
    market: str,
    endpoint: str,
    key: str,
    kind: str,
    exc: BaseException,
    retryable: bool,
) -> None:
    report["failures"].append(
        {
            "market": market,
            "endpoint": endpoint,
            "key": key,
            "kind": kind,
            "error": str(exc)[:500],
            "retryable": retryable,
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
    except Exception:  # noqa: BLE001 - absent legacy watermark is resumable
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
) -> list[dict[str, Any]]:
    def record_event(event: dict[str, Any]) -> None:
        report["rate_limit_events"].append(event)
        if log and event.get("kind") == "rate_limit_downshift":
            log(
                f"[rate-downshift] {endpoint} "
                f"{event['old_rate_per_min']:.0f}→"
                f"{event['new_rate_per_min']:.0f}/min "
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
    report["raw_rows"] += len(rows)
    if len(rows) >= ROW_LIMITS[endpoint]:
        raise DailyKlineBackfillError(
            f"suspected truncation: rows={len(rows)} limit={ROW_LIMITS[endpoint]}"
        )
    if not rows:
        raise DailyKlineBackfillError("empty response")
    return rows


def run_hk_dates(
    dates: Sequence[str],
    instruments: Sequence[Instrument],
    *,
    dry_run: bool,
    advance_global_watermark: bool = True,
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
    """Fetch full-market HK dates and commit each day independently."""
    endpoint = "hk_daily"
    report = _new_report("hk", dry_run)
    limiter = limiter or GlobalAdaptiveLimiter(rate_per_min=rate_per_min)
    current_watermark = (
        _read_partition_watermark(
            endpoint=endpoint,
            market="HK",
            instrument="ALL",
            connection_factory=connection_factory,
        )
        if resume_from_watermarks and not dry_run and advance_global_watermark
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
            rows, unknown, no_valid_close = normalize_daily_rows(
                raw_rows,
                endpoint=endpoint,
                instruments=instruments,
                start_date=trade_date,
                end_date=trade_date,
            )
            report["unknown_codes"] += len(unknown)
            if no_valid_close:
                raise DailyKlineBackfillError(
                    f"unexpected HK no-valid-close rows: {no_valid_close[:3]}"
                )
            if unknown:
                codes = sorted(unknown)
                report["known_gap_count"] += len(codes)
                report["known_gaps"].append(
                    {
                        "market": "HK",
                        "trade_date": trade_date,
                        "reason": "missing_core_instrument",
                        "codes": codes,
                        "count": len(codes),
                    }
                )
                if log:
                    log(
                        f"[known-gap] HK {trade_date}: "
                        f"missing_core_instrument={len(codes)}"
                    )
            if not rows:
                raise DailyKlineBackfillError("no valid in-window rows")
            if dry_run:
                report["mirror_upserts"] += len(rows)
                report["canonical_upserts"] += len(rows)
            else:
                result = write_daily_rows(
                    rows,
                    endpoint=endpoint,
                    market="HK",
                    covered_through=trade_date,
                    advance_partition_watermark=advance_global_watermark,
                    connection_factory=connection_factory,
                    replay=replay,
                )
                _accumulate_write(report, result)
                if advance_global_watermark:
                    current_watermark = trade_date
            report["batches"].append(
                {"market": "HK", "trade_date": trade_date, "rows": len(rows)}
            )
            if log:
                prefix = "dry-run" if dry_run else "written"
                log(f"[{prefix}] HK {trade_date}: rows={len(rows)}")
        except BackfillControlYield as exc:
            report["yielded"] = exc.status
            return _finalize_report(report)
        except Exception as exc:  # noqa: BLE001 - date partition is fail-closed
            kind = (
                "rate_limit" if isinstance(exc, RateLimitError) else "invalid_or_write"
            )
            if "truncation" in str(exc):
                kind = "truncated"
            elif "empty" in str(exc):
                kind = "empty"
            _record_failure(
                report,
                market="HK",
                endpoint=endpoint,
                key=trade_date,
                kind=kind,
                exc=exc,
                retryable=True,
            )
            if log:
                log(f"[failed-no-watermark] HK {trade_date}: {exc}")
            break  # a later date must never leap over a failed HK day
        finally:
            if heartbeat:
                heartbeat()
    return _finalize_report(report)


def run_us_symbols(
    instruments: Sequence[Instrument],
    *,
    start_date: str,
    end_date: str,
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
    """Fetch each US instrument exactly once for its one-year window."""
    endpoint = "us_daily"
    start_iso = normalize_date(start_date)
    end_iso = normalize_date(end_date)
    report = _new_report("us", dry_run)
    limiter = limiter or GlobalAdaptiveLimiter(rate_per_min=rate_per_min)
    for instrument in instruments:
        status = should_yield() if should_yield else None
        if status:
            report["yielded"] = status
            return _finalize_report(report)
        code = instrument.upstream_code
        if not instrument.active_during(start_iso, end_iso):
            report["expected_empty"] += 1
            report["batches"].append(
                {"market": "US", "symbol": code, "rows": 0, "status": "expected_empty"}
            )
            if heartbeat:
                heartbeat()
            continue
        existing = None
        if resume_from_watermarks and not dry_run:
            existing = _read_partition_watermark(
                endpoint=endpoint,
                market="US",
                instrument=code,
                connection_factory=connection_factory,
            )
        if existing is not None and existing >= end_iso:
            report["skipped_complete"] += 1
            if heartbeat:
                heartbeat()
            continue
        try:
            raw_rows = _fetch_for_report(
                report,
                endpoint,
                {
                    "ts_code": code,
                    "start_date": _compact_date(start_iso),
                    "end_date": _compact_date(end_iso),
                },
                limiter=limiter,
                fetch_call=fetch_call,
                rate_limit_retries=rate_limit_retries,
                log=log,
            )
            rows, unknown, no_valid_close = normalize_daily_rows(
                raw_rows,
                endpoint=endpoint,
                instruments=(instrument,),
                start_date=start_iso,
                end_date=end_iso,
            )
            report["unknown_codes"] += len(unknown)
            if unknown:
                raise MappingConflictError(
                    f"unexpected upstream code(s): {sorted(unknown)}"
                )
            if no_valid_close:
                gap_dates = sorted({trade_date for _, trade_date in no_valid_close})
                report["expected_empty"] += len(gap_dates)
                report["known_gap_count"] += len(gap_dates)
                report["known_gaps"].append(
                    {
                        "market": "US",
                        "symbol": code,
                        "reason": "no_valid_close",
                        "trade_dates": gap_dates,
                        "count": len(gap_dates),
                    }
                )
                if log:
                    log(f"[known-gap] US {code}: no_valid_close={len(gap_dates)}")
            if not rows and not no_valid_close:
                raise DailyKlineBackfillError("no valid in-window rows")
            if rows and dry_run:
                report["mirror_upserts"] += len(rows)
                report["canonical_upserts"] += len(rows)
            elif rows:
                result = write_daily_rows(
                    rows,
                    endpoint=endpoint,
                    market="US",
                    covered_through=end_iso,
                    watermark_instrument=code,
                    connection_factory=connection_factory,
                    replay=replay,
                )
                _accumulate_write(report, result)
            status = (
                "written_with_known_gaps"
                if rows and no_valid_close
                else ("written" if rows else "known_gap")
            )
            report["batches"].append(
                {"market": "US", "symbol": code, "rows": len(rows), "status": status}
            )
            if log:
                prefix = "dry-run" if dry_run else "written"
                log(f"[{prefix}] US {code}: rows={len(rows)}")
        except BackfillControlYield as exc:
            report["yielded"] = exc.status
            return _finalize_report(report)
        except Exception as exc:  # noqa: BLE001 - isolate individual instruments
            empty = str(exc) in {"empty response", "no valid in-window rows"}
            if empty:
                kind = "permanent_unsupported"
                retryable = False
                report["permanent_unsupported"] += 1
            elif isinstance(exc, RateLimitError):
                kind = "rate_limit"
                retryable = True
            elif "truncation" in str(exc):
                kind = "truncated"
                retryable = True
            else:
                kind = "mapping_or_write"
                retryable = True
            _record_failure(
                report,
                market="US",
                endpoint=endpoint,
                key=code,
                kind=kind,
                exc=exc,
                retryable=retryable,
            )
            if log:
                log(f"[{kind}-no-watermark] US {code}: {exc}")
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
    """Freeze a non-index universe while retaining valid historical listings."""
    normalized_market = market.upper()
    if normalized_market not in MARKETS:
        raise ValueError(f"unsupported market: {market}")
    conn = connection_factory()
    try:
        cur = conn.cursor()
        from core.us_product_master import (
            GOVERNANCE_EXCLUSION_SQL,
            execute_fetch,
        )

        rows = execute_fetch(
            cur,
            conn,
            "SELECT id,symbol,code,market,list_status,list_date,delist_date "
            "FROM core_instruments WHERE market=%s AND COALESCE(is_index,0)=0 "
            "AND (list_status IS NULL OR list_status IN ('L','D','P'))"
            f"{GOVERNANCE_EXCLUSION_SQL} ORDER BY id",
            (normalized_market,),
        )
        available = [
            Instrument(
                instrument_id=int(row["id"]),
                symbol=str(row["symbol"]).upper(),
                code=str(row["code"]).upper(),
                market=str(row["market"]).upper(),
                list_status=(
                    str(row["list_status"]).upper() if row["list_status"] else None
                ),
                list_date=(
                    normalize_date(row["list_date"]) if row["list_date"] else None
                ),
                delist_date=(
                    normalize_date(row["delist_date"]) if row["delist_date"] else None
                ),
            )
            for row in rows
        ]
    finally:
        conn.rollback()
        conn.close()
    if codes is None:
        return available[:limit] if limit is not None else available
    by_code: dict[str, Instrument] = {}
    for instrument in available:
        by_code[instrument.symbol] = instrument
        by_code[instrument.code] = instrument
        by_code[instrument.upstream_code] = instrument
    requested = [
        _normalize_code(code, normalized_market) for code in codes if str(code).strip()
    ]
    missing = [code for code in requested if code not in by_code]
    if missing:
        raise ValueError(
            f"codes missing from core_instruments {normalized_market}: {missing}"
        )
    selected = [by_code[code] for code in requested]
    return selected[:limit] if limit is not None else selected


def _completed_session_candidate(market: str, now: datetime | None = None) -> str:
    if market == "US":
        zone = ZoneInfo("America/New_York")
        current = now.astimezone(zone) if now else datetime.now(zone)
        cutoff = 16 * 60 + 30
    else:
        zone = ZoneInfo("Asia/Hong_Kong")
        current = now.astimezone(zone) if now else datetime.now(zone)
        cutoff = 16 * 60 + 30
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
    """Resolve through the last closed session, falling back if local data is short."""
    normalized_market = market.upper()
    if normalized_market not in MARKETS:
        raise ValueError(f"unsupported market: {market}")
    start_iso = normalize_date(start_date)
    requested_end = normalize_date(end_date)
    effective_ceiling = min(
        requested_end, _completed_session_candidate(normalized_market, now=now)
    )
    if effective_ceiling < start_iso:
        raise DailyKlineBackfillError(
            f"no already-closed session for {normalized_market} "
            f"in {start_iso}..{requested_end}"
        )
    dates: list[str] = []
    local_complete = False
    conn = connection_factory()
    try:
        try:
            cur = conn.cursor()
            cur.execute(
                "SELECT trade_date,is_trade_day FROM core_trade_calendar "
                "WHERE market=%s AND trade_date BETWEEN %s AND %s ORDER BY trade_date",
                (normalized_market, start_iso, effective_ceiling),
            )
            local_rows = cur.fetchall()
            if local_rows:
                last_local_date = normalize_date(local_rows[-1]["trade_date"])
                local_complete = last_local_date >= effective_ceiling
                dates = [
                    normalize_date(row["trade_date"])
                    for row in local_rows
                    if int(row["is_trade_day"] or 0) == 1
                ]
        except Exception:  # noqa: BLE001 - source calendar is the safe fallback
            conn.rollback()
    finally:
        conn.close()
    if not local_complete or not dates:
        endpoint = "hk_tradecal" if normalized_market == "HK" else "us_tradecal"
        calendar_limiter = limiter or GlobalAdaptiveLimiter(
            rate_per_min=DEFAULT_RATE_PER_MIN
        )
        raw_rows, _ = fetch_endpoint(
            endpoint,
            params={
                "start_date": _compact_date(start_iso),
                "end_date": _compact_date(effective_ceiling),
                "is_open": "1",
            },
            limiter=calendar_limiter,
            fetch_call=fetch_call,
        )
        dates = sorted(
            {
                normalize_date(row.get("cal_date") or row.get("trade_date"))
                for row in raw_rows
                if str(row.get("is_open", "1")) in {"1", "True", "true"}
                and start_iso
                <= normalize_date(row.get("cal_date") or row.get("trade_date"))
                <= effective_ceiling
            }
        )
    if not dates:
        raise DailyKlineBackfillError(
            f"no closed trade-calendar dates for {normalized_market} "
            f"in {start_iso}..{effective_ceiling}"
        )
    return dates


def _split_codes(raw: str | Sequence[str] | None) -> tuple[str, ...] | None:
    if raw is None:
        return None
    values = raw.split(",") if isinstance(raw, str) else raw
    return tuple(str(value).strip().upper() for value in values if str(value).strip())


def prepare_run(
    *,
    mode: str,
    phases: Sequence[str],
    start_date: str,
    end_date: str,
    micro_shard_size: int = DEFAULT_MICRO_SHARD_SIZE,
    date_shard_size: int = DEFAULT_DATE_SHARD_SIZE,
    us_codes: Sequence[str] | None = None,
    us_limit: int | None = None,
    connection_factory: ConnectionFactory = get_connection,
    limiter: FixedIntervalLimiter | GlobalAdaptiveLimiter | None = None,
    fetch_call: FetchCall = tushare_call,
) -> PreparedRun:
    if mode not in {"dry-run", "pilot", "full"}:
        raise ValueError("mode must be dry-run, pilot, or full")
    if micro_shard_size <= 0 or date_shard_size <= 0:
        raise ValueError("shard sizes must be positive")
    selected_phases = tuple(dict.fromkeys(phase.lower() for phase in phases))
    if not selected_phases or any(
        phase not in PHASE_ORDER for phase in selected_phases
    ):
        raise ValueError("phases must contain only hk/us")
    if mode != "full" and us_limit is not None and us_limit > US_MODE_CAPS[mode]:
        raise ValueError(f"{mode} safety cap is US<={US_MODE_CAPS[mode]}")

    instruments_by_market: dict[str, tuple[Instrument, ...]] = {}
    if "hk" in selected_phases:
        instruments_by_market["HK"] = tuple(
            load_instruments(market="HK", connection_factory=connection_factory)
        )
    if "us" in selected_phases:
        selected_codes = us_codes
        selected_limit = us_limit
        if mode != "full" and selected_codes is None:
            selected_codes = US_SAMPLE_CODES[: US_MODE_CAPS[mode]]
        if mode != "full" and selected_limit is None:
            selected_limit = US_MODE_CAPS[mode]
        us_instruments = load_instruments(
            market="US",
            codes=selected_codes,
            limit=selected_limit,
            connection_factory=connection_factory,
        )
        if mode != "full" and len(us_instruments) > US_MODE_CAPS[mode]:
            raise ValueError(f"{mode} safety cap is US<={US_MODE_CAPS[mode]}")
        instruments_by_market["US"] = tuple(us_instruments)
    for market, instruments in instruments_by_market.items():
        if not instruments:
            raise DailyKlineBackfillError(
                f"empty core_instruments universe for {market}"
            )

    phase_dates: dict[str, tuple[str, ...]] = {}
    effective_end_by_market: dict[str, str] = {}
    for phase in selected_phases:
        market = PHASE_MARKET[phase]
        dates = load_trade_dates(
            market=market,
            start_date=start_date,
            end_date=end_date,
            connection_factory=connection_factory,
            limiter=limiter,
            fetch_call=fetch_call,
        )
        effective_end_by_market[market] = dates[-1]
        if phase == "hk" and mode in HK_DATE_CAPS:
            dates = dates[-HK_DATE_CAPS[mode] :]
        phase_dates[phase] = tuple(dates)

    shards: list[PhaseShard] = []
    for phase in selected_phases:
        market = PHASE_MARKET[phase]
        instruments = instruments_by_market[market]
        if phase == "hk":
            for shard_no, dates in enumerate(
                _chunks(phase_dates[phase], date_shard_size)
            ):
                shards.append(
                    PhaseShard(
                        phase=phase,
                        shard_no=shard_no,
                        instruments=instruments,
                        dates=tuple(dates),
                        advances_global_watermark=mode == "full",
                    )
                )
        else:
            for shard_no, items in enumerate(_chunks(instruments, micro_shard_size)):
                shards.append(
                    PhaseShard(
                        phase=phase,
                        shard_no=shard_no,
                        instruments=tuple(items),
                    )
                )

    hash_payload = {
        "start": normalize_date(start_date),
        "end": normalize_date(end_date),
        "effective_end": effective_end_by_market,
        "instruments": [
            [item.instrument_id, market, item.upstream_code]
            for market in MARKETS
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
    if shard.phase == "hk":
        return run_hk_dates(
            shard.dates,
            shard.instruments,
            dry_run=dry_run,
            advance_global_watermark=shard.advances_global_watermark,
            replay=replay,
            limiter=limiter,
            fetch_call=fetch_call,
            connection_factory=connection_factory,
            rate_limit_retries=rate_limit_retries,
            should_yield=should_yield,
            heartbeat=heartbeat,
            log=log,
        )
    return run_us_symbols(
        shard.instruments,
        start_date=start_date,
        end_date=prepared.effective_end_by_market["US"],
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
        "mirror_upserts",
        "canonical_upserts",
        "mirror_new_keys",
        "canonical_new_keys",
        "replay_new_keys",
        "watermarks_advanced",
        "skipped_complete",
        "expected_empty",
        "permanent_unsupported",
        "unknown_codes",
        "known_gap_count",
        "failure_count",
        "retryable_failure_count",
    )
    summary: dict[str, Any] = {
        "run_id": run_id,
        "mode": mode,
        "source_policy": "tushare_only",
        "universe_hash": prepared.universe_hash,
        "universe_counts": {
            market: len(instruments)
            for market, instruments in prepared.instruments_by_market.items()
        },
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
    parser.add_argument("--start", default=DEFAULT_START)
    parser.add_argument("--end", default=DEFAULT_END)
    parser.add_argument("--rate-per-min", type=float, default=DEFAULT_RATE_PER_MIN)
    parser.add_argument(
        "--micro-shard-size", type=int, default=DEFAULT_MICRO_SHARD_SIZE
    )
    parser.add_argument("--date-shard-size", type=int, default=DEFAULT_DATE_SHARD_SIZE)
    parser.add_argument("--us-limit", type=int)
    parser.add_argument("--symbols-us")
    parser.add_argument("--idempotency-replay", action="store_true")
    parser.add_argument("--confirm-production-write", choices=("PILOT", "FULL"))
    parser.add_argument("--run-id")
    parser.add_argument("--report-json")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    require_mysql_production("sync.daily_kline_backfill")
    if args.mode == "pilot" and args.confirm_production_write != "PILOT":
        raise SystemExit("pilot requires --confirm-production-write PILOT")
    if args.mode == "full" and args.confirm_production_write != "FULL":
        raise SystemExit("full requires --confirm-production-write FULL")
    phases = PHASE_ORDER if args.phase == "all" else (args.phase,)
    limiter = GlobalAdaptiveLimiter(rate_per_min=args.rate_per_min)
    prepared = prepare_run(
        mode=args.mode,
        phases=phases,
        start_date=args.start,
        end_date=args.end,
        micro_shard_size=args.micro_shard_size,
        date_shard_size=args.date_shard_size,
        us_codes=_split_codes(args.symbols_us),
        us_limit=args.us_limit,
        limiter=limiter,
    )
    run_id = args.run_id or datetime.now(timezone.utc).strftime(
        "tushare-daily-kline-%Y%m%dT%H%M%SZ"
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
        if report.get("yielded") or report.get("retryable_failure_count"):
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
