#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Silicon Analysts 免费读接口。第三方估算，不是官方统计。"""

from __future__ import annotations

from . import common

NAME = "sa"
BASE = "https://siliconanalysts.com/api/v1"

ENDPOINTS = {
    "fabs": "/fabs",
    "allocation": "/allocation",
    "wfe": "/wfe-signals",
    "fab-events": "/fab-events",
    "policy": "/policy-events",
    "hbm-pricing": "/market-data/hbm-pricing",
    "wafer-pricing": "/foundry/wafer-pricing",
}


def _headers():
    h = {"Accept": "application/json"}
    key = common.get_key("SA_API_KEY")
    if key:
        h["Authorization"] = f"Bearer {key}"
    return h


def _flatten(obj, prefix=""):
    rows = []
    if isinstance(obj, list):
        for item in obj:
            rows.extend(_flatten(item, prefix))
        return rows
    if not isinstance(obj, dict):
        return [{"field": prefix or "value", "value": obj}]
    # list-like payload
    for key in ("data", "rows", "items", "results", "fabs", "events", "points"):
        if isinstance(obj.get(key), list) and obj[key] and isinstance(obj[key][0], dict):
            return obj[key]
    if all(not isinstance(v, (dict, list)) for v in obj.values()):
        return [obj]
    # nested
    out = []
    for k, v in obj.items():
        if k in ("success", "meta"):
            continue
        if isinstance(v, list) and v and isinstance(v[0], dict):
            out.extend(v)
        elif isinstance(v, dict):
            out.extend(_flatten(v, k))
    return out or [obj]


def fetch(what="fabs", limit=50):
    path = ENDPOINTS.get(what)
    if not path:
        raise SystemExit(f"[错误] sa 子命令为 {'|'.join(ENDPOINTS)}")
    payload = common.http_get_json(BASE + path, headers=_headers(), timeout=60)
    if isinstance(payload, dict) and payload.get("success") is False:
        raise RuntimeError(payload.get("error") or payload.get("message") or "Silicon Analysts 失败")
    meta = payload.get("meta") if isinstance(payload, dict) else {}
    rows = _flatten(payload)
    rows = rows[: int(limit)]
    note = "第三方估算。点内 data_type/confidence/source_name 必须保留；不得与 WSTS/SIA 混用。"
    if meta.get("tier") in ("anonymous", "free") or meta.get("history_access"):
        note += f" tier={meta.get('tier')} history={meta.get('history_access')}"
    return rows, {
        "endpoint": BASE + path,
        "note": note,
        "as_of": meta.get("as_of"),
        "count": len(rows),
        "meta": {k: meta[k] for k in ("mode", "as_of", "tier", "fabs", "count", "truncated") if k in meta},
    }
