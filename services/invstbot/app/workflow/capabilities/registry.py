"""能力注册表：按 kind 聚合三个 Provider，供目录 API 与 run stamp 使用。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .data_api_provider import data_api_capability, iter_data_api_capabilities
from .factor_provider import factor_capability, iter_factor_capabilities
from .models import Capability
from .script_provider import iter_script_capabilities, script_capability

KINDS = ("script", "factor", "data_api")


def list_capabilities(kind: str | None = None) -> list[Capability]:
    wanted = str(kind or "").strip().lower()
    if wanted and wanted not in KINDS and wanted != "all":
        raise ValueError(f"capability kind 仅支持 {', '.join(KINDS)}")
    items: list[Capability] = []
    if wanted in {"", "all", "script"}:
        items.extend(iter_script_capabilities())
    if wanted in {"", "all", "factor"}:
        items.extend(iter_factor_capabilities())
    if wanted in {"", "all", "data_api"}:
        items.extend(iter_data_api_capabilities())
    return items


def get_capability(key: str) -> Capability | None:
    raw = str(key or "").strip()
    if not raw:
        return None
    kind, _, name = raw.partition(":")
    if kind == "script":
        return script_capability(name)
    if kind == "factor":
        return factor_capability(name)
    if kind == "data_api":
        method, sep, path = name.partition(":")
        if sep and path:
            return data_api_capability(path, method.upper())
        return None
    return None


def resolve_node_capability(node_type: str, spec: Mapping[str, Any] | None) -> Capability | None:
    """由节点运行期 spec 解析命中的能力；解析失败返回 None（不阻断 run）。"""
    data = spec or {}
    if node_type in {"data_script", "watch"}:
        key = str(data.get("scriptKey") or "")
        return script_capability(key) if key else None
    if node_type == "data_factor":
        key = str(data.get("factorKey") or "")
        return factor_capability(key) if key else None
    if node_type == "data_api":
        path = str(data.get("endpoint") or "")
        method = str(data.get("method") or "GET")
        return data_api_capability(path, method) if path else None
    return None
