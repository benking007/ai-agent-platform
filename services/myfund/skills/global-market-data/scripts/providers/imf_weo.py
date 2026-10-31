#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""IMF WEO，SDMX 3.0 CSV。无 key。"""

from __future__ import annotations

import csv
import io

from .common import http_get_text, to_float

NAME = "imf_weo"
BASE = "https://api.imf.org/external/sdmx/3.0/data/dataflow/IMF.RES/WEO/+"

ALIASES = {
    "gdp": "NGDP_RPCH",
    "real_gdp": "NGDP_RPCH",
    "inflation": "PCPIPCH",
    "cpi": "PCPIPCH",
    "unemployment": "LUR",
    "unrate": "LUR",
    "cab": "BCA_NGDPD",
    "current_account": "BCA_NGDPD",
    "debt": "GGXWDG_NGDP",
}


def _code(series: str) -> str:
    raw = str(series).strip()
    if raw.upper() in {v for v in ALIASES.values()}:
        return raw.upper()
    code = ALIASES.get(raw.lower())
    if not code:
        raise RuntimeError(
            f"未知 IMF WEO 指标 {series}。别名: {', '.join(ALIASES)}，或直接用 NGDP_RPCH/PCPIPCH/LUR"
        )
    return code


def weo(series="gdp", country="USA", limit=12, start=None):
    code = _code(series)
    iso = str(country).strip().upper()
    url = f"{BASE}/{iso}.{code}"
    text = http_get_text(url, headers={"Accept": "text/csv"}, timeout=60)
    reader = csv.DictReader(io.StringIO(text))
    rows = []
    for rec in reader:
        period = (rec.get("TIME_PERIOD") or "").strip()
        if start and period and period < str(start)[:4]:
            continue
        val = to_float(rec.get("OBS_VALUE"))
        if val is None:
            continue
        rows.append(
            {
                "date": period,
                "value": val,
                "country": rec.get("COUNTRY") or iso,
                "indicator": rec.get("INDICATOR") or code,
                "freq": rec.get("FREQUENCY") or "A",
            }
        )
    rows.sort(key=lambda r: r["date"] or "", reverse=True)
    rows = rows[: int(limit)]
    if not rows:
        raise RuntimeError(f"IMF WEO 无数据: {iso}.{code}")
    return rows, f"{iso}.{code}"
