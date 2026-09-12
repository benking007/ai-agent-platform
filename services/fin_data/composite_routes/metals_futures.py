"""GET /api/v1/composite/metals-futures — 金银铜主力日线 / 会员持仓 / 仓单。"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from .metals_common import (
    ALLOWED_METALS,
    cached_collect,
    clamp_days,
    empty_payload,
    latest_date,
    member_bundle,
    parse_date_param,
    parse_metal_param,
    query,
    row_public,
    take_last_days,
    warehouse_bundle,
)

router = APIRouter()

SOURCE = "db:metal_futures_daily+metal_member_position+metal_warehouse_daily"
FIELD_NOTES = {
    "daily.open/high/low/close": "连续主力未复权可成交价；AU 元/克，AG 元/千克，CU 元/吨",
    "daily.contract_code": "当日主力实际合约（fut_mapping），不是带 L 的连续代码",
    "daily.vol/oi": "成交量/持仓量，单位手；缺失为 null",
    "members.long_top5/short_top5": "实际合约席位，多空分别排序取前 5；未入榜为 null",
    "warehouse.total_quantity": "注册仓单千克合计；已按 quality_flags 去掉合计/总计/别名行",
}


DAILY_KEYS = (
    "trade_date",
    "ts_code",
    "contract_code",
    "open",
    "high",
    "low",
    "close",
    "vol",
    "oi",
    "price_unit",
)


def collect_metals_futures(
    metal: str | None, days: int, as_of: str | None
) -> dict[str, Any]:
    metals = (metal,) if metal else ALLOWED_METALS
    daily_rows: list[dict[str, Any]] = []
    member_rows: dict[str, list[dict[str, Any]]] = {}
    warehouse_rows: dict[str, list[dict[str, Any]]] = {}
    for item in metals:
        params: tuple = (item, as_of) if as_of else (item,)
        date_sql = " AND trade_date<=%s" if as_of else ""
        daily_rows.extend(
            query(
                "SELECT trade_date,ts_code,contract_code,metal,open,high,low,close,"
                "vol,oi,price_unit,source FROM metal_futures_daily "
                f"WHERE metal=%s{date_sql} ORDER BY trade_date DESC LIMIT %s",
                params + (days,),
            )
        )
        latest = query(
            "SELECT MAX(trade_date) AS d FROM metal_member_position "
            f"WHERE metal=%s AND aggregation_level='contract'{date_sql}",
            params,
        )
        latest_day = latest[0]["d"] if latest else None
        if latest_day:
            member_rows[item] = query(
                "SELECT trade_date,contract_code,metal,broker,vol,long_hld,short_hld,"
                "long_chg,short_chg,long_rank,short_rank,source "
                "FROM metal_member_position WHERE metal=%s AND aggregation_level='contract' "
                "AND trade_date=%s",
                (item, latest_day),
            )
        wh_latest = query(
            "SELECT MAX(trade_date) AS d FROM metal_warehouse_daily "
            f"WHERE metal=%s{date_sql}",
            params,
        )
        wh_day = wh_latest[0]["d"] if wh_latest else None
        if wh_day:
            warehouse_rows[item] = query(
                "SELECT trade_date,metal,warehouse_name,quantity,change_qty,unit,"
                "quality_flags,source FROM metal_warehouse_daily "
                "WHERE metal=%s AND trade_date=%s",
                (item, wh_day),
            )
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in daily_rows:
        grouped[row["metal"]].append(row)
    items = []
    for item in metals:
        series = take_last_days(grouped.get(item, []), "trade_date", days)
        members = member_rows.get(item) or []
        warehouses = warehouse_rows.get(item) or []
        if not series and not members and not warehouses:
            continue
        day = (
            latest_date(series, "trade_date")
            or latest_date(members, "trade_date")
            or latest_date(warehouses, "trade_date")
        )
        items.append(
            {
                "metal": item,
                "as_of": day,
                "source": SOURCE,
                "daily": [row_public(r, DAILY_KEYS) for r in series],
                "members": member_bundle(members),
                "warehouse": warehouse_bundle(warehouses)
                if item != "CU"
                else {
                    "as_of": None,
                    "total_quantity": None,
                    "top_warehouses": [],
                    "note": "沪铜仓单未纳入本批采集",
                },
            }
        )
    if not items:
        return empty_payload(SOURCE)
    return {
        "success": True,
        "as_of": max(i["as_of"] for i in items if i.get("as_of")) if items else None,
        "source": SOURCE,
        "count": len(items),
        "items": items,
        "field_notes": FIELD_NOTES,
        "alignment": "行情/持仓/仓单按各自来源日期，不冒充同一时刻",
    }


@router.get("/metals-futures")
async def metals_futures(
    metal: str | None = Query(None, description="品种过滤 AU|AG|CU；默认三种"),
    days: int = Query(60, description="近 N 个交易日，默认 60"),
    date: str | None = Query(
        None, description="截止日期 YYYYMMDD / YYYY-MM-DD；默认最新"
    ),
):
    """金银铜期货主力日线 + 实际合约会员持仓前 5 名 + 仓单汇总（合计行按 quality_flags 过滤）。"""
    parsed_metal = parse_metal_param(metal)
    if parsed_metal == "bad":
        return JSONResponse(
            status_code=400,
            content={"error": "bad_metal", "detail": "metal 必须是 AU|AG|CU"},
        )
    parsed_date = parse_date_param(date)
    if parsed_date == "bad":
        return JSONResponse(
            status_code=400,
            content={
                "error": "bad_date",
                "detail": "date 必须是 YYYYMMDD 或 YYYY-MM-DD",
            },
        )
    window = clamp_days(days)
    key = f"futures:{parsed_metal}:{window}:{parsed_date}"
    return cached_collect(
        key, lambda: collect_metals_futures(parsed_metal, window, parsed_date)
    )
