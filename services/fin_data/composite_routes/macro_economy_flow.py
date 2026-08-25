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

import fcntl
import json
import logging
import os
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Iterator

from fastapi import APIRouter, Query

log = logging.getLogger("fin-data.macro-economy-flow")

router = APIRouter()

TTL_OK = 30 * 60
TTL_FAIL = 5 * 60

_DATA_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data",
    "economy_flow",
)


def _available_years() -> list[int]:
    """可用年度切片列表（按文件名 <year>.json 识别，降序）。"""
    years: list[int] = []
    try:
        for fn in os.listdir(_DATA_DIR):
            if fn.endswith(".json") and fn[:-5].isdigit():
                years.append(int(fn[:-5]))
    except OSError:
        pass
    return sorted(years, reverse=True)


def _resolve_year(year: int | None) -> tuple[int | None, str | None]:
    """把请求年份解析为实际切片。返回 (实际年份, 错误说明)。"""
    years = _available_years()
    if not years:
        return None, "无可用年度切片（data/economy_flow/<year>.json 缺失）"
    if year is None:
        return years[0], None
    if year not in years:
        return None, f"无 {year} 年度切片；可用年份: {years}"
    return year, None


_NARRATIVE_FIELDS = frozenset({"tagline", "role"})
_LABEL_MAX = 80
_VALUE_MAX = 500


def _year_invalid_msg(years: list[int] | None = None) -> str:
    years = _available_years() if years is None else years
    if not years:
        return "暂无年度切片"
    return "年份无效：可用 " + "、".join(str(y) for y in years)


def _load_slice(year: int) -> dict[str, Any] | None:
    """读取指定年度切片（不含覆盖层）。失败返回 None，不伪造。"""
    path = os.path.join(_DATA_DIR, f"{year}.json")
    try:
        if not os.path.exists(path):
            log.error("economy_flow data missing: %s", path)
            return None
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict) or not data.get("nodes"):
            log.error("economy_flow data malformed: %s", path)
            return None
        data.setdefault("meta", {})["year"] = year
        return data
    except Exception as exc:  # noqa: BLE001
        log.exception("economy_flow load fail year=%s: %s", year, exc)
        return None


def _load(year: int) -> dict[str, Any] | None:
    """读取指定年度切片数据（含人工覆盖层）。失败返回 None，不伪造。"""
    data = _load_slice(year)
    if data is None:
        return None
    _apply_overrides(data, year)
    return data


# ---------------------------------------------------------------------------
# 人工维护覆盖层：data/economy_flow/manual_overrides_<year>.json
# 修正/录入人工字段（C 类估算、D 类叙事）时写入覆盖层，不直接改切片，
# 避免破坏历史定稿；读取时叠加。结构：
#   {"year": 2025, "overrides": { "<nodeId>": { "<label>": {"value": "...", "source": "...", "updatedAt": "..."} } }}
# ---------------------------------------------------------------------------

def _overrides_path(year: int) -> str:
    return os.path.join(_DATA_DIR, f"manual_overrides_{year}.json")


def _load_overrides(year: int) -> dict[str, Any]:
    path = _overrides_path(year)
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict) and isinstance(data.get("overrides"), dict):
                return data["overrides"]
    except Exception as exc:  # noqa: BLE001
        log.exception("manual_overrides load fail year=%s: %s", year, exc)
    return {}


def _apply_overrides(data: dict[str, Any], year: int) -> None:
    """把覆盖层叠加进切片：同 label 替换 value（保留 key），新 label 追加；tagline/role 写节点顶层。"""
    overrides = _load_overrides(year)
    if not overrides:
        return
    nodes = {n.get("id"): n for n in (data.get("nodes") or [])}
    for node_id, fields in overrides.items():
        node = nodes.get(node_id)
        if not node or not isinstance(fields, dict):
            continue
        stats = node.setdefault("stats", [])
        stats_by_label = {s.get("label"): s for s in stats}
        for label, meta in fields.items():
            if not isinstance(meta, dict) or "value" not in meta:
                continue
            if label in _NARRATIVE_FIELDS:
                node[label] = meta["value"]
                continue
            if label in stats_by_label:
                stats_by_label[label]["value"] = meta["value"]
                stats_by_label[label]["manual"] = True
            else:
                stats.append({"label": label, "value": meta["value"], "manual": True})


def _save_overrides(year: int, overrides: dict[str, Any]) -> bool:
    """原子写覆盖层：mkstemp + fsync + os.replace，失败不破坏原文件。"""
    path = _overrides_path(year)
    payload = {"year": year, "overrides": overrides}
    fd: int | None = None
    tmp: str | None = None
    try:
        fd, tmp = tempfile.mkstemp(
            prefix=f".manual_overrides_{year}_",
            suffix=".tmp",
            dir=_DATA_DIR,
        )
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fd = None
            json.dump(payload, fh, ensure_ascii=False, indent=1)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        tmp = None
        return True
    except Exception as exc:  # noqa: BLE001
        log.exception("manual_overrides save fail year=%s: %s", year, exc)
        return False
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp is not None and os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


@contextmanager
def _overrides_lock(year: int) -> Iterator[None]:
    """覆盖层文件锁，防止连点保存丢更新。"""
    lock_path = os.path.join(_DATA_DIR, f".manual_overrides_{year}.lock")
    lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        finally:
            os.close(lock_fd)


_cache: dict[str, dict[str, Any]] = {}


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


def _build_full(year: int) -> dict[str, Any]:
    data = _load(year)
    if data is None:
        return {
            "success": False,
            "error": f"economy_flow {year} 年度切片缺失或损坏，未伪造数据",
            "note": f"数据文件缺失（data/economy_flow/{year}.json）",
        }
    meta = dict(data.get("meta") or {})
    meta["dataFile"] = f"{year}.json"
    return {
        "success": True,
        "year": year,
        "availableYears": _available_years(),
        "meta": meta,
        "nodes": data.get("nodes") or [],
        "categoryMeta": data.get("categoryMeta") or {},
        "flows": data.get("flows") or [],
        "directives": data.get("directives") or [],
        "reports": data.get("reports") or {},
        "note": f"静态快照（{meta.get('yearLabel') or f'{year} 年度'}），非实时采集；税收 17.64 万亿含个税 1.62 万亿（居民→财政）+ 企税/增值税 16.02 万亿（民企→财政），不可相加",
    }


def _build_subject(subject: str, year: int) -> dict[str, Any]:
    data = _load(year)
    if data is None:
        return {
            "success": False,
            "error": f"economy_flow {year} 年度切片缺失或损坏，未伪造数据",
            "note": f"数据文件缺失（data/economy_flow/{year}.json）",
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
        "year": year,
        "node": node,
        "inflow": inflow,
        "outflow": outflow,
        "inflowTotal": sum(f.get("amount") or 0 for f in inflow),
        "outflowTotal": sum(f.get("amount") or 0 for f in outflow),
        "report": subject_report,
        "note": "amount 为年度流量（亿元）；stock 为存量口径",
    }


@router.get("/macro-economy-flow")
async def macro_economy_flow(
    subject: str | None = Query(None),
    year: int | None = Query(None, ge=2000, le=2100),
):
    """中国经济资金流动全景图。year 缺省用最新切片；subject 缺省返回全量。"""
    actual_year, year_err = _resolve_year(year)
    if year_err:
        return {"success": False, "error": year_err, "availableYears": _available_years()}
    if subject:
        key = f"subject:{actual_year}:{subject.strip()}"
        hit = _cache_get(key)
        if isinstance(hit, dict):
            return _with_cached_flag(hit)
        data = _build_subject(subject.strip(), actual_year)
    else:
        key = f"full:{actual_year}"
        hit = _cache_get(key)
        if isinstance(hit, dict):
            return _with_cached_flag(hit)
        data = _build_full(actual_year)
    _cache_put(key, data, TTL_OK if data.get("success", True) else TTL_FAIL)
    return data


def _build_compare(a_year: int, b_year: int) -> dict[str, Any]:
    a = _load(a_year)
    b = _load(b_year)
    if a is None or b is None:
        missing = a_year if a is None else b_year
        return {
            "success": False,
            "error": f"{missing} 年度切片缺失或损坏，未伪造数据",
            "note": f"数据文件缺失（data/economy_flow/{missing}.json）",
        }

    a_flows = {f"{f.get('source')}->{f.get('target')}::{f.get('label')}": f for f in (a.get("flows") or [])}
    b_flows = {f"{f.get('source')}->{f.get('target')}::{f.get('label')}": f for f in (b.get("flows") or [])}

    flow_diffs: list[dict[str, Any]] = []
    all_keys = sorted(set(a_flows) | set(b_flows))
    for k in all_keys:
        fa = a_flows.get(k)
        fb = b_flows.get(k)
        amt_a = (fa or {}).get("amount") or 0
        amt_b = (fb or {}).get("amount") or 0
        if amt_a == amt_b and fa and fb:
            continue
        flow_diffs.append(
            {
                "source": (fb or fa).get("source"),
                "target": (fb or fa).get("target"),
                "label": (fb or fa).get("label"),
                "amountA": amt_a,
                "amountB": amt_b,
                "delta": amt_b - amt_a,
                "deltaPct": round((amt_b - amt_a) / amt_a * 100, 1) if amt_a else None,
                "noteA": (fa or {}).get("note", ""),
                "noteB": (fb or {}).get("note", ""),
                "onlyIn": "A" if fa and not fb else ("B" if fb and not fa else "both"),
            }
        )
    flow_diffs.sort(key=lambda x: abs(x["delta"]), reverse=True)

    # 节点 stats 对比（按 nodeId + label 对齐）
    a_nodes = {n.get("id"): n for n in (a.get("nodes") or [])}
    b_nodes = {n.get("id"): n for n in (b.get("nodes") or [])}
    stat_diffs: list[dict[str, Any]] = []
    for nid in sorted(set(a_nodes) | set(b_nodes)):
        na = a_nodes.get(nid) or {}
        nb = b_nodes.get(nid) or {}
        sa = {s.get("label"): s.get("value") for s in (na.get("stats") or [])}
        sb = {s.get("label"): s.get("value") for s in (nb.get("stats") or [])}
        for label in sorted(set(sa) | set(sb)):
            va, vb = sa.get(label), sb.get(label)
            if va == vb:
                continue
            stat_diffs.append(
                {
                    "node": nid,
                    "nodeName": nb.get("name") or na.get("name"),
                    "label": label,
                    "valueA": va,
                    "valueB": vb,
                }
            )

    return {
        "success": True,
        "yearA": a_year,
        "yearB": b_year,
        "flowDiffCount": len(flow_diffs),
        "flowDiffs": flow_diffs[:50],
        "statDiffCount": len(stat_diffs),
        "statDiffs": stat_diffs[:50],
        "note": f"对比 {a_year} → {b_year}；delta 为金额差（亿元）；onlyIn=A/B 表示仅该年度存在此边",
    }


@router.get("/macro-economy-flow/compare")
async def macro_economy_flow_compare(
    from_year: int = Query(..., ge=2000, le=2100, description="基准年度"),
    to_year: int = Query(..., ge=2000, le=2100, description="对比年度"),
):
    """跨年对比：两年度切片资金流金额与节点 stats 变化。"""
    years = _available_years()
    if from_year not in years or to_year not in years:
        return {"success": False, "error": f"可用年份: {years}"}
    key = f"compare:{from_year}:{to_year}"
    hit = _cache_get(key)
    if isinstance(hit, dict):
        return _with_cached_flag(hit)
    data = _build_compare(from_year, to_year)
    _cache_put(key, data, TTL_OK if data.get("success", True) else TTL_FAIL)
    return data


def _build_manual(year: int) -> dict[str, Any]:
    """人工维护清单：全部 stats（含自动/人工标记）+ 叙事字段 + 当前覆盖层。"""
    data = _load(year)
    years = _available_years()
    if data is None:
        return {
            "success": False,
            "error": f"economy_flow {year} 年度切片缺失或损坏",
            "availableYears": years,
            "note": f"数据文件缺失（data/economy_flow/{year}.json）",
        }
    overrides = _load_overrides(year)
    nodes: list[dict[str, Any]] = []
    for n in (data.get("nodes") or []):
        node_id = n.get("id")
        node_ov = overrides.get(node_id) if isinstance(overrides.get(node_id), dict) else {}
        nodes.append(
            {
                "id": node_id,
                "name": n.get("name"),
                "tagline": n.get("tagline"),
                "role": n.get("role"),
                "overridden": {
                    "tagline": isinstance(node_ov.get("tagline"), dict) and "value" in node_ov["tagline"],
                    "role": isinstance(node_ov.get("role"), dict) and "value" in node_ov["role"],
                },
                "stats": [
                    {
                        "label": s.get("label"),
                        "value": s.get("value"),
                        "auto": bool(s.get("key")),
                        "key": s.get("key"),
                        "manual": bool(s.get("manual")),
                    }
                    for s in (n.get("stats") or [])
                ],
            }
        )
    return {
        "success": True,
        "year": year,
        "availableYears": years,
        "nodes": nodes,
        "flows": [
            {
                "source": f.get("source"),
                "target": f.get("target"),
                "label": f.get("label"),
                "amount": f.get("amount"),
                "note": f.get("note"),
            }
            for f in (data.get("flows") or [])
        ],
        "directives": data.get("directives") or [],
        "reports": data.get("reports") or {},
        "manualOverrides": overrides,
        "note": "auto=true 为自动化字段（勿改）；其余为人工维护字段，可修正/录入",
    }


@router.get("/macro-economy-flow/manual")
async def macro_economy_flow_manual(
    year: int | None = Query(None),
):
    """人工维护清单：列出全部人工字段（C 类估算 + D 类叙事），支持前端编辑。"""
    years = _available_years()
    if year is not None and (not isinstance(year, int) or year < 2000 or year > 2100 or year not in years):
        return {"success": False, "error": _year_invalid_msg(years), "availableYears": years}
    actual_year, year_err = _resolve_year(year)
    if year_err:
        return {"success": False, "error": _year_invalid_msg(years), "availableYears": years}
    return _build_manual(actual_year)


def _stat_is_auto(node: dict[str, Any], label: str) -> bool:
    for s in (node.get("stats") or []):
        if s.get("label") == label and s.get("key"):
            return True
    return False


def _revert_override(year: int, node_id: str, label: str) -> dict[str, Any]:
    with _overrides_lock(year):
        overrides = _load_overrides(year)
        node_ov = overrides.get(node_id)
        if not isinstance(node_ov, dict) or label not in node_ov:
            return {"success": False, "error": f"{node_id} · {label} 没有可回滚的覆盖项"}
        node_ov.pop(label, None)
        if not node_ov:
            overrides.pop(node_id, None)
        if not _save_overrides(year, overrides):
            return {"success": False, "error": "覆盖层写入失败"}
    _cache.clear()
    return {
        "success": True,
        "year": year,
        "reverted": {"node": node_id, "label": label},
        "note": "已回滚该覆盖项",
    }


@router.post("/macro-economy-flow/manual")
async def macro_economy_flow_manual_save(payload: dict):
    """保存人工修正/录入，或回滚覆盖项。

    保存：{"year": 2025, "updates": [{"node": "moF", "label": "国债发行", "value": "约 17 万亿"}, ...]}
    叙事：{"year": 2025, "updates": [{"node": "moF", "field": "tagline", "value": "..."}]}
    回滚：{"year": 2025, "op": "revert", "node": "moF", "label": "国债发行"}
    """
    year = payload.get("year")
    years = _available_years()
    if not isinstance(year, int):
        return {"success": False, "error": "需要 year(整数)"}
    if year not in years:
        return {"success": False, "error": _year_invalid_msg(years)}

    if str(payload.get("op") or "").strip() == "revert":
        node_id = str(payload.get("node") or "").strip()
        label = str(payload.get("label") or payload.get("field") or "").strip()
        if not node_id or not label:
            return {"success": False, "error": "revert 需要 node 与 label"}
        return _revert_override(year, node_id, label)

    updates = payload.get("updates")
    if not isinstance(updates, list) or not updates:
        return {"success": False, "error": "需要 year(整数) 与 updates(非空列表)"}

    raw = _load_slice(year)
    if raw is None:
        return {"success": False, "error": f"economy_flow {year} 年度切片缺失或损坏"}
    nodes_by_id = {n.get("id"): n for n in (raw.get("nodes") or [])}
    valid_ids = set(nodes_by_id)
    applied: list[dict[str, Any]] = []

    with _overrides_lock(year):
        overrides = _load_overrides(year)
        for u in updates:
            if not isinstance(u, dict):
                return {"success": False, "error": "updates 每项必须是对象"}
            node_id = str(u.get("node") or "").strip()
            field = str(u.get("field") or u.get("kind") or "").strip()
            label = str(u.get("label") or "").strip()
            value = "" if u.get("value") is None else str(u.get("value")).strip()
            if node_id not in valid_ids:
                return {"success": False, "error": f"未知节点 {node_id}；有效: {sorted(valid_ids)}"}

            narr_key = field if field in _NARRATIVE_FIELDS else (label if label in _NARRATIVE_FIELDS else "")
            if narr_key:
                if not value:
                    return {"success": False, "error": f"node={node_id} 的 {narr_key} 不能为空"}
                if len(value) > _VALUE_MAX:
                    return {"success": False, "error": f"{narr_key} 长度不能超过 {_VALUE_MAX}"}
                overrides.setdefault(node_id, {})[narr_key] = {
                    "value": value,
                    "source": "dashboard 人工维护",
                    "updatedAt": datetime.now().isoformat(timespec="seconds"),
                    "kind": narr_key,
                }
                applied.append({"node": node_id, "field": narr_key, "value": value})
                continue

            if not label or not value:
                return {"success": False, "error": f"node={node_id} 的 label/value 不能为空"}
            if len(label) > _LABEL_MAX:
                return {"success": False, "error": f"label 长度不能超过 {_LABEL_MAX}"}
            if len(value) > _VALUE_MAX:
                return {"success": False, "error": f"value 长度不能超过 {_VALUE_MAX}"}
            node = nodes_by_id.get(node_id) or {}
            if _stat_is_auto(node, label):
                return {"success": False, "error": "自动化字段不可人工覆盖"}
            overrides.setdefault(node_id, {})[label] = {
                "value": value,
                "source": "dashboard 人工维护",
                "updatedAt": datetime.now().isoformat(timespec="seconds"),
            }
            applied.append({"node": node_id, "label": label, "value": value})

        if not _save_overrides(year, overrides):
            return {"success": False, "error": "覆盖层写入失败"}
    _cache.clear()
    return {
        "success": True,
        "year": year,
        "applied": applied,
        "note": "已写入人工覆盖层；自动化字段不受影响",
    }
