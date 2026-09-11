"""Shared helpers for metals composite endpoints (cache / dates / JSON / flags)."""

from __future__ import annotations

import json
import logging
import re
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

log = logging.getLogger("fin-data.metals-composite")

DO_NOT_SUM_FLAGS = (
    "aggregate_do_not_sum_with_details",
    "duplicate_alias_do_not_sum",
)

TTL_OK = 300.0
TTL_FAIL = 60.0
_DATE_RE = re.compile(r"^\d{8}$")
_ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
ALLOWED_METALS = ("AU", "AG", "CU")
ETF_BY_METAL = {"AU": ("GLD", "GLDM", "IAU"), "AG": ("SLV",), "CU": ()}
ALL_TICKERS = ("GLD", "GLDM", "IAU", "SLV")
METHOD_LABELS = {
    "tonnage_price_proxy": "吨数估值：Δ吨 × 金属美元价（估计，非官方现金流）",
    "shares_nav_proxy": "份额×NAV：Δ份额 × 单位净值（估计，非官方现金流）",
    "bid_close_tax_inclusive": (
        "含税进口成本：外盘 bid_close × 汇率"
        "（前瞻腾讯 USDCNY；历史缺项见 fx_pair=USDCNH）"
    ),
}
ALIGNMENT_NOTE = (
    "同日异步报价：国内 SHFE 收盘、FXCM GMT 日线、腾讯晨间 USD/CNY "
    "只按名义日期对齐，不是同步可成交套利，也不能直接用于无前视回测。"
    "历史缺 CNY 且有外盘价的行曾用离岸 USDCNH bid_close 一次性回填，"
    "标注 fx_pair=USDCNH / cnh_proxy_for_cny；前瞻日更仍只写腾讯 CNY。"
)


def as_day(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    if len(text) >= 10 and text[4:5] == "-":
        return text[:10]
    digits = "".join(ch for ch in text if ch.isdigit())
    if len(digits) >= 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return text[:10]


def parse_flags(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value]
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            loaded = json.loads(text)
        except json.JSONDecodeError:
            return [text]
        if isinstance(loaded, list):
            return [str(item) for item in loaded]
    return [str(value)]


def should_exclude_from_sum(flags: Any) -> bool:
    return any(flag in DO_NOT_SUM_FLAGS for flag in parse_flags(flags))


def lookback_start(as_of: str | None, days: int) -> str:
    end = (
        date.fromisoformat(as_of)
        if as_of
        else datetime.now(timezone(timedelta(hours=8))).date()
    )
    return (end - timedelta(days=days + 14)).isoformat()


_cache: dict[str, dict[str, Any]] = {}


def cache_get(key: str) -> Any | None:
    ent = _cache.get(key)
    if not ent:
        return None
    if time.time() - float(ent["ts"]) > float(ent["ttl"]):
        return None
    return ent["data"]


def cache_put(key: str, data: Any, ttl: float) -> None:
    _cache[key] = {"ts": time.time(), "ttl": ttl, "data": data}


def cached_collect(key: str, fn):
    hit = cache_get(key)
    if hit is not None:
        return hit
    try:
        payload = fn()
    except Exception as exc:  # noqa: BLE001 -- endpoint must degrade, not 500
        log.warning("metals composite %s failed: %s", key, type(exc).__name__)
        stale = _cache.get(key)
        if stale and isinstance(stale.get("data"), dict):
            data = dict(stale["data"])
            data["degraded"] = True
            data["error"] = "db_error"
            return data
        return {
            "success": False,
            "degraded": True,
            "error": "db_error",
            "detail": type(exc).__name__,
            "items": [],
            "as_of": None,
            "source": "db:metals",
        }
    has_items = bool(payload.get("items"))
    ttl = TTL_OK if payload.get("success") and has_items else TTL_FAIL
    cache_put(key, payload, ttl)
    return payload


def parse_date_param(value: str | None) -> str | None:
    if not value:
        return None
    text = value.strip()
    if _DATE_RE.fullmatch(text):
        return f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    if _ISO_RE.fullmatch(text):
        return text
    return "bad"


def parse_metal_param(value: str | None) -> str | None:
    if not value:
        return None
    metal = value.strip().upper()
    if metal not in ALLOWED_METALS:
        return "bad"
    return metal


def clamp_days(value: int | None, default: int = 60) -> int:
    days = default if value is None else int(value)
    return max(1, min(days, 500))


def jsonable(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%dT%H:%M:%S")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.decode("utf-8")
    return value


def row_public(row: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    return {key: jsonable(row.get(key)) for key in keys}


def query(sql: str, params: tuple = ()):
    from core.db_connection import get_connection

    conn = get_connection(adapt_sql=False, read_timeout=20)
    try:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def latest_date(rows: list[dict[str, Any]], field: str) -> str | None:
    days = [as_day(r.get(field)) for r in rows]
    days = [d for d in days if d]
    return max(days) if days else None


def take_last_days(
    rows: list[dict[str, Any]], field: str, days: int
) -> list[dict[str, Any]]:
    if not rows:
        return []
    ordered = sorted(rows, key=lambda r: as_day(r.get(field)) or "", reverse=True)
    keep = []
    seen: set[str] = set()
    for row in ordered:
        day = as_day(row.get(field))
        if day and day not in seen:
            seen.add(day)
        if day in seen and len(seen) > days:
            continue
        if day and len(seen) <= days:
            keep.append(row)
    keep.sort(key=lambda r: as_day(r.get(field)) or "")
    return keep


def warehouse_bundle(rows: list[dict[str, Any]]) -> dict[str, Any]:
    details = [r for r in rows if not should_exclude_from_sum(r.get("quality_flags"))]
    excluded = len(rows) - len(details)
    qtys = [float(r["quantity"]) for r in details if r.get("quantity") is not None]
    ranked = sorted(
        details,
        key=lambda r: float(r["quantity"]) if r.get("quantity") is not None else -1,
        reverse=True,
    )
    top = []
    for row in ranked[:5]:
        top.append(
            {
                "warehouse_name": row.get("warehouse_name"),
                "quantity": jsonable(row.get("quantity")),
                "change_qty": jsonable(row.get("change_qty")),
                "unit": row.get("unit") or "kg",
                "quality_flags": parse_flags(row.get("quality_flags")),
            }
        )
    return {
        "as_of": latest_date(rows, "trade_date"),
        "total_quantity": sum(qtys) if qtys else None,
        "unit": "kg",
        "warehouse_count": len(details),
        "excluded_aggregate_rows": excluded,
        "top_warehouses": top,
        "note": "合计/总计/别名行按 quality_flags 排除，禁止与明细累加",
    }


def member_bundle(rows: list[dict[str, Any]]) -> dict[str, Any]:
    def side(name: str) -> list[dict[str, Any]]:
        ranked = [r for r in rows if r.get(name + "_rank") is not None]
        ranked.sort(key=lambda r: int(r[name + "_rank"]))
        items = []
        for row in ranked[:5]:
            items.append(
                {
                    "rank": jsonable(row.get(name + "_rank")),
                    "broker": row.get("broker"),
                    "hld": jsonable(row.get(name + "_hld")),
                    "chg": jsonable(row.get(name + "_chg")),
                    "contract_code": row.get("contract_code"),
                }
            )
        return items

    return {
        "as_of": latest_date(rows, "trade_date"),
        "contract_code": rows[0].get("contract_code") if rows else None,
        "aggregation_level": "contract",
        "long_top5": side("long"),
        "short_top5": side("short"),
        "note": "实际合约真实排名；多空分别排序。未入榜一侧为 null，不是 0",
    }


def empty_payload(source: str, *, error: str = "no_data") -> dict[str, Any]:
    return {
        "success": True,
        "degraded": True,
        "error": error,
        "as_of": None,
        "source": source,
        "count": 0,
        "items": [],
    }
