#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""GIE AGSI 欧洲气库存 / ALSI LNG 接收站。必须 x-key；200 也会带 error。"""

from __future__ import annotations

from . import common

NAME = "gie"
AGSI = "https://agsi.gie.eu/api"
ALSI = "https://alsi.gie.eu/api"

AGSI_KEEP = (
    "name",
    "code",
    "gasDayStart",
    "gasInStorage",
    "full",
    "injection",
    "withdrawal",
    "trend",
)
ALSI_KEEP = (
    "name",
    "code",
    "gasDayStart",
    "lngInventory",
    "sendOut",
    "dtmi",
    "full",
)


def _area_params(area):
    raw = (area or "eu").strip().lower()
    if raw in ("eu", "ne", "ai"):
        return {"type": raw}
    if len(raw) == 2:
        return {"country": raw}
    raise SystemExit("[错误] --area 为 eu|ne|ai 或两位国别码（de/es/fr）")


def _query(kind, area, limit, start=None, end=None):
    key = common.require_key("GIE_API_KEY")
    size = min(max(int(limit), 1), 300)
    params = _area_params(area)
    params["size"] = str(size)
    params["reverse"] = "true"
    if start:
        params["from"] = start
    if end:
        params["to"] = end
    url = AGSI if kind == "storage" else ALSI
    payload = common.http_get_json(url, headers={"x-key": key}, params=params)
    if payload.get("error"):
        raise RuntimeError(f"GIE {payload.get('error')}: {payload.get('message') or 'access denied'}")
    rows = payload.get("data") or []
    if not isinstance(rows, list):
        raise RuntimeError(f"GIE 返回非列表: {type(rows)}")
    keep = AGSI_KEEP if kind == "storage" else ALSI_KEEP
    out = []
    for rec in rows:
        item = {k: rec.get(k) for k in keep}
        out.append(item)
    if not out:
        raise RuntimeError(f"GIE {kind} 无 {area} 记录")
    return out[: int(limit)], {
        "kind": kind,
        "area": area,
        "dataset": payload.get("dataset"),
        "count": len(out),
    }


def storage(area="eu", limit=30, start=None, end=None):
    return _query("storage", area, limit, start, end)


def lng(area="eu", limit=30, start=None, end=None):
    return _query("lng", area, limit, start, end)
