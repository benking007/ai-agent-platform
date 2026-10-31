#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""黄金：IMF IL 官方储备/购金，BGS 矿山产量。"""

from __future__ import annotations

from . import bgs as bgs_p
from . import common
from . import imf as imf_p

NAME = "gold"
IL_BASE = "https://api.imf.org/external/sdmx/3.0/data/dataflow/IMF.STA/IL/+"
INDICATOR = "RGV_REVS"
UNIT = "FTO"
OZ_PER_TONNE = 32150.7465686

COUNTRY = {
    "cn": "CHN",
    "china": "CHN",
    "us": "USA",
    "usa": "USA",
    "united states": "USA",
    "ru": "RUS",
    "russia": "RUS",
    "in": "IND",
    "india": "IND",
    "tr": "TUR",
    "turkey": "TUR",
    "de": "DEU",
    "germany": "DEU",
    "it": "ITA",
    "italy": "ITA",
    "fr": "FRA",
    "france": "FRA",
    "ch": "CHE",
    "switzerland": "CHE",
    "jp": "JPN",
    "japan": "JPN",
    "gb": "GBR",
    "uk": "GBR",
    "united kingdom": "GBR",
    "pl": "POL",
    "poland": "POL",
    "kz": "KAZ",
    "kazakhstan": "KAZ",
    "sa": "SAU",
    "saudi": "SAU",
    "saudi arabia": "SAU",
}


def _iso3(country):
    raw = (country or "").strip()
    if not raw:
        raise SystemExit("[错误] gold 必须 --country")
    if len(raw) == 3 and raw.isalpha():
        return raw.upper()
    code = COUNTRY.get(raw.lower())
    if not code:
        raise SystemExit(f"[错误] 未知黄金国别 {country}。用 ISO2/ISO3 或常用英文名")
    return code


def _period(raw):
    s = (raw or "").strip()
    if "-M" in s:
        y, m = s.split("-M", 1)
        return f"{y}-{m.zfill(2)}"
    return s


def _ounces(payload):
    data = payload.get("data") or payload
    datasets = data.get("dataSets") or []
    structures = data.get("structures") or []
    if not datasets or not structures:
        raise RuntimeError("IMF IL 无 dataSets")
    st = structures[0]
    times = ((st.get("dimensions") or {}).get("observation") or [{}])[0].get("values") or []
    periods = [_period(t.get("value") or t.get("id")) for t in times]
    series = datasets[0].get("series") or {}
    if not series:
        raise RuntimeError("IMF IL 无黄金储备观测")
    rows = []
    for body in series.values():
        for key, val in (body.get("observations") or {}).items():
            try:
                idx = int(key)
            except ValueError:
                continue
            oz = common.to_float(val[0] if isinstance(val, list) else val)
            if oz is None:
                continue
            period = periods[idx] if idx < len(periods) else str(key)
            rows.append({"period": period, "ounces": oz, "tonnes": oz / OZ_PER_TONNE})
    if not rows:
        raise RuntimeError("IMF IL 黄金储备为空")
    rows.sort(key=lambda r: r["period"] or "")
    return rows


def _fetch(country, limit):
    iso = _iso3(country)
    url = f"{IL_BASE}/{iso}.{INDICATOR}.{UNIT}.M"
    payload = common.http_get_json(
        url,
        headers=imf_p._headers(),
        params={"lastNObservations": str(max(int(limit), 1) + 1)},
    )
    rows = _ounces(payload)
    return iso, rows


def reserves(country, limit=24):
    iso, rows = _fetch(country, limit)
    rows = rows[-int(limit) :]
    rows.reverse()
    return rows, {
        "country": iso,
        "indicator": INDICATOR,
        "unit": "fine troy ounces / tonnes",
        "source": "IMF IL",
        "count": len(rows),
    }


def purchases(country, limit=12):
    iso, rows = _fetch(country, int(limit) + 1)
    out = []
    prev = None
    for rec in rows:
        item = {
            "period": rec["period"],
            "ounces": rec["ounces"],
            "tonnes": rec["tonnes"],
            "change_ounces": None if prev is None else rec["ounces"] - prev["ounces"],
            "change_tonnes": None if prev is None else rec["tonnes"] - prev["tonnes"],
        }
        out.append(item)
        prev = rec
    out = [r for r in out if r["change_ounces"] is not None]
    out.reverse()
    rows = out[: int(limit)]
    return rows, {
        "country": iso,
        "indicator": INDICATOR,
        "note": "购金=官方储备月末存量差额，不是成交单",
        "source": "IMF IL",
        "count": len(rows),
    }


def production(country=None, limit=20):
    rows, meta = bgs_p.minerals("gold", country=country, limit=limit)
    meta["source"] = "BGS"
    meta["note"] = "矿山产量，单位见 units（黄金多为 kilograms）"
    return rows, meta
