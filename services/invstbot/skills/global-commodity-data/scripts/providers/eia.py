#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""EIA Open Data v2。必须 api_key query 参数。"""

from __future__ import annotations

import urllib.parse

from . import common

NAME = "eia"
BASE = "https://api.eia.gov/v2"

STOCK_PRODUCTS = {
    "crude": ("EPC0", "Crude oil"),
    "gasoline": ("EPM0", "Finished motor gasoline"),
    "distillate": ("EPD00", "Distillate fuel oil"),
    "jet": ("EPJK", "Kerosene-type jet fuel"),
    "propane": ("EPLLPA", "Propane/propylene"),
}

PRICE_PRODUCTS = {
    "wti": ("EPCWTI", "WTI spot"),
    "brent": ("EPCBRENT", "Brent spot"),
    "crude": ("EPCWTI", "WTI spot"),
}

STEO_DEFAULT = ["COPRPUS", "PATCPUS", "BREPUUS", "WTIPUUS"]

SUPPLY_ITEMS = {
    "production": ("WCRFPUS2", "U.S. crude field production"),
    "runs": ("WCRRIUS2", "U.S. refinery net inputs"),
    "imports": ("WCEIMUS2", "U.S. crude imports"),
    "exports": ("WCREXUS2", "U.S. crude exports"),
    "spr": ("WCSSTUS1", "SPR stocks"),
    "utilization": ("WPULEUS3", "U.S. refinery utilization"),
}

PADD_UTIL = {
    "1": ("W_NA_YUP_R10_PER", "PADD 1 utilization"),
    "2": ("W_NA_YUP_R20_PER", "PADD 2 utilization"),
    "3": ("W_NA_YUP_R30_PER", "PADD 3 utilization"),
    "4": ("W_NA_YUP_R40_PER", "PADD 4 utilization"),
    "5": ("W_NA_YUP_R50_PER", "PADD 5 utilization"),
}


def _key():
    return common.require_key("EIA_API_KEY")


def _query(api_key, frequency, length, facets, start=None, end=None):
    parts = [
        f"api_key={urllib.parse.quote(api_key)}",
        f"frequency={urllib.parse.quote(frequency)}",
        "data[0]=value",
        "sort[0][column]=period",
        "sort[0][direction]=desc",
        "offset=0",
        f"length={int(length)}",
    ]
    if start:
        parts.append(f"start={urllib.parse.quote(start)}")
    if end:
        parts.append(f"end={urllib.parse.quote(end)}")
    for k, vals in facets.items():
        if not isinstance(vals, (list, tuple)):
            vals = [vals]
        for v in vals:
            parts.append(f"facets[{k}][]={urllib.parse.quote(str(v))}")
    return "&".join(parts)


def fetch(route, frequency, length, facets=None, start=None, end=None):
    route = route.strip().strip("/")
    q = _query(_key(), frequency, length, facets or {}, start=start, end=end)
    url = f"{BASE}/{route}/data/?{q}"
    payload = common.http_get_json(url)
    resp = payload.get("response") or {}
    rows = []
    for item in resp.get("data") or []:
        rec = dict(item)
        rec["value"] = common.to_float(item.get("value"))
        rec["period"] = item.get("period")
        rows.append(rec)
    meta = {
        "route": route,
        "frequency": frequency,
        "total": resp.get("total"),
        "url": url.split("api_key=")[0] + "api_key=***",
    }
    return rows, meta


def weekly_petroleum(product="crude", limit=12):
    code, label = STOCK_PRODUCTS.get(product.lower(), (None, None))
    if not code:
        raise SystemExit(f"[错误] 未知 --product {product}。可用: {', '.join(STOCK_PRODUCTS)}")
    rows, meta = fetch(
        "petroleum/stoc/wstk",
        "weekly",
        limit,
        {"product": code, "duoarea": "NUS"},
    )
    meta["product"] = label
    return rows, meta


def weekly_gas(limit=12):
    rows, meta = fetch(
        "natural-gas/stor/wkly",
        "weekly",
        limit,
        {"duoarea": "R48", "process": "SWO"},
    )
    if not rows:
        raise RuntimeError("EIA weekly-gas 无 Lower 48 工作库存")
    meta["item"] = "Lower 48 working gas in underground storage"
    return rows, meta


def series(route, facets=None, frequency="weekly", limit=12, start=None, end=None):
    return fetch(route, frequency, limit, facets or {}, start=start, end=end)


def steo(series_ids=None, limit=18):
    ids = series_ids or STEO_DEFAULT
    return fetch("steo", "monthly", limit, {"seriesId": ids})


def weekly_supply(item="production", limit=12):
    code, label = SUPPLY_ITEMS.get((item or "").strip().lower(), (None, None))
    if not code:
        raise SystemExit(f"[错误] 未知 --item {item}。可用: {', '.join(SUPPLY_ITEMS)}")
    rows, meta = fetch("petroleum/sum/sndw", "weekly", limit, {"series": code})
    if not rows:
        raise RuntimeError(f"EIA weekly-supply 无序列 {code}")
    meta["item"] = label
    meta["series"] = code
    return rows, meta


def refinery_padd(padd="all", limit=12):
    raw = (padd or "all").strip().lower()
    if raw == "all":
        ids = [v[0] for v in PADD_UTIL.values()]
        label = "PADD 1-5 utilization"
    else:
        pair = PADD_UTIL.get(raw)
        if not pair:
            raise SystemExit("[错误] --padd 为 all 或 1|2|3|4|5")
        ids, label = [pair[0]], pair[1]
    rows, meta = fetch("petroleum/pnp/wiup", "weekly", limit, {"series": ids})
    if not rows:
        raise RuntimeError(f"EIA refinery 无序列 {ids}")
    meta["padd"] = raw
    meta["item"] = label
    return rows, meta


def prices(commodity="wti", limit=24):
    code, label = PRICE_PRODUCTS.get(commodity.lower(), (None, None))
    if not code:
        raise SystemExit(f"[错误] EIA 价格别名未知: {commodity}。可用: {', '.join(PRICE_PRODUCTS)}")
    rows, meta = fetch(
        "petroleum/pri/spt",
        "weekly",
        limit,
        {"product": code},
    )
    meta["product"] = label
    return rows, meta
