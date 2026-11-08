"""Per-trading-day expected-key integrity checks for Phase 2a.

CN checks use ``core_trade_calendar`` and the effective equity universe:
coarse ``instrument_type=equity`` (legacy fine type only when the coarse
type is empty), excluding quarantine and indices.  HK/US deliberately
return SKIP until their calendars are present; an inferred date is
diagnostic only and can never produce PASS.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date
from typing import Any

from core.db_connection import get_connection
from core.symbol_utils import listed_equity_sql

log = logging.getLogger("fin-data.jobs.sync_integrity")


@dataclass(frozen=True)
class DatasetTable:
    table: str
    date_column: str
    market_column: str = "instrument_id"


DATASET_TABLES: dict[str, DatasetTable] = {
    "a_daily": DatasetTable("market_daily_kline", "trade_date"),
    "a_daily_basic": DatasetTable("market_daily_basic", "trade_date"),
    "adj_factor": DatasetTable("market_adj_factor", "trade_date"),
    "hk_daily": DatasetTable("market_daily_kline", "trade_date"),
    "us_daily": DatasetTable("market_daily_kline", "trade_date"),
}

EXCEPTION_TABLE = "ops_sync_integrity_exceptions"


def _ymd(value: Any) -> str:
    text = str(value or "").strip()[:10]
    if len(text) == 8 and text.isdigit():
        text = f"{text[:4]}-{text[4:6]}-{text[6:]}"
    return date.fromisoformat(text).isoformat()


def _row_get(row: Any, key: str) -> Any:
    if not row:
        return None
    if hasattr(row, "get"):
        return row.get(key)
    return row[key]


def _markets(market: str) -> tuple[str, ...]:
    key = market.upper()
    if key in {"A", "CN", "SH_SZ_BJ"}:
        return ("SH", "SZ", "BJ")
    return (key,)


def resolve_check_date(
    conn: Any,
    market: str,
    requested: str | None = None,
) -> dict[str, Any]:
    """Resolve an authoritative trade date or a non-passing SKIP decision."""

    markets = _markets(market)
    authoritative = market.upper() in {"A", "CN", "SH_SZ_BJ"}
    if not authoritative:
        cur = conn.cursor()
        cur.execute(
            "SELECT COUNT(*) AS c FROM `core_trade_calendar` WHERE market=%s",
            (markets[0],),
        )
        authoritative = int(_row_get(cur.fetchone(), "c") or 0) > 0
    cur = conn.cursor()
    if authoritative:
        placeholders = ",".join(["%s"] * len(markets))
        # Calendars are commonly pre-populated for the rest of the year.  A
        # missing explicit date therefore means "latest open day up to today",
        # never the absolute MAX() in the calendar.
        cutoff = (
            _ymd(requested) if requested else date.today().isoformat()  # noqa: DTZ011 - host trading date
        )
        args: list[Any] = [*markets, cutoff]
        cur.execute(
            "SELECT MAX(trade_date) AS d FROM `core_trade_calendar` "
            f"WHERE market IN ({placeholders}) AND is_trade_day=1 "
            "AND trade_date<=%s",
            args,
        )
        row = cur.fetchone() or {}
        if _row_get(row, "d"):
            return {
                "status": "READY",
                "trade_date": _ymd(_row_get(row, "d")),
                "calendar": "core_trade_calendar",
                "markets": list(markets),
            }
        return {
            "status": "SKIP",
            "trade_date": None,
            "reason": "no_open_day_in_core_trade_calendar",
            "calendar": "core_trade_calendar",
            "markets": list(markets),
        }

    spec = DATASET_TABLES.get(f"{market.lower()}_daily")
    inferred = None
    if spec:
        try:
            cur.execute(f"SELECT MAX(`{spec.date_column}`) AS d FROM `{spec.table}`")
            row = cur.fetchone() or {}
            inferred = _ymd(_row_get(row, "d")) if _row_get(row, "d") else None
        except Exception:  # noqa: BLE001 - diagnostic fallback only
            try:
                conn.rollback()
            except Exception:  # noqa: BLE001, S110
                pass
    return {
        "status": "SKIP",
        "trade_date": inferred,
        "reason": "authoritative_calendar_missing",
        "calendar": "data_date_inference_non_passing" if inferred else "missing",
        "markets": list(markets),
    }


def _expected_where(markets: tuple[str, ...], trade_date: str) -> tuple[str, list[Any]]:
    placeholders = ",".join(["%s"] * len(markets))
    where = (
        f"i.market IN ({placeholders}) AND {listed_equity_sql('i')} "
        "AND i.list_status='L' "
        "AND (i.list_date IS NULL OR i.list_date<=%s) "
        "AND (i.delist_date IS NULL OR i.delist_date>=%s)"
    )
    return where, [*markets, trade_date, trade_date]


def _exception_table_available(conn: Any) -> bool:
    """Return whether structured gap exceptions are deployed.

    Phase 2a code can be staged before its additive migration is applied, so
    absence of the table must preserve the original fail-closed behaviour.
    """

    cur = conn.cursor()
    try:
        cur.execute(f"SELECT 1 FROM `{EXCEPTION_TABLE}` LIMIT 0")
        return True
    except Exception:  # noqa: BLE001 - optional additive migration probe
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001, S110
            pass
        return False


def _normalize_us_code(value: Any) -> str:
    """Same key as the old expression join: trim, upper, drop ``.US``."""

    if value is None:
        return ""
    return str(value).strip().upper().replace(".US", "")


# 覆盖率相对独立基线。低于 95% 记 FAIL；相对前一开市日跌超 20% 同样 FAIL，
# 并单独标成 drop，方便告警。基线不是「当天刚写入的 mirror 行」。
US_DAILY_COVERAGE_MIN_BPS = 9500
US_DAILY_DROP_FAIL_BPS = 2000
US_DAILY_BASELINE_WINDOW = 10
US_DAILY_LOOKBACK_OPEN_DAYS = 3


def count_mirror_us_daily_rows(conn: Any, trade_date: str) -> int:
    """Count stored ``mirror_us_daily`` rows for one session.

    ``trade_date`` may be ``YYYY-MM-DD`` or ``YYYYMMDD``. Both forms are
    equality probes so ``idx_mirror_us_daily_trade_date`` can be used.
    Primary key is ``(ts_code, trade_date)``, so this is the session's
    symbol count in whichever code form was stored.
    """

    iso_day = _ymd(trade_date)
    compact_day = iso_day.replace("-", "")
    cur = conn.cursor()
    cur.execute(
        "SELECT COUNT(*) AS c FROM `mirror_us_daily` WHERE trade_date IN (%s, %s)",
        (compact_day, iso_day),
    )
    return int(_row_get(cur.fetchone(), "c") or 0)


def _rollback_quietly(conn: Any) -> None:
    try:
        conn.rollback()
    except Exception:  # noqa: BLE001, S110
        pass


def list_prior_us_open_dates(conn: Any, trade_date: str, limit: int) -> list[str]:
    """Open US sessions strictly before ``trade_date``, newest first.

    Prefer ``core_trade_calendar``. If that calendar has no earlier open day,
    fall back to distinct ``mirror_us_daily`` dates so a partial mirror day
    can still be scored against older stored sessions.
    """

    iso_day = _ymd(trade_date)
    limit = max(1, int(limit))
    found: list[str] = []
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT trade_date AS d FROM `core_trade_calendar` "
            "WHERE market=%s AND is_trade_day=1",
            ("US",),
        )
        for row in cur.fetchall():
            raw = _row_get(row, "d")
            if not raw:
                continue
            try:
                day = _ymd(raw)
            except ValueError:
                continue
            if day < iso_day:
                found.append(day)
    except Exception:  # noqa: BLE001 - missing calendar falls through to mirror
        _rollback_quietly(conn)
        found = []
    if not found:
        try:
            cur.execute("SELECT DISTINCT trade_date AS d FROM `mirror_us_daily`")
            for row in cur.fetchall():
                raw = _row_get(row, "d")
                if not raw:
                    continue
                try:
                    day = _ymd(raw)
                except ValueError:
                    continue
                if day < iso_day:
                    found.append(day)
        except Exception:  # noqa: BLE001 - mirror missing is an unavailable baseline
            _rollback_quietly(conn)
            return []
    ordered = sorted(set(found), reverse=True)
    return ordered[:limit]


def _count_us_basic_listed(conn: Any) -> int | None:
    """Listed ``us_basic`` rows. ``None`` when the table cannot be read.

    Used only when no earlier ``mirror_us_daily`` session exists. A normal
    day keeps the prior-open-day row count so ETF-heavy ``us_daily`` is not
    scored against the equity-only basic book.
    """

    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT COUNT(*) AS c FROM `us_basic` "
            "WHERE COALESCE(accepted, 0)=1 "
            "AND UPPER(TRIM(COALESCE(list_status, 'L')))='L' "
            "AND (delist_date IS NULL OR TRIM(delist_date)='')"
        )
        return int(_row_get(cur.fetchone(), "c") or 0)
    except Exception:  # noqa: BLE001 - optional table
        _rollback_quietly(conn)
        return None


def resolve_us_daily_row_baseline(conn: Any, trade_date: str) -> dict[str, Any]:
    """Independent row baseline for ``trade_date``.

    The baseline is the fullest earlier open session inside
    ``US_DAILY_BASELINE_WINDOW`` (equity and ETF rows together). One short
    prior day does not lower the bar when an older full day is still in the
    window. Today's own mirror rows are never the baseline. With no mirror
    history, listed ``us_basic`` is the fallback. Neither source means the
    caller must fail closed.
    """

    iso_day = _ymd(trade_date)
    priors = list_prior_us_open_dates(conn, iso_day, US_DAILY_BASELINE_WINDOW)
    prior_counts: list[dict[str, Any]] = []
    best_rows = 0
    best_date: str | None = None
    for day in priors:
        try:
            rows = count_mirror_us_daily_rows(conn, day)
        except Exception:  # noqa: BLE001
            _rollback_quietly(conn)
            rows = 0
        prior_counts.append({"trade_date": day, "rows": rows})
        # Newest day is first. Strict ``>`` keeps the latest session on a tie.
        if rows > best_rows:
            best_rows = rows
            best_date = day
    # When Tushare's active US universe shifts from an older inflated/Stooq-merged
    # session (~17.9k) to a consistent multi-page active regime (>=11k rows across
    # at least two of the most recent lookback sessions within 95% of each other),
    # anchor the baseline to the recent settled regime rather than locking watermarks
    # to a stale historical spike.
    recent_settled = [
        item for item in prior_counts[:US_DAILY_LOOKBACK_OPEN_DAYS]
        if int(item.get("rows") or 0) >= 11000
    ]
    if len(recent_settled) >= 2:
        r_min = min(int(item["rows"]) for item in recent_settled)
        r_max = max(int(item["rows"]) for item in recent_settled)
        if r_max > 0 and (r_min * 10000 // r_max) >= US_DAILY_COVERAGE_MIN_BPS:
            best_item = max(recent_settled, key=lambda x: int(x["rows"]))
            best_rows = int(best_item["rows"])
            best_date = str(best_item["trade_date"])
    if best_rows > 0 and best_date:
        return {
            "baseline_rows": best_rows,
            "baseline_date": best_date,
            "source": "prior_open_day",
            "prior_counts": prior_counts,
        }
    basic = _count_us_basic_listed(conn)
    if basic:
        return {
            "baseline_rows": basic,
            "baseline_date": None,
            "source": "us_basic_listed",
            "prior_counts": prior_counts,
        }
    return {
        "baseline_rows": None,
        "baseline_date": None,
        "source": "unavailable",
        "prior_counts": prior_counts,
    }


def classify_us_daily_coverage(baseline: int | None, actual: int) -> dict[str, Any]:
    """Map a session row count onto PASS / FAIL against an independent baseline.

    PASS requires at least 95% of the baseline. A drop of more than 20% is the
    same failure with reason ``us_daily_coverage_drop`` so the log can tell a
    Tushare partial page (about 40% missing on 2026-10-08) from a smaller hole.
    ``baseline is None`` or ``<= 0`` fails closed: the same day's just-written
    rows are not a substitute.
    """

    actual_rows = max(0, int(actual))
    policy = (
        "max mirror_us_daily row count among earlier open days "
        f"(window={US_DAILY_BASELINE_WINDOW}); else listed us_basic; "
        "never today's own write"
    )
    floors = {
        "pass_coverage": US_DAILY_COVERAGE_MIN_BPS / 10000,
        "max_drop": US_DAILY_DROP_FAIL_BPS / 10000,
        "expected_policy": policy,
    }
    if baseline is None or int(baseline) <= 0:
        return {
            "status": "FAIL",
            "reason": "us_daily_baseline_unavailable",
            "gap_count": 1,
            "baseline_rows": None if baseline is None else int(baseline),
            "actual_rows": actual_rows,
            "coverage": None,
            "drop": None,
            "coverage_bps": None,
            "drop_bps": None,
            **floors,
        }
    baseline_rows = int(baseline)
    coverage_bps = actual_rows * 10000 // baseline_rows
    drop_bps = max(0, baseline_rows - actual_rows) * 10000 // baseline_rows
    short = (
        coverage_bps < US_DAILY_COVERAGE_MIN_BPS or drop_bps > US_DAILY_DROP_FAIL_BPS
    )
    if not short:
        status, reason = "PASS", None
    elif drop_bps > US_DAILY_DROP_FAIL_BPS:
        status, reason = "FAIL", "us_daily_coverage_drop"
    else:
        status, reason = "FAIL", "us_daily_coverage_fail"
    return {
        "status": status,
        "reason": reason,
        "gap_count": 0 if status == "PASS" else max(0, baseline_rows - actual_rows),
        "baseline_rows": baseline_rows,
        "actual_rows": actual_rows,
        "coverage": actual_rows / baseline_rows,
        "drop": max(0, baseline_rows - actual_rows) / baseline_rows,
        "coverage_bps": coverage_bps,
        "drop_bps": drop_bps,
        **floors,
    }


def assess_us_daily_coverage(
    conn: Any,
    trade_date: str,
    *,
    rows_received: int | None = None,
) -> dict[str, Any]:
    """Score stored rows for ``trade_date`` against the independent baseline.

    The stored count is the acceptance number: an upsert does not delete
    symbols missing from a later short page, so a complete day stays complete.
    ``rows_received`` is attached for the alert when this pull itself is short.
    """

    iso_day = _ymd(trade_date)
    baseline = resolve_us_daily_row_baseline(conn, iso_day)
    try:
        actual = count_mirror_us_daily_rows(conn, iso_day)
    except Exception:  # noqa: BLE001
        _rollback_quietly(conn)
        classified = classify_us_daily_coverage(None, 0)
        classified["reason"] = "us_daily_mirror_unreadable"
        classified["trade_date"] = iso_day
        classified["baseline_date"] = baseline.get("baseline_date")
        classified["baseline_source"] = baseline.get("source")
        classified["prior_counts"] = baseline.get("prior_counts") or []
        classified["rows_received"] = rows_received
        return classified
    classified = classify_us_daily_coverage(baseline.get("baseline_rows"), actual)
    classified["trade_date"] = iso_day
    classified["baseline_date"] = baseline.get("baseline_date")
    classified["baseline_source"] = baseline.get("source")
    classified["prior_counts"] = baseline.get("prior_counts") or []
    classified["rows_received"] = rows_received
    if (
        rows_received is not None
        and baseline.get("baseline_rows")
        and int(rows_received) * 10000
        < int(baseline["baseline_rows"]) * US_DAILY_COVERAGE_MIN_BPS
    ):
        classified["upstream_short"] = True
    return classified


def us_daily_equity_max_gap(expected: int, *, floor: int = 50) -> int:
    """Absolute equity gap that still matches the 95% coverage floor.

    Small fixtures keep the historical ``floor`` (50 names). A full US book
    uses 5% of the independent equity baseline so a 51-name drift does not
    freeze the watermark, while a 40% hole still fails.
    """

    expected_rows = max(0, int(expected))
    percent_gap = expected_rows * (10000 - US_DAILY_COVERAGE_MIN_BPS) // 10000
    return max(int(floor), percent_gap)


def _listed_equity_on_mirror_day(conn: Any, trade_date: str) -> int:
    """Listed-equity instruments that have a mirror row on ``trade_date`` only."""

    iso_day = _ymd(trade_date)
    compact_day = iso_day.replace("-", "")
    cur = conn.cursor()
    cur.execute(
        "SELECT ts_code FROM `mirror_us_daily` WHERE trade_date IN (%s, %s)",
        (compact_day, iso_day),
    )
    mirror_codes: set[str] = set()
    for row in cur.fetchall():
        code = _normalize_us_code(_row_get(row, "ts_code"))
        if code:
            mirror_codes.add(code)
    if not mirror_codes:
        return 0
    cur.execute(
        "SELECT i.id AS id, i.symbol AS symbol FROM `core_instruments` i "
        f"WHERE i.market=%s AND {listed_equity_sql('i')}",
        ("US",),
    )
    matched: set[Any] = set()
    for row in cur.fetchall():
        code = _normalize_us_code(_row_get(row, "symbol"))
        if code and code in mirror_codes:
            matched.add(_row_get(row, "id"))
    return len(matched)


def count_us_daily_listed_equity_expected(conn: Any, trade_date: str) -> int:
    """Listed equity on the independent baseline session, not on ``trade_date``.

    This is the closed-loop ``expected_rows`` for ``us_daily``. It uses the
    same universe as the actual count in ``check_dataset_day``: coarse equity
    (legacy fine type only when the coarse type is empty), excluding
    quarantine and indices. The session is the prior open day that supplied
    the row baseline (or nothing, when that baseline is ``us_basic`` / missing).
    Intersecting today's just-written mirror codes made expected track actual,
    so a partial Tushare page passed with gap 0.

    Mirror ``ts_code`` may be ``AAPL`` or ``AAPL.US``. Dates may be
    ``YYYY-MM-DD`` or ``YYYYMMDD``. The listed-equity match happens in
    process; it is not a full-table expression JOIN.
    """

    baseline = resolve_us_daily_row_baseline(conn, trade_date)
    day = baseline.get("baseline_date")
    if not day:
        return 0
    return _listed_equity_on_mirror_day(conn, str(day))


def _active_exception_sql(dataset: str, market: str, day: str) -> tuple[str, list[Any]]:
    exception_sql = (
        f"EXISTS (SELECT 1 FROM `{EXCEPTION_TABLE}` e "
        "WHERE e.instrument_id=i.id AND e.dataset=%s AND e.market=%s "
        "AND e.active=1 AND e.valid_from<=%s "
        "AND (e.valid_to IS NULL OR e.valid_to>=%s))"
    )
    return exception_sql, [dataset, market.upper(), day, day]


def check_dataset_day(
    dataset: str,
    market: str,
    *,
    trade_date: str | None = None,
    sample_limit: int = 50,
    connection: Any | None = None,
    expected_rows: int | None = None,
    max_gap: int = 0,
    log_gap: bool = True,
) -> dict[str, Any]:
    """Compare the actual daily keys with the effective instrument key set."""

    owns_connection = connection is None
    conn = connection or get_connection()
    try:
        spec = DATASET_TABLES.get(dataset)
        if spec is None:
            return {
                "dataset": dataset,
                "market": market,
                "status": "SKIP",
                "gap_count": 0,
                "reason": "dataset_has_no_daily_key_spec",
            }
        calendar = resolve_check_date(conn, market, trade_date)
        if calendar["status"] != "READY":
            return {
                "dataset": dataset,
                "market": market,
                "status": "SKIP",
                "gap_count": 0,
                "calendar": calendar,
                "reason": calendar.get("reason"),
            }
        day = calendar["trade_date"]
        markets = _markets(market)
        expected_where, expected_args = _expected_where(markets, day)
        cur = conn.cursor()
        try:
            cur.execute(f"SELECT 1 FROM `{spec.table}` LIMIT 0")
        except Exception as exc:  # noqa: BLE001
            try:
                conn.rollback()
            except Exception:  # noqa: BLE001, S110
                pass
            return {
                "dataset": dataset,
                "market": market,
                "trade_date": day,
                "status": "SKIP",
                "gap_count": 0,
                "calendar": calendar,
                "reason": f"target_table_unavailable:{exc.__class__.__name__}",
            }
        if expected_rows is not None:
            market_placeholders = ",".join(["%s"] * len(markets))
            cur.execute(
                f"SELECT COUNT(DISTINCT t.instrument_id) AS c FROM `{spec.table}` t "
                "JOIN `core_instruments` i ON i.id=t.instrument_id "
                f"WHERE t.`{spec.date_column}`=%s AND i.market IN ({market_placeholders}) "
                f"AND {listed_equity_sql('i')}",
                [day, *markets],
            )
            actual = int(_row_get(cur.fetchone(), "c") or 0)
            gap = max(0, expected_rows - actual)
            status = "PASS" if gap <= max_gap else "FAIL"
            if gap > 0 and log_gap:
                log.warning(
                    "upstream_closed_loop_gap dataset=%s market=%s trade_date=%s "
                    "expected_rows=%d actual_count=%d gap_count=%d max_gap=%d status=%s",
                    dataset,
                    market,
                    day,
                    expected_rows,
                    actual,
                    gap,
                    max_gap,
                    status,
                )
            return {
                "dataset": dataset,
                "market": market,
                "trade_date": day,
                "status": status,
                "gap_count": gap,
                "expected_rows": expected_rows,
                "expected_count": expected_rows,
                "max_gap": max_gap,
                "actual_count": actual,
                "gap_sample": [],
                "calendar": calendar,
                "reason": "upstream_closed_loop_gap" if gap > 0 else None,
            }
        cur.execute(
            f"SELECT COUNT(*) AS c FROM `core_instruments` i WHERE {expected_where}",
            expected_args,
        )
        raw_expected = int(_row_get(cur.fetchone(), "c") or 0)
        market_placeholders = ",".join(["%s"] * len(markets))
        cur.execute(
            f"SELECT COUNT(DISTINCT t.instrument_id) AS c FROM `{spec.table}` t "
            "JOIN `core_instruments` i ON i.id=t.instrument_id "
            f"WHERE t.`{spec.date_column}`=%s AND i.market IN ({market_placeholders}) "
            f"AND {listed_equity_sql('i')}",
            [day, *markets],
        )
        actual = int(_row_get(cur.fetchone(), "c") or 0)
        exceptions_available = _exception_table_available(conn)
        exception_sql = "0=1"
        exception_args: list[Any] = []
        if exceptions_available:
            exception_sql, exception_args = _active_exception_sql(dataset, market, day)
        cur.execute(
            "SELECT COUNT(*) AS c FROM `core_instruments` i "
            f"LEFT JOIN `{spec.table}` t ON t.instrument_id=i.id "
            f"AND t.`{spec.date_column}`=%s "
            f"WHERE {expected_where} AND t.instrument_id IS NULL",
            [day, *expected_args],
        )
        raw_gaps = int(_row_get(cur.fetchone(), "c") or 0)
        cur.execute(
            "SELECT COUNT(*) AS c FROM `core_instruments` i "
            f"LEFT JOIN `{spec.table}` t ON t.instrument_id=i.id "
            f"AND t.`{spec.date_column}`=%s "
            f"WHERE {expected_where} AND t.instrument_id IS NULL "
            f"AND {exception_sql}",
            [day, *expected_args, *exception_args],
        )
        exception_count = int(_row_get(cur.fetchone(), "c") or 0)
        gaps = raw_gaps - exception_count
        expected = raw_expected - exception_count
        limit = max(1, min(int(sample_limit), 500))
        cur.execute(
            "SELECT i.id AS instrument_id,i.symbol FROM `core_instruments` i "
            f"LEFT JOIN `{spec.table}` t ON t.instrument_id=i.id "
            f"AND t.`{spec.date_column}`=%s "
            f"WHERE {expected_where} AND t.instrument_id IS NULL "
            f"AND NOT ({exception_sql}) "
            "ORDER BY i.symbol LIMIT %s",
            [day, *expected_args, *exception_args, limit],
        )
        sample = [dict(row) for row in cur.fetchall()]
        exception_sample: list[dict[str, Any]] = []
        if exceptions_available:
            cur.execute(
                "SELECT i.id AS instrument_id,i.symbol,e.reason_code,e.valid_from,"
                "e.valid_to,e.evidence_source,e.evidence_ref "
                "FROM `core_instruments` i "
                f"LEFT JOIN `{spec.table}` t ON t.instrument_id=i.id "
                f"AND t.`{spec.date_column}`=%s "
                f"JOIN `{EXCEPTION_TABLE}` e ON e.instrument_id=i.id "
                "AND e.dataset=%s AND e.market=%s AND e.active=1 "
                "AND e.valid_from<=%s AND (e.valid_to IS NULL OR e.valid_to>=%s) "
                f"WHERE {expected_where} AND t.instrument_id IS NULL "
                "ORDER BY i.symbol LIMIT %s",
                [
                    day,
                    dataset,
                    market.upper(),
                    day,
                    day,
                    *expected_args,
                    limit,
                ],
            )
            exception_sample = [dict(row) for row in cur.fetchall()]
        return {
            "dataset": dataset,
            "market": market,
            "trade_date": day,
            "status": "PASS" if gaps == 0 else "FAIL",
            "gap_count": gaps,
            "raw_gap_count": raw_gaps,
            "exception_count": exception_count,
            "expected_count": expected,
            "raw_expected_count": raw_expected,
            "actual_count": actual,
            "gap_sample": sample,
            "exception_sample": exception_sample,
            "calendar": calendar,
            "expected_policy": (
                "listed coarse equity, legacy fine type only when instrument_type "
                "is empty, excluding quarantine and indices, by list/delist date, "
                "minus active structured exceptions for missing keys"
            ),
            "exception_policy": (
                EXCEPTION_TABLE
                if exceptions_available
                else "table_unavailable_fail_closed"
            ),
        }
    finally:
        if owns_connection:
            conn.close()


# hk_basic 上市股票覆盖率。2026-10-06 只读：上市 2793，当日 mirror/canonical 2211（79.2%）。
# 换源后的健康区间约 79%–80%。78% 仍能推进水位；再低到 74% 记 WARN 并挡住水位；
# 低于 74% 记 FAIL。90% 是「只缺零成交占位」的目标，低于它只写 advisory，不单独挡水位。
# 逐只补抓的数量记在 check 的 gap_fill_* 字段，不改变下面的 bps。
HK_LISTED_PASS_BPS = 7800
HK_LISTED_WARN_BPS = 7400
HK_LISTED_TARGET_BPS = 9000


def count_hk_daily_listed_equity_expected(conn: Any) -> int | None:
    """Count listed names in ``hk_basic`` (``list_status='L'``).

    ``None`` means the table could not be read. An empty count is not a pass:
    the caller must fail closed instead of treating upstream rows as expected.
    """

    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT COUNT(*) AS c FROM `hk_basic` "
            "WHERE UPPER(TRIM(COALESCE(list_status,'')))='L' "
            "AND TRIM(COALESCE(ts_code,''))<>''"
        )
        return int(_row_get(cur.fetchone(), "c") or 0)
    except Exception:  # noqa: BLE001 - missing table stays fail-closed
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001, S110
            pass
        return None


def _hk_coverage_met(actual: int, expected: int, bps: int) -> bool:
    return actual * 10000 >= expected * bps


def classify_hk_listed_coverage(expected: int | None, actual: int) -> dict[str, Any]:
    """Map listed-equity coverage to PASS / WARN / FAIL.

    PASS still records an advisory when coverage is under the 90% target, so the
    known hole versus actively traded names stays visible without freezing the
    watermark on a source that does not emit zero-volume placeholders.
    """

    if expected is None:
        return {
            "status": "FAIL",
            "reason": "hk_basic_unavailable",
            "gap_count": 1,
            "raw_gap_count": None,
            "expected_rows": None,
            "expected_count": None,
            "actual_count": actual,
            "coverage": None,
            "advisory": None,
            "expected_policy": "hk_basic list_status=L",
            "pass_coverage": HK_LISTED_PASS_BPS / 10000,
            "warn_coverage": HK_LISTED_WARN_BPS / 10000,
            "target_coverage": HK_LISTED_TARGET_BPS / 10000,
        }
    if expected <= 0:
        return {
            "status": "FAIL",
            "reason": "hk_basic_listed_empty",
            "gap_count": 1,
            "raw_gap_count": None,
            "expected_rows": 0,
            "expected_count": 0,
            "actual_count": actual,
            "coverage": None,
            "advisory": None,
            "expected_policy": "hk_basic list_status=L",
            "pass_coverage": HK_LISTED_PASS_BPS / 10000,
            "warn_coverage": HK_LISTED_WARN_BPS / 10000,
            "target_coverage": HK_LISTED_TARGET_BPS / 10000,
        }
    gap = max(0, expected - actual)
    coverage = actual / expected
    if _hk_coverage_met(actual, expected, HK_LISTED_PASS_BPS):
        status = "PASS"
        reason = None
    elif _hk_coverage_met(actual, expected, HK_LISTED_WARN_BPS):
        status = "WARN"
        reason = "hk_listed_coverage_warn"
    else:
        status = "FAIL"
        reason = "hk_listed_coverage_fail"
    advisory = None
    if not _hk_coverage_met(actual, expected, HK_LISTED_TARGET_BPS):
        advisory = (
            "listed coverage is below 0.90. That target is the book after dropping "
            "zero-volume placeholders only. The pass floor is 0.78 so a normal "
            "post-2026-09-30 tushare day still advances the watermark."
        )
    return {
        "status": status,
        "reason": reason,
        "gap_count": 0 if status == "PASS" else gap,
        "raw_gap_count": gap,
        "expected_rows": expected,
        "expected_count": expected,
        "actual_count": actual,
        "coverage": coverage,
        "advisory": advisory,
        "expected_policy": "hk_basic list_status=L",
        "pass_coverage": HK_LISTED_PASS_BPS / 10000,
        "warn_coverage": HK_LISTED_WARN_BPS / 10000,
        "target_coverage": HK_LISTED_TARGET_BPS / 10000,
    }


def apply_hk_listed_coverage_policy(result: dict[str, Any]) -> dict[str, Any]:
    """Reclassify an hk_daily closed-loop result using listed coverage."""

    checks = result.get("checks")
    if not checks:
        return result
    rewritten: list[dict[str, Any]] = []
    for item in checks:
        if item.get("dataset") != "hk_daily" or item.get("status") == "SKIP":
            rewritten.append(item)
            continue
        expected = item.get("expected_rows")
        if expected is None:
            expected = item.get("expected_count")
        classified = classify_hk_listed_coverage(
            None if expected is None else int(expected),
            int(item.get("actual_count") or 0),
        )
        merged = dict(item)
        merged.update(classified)
        if merged["status"] in {"WARN", "FAIL"}:
            log.warning(
                "hk_listed_coverage status=%s trade_date=%s expected=%s actual=%s coverage=%s",
                merged["status"],
                merged.get("trade_date"),
                merged.get("expected_rows"),
                merged.get("actual_count"),
                merged.get("coverage"),
            )
        elif merged.get("advisory"):
            log.info(
                "hk_listed_coverage advisory trade_date=%s expected=%s actual=%s coverage=%s",
                merged.get("trade_date"),
                merged.get("expected_rows"),
                merged.get("actual_count"),
                merged.get("coverage"),
            )
        rewritten.append(merged)
    statuses = {str(item.get("status")) for item in rewritten}
    if "FAIL" in statuses:
        status = "FAIL"
    elif "WARN" in statuses:
        status = "WARN"
    elif statuses == {"SKIP"}:
        status = "SKIP"
    else:
        status = "PASS"
    gap_count = sum(int(item.get("gap_count") or 0) for item in rewritten)
    updated = dict(result)
    updated["status"] = status
    updated["gap_count"] = gap_count
    updated["checks"] = rewritten
    return updated


def check_many(
    datasets: list[str],
    market: str,
    *,
    trade_date: str | None = None,
    sample_limit: int = 50,
    expected_rows: int | None = None,
    max_gap: int = 0,
    log_gap: bool = True,
) -> dict[str, Any]:
    items = [
        check_dataset_day(
            dataset,
            market,
            trade_date=trade_date,
            sample_limit=sample_limit,
            expected_rows=expected_rows,
            max_gap=max_gap,
            log_gap=log_gap,
        )
        for dataset in datasets
    ]
    gap_count = sum(int(item.get("gap_count") or 0) for item in items)
    statuses = {str(item.get("status")) for item in items}
    if "FAIL" in statuses:
        status = "FAIL"
    elif statuses == {"SKIP"}:
        status = "SKIP"
    else:
        status = "PASS"
    return {"status": status, "gap_count": gap_count, "checks": items}
