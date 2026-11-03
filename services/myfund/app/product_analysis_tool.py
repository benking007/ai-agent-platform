"""Typed stock-analysis tool contracts and loss-aware JSON projections.

The data service owns identity resolution, module collection and snapshots. This
adapter never generates a report, guesses an endpoint, or clips JSON strings.
"""
from __future__ import annotations

import json
import re
from typing import Any

ANALYSIS_PATH = "/api/v1/composite/product-analysis"
SECTION_PATH = ANALYSIS_PATH + "/section"
SECTIONS = ("quote", "fundamentals", "valuation", "events", "ownership", "technicals", "specialty")
FOCUSES = ("overview", "fundamental", "trading", "risk")
PREFERENCE_RULE = (
    "股票研究若已挂载 product_analysis，优先用它按标的和研究目的获取结构化数据；"
    "需要更多证据时用 product_analysis_section 按返回的 snapshot_id/section 续查。"
    "这两个工具只取数，不额外生成 AI 报告；依照各模块时间、单位、缺项和限制分析，"
    "不把未覆盖或未命中当作事实不存在。基金、黄金等非股票沿用对应专用工具。"
)


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def analysis_params(args: dict) -> dict:
    query = args.get("query")
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= 160:
        raise ValueError("query 必须是 1–160 字的股票代码或名称")
    result = {"query": query.strip()}
    for key in ("market", "exchange"):
        value = args.get(key)
        if value is None or value == "":
            continue
        if not isinstance(value, str):
            raise ValueError(f"{key} 必须是字符串")
        value = value.strip().upper()
        if key == "market" and value not in {"CN", "HK", "US"}:
            raise ValueError("market 仅支持 CN、HK、US；本期仅支持股票")
        if key == "exchange" and not re.fullmatch(r"[A-Z][A-Z0-9_.-]{0,23}", value):
            raise ValueError("exchange 格式无效")
        result[key] = value
    focus = args.get("focus", "overview")
    if focus not in FOCUSES:
        raise ValueError("focus 仅支持 overview、fundamental、trading、risk")
    result["focus"] = focus
    return result


def section_params(args: dict) -> dict:
    snapshot = args.get("snapshot_id")
    if not isinstance(snapshot, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", snapshot):
        raise ValueError("snapshot_id 必须使用上次工具返回的有效快照标识")
    section = args.get("section")
    if section not in SECTIONS:
        raise ValueError("section 必须是返回的有效章节名称")
    result = {"snapshot_id": snapshot, "section": section}
    for key, default, lower, upper in (("offset", 0, 0, 1_000_000), ("limit", 10, 1, 50)):
        value = args.get(key, default)
        if isinstance(value, bool) or not isinstance(value, int) or not lower <= value <= upper:
            raise ValueError(f"{key} 必须是 {lower}–{upper} 的整数")
        result[key] = value
    return result


def error_json(code: str, message: str, *, max_chars: int = 4000) -> str:
    """Never echo arbitrarily long exception bodies into model context."""
    result = {"status": "error", "error": code, "message": message}
    text = _json(result)
    if len(text) <= max_chars:
        return text
    return _json({"status": "error", "error": code, "message": "查询未完成；错误详情超出工具输出预算"})


_OPERATIONAL_MODULE_FIELDS = frozenset({"evidence", "version_id", "fetched_at", "expires_at"})


def _module(module: dict) -> dict:
    # The immutable snapshot already binds cache generation and request provenance.
    # Those details remain in the API; all future availability/semantic fields,
    # especially stale/as_of/missing/limitations, stay in the model projection.
    return {**{key: value for key, value in module.items()
               if key not in {"metrics", "items"} | _OPERATIONAL_MODULE_FIELDS},
            "metrics": [], "items": []}


def compact_product_analysis(data: Any, *, max_chars: int = 4000, section: bool = False,
                             params: dict | None = None) -> str:
    """Keep semantic metadata first, then an explicit, recoverable row prefix.

    Section offsets address metrics followed by items, as defined by the API.
    Metadata that cannot fit fails closed: no numeric evidence is displayed
    without its missing-data and semantic qualifications.
    """
    if max_chars < 256:
        raise ValueError("product-analysis output budget must be at least 256 characters")
    if not isinstance(data, dict):
        return error_json("product_analysis_response_invalid", "数据接口返回结构无效", max_chars=max_chars)
    try:
        raw_bytes = len(_json(data).encode("utf-8"))
    except (ValueError, TypeError):
        return error_json("product_analysis_response_invalid", "数据接口包含无效数值或 JSON 类型", max_chars=max_chars)
    params = params or {}
    key = "data" if section else "modules"
    result = {name: value for name, value in data.items() if name != key and not (section and name == "modules")}
    usage = result.get("usage")
    result["usage"] = {**(usage if isinstance(usage, dict) else {}),
                       "tool_response_bytes": raw_bytes, "compact_omitted": {}}
    result["metric_rules"] = "保留单位、期间与日期；null/缺项/未覆盖不代表零或事实不存在。"

    if section:
        module = data.get("data")
        # Errors and ambiguous identity responses are valid service envelopes.
        if module is not None and not isinstance(module, dict):
            return error_json("product_analysis_response_invalid", "章节结构无效", max_chars=max_chars)
        modules = {str(data.get("section") or params.get("section") or ""): module} if module is not None else {}
    else:
        modules = data.get("modules", {})
        if not isinstance(modules, dict) or any(not isinstance(value, dict) for value in modules.values()):
            return error_json("product_analysis_response_invalid", "分析模块结构无效", max_chars=max_chars)
    for module in modules.values():
        if any(not isinstance(module.get(name, []), list) for name in ("metrics", "items")):
            return error_json("product_analysis_response_invalid", "章节列表结构无效", max_chars=max_chars)
    metadata_omitted = {}
    for name, value in modules.items():
        fields = tuple(sorted(_OPERATIONAL_MODULE_FIELDS & value.keys()))
        if fields:
            metadata_omitted.setdefault(fields, []).append(name)
    if metadata_omitted:
        result["usage"]["compact_metadata_omitted"] = [
            {"fields": list(fields), "modules": names} for fields, names in metadata_omitted.items()]
    projected = {name: _module(value) for name, value in modules.items()}
    result[key] = next(iter(projected.values())) if section and projected else (None if section else projected)
    counts = {name: {kind: 0 for kind in ("metrics", "items")} for name in modules}

    def update_projection() -> None:
        omitted = {}
        for name, module in modules.items():
            remaining = {kind: len(module.get(kind, [])) - counts[name][kind] for kind in ("metrics", "items")}
            projected[name]["omitted"] = remaining
            projected[name]["displayed_count"] = sum(counts[name].values())
            if any(remaining.values()):
                omitted[name] = remaining
                if not section:
                    # All module continuations use the single top-level snapshot_id.
                    projected[name]["continuation"] = {"section": name, "offset": 0}
            else:
                projected[name].pop("continuation", None)
        result["usage"]["compact_omitted"] = omitted
        if section and modules:
            name = next(iter(modules))
            displayed = sum(counts[name].values())
            offset = data.get("offset", params.get("offset", 0))
            result["offset"] = offset
            result["displayed_count"] = displayed
            returned = sum(len(modules[name].get(kind, [])) for kind in ("metrics", "items"))
            result["next_offset"] = offset + displayed if displayed < returned else data.get("next_offset")

    def rendered() -> str:
        update_projection()
        # Include exact serialized output bytes; stabilizes after at most a few digits.
        result["usage"]["tool_output_bytes"] = 0
        for _ in range(4):
            size = len(_json(result).encode("utf-8"))
            if result["usage"]["tool_output_bytes"] == size:
                break
            result["usage"]["tool_output_bytes"] = size
        return _json(result)

    def budget_error(code: str) -> str:
        failed = {"status": "budget_exceeded", "error": code, "analysis_status": data.get("status"),
                  "snapshot_id": data.get("snapshot_id"), "section": data.get("section") or params.get("section"),
                  "metrics_withheld": True, "semantic_details_omitted": True, "next_offset": None,
                  "message": "身份、缺项或语义说明无法完整展示；不可据此形成研究判断。"}
        if code == "product_analysis_row_too_large":
            failed["message"] = "本页首条证据超出工具预算，未展示；请缩小章节或由数据层提供摘要，勿原地重复翻页。"
        text = _json(failed)
        if len(text) <= max_chars:
            return text
        return _json({"status": "budget_exceeded", "error": code, "metrics_withheld": True,
                      "semantic_details_omitted": True, "next_offset": None})

    if len(rendered()) > max_chars:
        return budget_error("product_analysis_metadata_too_large")
    # Overview: distribute the limited context across modules. Section: retain
    # a contiguous prefix, so continuation never skips an undisplayed row.
    queues = {name: [(kind, row) for kind in ("metrics", "items") for row in module.get(kind, [])]
              for name, module in modules.items()}
    # Give each numeric module its first metric before an announcement/theme
    # list can consume the remaining overview budget. Later rounds still share
    # the space across modules, rather than filling the quote module first.
    active = [name for name in queues if modules[name].get("metrics")]
    active += [name for name in queues if not modules[name].get("metrics")]
    while active:
        following = []
        for name in active:
            if not queues[name]:
                continue
            kind, row = queues[name][0]
            projected[name][kind].append(row)
            counts[name][kind] += 1
            if len(rendered()) > max_chars:
                projected[name][kind].pop()
                counts[name][kind] -= 1
                if section and not sum(counts[name].values()):
                    return budget_error("product_analysis_row_too_large")
                continue
            queues[name].pop(0)
            if queues[name]:
                following.append(name)
        active = following
    return rendered()
