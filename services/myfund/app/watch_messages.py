"""Structured sentinel readings and plain-text notification presentation."""

from __future__ import annotations

import json
import logging
import re
from functools import lru_cache
from pathlib import Path

from .watch_hours import infer_market

logger = logging.getLogger(__name__)
MISSING_FIELD = "数据缺失"


@lru_cache(maxsize=256)
def _read_metadata(path: Path, mtime_ns: int, size: int) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def script_metadata(script_key: str) -> dict:
    from .workflow_sentinels import resolve_library_script

    try:
        script = resolve_library_script(script_key)
        path = (
            script.with_name("metadata.json")
            if script.name == "main.py"
            else script.with_suffix(".json")
        )
        stat = path.stat()
        metadata = _read_metadata(path, stat.st_mtime_ns, stat.st_size)
        return metadata if isinstance(metadata, dict) else {}
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return {}


def output_metadata(script_key: str) -> dict:
    try:
        return {
            item["path"]: item
            for item in script_metadata(script_key).get("outputs", [])
            if isinstance(item, dict) and "path" in item
        }
    except TypeError:
        return {}


def format_direct_watch_message(script_key: str, data) -> str | None:
    """Render declared direct templates using JSON paths only, never expressions."""
    notify = script_metadata(script_key).get("notify")
    if not isinstance(notify, dict):
        return None
    template = notify.get("template")
    modes = notify.get("modes", ["harness"])
    if (
        not isinstance(modes, list)
        or "direct" not in modes
        or not isinstance(template, str)
        or not template
    ):
        return None

    def reading(source, path):
        # Accept both actions[0].name and actions.0.name.
        normalized = re.sub(r"\[(\d+)\]", r".\1", path)
        try:
            for part in normalized.split("."):
                if isinstance(source, dict):
                    source = source[part]
                elif isinstance(source, list) and part.isdecimal():
                    source = source[int(part)]
                else:
                    raise KeyError(path)
            return source
        except (KeyError, IndexError):
            logger.warning(
                "watch direct template missing field script=%s path=%s",
                script_key,
                path,
            )
            return None

    def render(text, source, *, expand_actions=False):
        def replace(match):
            path = match.group(1)
            if path == "actions" and expand_actions:
                items = reading(source, str(notify.get("listField") or "actions"))
                action_line = notify.get("actionLine")
                if not isinstance(items, list) or not isinstance(action_line, str):
                    logger.warning(
                        "watch direct template invalid actions/actionLine script=%s",
                        script_key,
                    )
                    return ""
                return "\n".join(render(action_line, item) for item in items)
            value = reading(source, path)
            if value is None:
                return MISSING_FIELD
            if isinstance(value, (dict, list)):
                return json.dumps(value, ensure_ascii=False)
            return str(value)

        return re.sub(r"\{([^{}]+)\}", replace, text)

    return render(template, data, expand_actions=True)


def _reading(data, path):
    for part in path.split("."):
        if not isinstance(data, dict):
            return None
        data = data.get(part)
    return data


def _unit(metadata: dict, params: dict) -> str:
    unit = metadata.get("unit") or ""
    if unit.startswith("报价币种"):
        return {"A": "元", "HK": "港元", "US": "美元"}[infer_market(params)]
    return unit


def comparison_detail(data, spec: dict, script_key: str, params: dict) -> dict:
    fields = output_metadata(script_key)
    field = spec["field"]
    metadata = fields.get(field, {})
    current = _reading(data, field)
    other = spec.get("compareField")
    op = spec["op"]
    kind = (
        "compare"
        if other
        else op
        if op in {"contains", "truthy"}
        else "state"
        if metadata.get("role") == "state" or metadata.get("options")
        else "number"
        if metadata.get("type") == "number"
        or (isinstance(current, (int, float)) and not isinstance(current, bool))
        else "state"
    )
    return {
        "field": field,
        "label": metadata.get("label") or field,
        "op": op,
        "value": spec.get("value"),
        "compareField": other,
        "current": current,
        "unit": _unit(metadata, params),
        "kind": kind,
        "options": metadata.get("options") or [],
        "compareLabel": fields.get(other, {}).get("label") or other,
        "compareCurrent": _reading(data, other) if other else None,
        "compareUnit": _unit(fields.get(other, {}), params),
        "name": data.get("name") if isinstance(data, dict) else None,
    }


def _number(value, unit):
    from .workflow_sentinels import coerce_number_like

    try:
        return f"{coerce_number_like(value):.2f}{unit}"
    except (TypeError, ValueError, OverflowError):
        return "无读数" if value is None else str(value)


def _state(value, options):
    for option in options:
        if option.get("value") == value:
            return str(option.get("label") or value)
    if isinstance(value, bool):
        return "是" if value else "否"
    return "无读数" if value is None else str(value)


def format_watch_message(task_name: str, spec: dict, detail: dict, *, hit=True) -> str:
    from .security_master import lookup_security_name

    params = spec.get("params", {})
    symbol = params.get("symbol")
    title = task_name or "监听任务"
    if (
        isinstance(symbol, str)
        and symbol
        and not params.get("symbols")
        and spec.get("scriptKey") != "fetch_multi"
    ):
        name = detail.get("name") or lookup_security_name(symbol, infer_market(params))
        title = f"{name}（{symbol}）" if name else symbol
    kind, op = detail["kind"], detail["op"]
    value, current, unit = detail["value"], detail["current"], detail["unit"]
    operators = {
        "lt": "小于",
        "lte": "小于或等于",
        "gt": "大于",
        "gte": "大于或等于",
        "eq": "等于",
        "ne": "不等于",
    }
    if kind == "compare":
        verb = {"lt": "低于", "lte": "不高于", "gt": "高于", "gte": "不低于"}.get(
            op, operators[op]
        )
        condition = f"{verb} {detail['compareLabel']}"
        reading = f"{_number(current, unit)}（{detail['compareLabel']}：{_number(detail['compareCurrent'], detail['compareUnit'])}）"
    elif kind == "contains":
        condition, reading = f"包含 “{value}”", _state(current, [])
    elif kind == "truthy":
        condition, reading = "为真（非空/非零）", _state(current, [])
        if isinstance(current, (int, float)) and not isinstance(current, bool):
            reading = _number(current, unit)
    elif kind == "number":
        condition, reading = (
            f"{operators[op]} {_number(value, unit)}",
            _number(current, unit),
        )
    else:
        options = detail.get("options", [])
        condition, reading = (
            f"{operators[op]} {_state(value, options)}",
            _state(current, options),
        )
    status = "监控命中" if hit else "监控未命中"
    return f"【{status}】{title}\n指标：{detail['label']}\n条件：{condition}\n当前：{reading}"
