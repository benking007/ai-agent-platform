# -*- coding: utf-8 -*-
"""Bot 定时 / 到价创建去重：同条件复用并更新 automation_task，不盲插。

只服务 ``create_bot_schedule`` / ``create_bot_price_alert``（含到价降级定时）。
不读 ROUTING / CUTOVER，也不改调度器。
"""

from __future__ import annotations

import json
from typing import Any

from .automation import (
    _definition_with_notify_channel,
    _row_to_dict,
    _stored_schedule_type,
    _task_status,
    _validate_saved_workflow,
)
from .db import get_conn

_REUSABLE_STATUSES = frozenset({"active", "paused"})
_PRICE_SOURCES = frozenset({"mybot_workflow"})
_SCHEDULE_SOURCES = frozenset({"mybot_schedule"})
_RANGE_OPS = frozenset({"between", "not_between"})


def schedule_condition(parsed: dict[str, Any]) -> tuple[Any, ...]:
    """定时去重键：同一 bot 下同一 cron / 计划 / 提示词。"""
    return (
        "schedule",
        str(parsed.get("schedule_type") or "").strip(),
        str(parsed.get("schedule_value") or "").strip(),
        str(parsed.get("plan_type") or "repeat").strip(),
        str(parsed.get("prompt") or "").strip(),
    )


def schedule_condition_from_task(task: dict[str, Any]) -> tuple[Any, ...] | None:
    if not _is_schedule_task(task):
        return None
    return (
        "schedule",
        str(task.get("schedule_type") or "").strip(),
        str(task.get("schedule_value") or "").strip(),
        str(task.get("plan_type") or "").strip(),
        str(task.get("prompt") or "").strip(),
    )


def price_condition(
    *,
    symbol: str,
    field: str,
    op: str,
    value: Any,
    value2: int | float | None,
    channel: str,
) -> tuple[Any, ...]:
    """到价去重键：标的 + 字段 + 比较 + 阈值 + 渠道。频率 / 文案可更新。

    数值键与原来的 ``_num_key`` 相同。状态值保留原文，避免不同状态撞成同一条。
    """
    return (
        "price_alert",
        str(symbol or "").strip().upper(),
        str(field or "").strip(),
        str(op or "").strip().lower(),
        _condition_value_key(value),
        _num_key(value2),
        str(channel or "mybot").strip().lower() or "mybot",
    )


def price_condition_from_spec(spec: Any) -> tuple[Any, ...]:
    return price_condition(
        symbol=spec.symbol,
        field=spec.field,
        op=spec.op,
        value=spec.value,
        value2=spec.value2,
        channel=spec.channel,
    )


def price_condition_from_task(task: dict[str, Any]) -> tuple[Any, ...] | None:
    if not _is_price_task(task):
        return None
    extracted = _price_parts_from_definition(task.get("definition"))
    if extracted is None:
        return None
    symbol, field, op, value, value2, channel = extracted
    if not channel:
        channel = str(task.get("notify_channel") or "mybot")
    return price_condition(
        symbol=symbol,
        field=field,
        op=op,
        value=value,
        value2=value2,
        channel=channel,
    )


def find_reusable_bot_task(
    user_id: int,
    bot_id: int,
    condition: tuple[Any, ...],
    *,
    conn=None,
) -> dict[str, Any] | None:
    """同 bot 下最新一条可复用（active/paused）同条件任务。"""
    kind = condition[0] if condition else ""
    extractor = (
        price_condition_from_task if kind == "price_alert" else schedule_condition_from_task
    )

    def _scan(active_conn) -> dict[str, Any] | None:
        rows = active_conn.execute(
            "SELECT * FROM automation_task "
            "WHERE user_id = ? AND bot_id = ? ORDER BY id DESC",
            (int(user_id), int(bot_id)),
        ).fetchall()
        for row in rows:
            if _task_status(row) not in _REUSABLE_STATUSES:
                continue
            task = _row_to_dict(row)
            if extractor(task) == condition:
                return task
        return None

    if conn is not None:
        return _scan(conn)
    with get_conn() as owned:
        return _scan(owned)


def update_reusable_bot_task(
    user_id: int,
    task: dict[str, Any],
    *,
    name: str | None = None,
    description: str | None = None,
    prompt: str | None = None,
    notify_channel: Any = ...,
    symbols: list | None = None,
    definition: dict | None = None,
    timezone: str | None = None,
    change_note: str = "复用同条件任务",
) -> tuple[dict[str, Any], bool, bool]:
    """写回可更新字段；paused 则恢复 active。返回 (行, 是否改字段, 是否恢复启用)。"""
    task_id = int(task["id"])
    updates: dict[str, Any] = {}
    definition_fields: set[str] = set()
    next_definition = dict(task.get("definition") or {})

    if name is not None:
        cleaned = str(name).strip()[:64]
        if cleaned and cleaned != str(task.get("name") or ""):
            updates["name"] = cleaned
    if description is not None:
        cleaned = str(description).strip()
        if cleaned != str(task.get("description") or ""):
            updates["description"] = cleaned
    if prompt is not None:
        cleaned = str(prompt)
        if cleaned != str(task.get("prompt") or ""):
            updates["prompt"] = cleaned
    if timezone is not None:
        cleaned = str(timezone).strip() or "Asia/Shanghai"
        if cleaned != str(task.get("timezone") or ""):
            updates["timezone"] = cleaned
    if symbols is not None:
        normalized = [str(item).strip() for item in symbols if str(item).strip()]
        current = [str(item).strip() for item in (task.get("symbols") or [])]
        if normalized != current:
            updates["symbols"] = normalized
    if notify_channel is not ...:
        channel = str(notify_channel or "").strip() or None
        current = str(task.get("notify_channel") or "").strip() or None
        if channel != current:
            updates["notify_channel"] = channel
            next_definition = _definition_with_notify_channel(next_definition, channel)
            definition_fields.update({"notification_config", "creator_task_draft"})
    if definition is not None:
        merged = dict(next_definition)
        merged.update(definition)
        if notify_channel is not ...:
            merged = _definition_with_notify_channel(
                merged, str(notify_channel or "").strip() or None
            )
        _validate_saved_workflow(merged)
        if not _same_definition(merged, task.get("definition")):
            next_definition = merged
            definition_fields.add("params")

    if definition_fields:
        _validate_saved_workflow(next_definition)
        updates["definition"] = next_definition

    reenabled = False
    status = str(task.get("status") or "")
    if status == "paused" or not bool(task.get("enabled")):
        updates["enabled"] = 1
        updates["status"] = "active"
        reenabled = True

    if not updates:
        return task, False, False

    with get_conn() as conn:
        current = conn.execute(
            "SELECT * FROM automation_task WHERE id = ? AND user_id = ? AND bot_id = ?",
            (task_id, int(user_id), int(task["bot_id"])),
        ).fetchone()
        if current is None:
            return task, False, False
        if _task_status(current) not in _REUSABLE_STATUSES:
            return _row_to_dict(current), False, False

        from .automation_versions import (
            ensure_initial_automation_task_version,
            record_automation_task_version,
        )

        ensure_initial_automation_task_version(conn, task_id, int(user_id))

        assignments: list[str] = []
        values: list[Any] = []
        for key, value in updates.items():
            assignments.append(f"{key} = ?")
            if key == "schedule_type":
                value = _stored_schedule_type(value)
            elif key in {"symbols", "definition"}:
                value = json.dumps(value, ensure_ascii=False)
            elif key == "enabled":
                value = 1 if value else 0
            elif isinstance(value, str) and key != "prompt":
                value = value.strip()
            values.append(value)
        conn.execute(
            f"UPDATE automation_task SET {', '.join(assignments)} "
            "WHERE id = ? AND user_id = ?",
            (*values, task_id, int(user_id)),
        )
        row = conn.execute(
            "SELECT * FROM automation_task WHERE id = ?", (task_id,)
        ).fetchone()
        from .strategy_platform import sync_automation_strategy_from_task

        sync_automation_strategy_from_task(
            conn,
            row,
            changed_fields=set(updates) - {"definition", "enabled", "status"},
            definition_fields=definition_fields,
        )
        versioned = set(updates) & {
            "name",
            "description",
            "prompt",
            "notify_channel",
            "definition",
            "symbols",
            "timezone",
        }
        if versioned:
            record_automation_task_version(
                conn,
                task_id,
                int(user_id),
                created_by=f"user:{int(user_id)}",
                change_note=change_note,
            )
        row = conn.execute(
            "SELECT * FROM automation_task WHERE id = ?", (task_id,)
        ).fetchone()
    return _row_to_dict(row), True, reenabled


def _is_price_task(task: dict[str, Any]) -> bool:
    source = str(task.get("source") or "")
    task_type = str(task.get("task_type") or "")
    return source in _PRICE_SOURCES or task_type == "workflow"


def _is_schedule_task(task: dict[str, Any]) -> bool:
    source = str(task.get("source") or "")
    task_type = str(task.get("task_type") or "")
    return source in _SCHEDULE_SOURCES or task_type == "W6_SCHEDULED_REPORT"


def _price_parts_from_definition(
    definition: Any,
) -> tuple[str, str, str, int | float | None, int | float | None, str] | None:
    graph = _workflow_graph(definition)
    if graph is None:
        return None
    nodes = graph.get("nodes")
    if not isinstance(nodes, list):
        return None
    symbols: list[str] = []
    indicators: list[dict[str, Any]] = []
    watches: list[dict[str, Any]] = []
    channel = ""
    for node in nodes:
        if not isinstance(node, dict):
            continue
        kind = str(node.get("type") or "")
        data = node.get("data") if isinstance(node.get("data"), dict) else {}
        if kind == "product":
            symbol = str(data.get("symbol") or "").strip()
            if symbol:
                symbols.append(symbol)
        elif kind == "data_script":
            params = data.get("params") if isinstance(data.get("params"), dict) else {}
            symbol = str(params.get("symbol") or "").strip()
            if symbol:
                symbols.append(symbol)
        elif kind == "indicator":
            indicators.append(data)
        elif kind == "watch":
            watches.append(data)
        elif kind == "notify":
            channel = str(data.get("channel") or "").strip()
    cond = _condition_from_parts(indicators) or _condition_from_parts(watches)
    if cond is None:
        return None
    field, op, value, value2 = cond
    unique_symbols = list(dict.fromkeys(symbols))
    if len(unique_symbols) != 1:
        return None
    return unique_symbols[0], field, op, value, value2, channel


def _condition_from_parts(
    parts: list[dict[str, Any]],
) -> tuple[str, str, int | float | None, int | float | None] | None:
    cleaned: list[dict[str, Any]] = []
    for item in parts:
        op = str(item.get("op") or "").strip().lower()
        field = str(item.get("field") or "").strip()
        if not op or not field:
            continue
        cleaned.append(
            {
                "field": field,
                "op": op,
                "value": item.get("value"),
                "value2": item.get("value2"),
            }
        )
    if not cleaned:
        return None
    fields = {item["field"] for item in cleaned}
    if len(fields) != 1:
        return None
    field = next(iter(fields))
    if len(cleaned) == 1:
        item = cleaned[0]
        op = item["op"]
        value2 = item["value2"] if op in _RANGE_OPS else None
        return field, op, item["value"], value2
    if len(cleaned) == 2:
        ops = {item["op"] for item in cleaned}
        if ops == {"lt", "gt"}:
            low = next(item["value"] for item in cleaned if item["op"] == "lt")
            high = next(item["value"] for item in cleaned if item["op"] == "gt")
            if _num_key(low) is None or _num_key(high) is None:
                return None
            if _num_key(low) >= _num_key(high):
                return None
            return field, "not_between", low, high
    return None


def _workflow_graph(definition: Any) -> dict[str, Any] | None:
    raw = definition
    if isinstance(raw, str) and raw.strip():
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            return None
    if not isinstance(raw, dict):
        return None
    params = raw.get("params")
    graph = params.get("workflow") if isinstance(params, dict) else None
    return graph if isinstance(graph, dict) else None


def _same_definition(left: Any, right: Any) -> bool:
    return _json_canon(left) == _json_canon(right)


def _json_canon(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    except (TypeError, ValueError):
        return str(value)


def _condition_value_key(value: Any) -> Any:
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        number = _num_key(text)
        return text if number is None else number
    return _num_key(value)


def _num_key(value: Any) -> int | float | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in {float("inf"), float("-inf")}:
        return None
    if number.is_integer():
        return int(number)
    return number
