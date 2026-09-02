"""Persistent incremental-watermark helpers.

The SQL intentionally uses SQLite ``ON CONFLICT`` syntax.  The shared
``core.db_connection`` wrapper translates it to MySQL ``ON DUPLICATE KEY``
syntax in production.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any


@dataclass(frozen=True)
class StartResolution:
    """Resolved inclusive start date and the state used to derive it."""

    start_date: str
    basis: str
    last_complete_date: str | None = None


def normalize_date(raw: Any) -> str:
    if isinstance(raw, datetime):
        return raw.date().isoformat()
    if isinstance(raw, date):
        return raw.isoformat()
    text = str(raw or "").strip().replace("-", "")
    if len(text) != 8 or not text.isdigit():
        raise ValueError(f"invalid watermark date: {raw!r}")
    return f"{text[:4]}-{text[4:6]}-{text[6:8]}"


def build_watermark_key(
    dataset: str,
    market: str,
    instrument: str,
    source: str,
) -> str:
    """Build the required dataset×market×instrument×source key."""

    return "::".join(
        (
            dataset.strip().lower(),
            market.strip().upper(),
            instrument.strip().upper(),
            source.strip().lower(),
        )
    )


def read_watermark(
    conn: Any,
    *,
    target: str,
    source: str,
    watermark_key: str,
) -> str | None:
    cur = conn.cursor()
    cur.execute(
        "SELECT watermark_value FROM `watermark` "
        "WHERE target=%s AND source=%s AND watermark_key=%s",
        (target, source, watermark_key),
    )
    row = cur.fetchone()
    if not row:
        return None
    value = row.get("watermark_value") if hasattr(row, "get") else row[0]
    return normalize_date(value)


def global_max_trade_date(conn: Any) -> str | None:
    """Return the legacy global canonical MAX(trade_date) fallback."""

    cur = conn.cursor()
    cur.execute("SELECT MAX(trade_date) AS max_trade_date FROM `market_daily_kline`")
    row = cur.fetchone()
    if not row:
        return None
    value = row.get("max_trade_date") if hasattr(row, "get") else row[0]
    return normalize_date(value) if value is not None else None


def resolve_incremental_start(
    conn: Any,
    *,
    target: str,
    source: str,
    watermark_key: str,
    default_start: str,
    end_date: str,
    log: Callable[[str], None] | None = None,
) -> StartResolution:
    """Resolve an inclusive start, degrading to canonical global MAX.

    A missing watermark table, an unreadable row, or an as-yet-uninitialized
    key never blocks the sync.  The old global MAX(trade_date) behavior is
    retained in each case.  If the stored date is already current, the final
    date is replayed so the upsert remains an idempotent freshness check.
    """

    default_iso = normalize_date(default_start)
    end_iso = normalize_date(end_date)
    last_complete: str | None = None
    basis = "watermark"
    try:
        last_complete = read_watermark(
            conn,
            target=target,
            source=source,
            watermark_key=watermark_key,
        )
    except Exception as exc:  # noqa: BLE001 - graceful compatibility boundary
        basis = "global_max"
        if log:
            log(f"watermark unavailable for {watermark_key}; fallback MAX(trade_date): {exc}")
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001, S110
            pass

    if last_complete is None:
        basis = "global_max"
        last_complete = global_max_trade_date(conn)

    if last_complete is None:
        return StartResolution(default_iso, "default", None)
    if last_complete >= end_iso:
        return StartResolution(end_iso, basis, last_complete)
    next_day = (date.fromisoformat(last_complete) + timedelta(days=1)).isoformat()
    return StartResolution(next_day, basis, last_complete)


def advance_watermark(
    conn: Any,
    *,
    target: str,
    source: str,
    watermark_key: str,
    last_complete_date: str,
) -> None:
    value = normalize_date(last_complete_date)
    conn.cursor().execute(
        "INSERT INTO `watermark` "
        "(target, source, watermark_key, watermark_value) VALUES (%s,%s,%s,%s) "
        "ON CONFLICT(target, source, watermark_key) DO UPDATE SET "
        "watermark_value=excluded.watermark_value, updated_at=CURRENT_TIMESTAMP",
        (target, source, watermark_key, value),
    )
