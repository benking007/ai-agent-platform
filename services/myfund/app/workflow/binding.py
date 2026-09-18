"""HarnessBinding：白名单模板变量 + 材料预算裁剪（Phase 3）。

模板只认两种路径：

- ``{{materials.<node_id>.rendered}}``
- ``{{materials.<node_id>.payload.<dotted.path>}}``
- ``{{vars.<name>}}``

保存期解析失败 → 422；运行期按 ``materials_policy`` 超预算时裁剪并在 trace 留下记录。
未声明 ``template`` 的提示词节点保持原文拼接，既有任务零变化。
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

TEMPLATE_RE = re.compile(
    r"\{\{\s*(materials\.[A-Za-z0-9_.-]+|vars\.[A-Za-z][A-Za-z0-9_]*)\s*\}\}"
)
MATERIAL_RENDERED = re.compile(r"^materials\.([A-Za-z0-9_-]+)\.rendered$")
MATERIAL_PAYLOAD = re.compile(r"^materials\.([A-Za-z0-9_-]+)\.payload\.(.+)$")
VAR_REF = re.compile(r"^vars\.([A-Za-z][A-Za-z0-9_]*)$")
TEMPLATE_INVALID = "提示词模板变量非法：仅支持 {{materials.<id>.rendered}} / {{materials.<id>.payload.<path>}} / {{vars.<name>}}"
TEMPLATE_MISSING_NODE = "提示词模板引用了不存在的材料节点：{node_id}"
TEMPLATE_MISSING_VAR = "提示词模板引用了未声明的图变量：{name}"
SCHEMA_INVALID = "输出 schema 必须是 JSON 对象"
SCHEMA_OUTPUT_INVALID = "工作流产物未通过 output.schema 校验：{reason}"
DEFAULT_MAX_CHARS = 8000


def template_refs(template: str) -> list[str]:
    return TEMPLATE_RE.findall(template or "")


def parse_template_ref(ref: str) -> dict[str, str]:
    rendered = MATERIAL_RENDERED.fullmatch(ref)
    if rendered:
        return {"kind": "material_rendered", "node_id": rendered.group(1)}
    payload = MATERIAL_PAYLOAD.fullmatch(ref)
    if payload:
        return {
            "kind": "material_payload",
            "node_id": payload.group(1),
            "path": payload.group(2),
        }
    var = VAR_REF.fullmatch(ref)
    if var:
        return {"kind": "var", "name": var.group(1)}
    raise ValueError(TEMPLATE_INVALID)


def validate_template(template: str, graph: Any) -> None:
    """保存期：引用的节点必须在图里，引用的 vars 必须在 ``graph.inputs`` 声明。"""
    if not isinstance(template, str) or not template.strip():
        return
    declared_inputs = {}
    raw = getattr(graph, "raw", None) or {}
    if isinstance(raw, Mapping):
        declared_inputs = raw.get("inputs") if isinstance(raw.get("inputs"), dict) else {}
    known_ids = set(getattr(graph, "by_id", {}) or {})
    for ref in template_refs(template):
        parsed = parse_template_ref(ref)
        if parsed["kind"].startswith("material"):
            if parsed["node_id"] not in known_ids:
                raise ValueError(TEMPLATE_MISSING_NODE.format(node_id=parsed["node_id"]))
        elif parsed["kind"] == "var" and parsed["name"] not in declared_inputs:
            raise ValueError(TEMPLATE_MISSING_VAR.format(name=parsed["name"]))


def lookup_path(payload: Any, path: str) -> Any:
    current = payload
    for part in path.split("."):
        if isinstance(current, Mapping) and part in current:
            current = current[part]
        else:
            return None
    return current


def render_template(
    template: str,
    *,
    materials: Mapping[str, Mapping[str, Any]],
    vars: Mapping[str, Any],
) -> str:
    def replace(match: re.Match[str]) -> str:
        parsed = parse_template_ref(match.group(1))
        if parsed["kind"] == "var":
            value = vars.get(parsed["name"])
        else:
            record = materials.get(parsed["node_id"]) or {}
            if parsed["kind"] == "material_rendered":
                value = record.get("rendered")
            else:
                value = lookup_path(record.get("payload"), parsed["path"])
        if value is None:
            return ""
        if isinstance(value, (dict, list)):
            return json.dumps(value, ensure_ascii=False)
        return str(value)

    return TEMPLATE_RE.sub(replace, template)


def apply_material_budget(
    text: str,
    *,
    max_chars: int = DEFAULT_MAX_CHARS,
    truncate: str = "tail",
) -> tuple[str, dict[str, Any] | None]:
    compact = str(text or "")
    if max_chars <= 0 or len(compact) <= max_chars:
        return compact, None
    if truncate == "head":
        clipped = compact[-max_chars:]
    else:
        clipped = compact[:max_chars]
    return clipped, {
        "truncated": True,
        "original_chars": len(compact),
        "kept_chars": len(clipped),
        "truncate": truncate,
    }


def validate_output_schema_shape(schema: Any) -> dict[str, Any]:
    if not isinstance(schema, dict) or not schema:
        raise ValueError(SCHEMA_INVALID)
    return schema


def validate_against_schema(instance: Any, schema: Mapping[str, Any]) -> None:
    """极小 JSON Schema 子集：type / required / properties / items。"""
    expected = schema.get("type")
    if expected == "object":
        if not isinstance(instance, dict):
            raise ValueError(SCHEMA_OUTPUT_INVALID.format(reason="期望 object"))
        required = schema.get("required") or []
        missing = [key for key in required if key not in instance]
        if missing:
            raise ValueError(
                SCHEMA_OUTPUT_INVALID.format(reason="缺少字段 " + ",".join(missing))
            )
        properties = schema.get("properties") or {}
        for key, child in properties.items():
            if key in instance and isinstance(child, Mapping):
                validate_against_schema(instance[key], child)
        return
    if expected == "array":
        if not isinstance(instance, list):
            raise ValueError(SCHEMA_OUTPUT_INVALID.format(reason="期望 array"))
        item_schema = schema.get("items")
        if isinstance(item_schema, Mapping):
            for item in instance:
                validate_against_schema(item, item_schema)
        return
    if expected == "string" and not isinstance(instance, str):
        raise ValueError(SCHEMA_OUTPUT_INVALID.format(reason="期望 string"))
    if expected == "number" and not isinstance(instance, (int, float)):
        raise ValueError(SCHEMA_OUTPUT_INVALID.format(reason="期望 number"))
    if expected == "integer" and not isinstance(instance, int):
        raise ValueError(SCHEMA_OUTPUT_INVALID.format(reason="期望 integer"))
    if expected == "boolean" and not isinstance(instance, bool):
        raise ValueError(SCHEMA_OUTPUT_INVALID.format(reason="期望 boolean"))
