#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Eurostat JSON-stat。无 key。GDP / HICP / 失业率。"""

from __future__ import annotations

from .common import http_get_json, to_float

NAME = "eurostat"
BASE = "https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data"

DATASETS = {
    "gdp": {
        "dataset": "namq_10_gdp",
        "params": {"na_item": "B1GQ", "unit": "CLV_PCH_PRE", "s_adj": "SCA", "freq": "Q"},
        "unit": "qoq %",
    },
    "hicp": {
        "dataset": "prc_hicp_manr",
        "params": {"coicop": "CP00", "unit": "RCH_A", "freq": "M"},
        "unit": "yoy %",
    },
    "inflation": {
        "dataset": "prc_hicp_manr",
        "params": {"coicop": "CP00", "unit": "RCH_A", "freq": "M"},
        "unit": "yoy %",
    },
    "unemployment": {
        "dataset": "une_rt_m",
        "params": {"s_adj": "SA", "age": "TOTAL", "unit": "PC_ACT", "sex": "T", "freq": "M"},
        "unit": "%",
    },
    "unrate": {
        "dataset": "une_rt_m",
        "params": {"s_adj": "SA", "age": "TOTAL", "unit": "PC_ACT", "sex": "T", "freq": "M"},
        "unit": "%",
    },
}


def _rows(payload, extra, limit):
    value = payload.get("value") or {}
    dim = payload.get("dimension") or {}
    ids = payload.get("id") or []
    time_idx = ((dim.get("time") or {}).get("category") or {}).get("index") or {}
    time_inv = {v: k for k, v in time_idx.items()}
    time_pos = ids.index("time") if "time" in ids else len(ids) - 1
    rows = []
    for key, val in value.items():
        parts = str(key).split(":")
        t = int(parts[time_pos] if time_pos < len(parts) else parts[-1])
        rows.append({"date": time_inv.get(t, str(t)), "value": to_float(val), **extra})
    rows = [r for r in rows if r["value"] is not None]
    rows.sort(key=lambda r: r["date"] or "", reverse=True)
    return rows[: int(limit)]


def series(name="hicp", geo="EA", limit=24):
    spec = DATASETS.get(str(name).lower())
    if not spec:
        raise RuntimeError(f"未知 Eurostat 指标 {name}。可用: {', '.join(DATASETS)}")
    params = dict(spec["params"])
    params.update({
        "geo": geo,
        "lang": "EN",
        "format": "JSON",
        "lastTimePeriod": str(max(int(limit), 1)),
    })
    payload = http_get_json(f"{BASE}/{spec['dataset']}", params=params, timeout=90)
    extra = {"geo": geo, "dataset": spec["dataset"], "unit": spec["unit"]}
    rows = _rows(payload, extra, limit)
    if not rows:
        raise RuntimeError(f"Eurostat {spec['dataset']} 无数据 geo={geo}")
    return rows, f"{spec['dataset']}.{geo}"
