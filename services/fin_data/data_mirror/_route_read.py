"""Per-route A-share read cutover.

ADR 0006 Phase 3 keeps ``FIN_DATA_READ_SOURCE`` at ``shadow`` and gives each
quote API its own switch. Wired routes:

* ``GET /api/v1/tushare/stock/quote/daily`` — ``FIN_DATA_A_SHARE_QUOTE_DAILY_READ``
  Unset stays on mirror. Production sets this to ``market``.
* ``GET /api/v1/tushare/stock/daily-basic`` — ``FIN_DATA_A_SHARE_DAILY_BASIC_READ``
  Unset reads ``market_daily_basic``. Explicit ``mirror`` is the legacy path.
* ``GET /api/v1/tushare/stock/quote/adj-factor`` — ``FIN_DATA_A_SHARE_ADJ_FACTOR_READ``
  Unset reads ``market_adj_factor``. HK/US adj-factor handlers do not read this.

``FIN_DATA_A_SHARE_RED_K_FILL_READ`` is still reserved. Crawl history fill
does not read it.

Each wired flag:

* ``market``, or unset when that route's default is ``market``: read the
  canonical projection for the same window. Do not call ``get_or_fetch`` and
  do not upsert mirror or the market tables. The latest trade date in the
  window must be complete or the request is 503.
* empty, ``mirror``, ``shadow``, ``off``, or unset when that route's default
  is ``mirror``: existing ``get_or_fetch`` (mirror rows, shadow probe, mirror
  gap-fill).
* anything else, including ``canonical``: fail closed. ``canonical`` is
  reserved for the process-wide ``FIN_DATA_READ_SOURCE`` switch and must not
  be reused here.

Market mode is fail-closed when the latest trade date in the aligned window
is missing from the projection, or a comparable column on that date differs.
Older missing keys and ``canonical_only`` rows (holes in the old mirror) do
not 503. The request returns an error payload and does not fall through to
Tushare. Both sides empty is not incomplete: there is no mirror key to miss,
so the response is an empty list and nothing is fetched or written.

Flags are read from the process environment on each request. They do not
consult ``FIN_DATA_READ_SOURCE``.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any, Literal

from ._cache import (
    AShareCanonicalWriteError,
    _normalize_window,
    get_or_fetch_daily,
)
from ._read_source import (
    _safe_write_audit,
    compare_rows,
    query_canonical_rows,
    query_mirror_rows,
)
from ._schema import TABLE_DATE_COL

log = logging.getLogger("fin-data.route-read")

MIRROR_FLAG_VALUES = frozenset({"", "mirror", "shadow", "off"})
MARKET_FLAG_VALUES = frozenset({"market"})


@dataclass(frozen=True)
class RouteReadSpec:
    key: str
    env: str
    source: str
    path: str
    projection: str
    label: str
    error_slug: str
    default_mode: str = "mirror"


QUOTE_DAILY = RouteReadSpec(
    key="stock_quote_daily",
    env="FIN_DATA_A_SHARE_QUOTE_DAILY_READ",
    source="a_daily",
    path="routes.stock.quote.daily",
    projection="market_daily_kline",
    label="quote/daily",
    error_slug="quote_daily",
)
DAILY_BASIC = RouteReadSpec(
    key="stock_daily_basic",
    env="FIN_DATA_A_SHARE_DAILY_BASIC_READ",
    source="a_daily_basic",
    path="routes.stock.daily_basic",
    projection="market_daily_basic",
    label="daily-basic",
    error_slug="daily_basic",
    default_mode="market",
)
ADJ_FACTOR = RouteReadSpec(
    key="stock_quote_adj_factor",
    env="FIN_DATA_A_SHARE_ADJ_FACTOR_READ",
    source="adj_factor",
    path="routes.stock.quote.adj_factor",
    projection="market_adj_factor",
    label="quote/adj-factor",
    error_slug="adj_factor",
    default_mode="market",
)

QUOTE_DAILY_ENV = QUOTE_DAILY.env
QUOTE_DAILY_SOURCE = QUOTE_DAILY.source
QUOTE_DAILY_PATH = QUOTE_DAILY.path

WIRED_ROUTE_SPECS: tuple[RouteReadSpec, ...] = (QUOTE_DAILY, DAILY_BASIC, ADJ_FACTOR)

# Still unwired. Setting it does not change crawl history fill.
RESERVED_ROUTE_FLAGS: dict[str, dict[str, str]] = {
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


def classify_flag(raw: str | None, *, default: str = "mirror") -> str:
    """Return ``mirror``, ``market``, or ``invalid``.

    ``None`` uses ``default`` (``mirror`` or ``market``). An empty string is
    an explicit mirror choice. This does not read ``FIN_DATA_READ_SOURCE``.
    """
    if raw is None:
        return default if default in {"mirror", "market"} else "invalid"
    value = raw.strip().lower()
    if value in MIRROR_FLAG_VALUES:
        return "mirror"
    if value in MARKET_FLAG_VALUES:
        return "market"
    return "invalid"


def _spec_for_env(env_name: str) -> RouteReadSpec | None:
    for spec in WIRED_ROUTE_SPECS:
        if spec.env == env_name:
            return spec
    return None


def route_flag_mode(env_name: str) -> str:
    """Resolve one wired route flag. Invalid values raise."""
    spec = _spec_for_env(env_name)
    default = spec.default_mode if spec is not None else "mirror"
    raw = os.environ.get(env_name)
    mode = classify_flag(raw, default=default)
    if mode == "invalid":
        raise RouteReadFlagError(env_name, (raw or "")[:64])
    return mode


def quote_daily_flag_mode() -> str:
    """Resolve the wired quote/daily flag. Invalid values raise."""
    return route_flag_mode(QUOTE_DAILY_ENV)


def describe_route_reads() -> dict[str, Any]:
    """Operator view. Wired flags report ``mode``; red-K stays ``wired: false``."""
    wired = {
        spec.key: {
            "env": spec.env,
            "wired": True,
            "raw": os.environ.get(spec.env),
            "mode": classify_flag(
                os.environ.get(spec.env), default=spec.default_mode
            ),
            "default_mode": spec.default_mode,
            "source": spec.source,
            "projection": spec.projection,
            "path": spec.path,
        }
        for spec in WIRED_ROUTE_SPECS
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
    return {**wired, **reserved}


def _eligible(ts_code: str | None, trade_date: str | None) -> bool:
    return bool(ts_code) and "," not in ts_code and trade_date is None


def _audit(
    status: str,
    ts_code: str,
    start: str,
    end: str,
    metrics: dict[str, Any],
    error: str | None = None,
    *,
    source: str,
    path: str,
) -> None:
    _safe_write_audit(
        source=source,
        path=path,
        mode="market",
        ts_code=ts_code,
        start_date=start,
        end_date=end,
        status=status,
        metrics=metrics,
        duration_ms=0,
        error=error,
    )


def read_market_window(
    spec: RouteReadSpec,
    ts_code: str,
    start_date: str | None,
    end_date: str | None,
    limit: int | None,
) -> list[dict[str, Any]]:
    """Return projection rows, or raise when the window is not provably complete."""
    date_col = TABLE_DATE_COL[spec.source]
    start, end = _normalize_window(start_date, end_date, limit, date_col=date_col)
    try:
        market_rows = query_canonical_rows(
            spec.source,
            ts_code=ts_code,
            start_date=start,
            end_date=end,
            limit=None,
            descending=True,
        )
        mirror_rows = query_mirror_rows(
            spec.source,
            ts_code=ts_code,
            start_date=start,
            end_date=end,
            limit=None,
            descending=True,
        )
    except Exception as ex:  # noqa: BLE001
        log.warning(
            "%s market read failed ts_code=%s window=[%s,%s] err=%r",
            spec.label, ts_code, start, end, ex,
        )
        _audit(
            "ERROR", ts_code, start, end, {"mirror_count": 0}, error=repr(ex),
            source=spec.source, path=spec.path,
        )
        raise MarketReadError("query_failed") from ex

    # 两边都查完整窗口（limit=None）。阻断只看对齐后的最新交易日。
    # 更早的 missing 和 canonical_only（旧 mirror 空洞）不 503。
    metrics = compare_rows(spec.source, mirror_rows, market_rows, limit=None)
    reasons: list[str] = []
    if metrics["missing_in_canonical"]:
        reasons.append("missing_in_canonical")
    if metrics["value_diff"]:
        reasons.append("value_diff")
    if reasons:
        reason = ",".join(reasons)
        log.warning(
            "%s market read incomplete ts_code=%s window=[%s,%s] reason=%s "
            "session=%s mirror=%s canonical=%s same_day_missing=%s same_day_value_diff=%s "
            "historical_missing=%s canonical_only=%s",
            spec.label, ts_code, start, end, reason, metrics.get("session_date"),
            metrics["mirror_count"], metrics["canonical_count"],
            metrics["missing_in_canonical"], metrics["value_diff"],
            metrics.get("historical_missing"), metrics.get("canonical_only"),
        )
        _audit(
            "INCOMPLETE", ts_code, start, end, metrics, error=reason,
            source=spec.source, path=spec.path,
        )
        raise MarketReadIncomplete(reason, metrics)

    if not market_rows and not mirror_rows:
        log.info(
            "%s market read empty window ts_code=%s window=[%s,%s]",
            spec.label, ts_code, start, end,
        )
        _audit("EMPTY", ts_code, start, end, metrics, source=spec.source, path=spec.path)
        return []

    _audit("PASS", ts_code, start, end, metrics, source=spec.source, path=spec.path)
    log.info(
        "%s market read day_ok ts_code=%s window=[%s,%s] session=%s "
        "historical_missing=%s canonical_only=%s",
        spec.label, ts_code, start, end, metrics.get("session_date"),
        metrics.get("historical_missing"), metrics.get("canonical_only"),
    )
    if limit:
        return list(market_rows[:limit])
    return list(market_rows)


def read_market_quote_daily(
    ts_code: str,
    start_date: str | None,
    end_date: str | None,
    limit: int | None,
) -> list[dict[str, Any]]:
    """quote/daily projection. Raises when the window is not provably complete."""
    return read_market_window(QUOTE_DAILY, ts_code, start_date, end_date, limit)


def _fail(payload: dict[str, Any], status: int = 503) -> RoutedRead:
    return RoutedRead("fail", payload, status)


def _invalid_payload(spec: RouteReadSpec, raw: str) -> dict[str, Any]:
    return {
        "error": f"invalid_a_share_{spec.error_slug}_read_flag",
        "env": spec.env,
        "read_source": "rejected",
        "value": raw,
    }


def _unavailable_payload(spec: RouteReadSpec, reason: str) -> dict[str, Any]:
    return {
        "error": f"a_share_{spec.error_slug}_market_unavailable",
        "read_source": "market",
        "reason": reason,
    }


def _incomplete_payload(spec: RouteReadSpec, ex: MarketReadIncomplete) -> dict[str, Any]:
    metrics = ex.metrics
    return {
        "error": f"a_share_{spec.error_slug}_market_incomplete",
        "read_source": "market",
        "reason": ex.reason,
        "mirror_count": int(metrics.get("mirror_count", 0)),
        "canonical_count": int(metrics.get("canonical_count", 0)),
        "missing_in_canonical": int(metrics.get("missing_in_canonical", 0)),
        "value_diff": int(metrics.get("value_diff", 0)),
        "historical_missing": int(metrics.get("historical_missing", 0)),
        "canonical_only": int(metrics.get("canonical_only", 0)),
        "session_date": metrics.get("session_date"),
    }


def read_routed(
    spec: RouteReadSpec,
    *,
    ts_code: str | None,
    trade_date: str | None,
    start_date: str | None,
    end_date: str | None,
    limit: int | None,
    mirror_enabled: bool,
) -> RoutedRead:
    """Choose mirror or market for one single-code window.

    ``skip`` means the caller keeps today's upstream path (trade_date,
    multi-code, or a mirror-mode failure). ``fail`` must be returned to the
    client as-is.
    """
    if not _eligible(ts_code, trade_date):
        return RoutedRead("skip")

    try:
        mode = route_flag_mode(spec.env)
    except RouteReadFlagError as ex:
        log.error("%s read flag rejected value=%r", spec.label, ex.raw)
        return _fail(_invalid_payload(spec, ex.raw))

    if mode == "mirror":
        if not mirror_enabled:
            return RoutedRead("skip")
        try:
            rows = get_or_fetch_daily(
                spec.source,
                ts_code or "",
                start_date,
                end_date,
                limit,
                path=spec.path,
            )
        except AShareCanonicalWriteError as ex:
            # 显式 mirror 且打开了 API canonical sink。主表没写上就不能把
            # 上游或半截 mirror 当成这次请求的本地事实。
            log.error(
                "%s canonical write failed during mirror read err=%s",
                spec.label,
                ex,
            )
            return _fail(_unavailable_payload(spec, "canonical_write_failed"))
        except Exception as ex:  # noqa: BLE001
            log.warning("%s mirror read failed; falling through err=%r", spec.label, ex)
            return RoutedRead("skip")
        return RoutedRead("ok", {
            "count": len(rows),
            "items": rows,
            "_mirror": spec.source,
        })

    if not mirror_enabled:
        log.error("%s market read refused because mirror is disabled", spec.label)
        return _fail(_unavailable_payload(spec, "mirror_disabled"))

    try:
        rows = read_market_window(spec, ts_code or "", start_date, end_date, limit)
    except MarketReadIncomplete as ex:
        return _fail(_incomplete_payload(spec, ex))
    except MarketReadError as ex:
        return _fail(_unavailable_payload(spec, ex.reason))

    return RoutedRead("ok", {
        "count": len(rows),
        "items": rows,
        "_mirror": spec.source,
        "_read_source": "market",
    })


def read_stock_quote_daily(
    *,
    ts_code: str | None,
    trade_date: str | None,
    start_date: str | None,
    end_date: str | None,
    limit: int | None,
    mirror_enabled: bool,
) -> RoutedRead:
    """Choose mirror or market for one quote/daily request."""
    return read_routed(
        QUOTE_DAILY,
        ts_code=ts_code,
        trade_date=trade_date,
        start_date=start_date,
        end_date=end_date,
        limit=limit,
        mirror_enabled=mirror_enabled,
    )


def read_stock_daily_basic(
    *,
    ts_code: str | None,
    trade_date: str | None,
    start_date: str | None,
    end_date: str | None,
    limit: int | None,
    fields: str | None,
    mirror_enabled: bool,
) -> RoutedRead:
    """Choose mirror or market for one daily-basic request.

    A non-empty ``fields`` projection stays on the upstream path. The market
    projection is a fixed column set and does not honor that subset.
    """
    if fields:
        return RoutedRead("skip")
    return read_routed(
        DAILY_BASIC,
        ts_code=ts_code,
        trade_date=trade_date,
        start_date=start_date,
        end_date=end_date,
        limit=limit,
        mirror_enabled=mirror_enabled,
    )


def read_stock_adj_factor(
    *,
    ts_code: str | None,
    trade_date: str | None,
    start_date: str | None,
    end_date: str | None,
    limit: int | None,
    mirror_enabled: bool,
) -> RoutedRead:
    """Choose mirror or market for one A-share adj-factor request.

    HK and US adj-factor routes must not call this. The canonical projection
    is ``market_adj_factor`` filtered by the request symbol.
    """
    return read_routed(
        ADJ_FACTOR,
        ts_code=ts_code,
        trade_date=trade_date,
        start_date=start_date,
        end_date=end_date,
        limit=limit,
        mirror_enabled=mirror_enabled,
    )
