"""Canonical local DXY/TIPS reads shared by gold and macro composites."""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any

log = logging.getLogger("fin-data.gold-reference")

BJ_TZ = timezone(timedelta(hours=8))
DXY_SOURCE = "db:gold_pm_daily_snapshot.dxy"
TIPS_SOURCE = "db:bond_curve_daily.us_tips_10y"

_CONFIG = {
    "dxy": ("gold_pm_daily_snapshot", "dxy", DXY_SOURCE),
    "tips_10y": ("bond_curve_daily", "us_tips_10y", TIPS_SOURCE),
}


def _iso_date(value: Any) -> str | None:
    if isinstance(value, (date, datetime)):
        return value.strftime("%Y-%m-%d")
    raw = str(value or "").strip()
    if len(raw) >= 10 and raw[4:5] == "-" and raw[7:8] == "-":
        return raw[:10]
    if len(raw) >= 8 and raw[:8].isdigit():
        return f"{raw[:4]}-{raw[4:6]}-{raw[6:8]}"
    return None


def _number(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def read_reference_series(metric: str, *, limit: int = 1000) -> list[dict[str, Any]]:
    """Read one canonical series in ascending date order; never calls an upstream."""
    if metric not in _CONFIG:
        raise ValueError(f"unsupported gold reference metric: {metric}")
    table, column, source = _CONFIG[metric]
    today = datetime.now(BJ_TZ).date().isoformat()
    extra = ", dxy_pct_chg" if metric == "dxy" else ""
    try:
        from core.db import get_connection

        conn = get_connection()
        try:
            rows = conn.execute(
                f"SELECT trade_date, `{column}` AS value, collected_at, `source` AS raw_source"
                f"{extra} FROM {table} "
                f"WHERE `{column}` IS NOT NULL AND trade_date <= %s "
                "ORDER BY trade_date DESC LIMIT %s",
                (today, max(int(limit), 1)),
            ).fetchall()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        log.warning("gold reference read failed metric=%s err=%s", metric, exc)
        return []

    points: list[dict[str, Any]] = []
    for raw in reversed(list(rows or [])):
        row = dict(raw) if not isinstance(raw, dict) else raw
        as_of = _iso_date(row.get("trade_date"))
        value = _number(row.get("value"))
        if not as_of or value is None:
            continue
        point = {
            "date": as_of,
            "value": value,
            "source": source,
            "raw_source": str(row.get("raw_source") or ""),
            "collected_at": str(row.get("collected_at") or "") or None,
        }
        if metric == "dxy":
            point["change_pct"] = _number(row.get("dxy_pct_chg"))
        points.append(point)
    return points


def latest_reference(metric: str) -> dict[str, Any]:
    """Return a source/as-of explicit current block from the canonical local table."""
    rows = read_reference_series(metric, limit=2)
    source = _CONFIG.get(metric, ("", "", ""))[2]
    if not rows:
        return {
            "available": False,
            "metric": metric,
            "value": None,
            "as_of": None,
            "source": source,
            "error": "canonical_local_series_empty",
        }
    latest = rows[-1]
    change = None
    if metric == "dxy":
        change = latest.get("change_pct")
    elif len(rows) >= 2:
        change = round(float(latest["value"]) - float(rows[-2]["value"]), 4)
    return {
        "available": True,
        "metric": metric,
        "value": latest["value"],
        "as_of": latest["date"],
        "change": change,
        "source": latest["source"],
        "raw_source": latest.get("raw_source"),
        "collected_at": latest.get("collected_at"),
    }


__all__ = [
    "DXY_SOURCE",
    "TIPS_SOURCE",
    "latest_reference",
    "read_reference_series",
]
