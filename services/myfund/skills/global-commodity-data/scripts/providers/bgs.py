#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""BGS World Mineral Statistics OGC API。"""

from __future__ import annotations

from . import common

NAME = "bgs"
ITEMS = "https://ogcapi.bgs.ac.uk/collections/world-mineral-statistics/items"

# 官网 bgs_commodity_trans 用 "copper, mine" 这种写法
COMMODITY = {
    "aluminum": "aluminium, primary",
    "aluminium": "aluminium, primary",
    "bauxite": "bauxite",
    "alumina": "alumina",
    "copper": "copper, mine",
    "zinc": "zinc, mine",
    "lead": "lead, mine",
    "nickel": "nickel, mine",
    "tin": "tin, mine",
    "iron ore": "iron ore",
    "iron": "iron ore",
    "gold": "gold, mine",
    "silver": "silver, mine",
    "coal": "coal",
}


def minerals(commodity="copper", country=None, limit=20):
    raw = commodity.strip()
    name = COMMODITY.get(raw.lower(), raw)
    params = {
        "f": "json",
        "limit": str(int(limit)),
        "bgs_commodity_trans": name,
        "sortby": "-year",
    }
    if country:
        code = country.strip().upper()
        if len(code) == 2:
            params["country_iso2_code"] = code
        else:
            params["country_trans"] = country.strip()
    payload = common.http_get_json(ITEMS, params=params)
    feats = payload.get("features") or []
    rows = []
    for ft in feats:
        props = ft.get("properties") or {}
        rows.append(
            {
                "year": props.get("year"),
                "country": props.get("country_trans"),
                "iso2": props.get("country_iso2_code"),
                "commodity": props.get("bgs_commodity_trans"),
                "statistic": props.get("bgs_statistic_type_trans"),
                "quantity": common.to_float(props.get("quantity")),
                "units": props.get("units"),
                "precision": props.get("data_precision_description"),
            }
        )
    if not rows:
        raise RuntimeError(f"BGS 无记录 commodity={name} country={country}")
    return rows, {"commodity": name, "country": country, "matched": payload.get("numberMatched"), "count": len(rows)}
