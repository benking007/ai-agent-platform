# -*- coding: utf-8 -*-
"""按 bot 列出 automation_task，并切换 enabled。

列表只返回 ``bot_id`` 等于路径 bot 的行。``bot_id`` 为空的历史任务仍留在
myfund 账号级自动化里，不混进某个 bot，也不在这里补归属。

通知渠道行复用 ``notification_channel``（飞书/钉钉 Webhook 与其它 IM），
不新增 webhook 触发器，也不在这里改渠道配置。
"""
from __future__ import annotations

import json
from typing import Any

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from .automation import (
    TERMINAL_STATUSES,
    _raise_if_building,
    _task_status,
    insert_automation,
)
from .db import table_columns
from .mybot_schedule_nl import ScheduleParseError, parse_schedule_nl
from .scheduler import parse_cron

_IM_CHANNEL_LABELS = {
    "wechat": "微信",
    "feishu": "飞书",
    "dingtalk": "钉钉",
    "qq": "QQ",
    "telegram": "Telegram",
}
_WEBHOOK_PLATFORMS = frozenset({"feishu", "dingtalk"})


class ScheduleEnabledPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


class ScheduleCreateIn(BaseModel):
    """与 create_bot_schedule 对齐。管理页不提供创建表单，创建只在对话里。"""

    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=500)
    cron: str | None = Field(default=None, max_length=64)
    plan: str | None = Field(default=None, max_length=16)
    name: str | None = Field(default=None, max_length=64)
    prompt: str | None = Field(default=None, max_length=4000)


def _text(value: Any) -> str:
    return str(value or "").strip()


def _schedule_item(row) -> dict[str, Any]:
    keys = row.keys() if hasattr(row, "keys") else []
    notify = row["notify_channel"] if "notify_channel" in keys else None
    bot_id = row["bot_id"] if "bot_id" in keys else None
    return {
        "id": int(row["id"]),
        "bot_id": int(bot_id) if bot_id is not None else None,
        "name": _text(row["name"]),
        "description": _text(row["description"]) if "description" in keys else "",
        "prompt": _text(row["prompt"]) if "prompt" in keys else "",
        "enabled": bool(row["enabled"]),
        "status": _task_status(row),
        "schedule_type": _text(row["schedule_type"]),
        "schedule_value": _text(row["schedule_value"]),
        "timezone": _text(row["timezone"]) if "timezone" in keys else "Asia/Shanghai",
        "notify_channel": _text(notify) or None,
        "task_type": _text(row["task_type"]) if "task_type" in keys else "",
        "plan_type": _plan_type(row),
    }


def _notify_channels(conn, user_id: int) -> list[dict[str, Any]]:
    if "platform" not in table_columns(conn, "notification_channel"):
        return []
    rows = conn.execute(
        "SELECT id, platform, enabled FROM notification_channel "
        "WHERE user_id = ? ORDER BY id",
        (int(user_id),),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        platform = _text(row["platform"]).lower()
        if platform not in _IM_CHANNEL_LABELS:
            continue
        out.append(
            {
                "id": int(row["id"]),
                "platform": platform,
                "kind": "webhook" if platform in _WEBHOOK_PLATFORMS else "im",
                "enabled": bool(row["enabled"]),
                "label": _IM_CHANNEL_LABELS[platform],
            }
        )
    return out


def list_schedules(conn, user_id: int, bot_id: int) -> dict[str, Any]:
    rows = conn.execute(
        "SELECT * FROM automation_task "
        "WHERE user_id = ? AND bot_id = ? "
        "ORDER BY id DESC",
        (int(user_id), int(bot_id)),
    ).fetchall()
    items = [_schedule_item(row) for row in rows]
    return {
        "items": items,
        "notify_channels": _notify_channels(conn, user_id),
        "enabled_count": sum(1 for item in items if item["enabled"]),
    }


def set_schedule_enabled(
    conn,
    user_id: int,
    bot_id: int,
    task_id: int,
    enabled: bool,
) -> dict[str, Any]:
    row = conn.execute(
        "SELECT * FROM automation_task "
        "WHERE id = ? AND user_id = ? AND bot_id = ?",
        (int(task_id), int(user_id), int(bot_id)),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="定时任务不存在")
    _raise_if_building(row)
    status = _task_status(row)
    if status in TERMINAL_STATUSES:
        raise HTTPException(status_code=409, detail="已结束任务不可修改")
    if status == "pending_approval":
        raise HTTPException(status_code=409, detail="待批准任务请先批准或拒绝")
    if status in ("active", "paused"):
        next_status = "active" if enabled else "paused"
    else:
        next_status = status
    conn.execute(
        "UPDATE automation_task SET enabled = ?, status = ? "
        "WHERE id = ? AND user_id = ? AND bot_id = ?",
        (
            1 if enabled else 0,
            next_status,
            int(task_id),
            int(user_id),
            int(bot_id),
        ),
    )
    updated = conn.execute(
        "SELECT * FROM automation_task WHERE id = ?",
        (int(task_id),),
    ).fetchone()
    return _schedule_item(updated)


def _plan_type(row) -> str:
    keys = row.keys() if hasattr(row, "keys") else []
    direct = _text(row["plan_type"]) if "plan_type" in keys else ""
    if direct in {"once", "repeat", "manual"}:
        return direct
    raw = row["definition"] if "definition" in keys else None
    if isinstance(raw, str) and raw.strip():
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            raw = None
    if isinstance(raw, dict):
        value = _text(raw.get("plan_type")).lower()
        if value in {"once", "repeat", "manual"}:
            return value
    return "repeat"


def _require_schedule_bot(conn, user_id: int, bot_id: int):
    row = conn.execute(
        "SELECT id, enabled FROM mybot WHERE id = ? AND user_id = ?",
        (int(bot_id), int(user_id)),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="bot 不存在")
    if not bool(row["enabled"]):
        raise HTTPException(status_code=409, detail="bot 已停用")
    return row


def _ensure_schedule_bot(user_id: int, bot_id: int):
    """提案和落库都要求 bot 仍启用。停用 bot 不能先记下确认卡。"""

    from .db import get_conn

    with get_conn() as conn:
        return _require_schedule_bot(conn, int(user_id), int(bot_id))


def _resolved_schedule(
    *,
    text: str,
    cron: str | None,
    plan: str | None,
    name: str | None,
    prompt: str | None,
) -> dict:
    cleaned = _text(text)
    explicit_cron = _text(cron)
    plan_name = _text(plan).lower()
    if plan_name and plan_name not in {"once", "repeat"}:
        raise HTTPException(status_code=400, detail="plan 只能是 once 或 repeat")
    if explicit_cron:
        if parse_cron(explicit_cron) is None:
            raise HTTPException(status_code=400, detail="cron 必须是可执行的五段表达式")
        parsed = {
            "name": _text(name) or (cleaned[:32] if cleaned else "定时任务"),
            "schedule_type": "cron",
            "schedule_value": explicit_cron,
            "plan_type": plan_name or "repeat",
            "prompt": _text(prompt) or cleaned or explicit_cron,
            "description": cleaned or explicit_cron,
            "timezone": "Asia/Shanghai",
            "symbols": [],
        }
        return parsed
    if not cleaned:
        raise HTTPException(status_code=400, detail="请写一句定时，或直接给 cron")
    try:
        parsed = parse_schedule_nl(cleaned)
    except ScheduleParseError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if plan_name:
        parsed["plan_type"] = plan_name
    if _text(name):
        parsed["name"] = _text(name)[:64]
    if _text(prompt):
        parsed["prompt"] = _text(prompt)
    return parsed


def propose_bot_schedule(
    user_id: int,
    bot_id: int,
    *,
    text: str = "",
    cron: str | None = None,
    plan: str | None = None,
    name: str | None = None,
    prompt: str | None = None,
) -> dict[str, Any]:
    """HTTP 创建入口只登记确认卡。即使用户已有确认记录，这里也不落库。"""

    from .mybot_task_gate import USER_TURN, ApprovalRequired

    try:
        create_bot_schedule(
            int(user_id),
            int(bot_id),
            text=text,
            cron=cron,
            plan=plan,
            name=name,
            prompt=prompt,
            turn=USER_TURN,
            stage=True,
            commit=False,
        )
    except ApprovalRequired as exc:
        return exc.card
    raise HTTPException(status_code=500, detail="定时提案没有生成")


def create_bot_schedule(
    user_id: int,
    bot_id: int,
    *,
    text: str = "",
    cron: str | None = None,
    plan: str | None = None,
    name: str | None = None,
    prompt: str | None = None,
    degrade_reason: str | None = None,
    _skip_price_route: bool = False,
    turn=None,
    stage: bool = False,
    commit: bool = True,
    run_id: int | None = None,
) -> dict[str, Any]:
    """写入本 bot 的 automation_task。没有用户确认时不 INSERT。

    一次性任务 plan_type=once。到点唤醒成功后删除该行，见 mybot_wake。
    到价/盯盘能编译成工作流时改走 ``create_bot_price_alert``，同样要确认。
    确认后，同一 bot 下相同 cron / 计划 / 提示词复用并更新已有行，不另插。
    """
    from .mybot_task_dedupe import find_reusable_bot_task, schedule_condition
    from .mybot_task_gate import (
        ApprovalRequired,
        fingerprint_for,
        lookup_approved,
        refuse_unless_user_turn,
        stage_approval,
    )

    refuse_unless_user_turn(turn)
    _ensure_schedule_bot(int(user_id), int(bot_id))
    cleaned_text = _text(text)
    if not _skip_price_route and cleaned_text and not _text(cron):
        from .price_alert_compile import create_bot_price_alert, interpret_price_alert

        decision = interpret_price_alert(cleaned_text)
        if decision.kind == "clarify":
            raise HTTPException(status_code=400, detail=decision.message)
        if decision.kind == "ready":
            return create_bot_price_alert(
                int(user_id),
                int(bot_id),
                text=cleaned_text,
                name=name,
                turn=turn,
                stage=stage,
                commit=commit,
                run_id=run_id,
            )
        if decision.kind == "degrade" and not degrade_reason:
            degrade_reason = decision.message
    parsed = _resolved_schedule(
        text=text, cron=cron, plan=plan, name=name, prompt=prompt
    )
    condition = schedule_condition(parsed)
    fingerprint = fingerprint_for(condition)
    approval = None
    if commit:
        approval = lookup_approved(int(user_id), int(bot_id), "schedule", fingerprint)
    if approval is None:
        if not stage:
            raise ApprovalRequired(
                {"message": "需要用户确认后才能创建定时任务。确认前不会写入。"}
            )
        existing = find_reusable_bot_task(int(user_id), int(bot_id), condition)
        summary = _preview_schedule_message(parsed)
        reuse_id = int(existing["id"]) if existing else None
        if existing is not None:
            message = _schedule_reuse_message(existing, summary)
        else:
            message = f"请确认后才会创建定时任务。确认前不会写入。{summary}"
        if degrade_reason:
            message = f"将降级为提示词调度：{degrade_reason}。{message}"
        raise ApprovalRequired(
            stage_approval(
                user_id=int(user_id),
                bot_id=int(bot_id),
                kind="schedule",
                fingerprint=fingerprint,
                payload={
                    "text": text,
                    "cron": cron,
                    "plan": plan,
                    "name": name,
                    "prompt": prompt,
                    "degrade_reason": degrade_reason,
                },
                message=message,
                reuse_task_id=reuse_id,
                run_id=run_id,
            )
        )
    return _write_schedule(
        int(user_id),
        int(bot_id),
        parsed,
        approval,
        degrade_reason=degrade_reason,
    )


def commit_approved_schedule(
    user_id: int,
    bot_id: int,
    payload: dict,
    approval: dict,
) -> dict[str, Any]:
    """确认接口按冻结的定时内容落库，不再改判成到价。"""

    parsed = _resolved_schedule(
        text=str(payload.get("text") or ""),
        cron=payload.get("cron"),
        plan=payload.get("plan"),
        name=payload.get("name"),
        prompt=payload.get("prompt"),
    )
    reason = payload.get("degrade_reason")
    return _write_schedule(
        int(user_id),
        int(bot_id),
        parsed,
        approval,
        degrade_reason=str(reason) if reason else None,
    )


def _write_schedule(
    user_id: int,
    bot_id: int,
    parsed: dict,
    approval: dict,
    *,
    degrade_reason: str | None,
) -> dict[str, Any]:
    from .db import get_conn
    from .mybot_task_dedupe import schedule_condition
    from .mybot_task_gate import assert_user_grant, consume_approval, fingerprint_for

    fingerprint = fingerprint_for(schedule_condition(parsed))
    assert_user_grant(approval, kind="schedule", fingerprint=fingerprint)
    reuse_id = approval.get("reuse_task_id")
    if reuse_id:
        reused = _reuse_schedule(user_id, bot_id, int(reuse_id), parsed)
        if reused is not None:
            item, updated, reenabled = reused
            consume_approval(int(approval["id"]), int(item["id"]))
            return _decorate_schedule(
                item,
                degrade_reason,
                reused=True,
                updated=updated,
                reenabled=reenabled,
            )
    with get_conn() as conn:
        _require_schedule_bot(conn, int(user_id), int(bot_id))
    created = insert_automation(
        int(user_id),
        name=str(parsed["name"] or "定时任务")[:64],
        description=str(parsed.get("description") or ""),
        task_type="W6_SCHEDULED_REPORT",
        schedule_type="cron",
        schedule_value=str(parsed["schedule_value"]),
        symbols=list(parsed.get("symbols") or []),
        enabled=True,
        status="active",
        timezone=str(parsed.get("timezone") or "Asia/Shanghai"),
        prompt=str(parsed.get("prompt") or ""),
        plan_type=str(parsed.get("plan_type") or "repeat"),
        completion_policy="success_only",
        source="mybot_schedule",
        definition={
            "schema_version": 1,
            "plan_type": str(parsed.get("plan_type") or "repeat"),
        },
        bot_id=int(bot_id),
    )
    item = _schedule_item(created)
    consume_approval(int(approval["id"]), int(item["id"]))
    return _decorate_schedule(item, degrade_reason, reused=False)


def _reuse_schedule(
    user_id: int,
    bot_id: int,
    task_id: int,
    parsed: dict,
) -> tuple[dict[str, Any], bool, bool] | None:
    from .automation import _row_to_dict
    from .db import get_conn
    from .mybot_task_dedupe import update_reusable_bot_task

    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM automation_task WHERE id = ? AND user_id = ? AND bot_id = ?",
            (int(task_id), int(user_id), int(bot_id)),
        ).fetchone()
    if row is None:
        return None
    task = _row_to_dict(row)
    if str(task.get("status") or "") not in {"active", "paused"}:
        return None
    created, updated, reenabled = update_reusable_bot_task(
        int(user_id),
        task,
        name=str(parsed.get("name") or "") or None,
        description=str(parsed.get("description") or ""),
        prompt=str(parsed.get("prompt") or ""),
        timezone=str(parsed.get("timezone") or "Asia/Shanghai"),
        symbols=list(parsed.get("symbols") or []),
        change_note="复用同条件定时任务",
    )
    return _schedule_item(created), bool(updated), bool(reenabled)


def _decorate_schedule(
    item: dict[str, Any],
    degrade_reason: str | None,
    *,
    reused: bool,
    updated: bool = False,
    reenabled: bool = False,
) -> dict[str, Any]:
    item["kind"] = "schedule"
    item["degraded"] = bool(degrade_reason)
    item["reused"] = reused
    item["updated"] = bool(updated or reenabled)
    if degrade_reason:
        item["degrade_reason"] = degrade_reason
    message = _schedule_result_message(item, reused=reused, reenabled=reenabled)
    if degrade_reason:
        prefix = f"已降级为提示词调度：{degrade_reason}。"
        if prefix not in message:
            message = f"{prefix}{message}"
    item["message"] = message
    return item


def _schedule_reuse_message(existing: dict, summary: str) -> str:
    task_id = int(existing["id"])
    paused = str(existing.get("status") or "") == "paused" or not bool(existing.get("enabled"))
    follow = "确认后写回名称和提示词"
    if paused:
        follow += "，并重新启用"
    return f"请确认：将复用已有任务 #{task_id}，不另建一条。{follow}。{summary}"


def _preview_schedule_message(parsed: dict) -> str:
    cron = _text(parsed.get("schedule_value"))
    if parsed.get("plan_type") == "once":
        return f"将创建一次性任务（{cron}）。成功执行后会删除，不会再次触发。"
    return f"将创建重复定时（{cron}）。到点会唤醒这个 bot。"


def _created_message(item: dict[str, Any]) -> str:
    return _schedule_result_message(item, reused=False, reenabled=False)


def _schedule_result_message(
    item: dict[str, Any], *, reused: bool, reenabled: bool
) -> str:
    cron = _text(item.get("schedule_value"))
    task_id = item.get("id")
    if item.get("plan_type") == "once":
        created = f"已创建一次性任务（{cron}）。成功执行后会删除，不会再次触发。"
        reused_text = f"已复用一次性任务 {task_id}（{cron}），没有新建。"
    else:
        created = f"已创建重复定时（{cron}）。到点会唤醒这个 bot。"
        reused_text = f"已复用重复定时 {task_id}（{cron}），没有新建。"
    if not reused:
        return created
    if reenabled:
        return f"{reused_text}已重新启用。"
    return reused_text
