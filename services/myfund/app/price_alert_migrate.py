# -*- coding: utf-8 -*-
"""检测类 task 153 的提示词盯盘，并在用户确认后换成到价工作流。

只出建议或按显式 confirm 迁移。不批量改生产任务。
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from fastapi import HTTPException

logger = logging.getLogger(__name__)

_PROMPT_TYPES = frozenset(
    {
        "W6_SCHEDULED_REPORT",
        "W3_CONDITION",
        "W1_WATCH_TIME",
        "W2_WATCH_REASON",
    }
)
_PROMPT_SOURCES = frozenset({"mybot_schedule", "proposal", "auto"})
_CONDITION_TYPES = frozenset({"W3_CONDITION", "W1_WATCH_TIME", "W2_WATCH_REASON"})
_MIGRATED_MARK = "已换成到价工作流"
_BLOCKED_STATUSES = frozenset({"building", "rejected", "completed", "failed"})
_PRICE_CUES = ("盯", "跌破", "涨过", "涨破", "到价", "金价", "伦敦金", "茅台")


def list_price_alert_migrations(user_id: int, bot_id: int) -> dict[str, Any]:
    """当前 bot 下可迁移的提示词盯盘。不改任务。"""
    items = []
    for task in _tasks(user_id, bot_id):
        suggestion = classify_price_alert_migration(task)
        if suggestion is not None:
            items.append(suggestion)
    return {"items": items, "count": len(items)}


def migrate_prompt_price_watch(
    user_id: int,
    bot_id: int,
    task_id: int,
    *,
    confirm: bool,
    turn=None,
    stage: bool = False,
    run_id: int | None = None,
) -> dict[str, Any]:
    """``confirm`` 为假时只返回预览。

    ``confirm=true`` 只是模型布尔，不能落库。没有 ``actor=user_http`` 的
    确认记录时，最多登记一张确认卡。
    """
    from .mybot_task_gate import (
        ApprovalRequired,
        condition_key,
        find_reusable_task_id,
        lookup_approved,
        refuse_unless_user_turn,
        stage_approval,
    )

    task = _task(user_id, bot_id, task_id)
    suggestion = classify_price_alert_migration(task)
    if suggestion is None:
        raise HTTPException(status_code=400, detail="这条不是可迁移的提示词盯盘")
    status = str(task.get("status") or "")
    if status in _BLOCKED_STATUSES:
        raise HTTPException(status_code=409, detail="已结束或构建中的任务不能迁移")
    if not suggestion.get("applicable"):
        return {**suggestion, "applied": False}
    if not confirm:
        return {**suggestion, "applied": False}
    refuse_unless_user_turn(turn)
    fingerprint = condition_key(f"migrate\n{int(task_id)}")
    approval = lookup_approved(int(user_id), int(bot_id), "migrate", fingerprint)
    if approval is None:
        if not stage:
            raise ApprovalRequired(
                {
                    "applied": False,
                    "message": "需要用户确认后才能迁移盯盘。模型里的 confirm 不算确认。",
                }
            )
        reuse_id = _migration_reuse_id(user_id, bot_id, suggestion, task_id)
        if reuse_id:
            message = (
                f"请确认：将停用提示词任务 #{int(task_id)}，"
                f"并复用已有到价任务 #{reuse_id}，不另建。"
                "确认前不会改原任务。"
            )
        else:
            message = (
                f"请确认：将停用提示词任务 #{int(task_id)}，并新建到价工作流。"
                "确认前不会改原任务。"
            )
        card = stage_approval(
            user_id=int(user_id),
            bot_id=int(bot_id),
            kind="migrate",
            fingerprint=fingerprint,
            payload={
                "task_id": int(task_id),
                "text": str(suggestion.get("text") or ""),
                "name": str(task.get("name") or "") or None,
            },
            message=message,
            reuse_task_id=reuse_id,
            run_id=run_id,
        )
        return {**suggestion, "applied": False, **card}
    return commit_approved_migration(int(user_id), int(bot_id), _migration_payload(task, suggestion), approval)


def commit_approved_migration(
    user_id: int,
    bot_id: int,
    payload: dict,
    approval: dict,
) -> dict[str, Any]:
    """用户确认后才停用原任务并建成或复用到价工作流。"""

    from .mybot_task_gate import assert_user_grant, condition_key, consume_approval
    from .price_alert_compile import (
        _insert_price_alert_row,
        _reuse_price_alert,
        _spec_from_payload,
    )

    task_id = int(payload.get("task_id") or 0)
    fingerprint = condition_key(f"migrate\n{task_id}")
    assert_user_grant(approval, kind="migrate", fingerprint=fingerprint)
    task = _task(user_id, bot_id, task_id)
    suggestion = classify_price_alert_migration(task)
    if suggestion is None or not suggestion.get("applicable"):
        raise HTTPException(status_code=409, detail="这条已经不能迁移")
    spec = _spec_from_payload(
        {
            "text": str(payload.get("text") or suggestion.get("text") or ""),
            "name": payload.get("name") or task.get("name"),
        }
    )
    text = str(payload.get("text") or suggestion.get("text") or "")
    reuse_id = approval.get("reuse_task_id")
    if reuse_id:
        created = _reuse_price_alert(int(user_id), int(bot_id), int(reuse_id), spec, text)
    else:
        created = None
    if created is None:
        created = _insert_price_alert_row(int(user_id), int(bot_id), spec, text)
    new_id = int(created["id"])
    _pause_replaced(user_id, task_id, task, new_id)
    consume_approval(int(approval["id"]), new_id)
    reused = bool(created.get("reused"))
    action = "复用" if reused else "建成"
    return {
        **suggestion,
        "applied": True,
        "reused": reused,
        "old_task_id": int(task_id),
        "new_task_id": new_id,
        "id": new_id,
        "message": (
            f"已把任务 {task_id} 停用，并{action}到价工作流 {new_id}。"
            f"{created.get('message') or ''}"
        ),
    }


def _migration_payload(task: dict, suggestion: dict) -> dict:
    return {
        "task_id": int(task["id"]),
        "text": str(suggestion.get("text") or ""),
        "name": str(task.get("name") or "") or None,
    }


def _migration_reuse_id(user_id: int, bot_id: int, suggestion: dict, task_id: int) -> int | None:
    from .mybot_task_dedupe import find_reusable_bot_task, price_condition_from_spec
    from .price_alert_compile import interpret_price_alert

    decision = interpret_price_alert(str(suggestion.get("text") or ""))
    if decision.kind != "ready" or decision.spec is None:
        return None
    existing = find_reusable_bot_task(
        int(user_id),
        int(bot_id),
        price_condition_from_spec(decision.spec),
    )
    if existing is None or int(existing["id"]) == int(task_id):
        return None
    return int(existing["id"])


def _ready_proposal_text(parsed: dict, interpret) -> str:
    """取第一段能编成到价的原文。避免名称和说明里同一阈值被数两遍。"""
    name = str(parsed.get("name") or "").strip()
    description = str(parsed.get("description") or "").strip()
    symbols = " ".join(
        str(item).strip()
        for item in (parsed.get("symbols") or [])
        if str(item).strip()
    )
    candidates = (
        name,
        f"{name} {symbols}".strip(),
        f"{description} {symbols}".strip(),
        f"{name} {description}".strip(),
        f"{name} {description} {symbols}".strip(),
    )
    seen: set[str] = set()
    for candidate in candidates:
        if not candidate or candidate in seen:
            continue
        seen.add(candidate)
        if interpret(candidate).kind == "ready":
            return candidate
    return ""


def compile_condition_proposal(
    user_id: int,
    bot_id: int | None,
    parsed: dict,
) -> dict | None:
    """条件提案不再静默建成 active 工作流。

    能编成到价也返回 ``None``，调用方仍把原提案写成 ``pending_approval``。
    真正的到价工作流要等用户确认 ``create_bot_price_alert``。
    """

    del user_id
    if bot_id is None:
        return None
    task_type = str(parsed.get("task_type") or "")
    if task_type not in _CONDITION_TYPES:
        return None
    from .price_alert_compile import interpret_price_alert

    text = _ready_proposal_text(parsed, interpret_price_alert)
    if not text:
        return None
    logger.info(
        "condition proposal stays pending_approval bot_id=%s",
        bot_id,
    )
    return None


def classify_price_alert_migration(task: dict) -> dict | None:
    """一条任务是否像半小时提示词盯盘或可编译的条件提醒。"""
    if _MIGRATED_MARK in str(task.get("description") or ""):
        return None
    if _already_workflow(task):
        return None
    text = _task_text(task)
    task_type = str(task.get("task_type") or "")
    source = str(task.get("source") or "")
    half = _half_hour(task, text)
    promptish = task_type in _PROMPT_TYPES or source in _PROMPT_SOURCES or half
    if not promptish:
        return None
    from .price_alert_compile import _price_attempt, interpret_price_alert

    decision = interpret_price_alert(text)
    task_id = int(task["id"]) if task.get("id") is not None else None
    if decision.kind == "ready" and (
        half or task_type in _PROMPT_TYPES or _price_attempt(text)
    ):
        reason = "half_hour_prompt_watch" if half else "condition_prompt_watch"
        return {
            "task_id": task_id,
            "reason": reason,
            "applicable": True,
            "text": text,
            "message": (
                "这条是提示词盯盘，可以一键换成到价工作流。"
                "确认前不会改原任务。"
            ),
        }
    if half and (_price_attempt(text) or any(cue in text for cue in _PRICE_CUES)):
        return {
            "task_id": task_id,
            "reason": "half_hour_prompt_watch_unclear",
            "applicable": False,
            "text": text,
            "message": (
                "检测到半小时提示词盯盘，但还编不出价格条件。"
                "补上标的和阈值后再迁移。原任务没有改。"
            ),
        }
    return None


def _already_workflow(task: dict) -> bool:
    types = {
        node.get("type")
        for node in _graph_nodes(task)
        if isinstance(node, dict)
    }
    if types & {"product", "indicator", "trigger", "watch", "data_script"}:
        return True
    return str(task.get("task_type") or "") == "workflow" and bool(types)


def _graph_nodes(task: dict) -> list:
    definition = task.get("definition")
    if isinstance(definition, str):
        try:
            definition = json.loads(definition)
        except json.JSONDecodeError:
            definition = {}
    if not isinstance(definition, dict):
        return []
    params = definition.get("params")
    graph = params.get("workflow") if isinstance(params, dict) else None
    if not isinstance(graph, dict):
        return []
    nodes = graph.get("nodes")
    return nodes if isinstance(nodes, list) else []


def _task_text(task: dict) -> str:
    definition = task.get("definition")
    if isinstance(definition, str):
        try:
            definition = json.loads(definition)
        except json.JSONDecodeError:
            definition = {}
    prompt = str(task.get("prompt") or "")
    if not prompt and isinstance(definition, dict):
        prompt = str(definition.get("prompt") or "")
    parts = [
        str(task.get("name") or ""),
        str(task.get("description") or ""),
        prompt,
    ]
    symbols = task.get("symbols")
    if isinstance(symbols, list):
        parts.append(" ".join(str(item) for item in symbols))
    return " ".join(part.strip() for part in parts if part and part.strip())


def _half_hour(task: dict, text: str) -> bool:
    schedule_type = str(task.get("schedule_type") or "")
    value = str(task.get("schedule_value") or "").strip()
    parts = value.split()
    if schedule_type == "cron" and parts and parts[0] in {"0,30", "*/30"}:
        return True
    return bool(re.search(r"每\s*30\s*分钟|每半小时|每半个小时", text))


def _tasks(user_id: int, bot_id: int) -> list[dict]:
    from .automation import _row_to_dict
    from .db import get_conn

    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM automation_task "
            "WHERE user_id = ? AND bot_id = ? ORDER BY id DESC",
            (int(user_id), int(bot_id)),
        ).fetchall()
    return [_row_to_dict(row) for row in rows]


def _task(user_id: int, bot_id: int, task_id: int) -> dict:
    from .automation import _row_to_dict
    from .db import get_conn

    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM automation_task "
            "WHERE id = ? AND user_id = ? AND bot_id = ?",
            (int(task_id), int(user_id), int(bot_id)),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="定时任务不存在")
    return _row_to_dict(row)


def _pause_replaced(user_id: int, task_id: int, task: dict, new_id: int) -> None:
    from .db import get_conn

    description = str(task.get("description") or "").strip()
    note = f"{_MIGRATED_MARK} #{new_id}，原提示词任务已停用"
    merged = f"{description} {note}".strip() if description else note
    with get_conn() as conn:
        conn.execute(
            "UPDATE automation_task SET enabled = 0, status = 'paused', "
            "description = ? WHERE id = ? AND user_id = ?",
            (merged[:2000], int(task_id), int(user_id)),
        )
