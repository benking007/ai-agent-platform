#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""IMF PCPS，SDMX 3.0。"""

from __future__ import annotations

from . import common

NAME = "imf"
BASE = "https://api.imf.org/external/sdmx/3.0/data/dataflow/IMF.RES/PCPS/+"

ALIASES = {
    "crude": "POILAPSP",
    "oil": "POILAPSP",
    "brent": "POILBRE",
    "wti": "POILWTI",
    "coal": "PCOALAU",
    "coal_au": "PCOALAU",
    "coal_sa": "PCOALSA",
    "copper": "PCOPP",
    "aluminum": "PALUM",
    "aluminium": "PALUM",
    "nickel": "PNICK",
    "zinc": "PZINC",
    "lead": "PLEAD",
    "tin": "PTIN",
    "iron_ore": "PIORECR",
    "iron": "PIORECR",
    "gold": "PGOLD",
    "silver": "PSILVER",
    "wheat": "PWHEAMT",
    "corn": "PMAIZMT",
    "maize": "PMAIZMT",
    "soybean": "PSOYB",
    "soybeans": "PSOYB",
    "sugar": "PSUGAISA",
    "coffee": "PCOFFOTM",
}


def _indicator(commodity):
    raw = commodity.strip()
    if raw.upper().startswith("P") and raw.isupper() or raw.upper() in {v for v in ALIASES.values()}:
        return raw.upper()
    code = ALIASES.get(raw.lower())
    if not code:
        raise SystemExit(f"[错误] 未知 IMF 商品 {commodity}。可用别名: {', '.join(ALIASES)} 或 PCPS 码")
    return code


def _headers():
    return {"Accept": "application/vnd.sdmx.data+json;version=2.0.0, application/json"}


def _obs_from_sdmx(payload):
    data = payload.get("data") or payload
    datasets = data.get("dataSets") or []
    structures = data.get("structures") or data.get("structure")
    if not datasets:
        raise RuntimeError("IMF PCPS 无 dataSets")

    time_values = []
    if isinstance(structures, list) and structures:
        dims = (structures[0].get("dimensions") or {})
        obs_dims = dims.get("observation") or dims.get("observationDimension") or []
        if obs_dims:
            time_values = [v.get("id") or v.get("value") for v in (obs_dims[0].get("values") or [])]
        elif (dims.get("series") or dims.get("dataSet")):
            pass
    elif isinstance(structures, dict):
        dims = ((structures.get("dimensions") or {}).get("observation") or [])
        if dims:
            time_values = [v.get("id") for v in (dims[0].get("values") or [])]

    rows = []
    ds0 = datasets[0]
    observations = ds0.get("observations")
    if observations:
        for key, val in observations.items():
            idx = int(str(key).split(":")[-1])
            period = time_values[idx] if idx < len(time_values) else str(key)
            price = common.to_float(val[0] if isinstance(val, list) else val)
            rows.append({"period": period, "price": price})
        return rows

    series = ds0.get("series") or {}
    if not time_values:
        dims = {}
        if isinstance(structures, list) and structures:
            dims = structures[0].get("dimensions") or {}
        elif isinstance(structures, dict):
            dims = structures.get("dimensions") or {}
        obs = dims.get("observation") or []
        if obs:
            time_values = [v.get("id") for v in (obs[0].get("values") or [])]
    for _sid, body in series.items():
        obs = body.get("observations") or {}
        for key, val in obs.items():
            try:
                idx = int(key)
            except ValueError:
                idx = None
            period = time_values[idx] if idx is not None and idx < len(time_values) else str(key)
            price = common.to_float(val[0] if isinstance(val, list) else val)
            rows.append({"period": period, "price": price})
    return rows


def prices(commodity="POILWTI", limit=24, start=None):
    code = _indicator(commodity)
    # COUNTRY.INDICATOR.DATA_TRANSFORMATION.FREQUENCY
    key = f"G001.{code}.USD.M"
    url = f"{BASE}/{key}"
    params = {}
    if start:
        params["startPeriod"] = start
    payload = common.http_get_json(url, headers=_headers(), params=params or None)
    rows = _obs_from_sdmx(payload)
    rows.sort(key=lambda r: r["period"] or "", reverse=True)
    for r in rows:
        r["indicator"] = code
    return rows[: int(limit)], {"indicator": code, "key": key, "count": len(rows)}
