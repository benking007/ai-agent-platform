"""Versioned, read-only coding references for micro research workspaces.

Only fixed built-in resource IDs are addressable. Listing/searching returns
metadata; bodies enter model context only after an explicit read selection.
Reading a reference never executes it, accesses the network or grants tools.
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import Path
from typing import Any

LIBRARY_VERSION_ID = "micro-coding-20261105.1"
MAX_QUERY_CHARS = 120
MAX_RESOURCE_BYTES = 20_000
MAX_RESPONSE_BYTES = 20_000
MAX_SECTION_CHARS = 6_000
_SECTIONS = ("overview", "html", "css", "javascript", "bridge", "acceptance", "notes")
_RESOURCE_ROOT = Path(__file__).with_name("micro_research_library")
_CATALOG = (
    {"id": "component.quote_card", "file": "quote-card.json", "kind": "component", "version": "1.0.0",
     "title": "行情卡 · Quote card", "summary": "公开股票行情、切换标的、刷新、缺失与失败状态。",
     "tags": ["行情", "quote", "card", "refresh", "identity", "price"], "permissions": ["quote"]},
    {"id": "component.compare_table", "file": "compare-table.json", "kind": "component", "version": "1.0.0",
     "title": "筛选比较表 · Comparison table", "summary": "有限公开标的的查询、文字筛选、数值排序和刷新；不是全市场选股器。",
     "tags": ["表格", "比较", "筛选", "排序", "table", "filter", "sort", "quote"], "permissions": ["quote"]},
    {"id": "component.readable_chart", "file": "readable-chart.json", "kind": "component", "version": "1.0.0",
     "title": "可读指标图 · Readable metric chart", "summary": "同一公开估值指标的CSS条形比较、可读数值与排序；不伪造历史走势。",
     "tags": ["图表", "指标", "chart", "bars", "valuation", "accessible"], "permissions": ["basic_analysis"]},
    {"id": "component.state_feedback", "file": "state-feedback.json", "kind": "component", "version": "1.0.0",
     "title": "状态反馈 · State feedback", "summary": "可复用的加载、空结果、错误和重试控制器，附公开行情接线示例。",
     "tags": ["状态", "加载", "错误", "重试", "loading", "empty", "error", "retry"], "permissions": []},
    {"id": "component.responsive_layout", "file": "responsive-layout.json", "kind": "component", "version": "1.0.0",
     "title": "响应式研究布局 · Responsive layout", "summary": "品牌字体与色彩、窄屏单列、可访问说明折叠和稳定内容容器。",
     "tags": ["布局", "响应式", "窄屏", "layout", "responsive", "typography"], "permissions": []},
    {"id": "skill.research_panel", "file": "research-panel-skill.json", "kind": "skill", "version": "1.0.0",
     "title": "研究面板 Coding Skill", "summary": "两文件约定、数据能力、精度、局部修改与P1验收的开发步骤。",
     "tags": ["skill", "规范", "研究", "coding", "requirements", "acceptance", "precision"], "permissions": []},
)
_BY_ID = {row["id"]: row for row in _CATALOG}
MICRO_CODING_LIBRARY_TOOL = {"type": "function", "function": {
    "name": "invstbot_coding_library",
    "description": "按需查阅服务器内置只读组件与微应用Coding Skills。list/search只给目录，read只读一个选中资源；引用不扩大权限，不代替真实修改和自测。",
    "parameters": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["list", "search", "read"]},
        "query": {"type": "string", "minLength": 1, "maxLength": MAX_QUERY_CHARS},
        "id": {"type": "string", "enum": list(_BY_ID)},
        "kind": {"type": "string", "enum": ["component", "skill"]},
        "sections": {"type": "array", "minItems": 1, "maxItems": len(_SECTIONS), "uniqueItems": True,
                     "items": {"type": "string", "enum": list(_SECTIONS)}},
        "limit": {"type": "integer", "minimum": 1, "maximum": len(_CATALOG)},
        "version_id": {"type": "string", "maxLength": 64}},
        "required": ["action"], "additionalProperties": False}}}


def _metadata(row):
    return {key: value for key, value in row.items() if key != "file"}


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _load_resource(identifier):
    # Never concatenate user strings into paths or enumerate arbitrary files.
    row = _BY_ID[identifier]
    path = _RESOURCE_ROOT / row["file"]
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_RESOURCE_BYTES:
            raise ValueError("coding_library_resource_invalid")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(MAX_RESOURCE_BYTES + 1)
    finally:
        os.close(fd)
    if len(raw) > MAX_RESOURCE_BYTES:
        raise ValueError("coding_library_resource_too_large")
    resource = json.loads(raw)
    if (not isinstance(resource, dict) or set(resource) != {"id", "version", "sections"}
            or resource["id"] != identifier or resource["version"] != row["version"]
            or not isinstance(resource["sections"], dict) or set(resource["sections"]) != set(_SECTIONS)):
        raise ValueError("coding_library_resource_invalid")
    for name, content in resource["sections"].items():
        if name == "acceptance":
            from .micro_research_requirements import validate_acceptance_suite
            resource["sections"][name] = validate_acceptance_suite({"schema_version": 1, "cases": content})["cases"]
        elif not isinstance(content, str) or len(content) > MAX_SECTION_CHARS or "\x00" in content:
            raise ValueError("coding_library_resource_invalid")
    return {**_metadata(row), "fingerprint": hashlib.sha256(raw).hexdigest(), "sections": resource["sections"]}


def _query(arguments):
    if not isinstance(arguments, dict) or set(arguments) - {"action", "query", "id", "kind", "sections", "limit", "version_id"}:
        raise ValueError("invalid_coding_library_query")
    if arguments.get("version_id", LIBRARY_VERSION_ID) != LIBRARY_VERSION_ID:
        raise ValueError("coding_library_version_not_available")
    action = arguments.get("action")
    if action not in {"list", "search", "read"}:
        raise ValueError("invalid_coding_library_action")
    if action == "read":
        if set(arguments) - {"action", "id", "sections", "version_id"}:
            raise ValueError("invalid_coding_library_read")
        identifier = arguments.get("id")
        if not isinstance(identifier, str) or identifier not in _BY_ID:
            raise ValueError("coding_library_resource_not_found")
        sections = arguments.get("sections", list(_SECTIONS))
        if (not isinstance(sections, list) or not 1 <= len(sections) <= len(_SECTIONS)
                or any(not isinstance(item, str) or item not in _SECTIONS for item in sections)
                or len(set(sections)) != len(sections)):
            raise ValueError("invalid_coding_library_sections")
        resource = _load_resource(identifier)
        resource["sections"] = {name: resource["sections"][name] for name in sections}
        return {"ok": True, "version_id": LIBRARY_VERSION_ID, "scope": "read_only_snippets", "resource": resource}
    if set(arguments) - {"action", "query", "kind", "limit", "version_id"}:
        raise ValueError("invalid_coding_library_query")
    kind = arguments.get("kind")
    if kind is not None and kind not in {"component", "skill"}:
        raise ValueError("invalid_coding_library_kind")
    limit = arguments.get("limit", len(_CATALOG))
    if type(limit) is not int or not 1 <= limit <= len(_CATALOG):
        raise ValueError("invalid_coding_library_limit")
    query = arguments.get("query")
    if action == "search":
        if not isinstance(query, str) or not query.strip() or len(query) > MAX_QUERY_CHARS or any(ord(char) < 32 for char in query):
            raise ValueError("invalid_coding_library_search")
        terms = query.casefold().split()
    else:
        if "query" in arguments:
            raise ValueError("invalid_coding_library_query")
        terms = []
    matches = []
    for row in _CATALOG:
        haystack = " ".join([row["id"], row["title"], row["summary"], *row["tags"]]).casefold()
        if (kind is None or row["kind"] == kind) and all(term in haystack for term in terms):
            matches.append(_metadata(row))
    return {"ok": True, "version_id": LIBRARY_VERSION_ID, "items": matches[:limit],
            "match_count": len(matches), "truncated": len(matches) > limit}


def query_coding_library(arguments: dict[str, Any]) -> dict:
    """Return bounded immutable references or a finite, non-sensitive error."""
    try:
        result = _query(arguments)
        if len(_encoded(result)) > MAX_RESPONSE_BYTES:
            raise ValueError("coding_library_response_too_large")
        # Returned metadata/sections must never mutate the process catalog.
        return json.loads(_encoded(result))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {"ok": False, "error": "coding_library_unavailable", "version_id": LIBRARY_VERSION_ID}
    except (TypeError, ValueError) as exc:
        code = str(exc)
        if not code.startswith(("coding_library_", "invalid_coding_library_")):
            code = "coding_library_resource_invalid"
        return {"ok": False, "error": code, "version_id": LIBRARY_VERSION_ID}
