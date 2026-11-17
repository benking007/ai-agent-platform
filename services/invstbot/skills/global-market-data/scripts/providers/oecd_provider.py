#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""OECD Economic Outlook SDMX CSV。无 key。"""

from __future__ import annotations

import csv
import io

from .common import http_get_text, to_float

NAME = "oecd"
BASE = "https://sdmx.oecd.org/public/rest/data/OECD.ECO.MAD,DSD_EO@DF_EO"

ALIASES = {
    "gdp": "GDPV_ANNPCT",
    "real_gdp": "GDPV_ANNPCT",
    "unemployment": "UNR",
    "unrate": "UNR",
    "cab": "CBGDPR",
    "current_account": "CBGDPR",
}


def _code(series: str) -> str:
    raw = str(series).strip()
    if raw.upper() in {v for v in ALIASES.values()}:
        return raw.upper()
    code = ALIASES.get(raw.lower())
    if not code:
        raise RuntimeError(
            f"未知 OECD EO 指标 {series}。别名: {', '.join(ALIASES)}，或直接用 GDPV_ANNPCT/UNR"
        )
    return code


def outlook(series="gdp", country="USA", limit=12, start=None):
    code = _code(series)
    iso = str(country).strip().upper()
    start_year = (str(start)[:4] if start else "2000")
    url = (
        f"{BASE}/{iso}.{code}.A"
        f"?startPeriod={start_year}&dimensionAtObservation=AllDimensions&format=csvfilewithlabels"
    )
    text = http_get_text(url, timeout=60)
    reader = csv.DictReader(io.StringIO(text))
    rows = []
    for rec in reader:
        period = (rec.get("TIME_PERIOD") or "").strip()
        val = to_float(rec.get("OBS_VALUE"))
        if val is None:
            continue
        rows.append(
            {
                "date": period,
                "value": val,
                "country": rec.get("REF_AREA") or iso,
                "indicator": rec.get("MEASURE") or code,
                "freq": rec.get("FREQ") or "A",
            }
        )
    rows.sort(key=lambda r: r["date"] or "", reverse=True)
    rows = rows[: int(limit)]
    if not rows:
        raise RuntimeError(f"OECD EO 无数据: {iso}.{code}")
    return rows, f"{iso}.{code}"
