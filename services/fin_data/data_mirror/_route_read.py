"""Per-route A-share read cutover. Default stays on the mirror/shadow path.

ADR 0006 Phase 3 wants each quote API to leave ``FIN_DATA_READ_SOURCE`` at
``shadow`` and use its own switch. This module wires only
``GET /api/v1/tushare/stock/quote/daily``. The daily-basic, adj-factor, and
red-K fill names are reserved so operators can see them, and those callers
do not read the variables yet.

``FIN_DATA_A_SHARE_QUOTE_DAILY_READ``:

* unset, empty, ``mirror``, ``shadow``, ``off``: existing ``get_or_fetch``
  (mirror rows, shadow probe, mirror gap-fill). This is the default.
* ``market``: read the ``a_daily`` canonical projection
  (``market_daily_kline``) for the same window. Do not call ``get_or_fetch``
  and do not upsert mirror or the market tables.
* anything else, including ``canonical``: fail closed. ``canonical`` is
  reserved for the process-wide ``FIN_DATA_READ_SOURCE`` switch and must not
  be reused here.

Market mode is fail-closed when the latest trade date in the aligned window
is missing from the projection, or a comparable column on that date differs.
Older missing keys and ``canonical_only`` rows (holes in the old mirror) do
not 503. The request returns an error payload and does not fall through to
Tushare. Both sides empty is not incomplete: there is no mirror key to miss,
so the response is an empty list and nothing is fetched or written.

The flag is read from the process environment on each request. It does not
consult ``FIN_DATA_READ_SOURCE``.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any, Literal

from ._cache import _normalize_window, get_or_fetch_daily
from ._read_source import (
    _safe_write_audit,
    compare_rows,
    query_canonical_rows,
    query_mirror_rows,
)
from ._schema import TABLE_DATE_COL

log = logging.getLogger("fin-data.route-read")

QUOTE_DAILY_ENV = "FIN_DATA_A_SHARE_QUOTE_DAILY_READ"
QUOTE_DAILY_SOURCE = "a_daily"
QUOTE_DAILY_PATH = "routes.stock.quote.daily"

MIRROR_FLAG_VALUES = frozenset({"", "mirror", "shadow", "off"})
MARKET_FLAG_VALUES = frozenset({"market"})

# Names reserved for the next Phase 3 readers. Nothing in the request or
# crawl path consults them. Setting one does not change behavior.
RESERVED_ROUTE_FLAGS: dict[str, dict[str, str]] = {
    "stock_daily_basic": {
        "env": "FIN_DATA_A_SHARE_DAILY_BASIC_READ",
        "source": "a_daily_basic",
        "path": "routes.stock.daily_basic",
        "wire": "routes/tushare_stock_aux_routes.py stock_daily_basic",
    },
    "stock_quote_adj_factor": {
        "env": "FIN_DATA_A_SHARE_ADJ_FACTOR_READ",
        "source": "adj_factor",
        "path": "routes.stock.quote.adj_factor",
        "wire": "routes/tushare_stock_routes.py stock_quote_adj_factor",
    },
    "red_k_fill": {
        "env": "FIN_DATA_A_SHARE_RED_K_FILL_READ",
        "source": "a_daily",
        "path": "crawl.kline_stats.history",
        "wire": "crawl/crawl_kline_stats.py _fetch_mirror_daily",
    },
}


class RouteReadFlagError(Exception):
    def __init__(self, env_name: str, raw: str):
        self.env_name = env_name
        self.raw = raw
        super().__init__(f"invalid {env_name}={raw!r}")


class MarketReadError(Exception):
    """Market mode could not be served. Callers must not fall through."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


class MarketReadIncomplete(MarketReadError):
    def __init__(self, reason: str, metrics: dict[str, Any]):
        self.metrics = metrics
        super().__init__(reason)


@dataclass(frozen=True)
class RoutedRead:
    action: Literal["skip", "ok", "fail"]
    payload: dict[str, Any] | None = None
    status: int = 200


def classify_flag(raw: str | None) -> str:
    """Return ``mirror``, ``market``, or ``invalid``.

    ``None`` is mirror. This does not read ``FIN_DATA_READ_SOURCE``.
    """
    if raw is None:
        return "mirror"
    value = raw.strip().lower()
    if value in MIRROR_FLAG_VALUES:
        return "mirror"
    if value in MARKET_FLAG_VALUES:
        return "market"
    return "invalid"


def quote_daily_flag_mode() -> str:
    """Resolve the wired quote/daily flag. Invalid values raise."""
    raw = os.environ.get(QUOTE_DAILY_ENV)
    mode = classify_flag(raw)
    if mode == "invalid":
        raise RouteReadFlagError(QUOTE_DAILY_ENV, (raw or "")[:64])
    return mode


def describe_route_reads() -> dict[str, Any]:
    """Operator view. Reserved flags stay ``wired: false`` even if set."""
    raw = os.environ.get(QUOTE_DAILY_ENV)
    wired = {
        "env": QUOTE_DAILY_ENV,
        "wired": True,
        "raw": raw,
        "mode": classify_flag(raw),
        "source": QUOTE_DAILY_SOURCE,
        "projection": "market_daily_kline",
        "path": QUOTE_DAILY_PATH,
    }
    reserved = {
        key: {
            "env": spec["env"],
            "wired": False,
            "raw": os.environ.get(spec["env"]),
            "effect": "ignored",
            "source": spec["source"],
            "path": spec["path"],
            "wire": spec["wire"],
        }
        for key, spec in RESERVED_ROUTE_FLAGS.items()
    }
    return {"stock_quote_daily": wired, **reserved}


def _eligible(ts_code: str | None, trade_date: str | None) -> bool:
    return bool(ts_code) and "," not in ts_code and trade_date is None


def _audit(status: str, ts_code: str, start: str, end: str, metrics: dict[str, Any], error: str | None = None) -> None:
    _safe_write_audit(
        source=QUOTE_DAILY_SOURCE,
        path=QUOTE_DAILY_PATH,
        mode="market",
        ts_code=ts_code,
        start_date=start,
        end_date=end,
        status=status,
        metrics=metrics,
        duration_ms=0,
        error=error,
    )


def read_market_quote_daily(
    ts_code: str,
    start_date: str | None,
    end_date: str | None,
    limit: int | None,
) -> list[dict[str, Any]]:
    """Return projection rows, or raise when the window is not provably complete."""
    date_col = TABLE_DATE_COL[QUOTE_DAILY_SOURCE]
    start, end = _normalize_window(start_date, end_date, limit, date_col=date_col)
    try:
        market_rows = query_canonical_rows(
            QUOTE_DAILY_SOURCE,
            ts_code=ts_code,
            start_date=start,
            end_date=end,
            limit=None,
            descending=True,
        )
        mirror_rows = query_mirror_rows(
            QUOTE_DAILY_SOURCE,
            ts_code=ts_code,
            start_date=start,
            end_date=end,
            limit=None,
            descending=True,
        )
    except Exception as ex:  # noqa: BLE001
        log.warning(
            "quote/daily market read failed ts_code=%s window=[%s,%s] err=%r",
            ts_code, start, end, ex,
        )
        _audit("ERROR", ts_code, start, end, {"mirror_count": 0}, error=repr(ex))
        raise MarketReadError("query_failed") from ex

    # 两边都查完整窗口（limit=None）。阻断只看对齐后的最新交易日。
    # 更早的 missing 和 canonical_only（旧 mirror 空洞）不 503。
    metrics = compare_rows(QUOTE_DAILY_SOURCE, mirror_rows, market_rows, limit=None)
    reasons: list[str] = []
    if metrics["missing_in_canonical"]:
        reasons.append("missing_in_canonical")
    if metrics["value_diff"]:
        reasons.append("value_diff")
    if reasons:
        reason = ",".join(reasons)
        log.warning(
            "quote/daily market read incomplete ts_code=%s window=[%s,%s] reason=%s "
            "session=%s mirror=%s canonical=%s same_day_missing=%s same_day_value_diff=%s "
            "historical_missing=%s canonical_only=%s",
            ts_code, start, end, reason, metrics.get("session_date"),
            metrics["mirror_count"], metrics["canonical_count"],
            metrics["missing_in_canonical"], metrics["value_diff"],
            metrics.get("historical_missing"), metrics.get("canonical_only"),
        )
        _audit("INCOMPLETE", ts_code, start, end, metrics, error=reason)
        raise MarketReadIncomplete(reason, metrics)

    if not market_rows and not mirror_rows:
        log.info(
            "quote/daily market read empty window ts_code=%s window=[%s,%s]",
            ts_code, start, end,
        )
        _audit("EMPTY", ts_code, start, end, metrics)
        return []

    _audit("PASS", ts_code, start, end, metrics)
    log.info(
        "quote/daily market read day_ok ts_code=%s window=[%s,%s] session=%s "
        "historical_missing=%s canonical_only=%s",
        ts_code, start, end, metrics.get("session_date"),
        metrics.get("historical_missing"), metrics.get("canonical_only"),
    )
    if limit:
        return list(market_rows[:limit])
    return list(market_rows)


def _fail(payload: dict[str, Any], status: int = 503) -> RoutedRead:
    return RoutedRead("fail", payload, status)


def read_stock_quote_daily(
    *,
    ts_code: str | None,
    trade_date: str | None,
    start_date: str | None,
    end_date: str | None,
    limit: int | None,
    mirror_enabled: bool,
) -> RoutedRead:
    """Choose mirror or market for one quote/daily request.

    ``skip`` means the caller keeps today's upstream path (trade_date,
    multi-code, or a mirror-mode failure). ``fail`` must be returned to the
    client as-is.
    """
    if not _eligible(ts_code, trade_date):
        return RoutedRead("skip")

    try:
        mode = quote_daily_flag_mode()
    except RouteReadFlagError as ex:
        log.error("quote/daily read flag rejected value=%r", ex.raw)
        return _fail({
            "error": "invalid_a_share_quote_daily_read_flag",
            "env": QUOTE_DAILY_ENV,
            "read_source": "rejected",
            "value": ex.raw,
        })

    if mode == "mirror":
        if not mirror_enabled:
            return RoutedRead("skip")
        try:
            rows = get_or_fetch_daily(
                QUOTE_DAILY_SOURCE,
                ts_code or "",
                start_date,
                end_date,
                limit,
                path=QUOTE_DAILY_PATH,
            )
        except Exception as ex:  # noqa: BLE001
            log.warning("quote/daily mirror read failed; falling through err=%r", ex)
            return RoutedRead("skip")
        return RoutedRead("ok", {
            "count": len(rows),
            "items": rows,
            "_mirror": QUOTE_DAILY_SOURCE,
        })

    if not mirror_enabled:
        log.error("quote/daily market read refused because mirror is disabled")
        return _fail({
            "error": "a_share_quote_daily_market_unavailable",
            "read_source": "market",
            "reason": "mirror_disabled",
        })

    try:
        rows = read_market_quote_daily(ts_code or "", start_date, end_date, limit)
    except MarketReadIncomplete as ex:
        metrics = ex.metrics
        return _fail({
            "error": "a_share_quote_daily_market_incomplete",
            "read_source": "market",
            "reason": ex.reason,
            "mirror_count": int(metrics.get("mirror_count", 0)),
            "canonical_count": int(metrics.get("canonical_count", 0)),
            "missing_in_canonical": int(metrics.get("missing_in_canonical", 0)),
            "value_diff": int(metrics.get("value_diff", 0)),
            "historical_missing": int(metrics.get("historical_missing", 0)),
            "canonical_only": int(metrics.get("canonical_only", 0)),
            "session_date": metrics.get("session_date"),
        })
    except MarketReadError as ex:
        return _fail({
            "error": "a_share_quote_daily_market_unavailable",
            "read_source": "market",
            "reason": ex.reason,
        })

    return RoutedRead("ok", {
        "count": len(rows),
        "items": rows,
        "_mirror": QUOTE_DAILY_SOURCE,
        "_read_source": "market",
    })
