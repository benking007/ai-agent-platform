"""GET /api/v1/composite/metals-import-spread — 金银内外盘含税进口价差。"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from .metals_common import (
    ALIGNMENT_NOTE,
    METHOD_LABELS,
    cached_collect,
    clamp_days,
    empty_payload,
    jsonable,
    lookback_start,
    parse_date_param,
    parse_metal_param,
    query,
    take_last_days,
)

router = APIRouter()

SOURCE = "db:metal_import_spread"
FIELD_NOTES = {
    "latest.cost": "含税进口成本。银=外盘折算×1.13+300（元/千克）；金=外盘折算+2（元/克）",
    "latest.profit": "内盘价 − 进口成本；正数表示内盘高于进口成本",
    "latest.profit_rate": "盈亏率 = profit/cost×100",
    "latest.usdcny": (
        "前瞻日更为腾讯晨间 USD/CNY；采集链缺行保持 null，不用 CNH 顶替。"
        "历史回填行该列可能是离岸 CNH 代理，以 fx_pair=USDCNH / "
        "quality_flags.cnh_proxy_for_cny 为准"
    ),
    "latest.fx_pair": "USDCNY=腾讯在岸；USDCNH=历史离岸代理（cnh_proxy_for_cny）",
    "latest.foreign_usd_oz": "Tushare FXCM bid_close；缺行保持 null",
}

SERIES_KEYS = (
    "valuation_date",
    "domestic_price",
    "foreign_usd_oz",
    "usdcny",
    "cost",
    "profit",
    "profit_rate",
    "vat_rate",
    "fee",
    "fx_pair",
    "method",
)


def collect_metals_import_spread(
    metal: str | None, days: int, as_of: str | None
) -> dict[str, Any]:
    if metal == "CU":
        payload = empty_payload(SOURCE)
        payload["error"] = "no_import_spread_for_cu"
        payload["alignment"] = ALIGNMENT_NOTE
        return payload
    metals = (metal,) if metal else ("AU", "AG")
    marks = ",".join(["%s"] * len(metals))
    lower = lookback_start(as_of, days)
    date_sql = " AND valuation_date<=%s" if as_of else ""
    rows = query(
        "SELECT valuation_date,metal,benchmark,domestic_price,foreign_usd_oz,usdcny,"
        "cost,profit,profit_rate,vat_rate,fee,fx_pair,method,source,fx_at "
        f"FROM metal_import_spread WHERE metal IN ({marks}) AND valuation_date>=%s{date_sql} "
        "ORDER BY valuation_date DESC",
        metals + (lower,) + ((as_of,) if as_of else ()),
    )
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[row["metal"]].append(row)
    items = []
    for item in metals:
        series = take_last_days(grouped.get(item, []), "valuation_date", days)
        if not series:
            continue
        latest = series[-1]
        items.append(
            {
                "metal": item,
                "as_of": jsonable(latest.get("valuation_date")),
                "source": SOURCE,
                "unit": "CNY/kg" if item == "AG" else "CNY/g",
                "benchmark": latest.get("benchmark"),
                "method": latest.get("method"),
                "method_label": METHOD_LABELS.get(
                    latest.get("method"), latest.get("method")
                ),
                "latest": {key: jsonable(latest.get(key)) for key in SERIES_KEYS},
                "series": [
                    {key: jsonable(row.get(key)) for key in SERIES_KEYS}
                    for row in series
                ],
            }
        )
    if not items:
        payload = empty_payload(SOURCE)
        payload["alignment"] = ALIGNMENT_NOTE
        return payload
    return {
        "success": True,
        "as_of": max((i["as_of"] for i in items if i.get("as_of")), default=None),
        "source": SOURCE,
        "count": len(items),
        "items": items,
        "field_notes": FIELD_NOTES,
        "alignment": ALIGNMENT_NOTE,
    }


@router.get("/metals-import-spread")
async def metals_import_spread(
    metal: str | None = Query(None, description="品种过滤 AU|AG；CU 无进口价差"),
    days: int = Query(60, description="近 N 日序列，默认 60"),
    date: str | None = Query(
        None, description="截止日期 YYYYMMDD / YYYY-MM-DD；默认最新"
    ),
):
    """金银内外盘含税价差（进口成本 / 盈亏 / 盈亏率）；响应注明同日异步报价口径。"""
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
    key = f"spread:{parsed_metal}:{window}:{parsed_date}"
    return cached_collect(
        key, lambda: collect_metals_import_spread(parsed_metal, window, parsed_date)
    )
