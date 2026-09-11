"""GET /api/v1/composite/metals-etf-flow — GLD/GLDM/IAU/SLV 持仓与流量代理。"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from .metals_common import (
    ALL_TICKERS,
    ETF_BY_METAL,
    METHOD_LABELS,
    cached_collect,
    clamp_days,
    empty_payload,
    jsonable,
    latest_date,
    lookback_start,
    parse_date_param,
    parse_metal_param,
    query,
    take_last_days,
)

router = APIRouter()

SOURCE = "db:global_metal_etp_holdings+global_metal_etp_flow"
FIELD_NOTES = {
    "holdings.tons": "发行人吨数；IAU/SLV 长期历史可能为 null（只有份额/NAV）",
    "holdings.shares": "发行份额；GLD/GLDM 缺份额时为 null，不用成交量代替",
    "holdings.nav_per_share": "单位净值美元",
    "flow.method": "tonnage_price_proxy 或 shares_nav_proxy，两条都保留",
    "flow.flow_usd": "估计值；缺前值/吨数/NAV/价格时为 null，不补 0",
}


HOLDING_KEYS = ("as_of", "tons", "ounces", "shares", "nav_usd", "nav_per_share")
FLOW_KEYS = (
    "as_of",
    "previous_as_of",
    "method",
    "method_label",
    "delta_tons",
    "delta_shares",
    "flow_usd",
    "split_factor",
    "metal_price_usd_oz",
    "nav_per_share",
)


def _tickers(metal: str | None) -> tuple[str, ...]:
    if metal is None:
        return ALL_TICKERS
    return ETF_BY_METAL.get(metal, ())


def _latest_holdings(
    tickers: tuple[str, ...], as_of: str | None
) -> dict[str, dict[str, Any]]:
    if not tickers:
        return {}
    marks = ",".join(["%s"] * len(tickers))
    date_sql = " AND as_of<=%s" if as_of else ""
    params: tuple = tickers + ((as_of,) if as_of else ())
    rows = query(
        "SELECT h.ticker,h.metal,h.as_of,h.tons,h.ounces,h.shares,h.nav_usd,"
        "h.nav_per_share,h.source,h.revision FROM global_metal_etp_holdings h "
        "INNER JOIN (SELECT ticker,MAX(as_of) AS as_of FROM global_metal_etp_holdings "
        f"WHERE ticker IN ({marks}){date_sql} GROUP BY ticker) t "
        "ON h.ticker=t.ticker AND h.as_of=t.as_of",
        params,
    )
    latest: dict[str, dict[str, Any]] = {}
    for row in rows:
        old = latest.get(row["ticker"])
        if old is None or int(row.get("revision") or 0) >= int(
            old.get("revision") or 0
        ):
            latest[row["ticker"]] = row
    return latest


def collect_metals_etf_flow(
    metal: str | None, days: int, as_of: str | None
) -> dict[str, Any]:
    tickers = _tickers(metal)
    if not tickers:
        payload = empty_payload(SOURCE)
        payload["error"] = "no_etf_for_metal"
        return payload
    holdings = _latest_holdings(tickers, as_of)
    marks = ",".join(["%s"] * len(tickers))
    lower = lookback_start(as_of, days)
    date_sql = " AND as_of<=%s" if as_of else ""
    flow_rows = query(
        "SELECT ticker,as_of,previous_as_of,method,delta_tons,delta_shares,flow_usd,"
        "split_factor,metal_price_usd_oz,nav_per_share,is_estimate,source "
        f"FROM global_metal_etp_flow WHERE ticker IN ({marks}) AND as_of>=%s{date_sql} "
        "ORDER BY as_of DESC",
        tickers + (lower,) + ((as_of,) if as_of else ()),
    )
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in flow_rows:
        grouped[row["ticker"]].append(row)
    items = []
    for ticker in tickers:
        hold = holdings.get(ticker)
        series = take_last_days(grouped.get(ticker, []), "as_of", days)
        if hold is None and not series:
            continue
        day = (hold or {}).get("as_of") or latest_date(series, "as_of")
        flow_items = []
        for row in series:
            item = {
                key: jsonable(row.get(key))
                for key in FLOW_KEYS
                if key != "method_label"
            }
            item["method_label"] = METHOD_LABELS.get(
                row.get("method"), row.get("method")
            )
            item["is_estimate"] = bool(row.get("is_estimate"))
            flow_items.append(item)
        items.append(
            {
                "ticker": ticker,
                "metal": (hold or {}).get("metal")
                or ("AG" if ticker == "SLV" else "AU"),
                "as_of": jsonable(day),
                "source": SOURCE,
                "holdings": (
                    {key: jsonable(hold.get(key)) for key in HOLDING_KEYS}
                    if hold
                    else None
                ),
                "flow": flow_items,
            }
        )
    if not items:
        return empty_payload(SOURCE)
    return {
        "success": True,
        "as_of": max((i["as_of"] for i in items if i.get("as_of")), default=None),
        "source": SOURCE,
        "count": len(items),
        "items": items,
        "field_notes": FIELD_NOTES,
        "alignment": "发行人 as_of 与金属价名义日期对齐；流量是估计代理，不是官方净申购",
    }


@router.get("/metals-etf-flow")
async def metals_etf_flow(
    metal: str | None = Query(None, description="AU→GLD/GLDM/IAU，AG→SLV；默认四只"),
    days: int = Query(60, description="近 N 日流量，默认 60"),
    date: str | None = Query(
        None, description="截止日期 YYYYMMDD / YYYY-MM-DD；默认最新"
    ),
):
    """GLD/GLDM/IAU/SLV 最新持仓 + 吨数估值 / 份额×NAV 两种流量，NULL 原样返回。"""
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
    key = f"etf:{parsed_metal}:{window}:{parsed_date}"
    return cached_collect(
        key, lambda: collect_metals_etf_flow(parsed_metal, window, parsed_date)
    )
