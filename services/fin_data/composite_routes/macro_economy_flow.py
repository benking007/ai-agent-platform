"""/api/v1/composite/macro-economy-flow — 中国经济资金流动全景图。

数据源：cn-economy-flow（https://github.com/OrangesHuang/cn-economy-flow）
整合为 fin-data composite 端点：节点（经济主体）/ 资金流边 / 政策指令 /
部门解读报告。数据为 2025 年度 / 2025 年末公开统计快照（财政部、人民银行、
统计局口径），非实时采集——只读静态 JSON，不触发采集。

端点：
  GET /macro-economy-flow                全景图全量（meta/nodes/flows/directives/reports）
  GET /macro-economy-flow?subject=<id>   单主体视图（节点 + 流入/流出边 + 解读报告）

口径说明：
  - flows[].amount 为年度流量（亿元）；stock 为存量口径（标注"年末存量"）
  - 税收拆分提醒：17.64 万亿 = 个人所得税（居民→财政部 1.62 万亿）+
    企业所得税/增值税等（民企→财政部 16.02 万亿），同一笔税收两种视角，不可相加
"""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any

from fastapi import APIRouter, Query

log = logging.getLogger("fin-data.macro-economy-flow")

router = APIRouter()

TTL_OK = 30 * 60
TTL_FAIL = 5 * 60

_DATA_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data",
    "economy_flow",
    "economy_flow_data.json",
)

_cache: dict[str, dict[str, Any]] = {}


def _load() -> dict[str, Any] | None:
    """读取静态数据文件。失败返回 None，不伪造。"""
    try:
        if not os.path.exists(_DATA_PATH):
            log.error("economy_flow data missing: %s", _DATA_PATH)
            return None
        with open(_DATA_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict) or not data.get("nodes"):
            log.error("economy_flow data malformed: %s", _DATA_PATH)
            return None
        return data
    except Exception as exc:  # noqa: BLE001
        log.exception("economy_flow load fail: %s", exc)
        return None


def _cache_get(key: str) -> dict[str, Any] | None:
    hit = _cache.get(key)
    if not hit:
        return None
    if time.time() - hit["ts"] > hit["ttl"]:
        _cache.pop(key, None)
        return None
    return hit["data"]


def _cache_put(key: str, data: dict[str, Any], ttl: int) -> None:
    _cache[key] = {"data": data, "ts": time.time(), "ttl": ttl}


def _with_cached_flag(data: dict[str, Any]) -> dict[str, Any]:
    out = dict(data)
    out["_cached"] = True
    return out


def _build_full() -> dict[str, Any]:
    data = _load()
    if data is None:
        return {
            "success": False,
            "error": "economy_flow 数据文件缺失或损坏，未伪造数据",
            "note": "数据文件缺失（data/economy_flow/economy_flow_data.json）",
        }
    meta = dict(data.get("meta") or {})
    meta["dataFile"] = os.path.basename(_DATA_PATH)
    return {
        "success": True,
        "meta": meta,
        "nodes": data.get("nodes") or [],
        "categoryMeta": data.get("categoryMeta") or {},
        "flows": data.get("flows") or [],
        "directives": data.get("directives") or [],
        "reports": data.get("reports") or {},
        "note": "静态快照（2025 年度/年末），非实时采集；税收 17.64 万亿含个税 1.62 万亿（居民→财政）+ 企税/增值税 16.02 万亿（民企→财政），不可相加",
    }


def _build_subject(subject: str) -> dict[str, Any]:
    data = _load()
    if data is None:
        return {
            "success": False,
            "error": "economy_flow 数据文件缺失或损坏，未伪造数据",
            "note": "数据文件缺失（data/economy_flow/economy_flow_data.json）",
        }
    nodes: list[dict[str, Any]] = data.get("nodes") or []
    flows: list[dict[str, Any]] = data.get("flows") or []
    reports: dict[str, Any] = data.get("reports") or {}

    node = next((n for n in nodes if n.get("id") == subject), None)
    if node is None:
        ids = [n.get("id") for n in nodes]
        return {"success": False, "error": f"未知主体 {subject}", "validIds": ids}

    inflow = [f for f in flows if f.get("target") == subject]
    outflow = [f for f in flows if f.get("source") == subject]
    subject_report = next(
        (r for r in (reports.get("subjects") or []) if r.get("nodeId") == subject),
        None,
    )
    return {
        "success": True,
        "node": node,
        "inflow": inflow,
        "outflow": outflow,
        "inflowTotal": sum(f.get("amount") or 0 for f in inflow),
        "outflowTotal": sum(f.get("amount") or 0 for f in outflow),
        "report": subject_report,
        "note": "amount 为年度流量（亿元）；stock 为存量口径",
    }


@router.get("/macro-economy-flow")
async def macro_economy_flow(subject: str | None = Query(None)):
    """中国经济资金流动全景图。subject 缺省返回全量；给 id 返回单主体视图。"""
    if subject:
        key = f"subject:{subject.strip()}"
        hit = _cache_get(key)
        if isinstance(hit, dict):
            return _with_cached_flag(hit)
        data = _build_subject(subject.strip())
    else:
        key = "full"
        hit = _cache_get(key)
        if isinstance(hit, dict):
            return _with_cached_flag(hit)
        data = _build_full()
    _cache_put(key, data, TTL_OK if data.get("success", True) else TTL_FAIL)
    return data
