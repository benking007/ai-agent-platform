#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FRED 半导体产业统计（工业生产/产能/利用率/PPI/订单）。"""

from __future__ import annotations

from . import common

NAME = "fred"
BASE = "https://api.stlouisfed.org/fred/series/observations"

SERIES = {
    "ipg3344s": ("IPG3344S", "工业生产 半导体及其他电子元件 NAICS 3344", "index 2017=100"),
    "ip": ("IPG3344S", "工业生产 半导体及其他电子元件 NAICS 3344", "index 2017=100"),
    "capg3344s": ("CAPG3344S", "产能 半导体及其他电子元件", "index 2017=100"),
    "capacity": ("CAPG3344S", "产能 半导体及其他电子元件", "index 2017=100"),
    "caputlg3344s": ("CAPUTLG3344S", "产能利用率 半导体及其他电子元件", "percent"),
    "utilization": ("CAPUTLG3344S", "产能利用率 半导体及其他电子元件", "percent"),
    "pcu3344133441": ("PCU3344133441", "PPI 半导体及其他电子元件制造", "index"),
    "ppi": ("PCU3344133441", "PPI 半导体及其他电子元件制造", "index"),
    "a34sno": ("A34SNO", "制造商新订单 半导体及相关", "USD million"),
    "neworders": ("A34SNO", "制造商新订单 半导体及相关", "USD million"),
    "a34svs": ("A34SVS", "制造商出货 半导体及相关", "USD million"),
    "shipments": ("A34SVS", "制造商出货 半导体及相关", "USD million"),
    "a34sti": ("A34STI", "制造商库存 半导体及相关", "USD million"),
    "inventories": ("A34STI", "制造商库存 半导体及相关", "USD million"),
    "ces3133440001": ("CES3133440001", "就业 半导体及其他电子元件", "thousands"),
    "employment": ("CES3133440001", "就业 半导体及其他电子元件", "thousands"),
}


def observations(series="ipg3344s", limit=24):
    key = common.require_key("FRED_API_KEY")
    spec = SERIES.get(series.strip().lower())
    if spec is None:
        sid = series.strip().upper()
        label, unit = sid, ""
    else:
        sid, label, unit = spec
    payload = common.http_get_json(
        BASE,
        params={
            "series_id": sid,
            "api_key": key,
            "file_type": "json",
            "sort_order": "desc",
            "limit": int(limit),
        },
    )
    obs = payload.get("observations") or []
    if not obs:
        raise RuntimeError(f"FRED 无序列 {sid}")
    rows = []
    for o in obs:
        val = common.to_float(o.get("value"))
        if val is None:
            continue
        rows.append({"period": o.get("date"), "value": val, "series_id": sid, "label": label, "unit": unit})
    return rows, {"series_id": sid, "label": label, "count": len(rows)}
