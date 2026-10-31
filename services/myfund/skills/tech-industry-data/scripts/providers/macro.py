#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Eurostat 电子工业生产指数。"""

from __future__ import annotations

from . import common

NAME = "macro"


def eurostat_ip(nace="C26", limit=24):
    url = "https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/STS_INPR_M"
    payload = common.http_get_json(
        url,
        params={
            "geo": "EU27_2020",
            "nace_r2": nace,
            "s_adj": "SCA",
            "unit": "I21",
            "freq": "M",
            "lang": "EN",
            "format": "JSON",
        },
        timeout=90,
    )
    value = payload.get("value") or {}
    dim = payload.get("dimension") or {}
    time_idx = ((dim.get("time") or {}).get("category") or {}).get("index") or {}
    time_inv = {v: k for k, v in time_idx.items()}
    rows = []
    for key, val in value.items():
        parts = str(key).split(":")
        t_idx = int(parts[-1])
        rows.append(
            {
                "period": time_inv.get(t_idx, str(t_idx)),
                "value": common.to_float(val),
                "nace": nace,
                "geo": "EU27_2020",
                "unit": "index 2021=100",
                "s_adj": "SCA",
            }
        )
    rows.sort(key=lambda r: r["period"], reverse=True)
    rows = [r for r in rows if r["value"] is not None][: int(limit)]
    if not rows:
        raise RuntimeError(f"Eurostat STS_INPR_M 无 NACE {nace} 数据")
    return rows, {"dataset": "STS_INPR_M", "nace": nace, "count": len(rows)}
