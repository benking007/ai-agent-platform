#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""半导体 HS 贸易：Eurostat Comext。"""

from __future__ import annotations

from . import common

NAME = "trade"

HS = {
    "8541": "半导体器件",
    "8542": "集成电路",
    "8471": "自动数据处理设备（含服务器）",
    "8486": "半导体制造设备",
    "3818": "已掺杂电子用化学元素（硅片，不含光刻胶）",
}


def _hs(cmd):
    raw = str(cmd).replace(".", "").strip()
    if raw.lower() in ("ic", "chip", "chips"):
        return "8542"
    if raw.lower() in ("device", "devices", "discrete"):
        return "8541"
    if raw.lower() in ("wfe", "equipment", "eqp"):
        return "8486"
    if raw.lower() in ("wafer", "wafers", "si"):
        return "3818"
    return raw


def eurostat(cn="8542", period=None, reporter="EU27_2020", partner="CN", flow="2", limit=50):
    cmd = _hs(cn)
    url = "https://ec.europa.eu/eurostat/api/comext/dissemination/statistics/1.0/data/ds-045409"
    params = {
        "lang": "EN",
        "format": "JSON",
        "reporter": reporter,
        "partner": partner,
        "product": cmd,
        "flow": flow,
        "freq": "M",
        "indicators": "VALUE_IN_EUROS",
    }
    if period:
        params["time"] = period.replace("-", "")
        if len(params["time"]) == 6:
            params["time"] = params["time"][:4] + "-" + params["time"][4:]
    payload = common.http_get_json(url, params=params, timeout=90)
    value = payload.get("value") or {}
    dim = payload.get("dimension") or {}
    ids = payload.get("id") or list(dim.keys())
    sizes = payload.get("size") or []
    time_cat = ((dim.get("time") or {}).get("category") or {}).get("index") or {}
    time_inv = {int(v): k for k, v in time_cat.items()}
    time_pos = ids.index("time") if "time" in ids else (len(ids) - 1)

    def _time_of(key):
        n = int(str(key).split(":")[-1] if ":" in str(key) else key)
        if sizes and time_pos is not None:
            coords = []
            x = n
            for s in reversed([int(z) for z in sizes]):
                coords.append(x % s)
                x //= s
            coords.reverse()
            n = coords[time_pos]
        return time_inv.get(n, time_inv.get(str(n)))

    out = []
    for key, val in value.items():
        out.append(
            {
                "period": _time_of(key),
                "reporter": reporter,
                "partner": partner,
                "hs": cmd,
                "flow": "exports" if str(flow) == "2" else "imports",
                "value_eur": common.to_float(val),
            }
        )
    out.sort(key=lambda r: r["period"], reverse=True)
    out = out[: int(limit)]
    if not out:
        raise RuntimeError(f"Eurostat Comext 无 CN {cmd} 数据。dataset=ds-045409")
    return out, {"dataset": "ds-045409", "hs": cmd, "hs_name": HS.get(cmd, ""), "count": len(out)}
