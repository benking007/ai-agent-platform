"""因子能力：``factor_catalog.json`` ∪ 可筛选字段目录（谓词注册从该目录派生）。"""

from __future__ import annotations

import json
from typing import Any

from .models import Capability, content_hash

SCREENABLE_CATALOG_PATH = (
    __import__("pathlib").Path(__file__).resolve().parents[3]
    / "data"
    / "factors"
    / "screenable_fields.json"
)


def load_screenable_catalog() -> dict[str, dict[str, Any]]:
    raw = json.loads(SCREENABLE_CATALOG_PATH.read_text(encoding="utf-8"))
    items = raw.get("fields") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        raise TypeError("screenable_fields.json 必须是 {fields: [...]} 或数组")
    catalog: dict[str, dict[str, Any]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        key = str(item.get("factor_key") or item.get("key") or "").strip()
        if key:
            catalog[key] = item
    return catalog


def _catalog_items() -> list[dict[str, Any]]:
    from ...factor_catalog import load_factor_catalog

    return load_factor_catalog()


def _merge_screenable(item: dict[str, Any], overlay: dict[str, Any] | None) -> dict[str, Any]:
    merged = dict(item)
    source = overlay or {}
    if source or item.get("screenable") is True:
        merged["screenable"] = True
        for field in (
            "screen_source",
            "ops",
            "windows",
            "units",
            "valueType",
            "enumOptions",
            "supported",
            "unsupportedWindows",
            "unsupportedReason",
            "labelZh",
            "labelEn",
            "unit_label",
        ):
            if field in source and field not in merged:
                merged[field] = source[field]
            elif field in item:
                merged[field] = item[field]
        if "screen_source" not in merged and source.get("source"):
            merged["screen_source"] = source["source"]
    return merged


def iter_factor_capabilities() -> list[Capability]:
    screenable = load_screenable_catalog()
    seen: set[str] = set()
    items: list[Capability] = []
    for item in _catalog_items():
        key = str(item.get("factor_key") or "")
        if not key:
            continue
        seen.add(key)
        items.append(_factor_capability(_merge_screenable(item, screenable.get(key))))
    for key, overlay in screenable.items():
        if key in seen:
            continue
        synthetic = {
            "factor_key": key,
            "display_name": overlay.get("labelZh") or key,
            "display_name_en": overlay.get("labelEn") or key,
            "description": overlay.get("description") or "",
            "source": overlay.get("source") or "screen_spec",
            "enabled": True,
        }
        items.append(_factor_capability(_merge_screenable(synthetic, overlay)))
    items.sort(key=lambda cap: cap.key)
    return items


def factor_capability(factor_key: str) -> Capability | None:
    key = str(factor_key or "").strip()
    if not key:
        return None
    for capability in iter_factor_capabilities():
        if capability.extra.get("factorKey") == key:
            return capability
    return None


def _factor_capability(item: dict[str, Any]) -> Capability:
    key = str(item.get("factor_key") or "")
    version = str(item.get("version") or "1.0.0")
    screenable = item.get("screenable") is True
    digest = content_hash(key, version, json.dumps(item, sort_keys=True, default=str))
    title_zh = str(item.get("labelZh") or item.get("display_name") or key).lstrip("#")
    title_en = str(item.get("labelEn") or item.get("display_name_en") or title_zh).lstrip(
        "#"
    )
    extra: dict[str, Any] = {
        "factorKey": key,
        "screenable": screenable,
        "category": item.get("category") or "",
        "coverage": item.get("coverage") or "",
        "catalog_source": item.get("source") or "",
    }
    if screenable:
        extra.update(
            {
                "screen_source": item.get("screen_source") or item.get("source"),
                "ops": list(item.get("ops") or []),
                "windows": list(item.get("windows") or []),
                "units": list(item.get("units") or []),
                "valueType": item.get("valueType") or "number",
            }
        )
        for field in (
            "enumOptions",
            "supported",
            "unsupportedWindows",
            "unsupportedReason",
            "unit_label",
        ):
            if field in item:
                extra[field] = item[field]
    return Capability(
        key=f"factor:{key}",
        kind="factor",
        version=version,
        content_hash=digest,
        title={"zh": title_zh, "en": title_en},
        input_schema={"type": "object", "properties": {"symbol": {"type": "string"}}},
        output_schema={"fields": [{"path": key, "type": "number"}]},
        side_effect="read",
        permission="market:read",
        freshness=str(item.get("coverage") or item.get("freshness") or "T+1"),
        source=str(item.get("screen_source") or item.get("source") or "factor_catalog"),
        status="active" if item.get("enabled", True) else "deprecated",
        exposure={"watch": False, "canvas": True},
        extra=extra,
    )
