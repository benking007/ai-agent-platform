#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""USDA PSD Online 整库 CSV（无需 Key）与 NASS QuickStats（需 Key）。"""

from __future__ import annotations

import csv
import io
import zipfile

from . import common

PSD_COMMODITY = {
    "wheat": "0410000",
    "corn": "0440000",
    "rice": "0422110",
    "soybean": "2222000",
    "soybeans": "2222000",
    "cotton": "2631000",
    "sugar": "0612000",
    "coffee": "0711100",
    "cocoa": "0722000",
}

PSD_COUNTRY = {
    "world": "99",
    "united states": "US",
    "us": "US",
    "usa": "US",
    "brazil": "BR",
    "br": "BR",
    "china": "CH",
    "cn": "CH",
    "argentina": "AR",
    "ar": "AR",
    "india": "IN",
    "in": "IN",
    "russia": "RS",
    "ru": "RS",
    "ukraine": "UP",
    "ua": "UP",
}

PSD_ZIP = "https://apps.fas.usda.gov/psdonline/downloads/psd_alldata_csv.zip"
NASS_URL = "https://quickstats.nass.usda.gov/api/api_GET/"


def _psd_code(commodity):
    raw = commodity.strip()
    if raw.isdigit():
        return raw
    code = PSD_COMMODITY.get(raw.lower())
    if not code:
        raise SystemExit(f"[错误] 未知 PSD 商品 {commodity}。别名见 references/series.md")
    return code


def psd(commodity, country=None, year=None, limit=200):
    """PSD Online 整库 CSV。不传 --year 取该商品最新市场年度。"""
    code = _psd_code(commodity)
    raw, _, final = common.http_get_bytes(PSD_ZIP, timeout=180)
    zf = zipfile.ZipFile(io.BytesIO(raw))
    text = zf.read(zf.namelist()[0]).decode("utf-8-sig", errors="replace")
    rows = [r for r in csv.DictReader(io.StringIO(text)) if r["Commodity_Code"] == code]
    if not rows:
        raise RuntimeError(f"PSD 无商品 {code}")
    year_s = str(year) if year else max(r["Market_Year"] for r in rows)
    rows = [r for r in rows if r["Market_Year"] == year_s]
    world = False
    if country:
        want = PSD_COUNTRY.get(country.strip().lower(), country.strip())
        if want == "99":
            world = True
        else:
            rows = [r for r in rows if want.lower() in (r["Country_Code"].lower(), r["Country_Name"].lower())]
            if not rows:
                raise RuntimeError(f"PSD {code} {year_s} 无国别 {country}")
    if world:
        agg = {}
        for r in rows:
            k = (r["Attribute_Description"], r["Unit_Description"])
            agg[k] = agg.get(k, 0.0) + (common.to_float(r["Value"]) or 0.0)
        out = [
            {"country": "World (sum)", "marketYear": year_s, "attribute": a, "unit": u, "value": v}
            for (a, u), v in agg.items()
        ]
    else:
        out = [
            {
                "country": r["Country_Name"],
                "countryCode": r["Country_Code"],
                "marketYear": r["Market_Year"],
                "calendarYear": r["Calendar_Year"],
                "month": r["Month"],
                "attribute": r["Attribute_Description"],
                "unit": r["Unit_Description"],
                "value": common.to_float(r["Value"]),
            }
            for r in rows
        ]
    return out[: int(limit)], {"commodity": code, "country": country, "year": year_s, "count": len(out), "url": final}


def nass(commodity, stat="YIELD", year=None, limit=50):
    key = common.require_key("USDA_NASS_API_KEY")
    params = {
        "key": key,
        "commodity_desc": commodity.strip().upper(),
        "statisticcat_desc": stat.strip().upper(),
        "format": "JSON",
        "agg_level_desc": "NATIONAL",
    }
    if year:
        params["year"] = str(year)
    payload = common.http_get_json(NASS_URL, params=params)
    rows = payload.get("data") or []
    if payload.get("error"):
        raise RuntimeError(str(payload["error"]))
    return rows[: int(limit)], {"commodity": commodity, "stat": stat, "year": year, "count": len(rows)}
