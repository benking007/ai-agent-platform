#!/usr/bin/env python3
"""Tushare realtime snapshot fetch, normalization, and atomic replacement.

The four target tables intentionally hold one complete snapshot only.  A write
upserts the new round and removes rows whose ``snapshot_id`` is not the current
round in the same transaction, so readers see either the old complete snapshot
or the new complete snapshot.
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
import signal
import threading
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from clients.tushare_client_pool import call as tushare_call
from core.db_connection import get_connection
from jobs.tushare_global_limiter import (
    DEFAULT_GLOBAL_RATE_PER_MIN,
    GlobalAdaptiveLimiter,
    shared_tushare_limiter,
)

log = logging.getLogger("fin-data.rt-snapshot")

BJ_TZ = timezone(timedelta(hours=8))
HK_CALENDAR_TTL_S = 24 * 60 * 60
CALENDAR_RETRY_S = 60.0
DEFAULT_RATE_LIMIT_RETRIES = 1

FetchCall = Callable[..., Any]
ConnectionFactory = Callable[[], Any]


class SnapshotRateLimitError(RuntimeError):
    """Raised after a rate-limit response has downshifted the shared limiter."""


@dataclass(frozen=True)
class SnapshotAdapter:
    kind: str
    endpoint: str
    table: str
    market: str
    columns: tuple[str, ...]


_META_COLUMNS = ("snapshot_id", "session_date", "as_of", "fetched_at")

ADAPTERS: dict[str, SnapshotAdapter] = {
    "rt_k": SnapshotAdapter(
        kind="rt_k",
        endpoint="rt_k",
        table="rt_a_kline_snapshot",
        market="CN",
        columns=(
            "ts_code",
            "name",
            "pre_close",
            "high",
            "open",
            "low",
            "close",
            "vol",
            "amount",
            "num",
            *_META_COLUMNS,
        ),
    ),
    "rt_hk_k": SnapshotAdapter(
        kind="rt_hk_k",
        endpoint="rt_hk_k",
        table="rt_hk_kline_snapshot",
        market="HK",
        columns=(
            "ts_code",
            "pre_close",
            "close",
            "high",
            "open",
            "low",
            "vol",
            "amount",
            *_META_COLUMNS,
        ),
    ),
    "rt_etf_sz_iopv": SnapshotAdapter(
        kind="rt_etf_sz_iopv",
        endpoint="rt_etf_sz_iopv",
        table="rt_etf_iopv_snapshot",
        market="CN",
        columns=(
            "ts_code",
            "trade_time",
            "vol",
            "num",
            "amount",
            "price",
            "iopv",
            "pre_iopv",
            "buy_num",
            "buy_vol",
            "sell_num",
            "sell_vol",
            *_META_COLUMNS,
        ),
    ),
    "rt_sw_k": SnapshotAdapter(
        kind="rt_sw_k",
        endpoint="rt_sw_k",
        table="rt_sw_kline_snapshot",
        market="CN",
        columns=(
            "ts_code",
            "name",
            "trade_time",
            "close",
            "pre_close",
            "high",
            "open",
            "low",
            "vol",
            "amount",
            "pct_change",
            *_META_COLUMNS,
        ),
    ),
}

LOW_FREQUENCY_KINDS = ("rt_k", "rt_etf_sz_iopv", "rt_sw_k")
KIND_ALIASES = {
    "a": "rt_k",
    "hk": "rt_hk_k",
    "etf": "rt_etf_sz_iopv",
    "sw": "rt_sw_k",
}

CN_WINDOWS = (((9, 30), (11, 30)), ((13, 0), (15, 0)))
HK_WINDOWS = (((9, 30), (12, 0)), ((13, 0), (16, 0)))


def _adapter(kind: str) -> SnapshotAdapter:
    normalized = KIND_ALIASES.get(kind, kind)
    try:
        return ADAPTERS[normalized]
    except KeyError as exc:
        raise ValueError(f"unknown snapshot kind: {kind}") from exc


def _selected_kinds(kind: str) -> tuple[str, ...]:
    if kind == "minute":
        return LOW_FREQUENCY_KINDS
    return (_adapter(kind).kind,)


def _request_params(kind: str) -> dict[str, str]:
    if kind == "rt_k":
        return {
            "ts_code": os.environ.get("FIN_DATA_RT_K_CODES", "3*.SZ,6*.SH,0*.SZ,9*.BJ")
        }
    if kind == "rt_hk_k":
        # All HK security codes are five digits and begin with zero.
        return {"ts_code": os.environ.get("FIN_DATA_RT_HK_CODES", "0*.HK")}
    return {}


def _beijing_datetime(value: datetime | None = None) -> datetime:
    if value is None:
        return datetime.now(BJ_TZ)
    if value.tzinfo is None:
        return value.replace(tzinfo=BJ_TZ)
    return value.astimezone(BJ_TZ)


def _db_datetime(value: datetime) -> datetime:
    return _beijing_datetime(value).replace(tzinfo=None)


def _clean_scalar(value: Any) -> Any:
    if value is None:
        return None
    if hasattr(value, "to_pydatetime"):
        try:
            return value.to_pydatetime()
        except (TypeError, ValueError):
            pass
    if hasattr(value, "item") and not isinstance(value, (str, bytes, Decimal)):
        try:
            value = value.item()
        except (TypeError, ValueError):
            pass
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _text(value: Any, *, upper: bool = False) -> str | None:
    value = _clean_scalar(value)
    if value is None:
        return None
    result = str(value).strip()
    if not result or result.lower() in {"nan", "nat", "none"}:
        return None
    return result.upper() if upper else result


def _number(value: Any) -> float | None:
    value = _clean_scalar(value)
    if value in (None, ""):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _integer(value: Any) -> int | None:
    number = _number(value)
    return int(number) if number is not None else None


def _parse_datetime(value: Any) -> datetime | None:
    value = _clean_scalar(value)
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return _db_datetime(value)
    if isinstance(value, date):
        return datetime.combine(value, datetime.min.time())
    text = str(value).strip()
    if not text or text.lower() in {"nan", "nat", "none"}:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return _db_datetime(parsed) if parsed.tzinfo is not None else parsed
    except ValueError:
        pass
    for fmt in ("%Y%m%d%H%M%S", "%Y%m%d %H:%M:%S", "%Y%m%d"):
        try:
            parsed = datetime.strptime(text, fmt).replace(tzinfo=BJ_TZ)
            return _db_datetime(parsed)
        except ValueError:
            continue
    log.warning("unparseable upstream trade_time=%r", text[:80])
    return None


def _frame_to_records(value: Any) -> list[dict[str, Any]]:
    if value is None:
        return []
    if isinstance(value, Mapping):
        return [dict(value)]
    if hasattr(value, "to_dict"):
        try:
            value = value.to_dict(orient="records")
        except TypeError:
            value = value.to_dict("records")
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise TypeError(f"unsupported Tushare response type: {type(value).__name__}")
    records: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, Mapping):
            raise TypeError(f"snapshot row is not a mapping: {type(item).__name__}")
        records.append(dict(item))
    return records


def _base_metadata(
    raw: Mapping[str, Any],
    *,
    snapshot_id: str,
    fetched_at: datetime,
) -> dict[str, Any]:
    trade_time = _parse_datetime(raw.get("trade_time"))
    fetched_db = _db_datetime(fetched_at)
    return {
        "snapshot_id": snapshot_id,
        "session_date": fetched_db.date(),
        "as_of": trade_time or fetched_db,
        "fetched_at": fetched_db,
    }


def _normalize_row(
    kind: str,
    raw: Mapping[str, Any],
    *,
    snapshot_id: str,
    fetched_at: datetime,
) -> dict[str, Any] | None:
    ts_code = _text(raw.get("ts_code"), upper=True)
    if not ts_code:
        log.warning("drop %s row without ts_code", kind)
        return None
    meta = _base_metadata(raw, snapshot_id=snapshot_id, fetched_at=fetched_at)
    if kind == "rt_k":
        return {
            "ts_code": ts_code,
            "name": _text(raw.get("name")),
            "pre_close": _number(raw.get("pre_close")),
            "high": _number(raw.get("high")),
            "open": _number(raw.get("open")),
            "low": _number(raw.get("low")),
            "close": _number(raw.get("close")),
            "vol": _number(raw.get("vol")),
            "amount": _number(raw.get("amount")),
            "num": _integer(raw.get("num")),
            **meta,
        }
    if kind == "rt_hk_k":
        return {
            "ts_code": ts_code,
            "pre_close": _number(raw.get("pre_close")),
            "close": _number(raw.get("close")),
            "high": _number(raw.get("high")),
            "open": _number(raw.get("open")),
            "low": _number(raw.get("low")),
            "vol": _number(raw.get("vol")),
            "amount": _number(raw.get("amount")),
            **meta,
        }
    trade_time = _parse_datetime(raw.get("trade_time"))
    if kind == "rt_etf_sz_iopv":
        return {
            "ts_code": ts_code,
            "trade_time": trade_time,
            "vol": _number(raw.get("vol")),
            "num": _integer(raw.get("num")),
            "amount": _number(raw.get("amount")),
            "price": _number(raw.get("price")),
            "iopv": _number(raw.get("iopv")),
            "pre_iopv": _number(raw.get("pre_iopv")),
            "buy_num": _integer(raw.get("buy_num")),
            "buy_vol": _number(raw.get("buy_vol")),
            "sell_num": _integer(raw.get("sell_num")),
            "sell_vol": _number(raw.get("sell_vol")),
            **meta,
        }
    if kind == "rt_sw_k":
        return {
            "ts_code": ts_code,
            "name": _text(raw.get("name")),
            "trade_time": trade_time,
            "close": _number(raw.get("close")),
            "pre_close": _number(raw.get("pre_close")),
            "high": _number(raw.get("high")),
            "open": _number(raw.get("open")),
            "low": _number(raw.get("low")),
            "vol": _number(raw.get("vol")),
            "amount": _number(raw.get("amount")),
            "pct_change": _number(raw.get("pct_change")),
            **meta,
        }
    raise ValueError(f"unknown snapshot kind: {kind}")


def normalize_snapshot(
    kind: str,
    raw_rows: Sequence[Mapping[str, Any]],
    *,
    snapshot_id: str | None = None,
    fetched_at: datetime | None = None,
) -> list[dict[str, Any]]:
    """Map an upstream response to the flat table columns and deduplicate keys."""
    adapter = _adapter(kind)
    batch_id = snapshot_id or str(uuid.uuid4())
    fetched = _beijing_datetime(fetched_at)
    by_code: dict[str, dict[str, Any]] = {}
    for raw in raw_rows:
        row = _normalize_row(
            adapter.kind,
            raw,
            snapshot_id=batch_id,
            fetched_at=fetched,
        )
        if row is not None:
            by_code[row["ts_code"]] = row
    if raw_rows and not by_code:
        raise ValueError(f"{kind}: upstream returned rows but none had a valid ts_code")
    return list(by_code.values())


def _is_rate_limit_error(exc: BaseException) -> bool:
    text = str(exc).lower()
    return any(
        marker in text
        for marker in (
            "429",
            "频率",
            "限频",
            "限流",
            "rate limit",
            "too many request",
            "retry shortly",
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


def _log_limiter_events(limiter: Any) -> None:
    drain = getattr(limiter, "drain_events", None)
    if not callable(drain):
        return
    for event in drain():
        log.warning("tushare limiter event=%s", json.dumps(event, ensure_ascii=False))


def fetch_snapshot(
    kind: str,
    *,
    fetch_call: FetchCall = tushare_call,
    limiter: GlobalAdaptiveLimiter | Any | None = None,
    fetched_at: datetime | None = None,
    rate_limit_retries: int = DEFAULT_RATE_LIMIT_RETRIES,
) -> list[dict[str, Any]]:
    """Fetch one complete upstream round through the host-wide limiter."""
    adapter = _adapter(kind)
    active_limiter = limiter or shared_tushare_limiter(DEFAULT_GLOBAL_RATE_PER_MIN)
    attempt = 0
    while True:
        active_limiter.wait()
        _log_limiter_events(active_limiter)
        try:
            value = fetch_call(
                adapter.endpoint,
                ttl=0,
                **_request_params(adapter.kind),
            )
        except Exception as exc:
            if not _is_rate_limit_error(exc):
                raise
            event = active_limiter.on_rate_limit(
                endpoint=adapter.endpoint,
                attempt=attempt,
                error=exc,
                retry_after_s=_retry_after_seconds(exc),
            )
            log.warning(
                "rate limited endpoint=%s attempt=%s backoff_s=%s new_rate_per_min=%s error=%s",
                adapter.endpoint,
                attempt + 1,
                event.get("backoff_s"),
                event.get("new_rate_per_min"),
                str(exc)[:300],
            )
            if attempt >= max(0, rate_limit_retries):
                raise SnapshotRateLimitError(
                    f"{adapter.endpoint}: rate limit retries exhausted: {exc}"
                ) from exc
            active_limiter.sleep_backoff(float(event.get("backoff_s") or 0.0))
            attempt += 1
            continue
        raw_rows = _frame_to_records(value)
        return normalize_snapshot(adapter.kind, raw_rows, fetched_at=fetched_at)


def replace_snapshot(
    kind: str,
    rows: Sequence[Mapping[str, Any]],
    *,
    connection_factory: ConnectionFactory = get_connection,
) -> int:
    """Atomically replace a table's visible snapshot and return its row count."""
    adapter = _adapter(kind)
    if not rows:
        log.warning(
            "empty snapshot rejected endpoint=%s table=%s alert=empty_snapshot freshness=stale",
            adapter.endpoint,
            adapter.table,
        )
        return 0

    snapshot_ids = {str(row.get("snapshot_id") or "") for row in rows}
    if len(snapshot_ids) != 1 or "" in snapshot_ids:
        raise ValueError("all replacement rows must share one non-empty snapshot_id")

    quoted_columns = ", ".join(f"`{column}`" for column in adapter.columns)
    placeholders = ", ".join(["%s"] * len(adapter.columns))
    updates = ", ".join(
        f"`{column}`=excluded.{column}"
        for column in adapter.columns
        if column != "ts_code"
    )
    upsert_sql = (
        f"INSERT INTO `{adapter.table}` ({quoted_columns}) VALUES ({placeholders}) "
        f"ON CONFLICT(ts_code) DO UPDATE SET {updates}"
    )
    values = [tuple(row.get(column) for column in adapter.columns) for row in rows]

    conn = connection_factory()
    try:
        conn.executemany(upsert_sql, values)
        conn.execute(
            f"DELETE FROM `{adapter.table}` WHERE snapshot_id <> %s",
            (next(iter(snapshot_ids)),),
        )
        conn.commit()
        return len(values)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


class TradeDayResolver:
    """Daily cached CN/HK calendar lookup used by persistent scheduler loops."""

    def __init__(
        self,
        *,
        connection_factory: ConnectionFactory = get_connection,
        fetch_call: FetchCall = tushare_call,
        limiter: GlobalAdaptiveLimiter | Any | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.connection_factory = connection_factory
        self.fetch_call = fetch_call
        self.limiter = limiter or shared_tushare_limiter(DEFAULT_GLOBAL_RATE_PER_MIN)
        self.monotonic = monotonic
        self._cache: dict[tuple[str, date], bool] = {}
        self._retry_after: dict[tuple[str, date], float] = {}

    def is_trade_day(self, market: str, target: date) -> bool:
        if target.weekday() >= 5:
            return False
        key = (market, target)
        if key in self._cache:
            return self._cache[key]
        if self.monotonic() < self._retry_after.get(key, 0.0):
            return False
        if market == "CN":
            result = self._cn_trade_day(target)
        elif market == "HK":
            result = self._hk_trade_day(target)
        else:
            raise ValueError(f"unsupported calendar market: {market}")
        if result is None:
            self._retry_after[key] = self.monotonic() + CALENDAR_RETRY_S
            return False
        self._cache[key] = result
        return result

    def _cn_trade_day(self, target: date) -> bool | None:
        conn = None
        try:
            conn = self.connection_factory()
            row = conn.execute(
                "SELECT MAX(is_trade_day) AS is_open FROM core_trade_calendar "
                "WHERE market IN ('SH','SZ') AND trade_date=%s",
                (target.isoformat(),),
            ).fetchone()
            value = dict(row).get("is_open") if row is not None else None
            if value is None:
                log.error("CN calendar has no row for %s; fail closed", target)
                return None
            return int(value) == 1
        except Exception as exc:  # noqa: BLE001 - database failure must fail closed
            log.error("CN calendar lookup failed for %s; fail closed: %s", target, exc)
            return None
        finally:
            if conn is not None:
                conn.close()

    def _hk_trade_day(self, target: date) -> bool | None:
        compact = target.strftime("%Y%m%d")
        try:
            self.limiter.wait()
            _log_limiter_events(self.limiter)
            value = self.fetch_call(
                "hk_tradecal",
                ttl=HK_CALENDAR_TTL_S,
                start_date=compact,
                end_date=compact,
            )
            rows = _frame_to_records(value)
        except Exception as exc:  # noqa: BLE001 - upstream failure must fail closed
            if _is_rate_limit_error(exc):
                event = self.limiter.on_rate_limit(
                    endpoint="hk_tradecal",
                    attempt=0,
                    error=exc,
                    retry_after_s=_retry_after_seconds(exc),
                )
                log.warning("HK calendar rate limited: %s", event)
            else:
                log.error("HK calendar lookup failed for %s: %s", target, exc)
            return None
        for row in rows:
            cal_date = _text(row.get("cal_date") or row.get("trade_date"))
            if cal_date and cal_date.replace("-", "") != compact:
                continue
            try:
                return int(row.get("is_open")) == 1
            except (TypeError, ValueError):
                continue
        log.error("HK calendar has no usable row for %s; fail closed", target)
        return None


def _inside_window(
    current: datetime,
    windows: Sequence[tuple[tuple[int, int], tuple[int, int]]],
) -> bool:
    current_second = (
        current.hour * 60 * 60
        + current.minute * 60
        + current.second
        + current.microsecond / 1_000_000
    )
    return any(
        start_h * 60 * 60 + start_m * 60
        <= current_second
        <= end_h * 60 * 60 + end_m * 60
        for (start_h, start_m), (end_h, end_m) in windows
    )


def is_trading_session(
    kind: str,
    *,
    now: datetime | None = None,
    calendar: TradeDayResolver | Any,
) -> bool:
    adapter = _adapter(kind)
    current = _beijing_datetime(now)
    windows = HK_WINDOWS if adapter.market == "HK" else CN_WINDOWS
    if current.weekday() >= 5 or not _inside_window(current, windows):
        return False
    return bool(calendar.is_trade_day(adapter.market, current.date()))


def run_once(
    kind: str,
    *,
    dry_run: bool = False,
    force: bool = False,
    now: datetime | None = None,
    calendar: TradeDayResolver | Any | None = None,
    fetch_call: FetchCall = tushare_call,
    limiter: GlobalAdaptiveLimiter | Any | None = None,
    connection_factory: ConnectionFactory = get_connection,
    rate_limit_retries: int = DEFAULT_RATE_LIMIT_RETRIES,
) -> dict[str, Any]:
    adapter = _adapter(kind)
    current = _beijing_datetime(now)
    active_limiter = limiter or shared_tushare_limiter(DEFAULT_GLOBAL_RATE_PER_MIN)
    active_calendar = calendar or TradeDayResolver(
        connection_factory=connection_factory,
        fetch_call=fetch_call,
        limiter=active_limiter,
    )
    if not force and not is_trading_session(
        adapter.kind,
        now=current,
        calendar=active_calendar,
    ):
        return {
            "kind": adapter.kind,
            "endpoint": adapter.endpoint,
            "table": adapter.table,
            "status": "skipped_outside_session",
            "row_count": 0,
            "checked_at": current.isoformat(),
        }

    rows = fetch_snapshot(
        adapter.kind,
        fetch_call=fetch_call,
        limiter=active_limiter,
        rate_limit_retries=rate_limit_retries,
    )
    if not rows:
        log.warning(
            "empty snapshot skipped endpoint=%s table=%s alert=empty_snapshot freshness=stale",
            adapter.endpoint,
            adapter.table,
        )
        return {
            "kind": adapter.kind,
            "endpoint": adapter.endpoint,
            "table": adapter.table,
            "status": "skipped_empty",
            "freshness": "stale",
            "row_count": 0,
            "snapshot_id": None,
            "started_at": current.isoformat(),
            "checked_at": _beijing_datetime().isoformat(),
        }

    if not dry_run:
        replace_snapshot(
            adapter.kind,
            rows,
            connection_factory=connection_factory,
        )
    fetched_db = rows[0]["fetched_at"] if rows else _db_datetime(_beijing_datetime())
    return {
        "kind": adapter.kind,
        "endpoint": adapter.endpoint,
        "table": adapter.table,
        "status": "dry_run" if dry_run else "written",
        "freshness": "fresh",
        "row_count": len(rows),
        "snapshot_id": rows[0]["snapshot_id"] if rows else None,
        "started_at": current.isoformat(),
        "fetched_at": _beijing_datetime(fetched_db).isoformat(),
    }


def run_selected(
    kind: str,
    **kwargs: Any,
) -> list[dict[str, Any]]:
    """Run one class or the shared minute group, keeping failures isolated."""
    results: list[dict[str, Any]] = []
    for selected in _selected_kinds(kind):
        try:
            results.append(run_once(selected, **kwargs))
        except Exception as exc:
            adapter = _adapter(selected)
            log.exception("snapshot round failed endpoint=%s", adapter.endpoint)
            results.append(
                {
                    "kind": selected,
                    "endpoint": adapter.endpoint,
                    "table": adapter.table,
                    "status": "error",
                    "error": f"{exc.__class__.__name__}: {exc}",
                }
            )
    return results


def run_loop(
    kind: str,
    *,
    interval_s: float,
    dry_run: bool = False,
    force: bool = False,
    max_rounds: int | None = None,
    rate_limit_retries: int = DEFAULT_RATE_LIMIT_RETRIES,
) -> int:
    if not math.isfinite(interval_s) or interval_s <= 0:
        raise ValueError("interval must be a finite positive number")
    stop = threading.Event()

    def request_stop(signum: int, _frame: Any) -> None:
        log.info("received signal=%s; stopping after current snapshot round", signum)
        stop.set()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)

    limiter = shared_tushare_limiter(DEFAULT_GLOBAL_RATE_PER_MIN)
    calendar = TradeDayResolver(limiter=limiter)
    rounds = 0
    had_error = False
    while not stop.is_set():
        started = time.monotonic()
        results = run_selected(
            kind,
            dry_run=dry_run,
            force=force,
            calendar=calendar,
            limiter=limiter,
            rate_limit_retries=rate_limit_retries,
        )
        print(json.dumps(results, ensure_ascii=False, default=str), flush=True)
        had_error = had_error or any(item["status"] == "error" for item in results)
        rounds += 1
        if max_rounds is not None and rounds >= max_rounds:
            break
        elapsed = time.monotonic() - started
        stop.wait(max(0.0, interval_s - elapsed))
    return 1 if had_error else 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--log-level",
        default=os.environ.get("FIN_DATA_RT_SNAPSHOT_LOG_LEVEL", "INFO"),
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    choices = tuple(ADAPTERS) + ("minute",) + tuple(KIND_ALIASES)

    once = subparsers.add_parser("once", help="run one snapshot round")
    once.add_argument("--kind", required=True, choices=choices)
    once.add_argument("--dry-run", action="store_true", help="fetch/normalize only")
    once.add_argument(
        "--force", action="store_true", help="ignore session/calendar gate"
    )
    once.add_argument(
        "--rate-limit-retries", type=int, default=DEFAULT_RATE_LIMIT_RETRIES
    )

    loop = subparsers.add_parser("loop", help="run a persistent fixed-interval loop")
    loop.add_argument("--kind", required=True, choices=choices)
    loop.add_argument("--interval", required=True, type=float)
    loop.add_argument("--dry-run", action="store_true", help="fetch/normalize only")
    loop.add_argument(
        "--force", action="store_true", help="ignore session/calendar gate"
    )
    loop.add_argument("--max-rounds", type=int, default=None)
    loop.add_argument(
        "--rate-limit-retries", type=int, default=DEFAULT_RATE_LIMIT_RETRIES
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, str(args.log_level).upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    if args.rate_limit_retries < 0:
        parser.error("--rate-limit-retries must be >= 0")
    if not args.dry_run:
        from core.db_config import require_mysql_production

        require_mysql_production("sync.rt_snapshot")

    if args.command == "once":
        results = run_selected(
            args.kind,
            dry_run=args.dry_run,
            force=args.force,
            rate_limit_retries=args.rate_limit_retries,
        )
        print(json.dumps(results, ensure_ascii=False, default=str))
        return 1 if any(item["status"] == "error" for item in results) else 0
    if args.max_rounds is not None and args.max_rounds <= 0:
        parser.error("--max-rounds must be > 0")
    return run_loop(
        args.kind,
        interval_s=args.interval,
        dry_run=args.dry_run,
        force=args.force,
        max_rounds=args.max_rounds,
        rate_limit_retries=args.rate_limit_retries,
    )


if __name__ == "__main__":
    raise SystemExit(main())
