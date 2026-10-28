# -*- coding: utf-8 -*-
"""Proposal parsing, automation intent context, and proposal persistence."""

from __future__ import annotations

import json
import re
from typing import Optional

from . import config
from .automation import (
    _row_to_dict as _default_row_to_dict,
    insert_automation as _default_insert_automation,
    list_automations_summary as _default_list_automations_summary,
    normalize_task_semantics as _default_normalize_task_semantics,
)
from .chat_ask_user import (
    _strip_marked_json as _default_strip_marked_json,
    strip_ask_user_json as _default_strip_ask_user_json,
)
from .chat_auto_command import _normalize_auto_meta as _default_normalize_auto_meta
from .chat_event_parser import _extract_json_object as _default_extract_json_object
from .chat_persistence import _resolve_chat_dependency
from .db import get_conn as _default_get_conn

_PROPOSAL_MARK = re.compile(r'\{\s*"proposal"\s*:')
_SCHEDULE_TYPES = {"cron", "interval", "daily"}
_AUTOMATION_HINTS = ("盯住", "监控")
# 摘要注入比会话启发式更宽：创建/改/停/恢复/删/查看自动化，以及盯盘/提醒检查。
_AUTOMATION_INTENT_HINTS = _AUTOMATION_HINTS + ("盯盘", "自动化", "提醒检查")
_AUTOMATION_INTENT_VERB_RE = re.compile(
    r"(创建|修改|暂停|恢复|删除|查看).{0,16}(自动化|监控|任务)"
)


def extract_proposal(answer: str) -> Optional[dict]:
    """提取 answer 中最后一块 {"proposal": {...}}，校验必填字段。失败返回 None。"""
    if not answer:
        return None
    extract_json_object = _resolve_chat_dependency(
        "_extract_json_object", _default_extract_json_object
    )
    normalize_task_semantics = _resolve_chat_dependency(
        "normalize_task_semantics", _default_normalize_task_semantics
    )
    proposal_mark = _resolve_chat_dependency("_PROPOSAL_MARK", _PROPOSAL_MARK)
    schedule_types = _resolve_chat_dependency("_SCHEDULE_TYPES", _SCHEDULE_TYPES)
    last = None
    for match in proposal_mark.finditer(answer):
        blob = extract_json_object(answer, match.start())
        if not blob:
            continue
        try:
            obj = json.loads(blob)
        except (ValueError, TypeError):
            continue
        if not isinstance(obj, dict):
            continue
        prop = obj.get("proposal")
        if isinstance(prop, dict) and prop.get("name") and prop.get("task_type"):
            last = prop
    if last is None:
        return None
    task_type = str(last.get("task_type") or "").strip()
    schedule_type = str(last.get("schedule_type") or "").strip()
    schedule_value = str(last.get("schedule_value") or "").strip()
    name = str(last.get("name") or "").strip()
    if (
        not name
        or not task_type
        or len(task_type) > 64
        or schedule_type not in schedule_types
    ):
        return None
    if not schedule_value:
        return None
    symbols = last.get("symbols") if isinstance(last.get("symbols"), list) else []
    symbols = [str(s).strip() for s in symbols if str(s).strip()]
    clarification = last.get("clarification")
    if not isinstance(clarification, list):
        clarification = []
    try:
        semantics = normalize_task_semantics(last)
    except (TypeError, ValueError):
        return None
    return {
        "name": name[:128],
        "task_type": task_type,
        "schedule_type": schedule_type,
        "schedule_value": schedule_value[:256],
        "description": str(last.get("description") or "").strip()[:2000],
        "symbols": symbols[:200],
        "timezone": str(last.get("timezone") or "Asia/Shanghai").strip()
        or "Asia/Shanghai",
        "clarification": clarification,
        "raw": last,
        **semantics,
    }


def strip_proposal_json(answer: str) -> str:
    """去掉答案末尾的 proposal JSON（及包裹它的 markdown 围栏），供展示。"""
    strip_marked_json = _resolve_chat_dependency(
        "_strip_marked_json", _default_strip_marked_json
    )
    proposal_mark = _resolve_chat_dependency("_PROPOSAL_MARK", _PROPOSAL_MARK)
    return strip_marked_json(answer, proposal_mark)


def strip_display_json(answer: str) -> str:
    """去掉供展示的 proposal / ask_user JSON 块。"""
    strip_ask_user_json = _resolve_chat_dependency(
        "strip_ask_user_json", _default_strip_ask_user_json
    )
    proposal_stripper = _resolve_chat_dependency(
        "strip_proposal_json", strip_proposal_json
    )
    return proposal_stripper(strip_ask_user_json(answer or ""))


def _proposal_view(persisted: dict) -> dict:
    """事件流里的提案视图：嵌套 proposal + 调度/创建时间，供前端双卡使用。"""
    view = dict(persisted.get("proposal") or {})
    for key in (
        "name",
        "description",
        "timezone",
        "schedule_type",
        "schedule_value",
        "created_at",
        "task_type",
        "symbols",
        "source",
        "template_id",
        "plugin",
        "plan_type",
        "params",
        "conditions",
        "universe",
        "required_dimensions",
        "optional_dimensions",
        "metrics",
        "output_contract",
        "data_plan",
    ):
        if persisted.get(key) not in (None, "", []):
            view.setdefault(key, persisted.get(key))
    if persisted.get("created_at"):
        view["created_at"] = persisted["created_at"]
    return view


def is_automation_intent(message: str) -> bool:
    """用户消息是否在管自动化任务（创建/改/停/恢复/删/查看/盯盘/监控）。

    automation.py / automation_creator.py 无现成 should_*，此处与
    ``_AUTOMATION_HINTS`` 对齐并补齐任务动词。普通分析/续聊返回 False。
    """
    text = (message or "").strip()
    if not text:
        return False
    intent_hints = _resolve_chat_dependency(
        "_AUTOMATION_INTENT_HINTS", _AUTOMATION_INTENT_HINTS
    )
    intent_verb_re = _resolve_chat_dependency(
        "_AUTOMATION_INTENT_VERB_RE", _AUTOMATION_INTENT_VERB_RE
    )
    if any(hint in text for hint in intent_hints):
        return True
    return bool(intent_verb_re.search(text))


def _with_automations_context(user_id: int, message: str) -> str:
    """仅在自动化意图时注入精简摘要（任务名/状态/类型/频率，不含标的）。"""
    automation_intent = _resolve_chat_dependency(
        "is_automation_intent", is_automation_intent
    )
    if not automation_intent(message):
        return message
    list_automations_summary = _resolve_chat_dependency(
        "list_automations_summary", _default_list_automations_summary
    )
    try:
        items = list_automations_summary(user_id)
    except Exception:  # pylint: disable=broad-exception-caught
        items = []
    if items:
        lines = ["【现有自动化】先对照避免重复创建："]
        for it in items:
            lines.append(
                f"- #{it['id']} {it['name']} status={it['status']} "
                f"type={it['task_type']} {it['schedule_type']}={it['schedule_value']}"
            )
    else:
        lines = ["【现有自动化】当前没有自动化任务。"]
    return f"{message}\n\n" + "\n".join(lines)


def _session_proposal_event(session_id: int) -> Optional[dict]:
    """从会话助理消息 events 里取已落库的 proposal（幂等）。"""
    get_conn = _resolve_chat_dependency("get_conn", _default_get_conn)
    assistant_event_rows = _resolve_chat_dependency("_assistant_event_rows")
    try:
        with get_conn() as conn:
            rows = assistant_event_rows(conn, session_id)
    except Exception:
        return None
    for _mid, evs in rows:
        for ev in reversed(evs):
            if isinstance(ev, dict) and ev.get("proposal_id"):
                return ev
    return None


def persist_proposal_from_answer(
    user_id: int,
    answer: str,
    session_id: Optional[int] = None,
    auto_meta: Optional[dict] = None,
    bot_id: Optional[int] = None,
) -> Optional[dict]:
    """解析 answer 中的 proposal JSON 并落库 pending_approval。失败静默返回 None。

    同一 session 已有提案则直接返回已有任务，不重复建。
    mybot 上下文传入 bot_id 时写入 automation_task.bot_id；myfund 对话不传。
    """
    if not config.PROPOSAL_ENABLED:
        return None
    session_proposal_event = _resolve_chat_dependency(
        "_session_proposal_event", _session_proposal_event
    )
    get_conn = _resolve_chat_dependency("get_conn", _default_get_conn)
    row_to_dict = _resolve_chat_dependency("_row_to_dict", _default_row_to_dict)
    if session_id:
        existing_ev = session_proposal_event(session_id)
        if existing_ev and existing_ev.get("proposal_id"):
            try:
                with get_conn() as conn:
                    row = conn.execute(
                        "SELECT * FROM automation_task WHERE id = ? AND user_id = ?",
                        (existing_ev["proposal_id"], user_id),
                    ).fetchone()
                if row is not None:
                    return row_to_dict(row)
            except Exception:
                return existing_ev.get("proposal")
    proposal_extractor = _resolve_chat_dependency(
        "extract_proposal", extract_proposal
    )
    parsed = proposal_extractor(answer)
    if parsed is None:
        return None
    from .price_alert_migrate import compile_condition_proposal

    handled = compile_condition_proposal(int(user_id), bot_id, parsed)
    if handled is not None:
        return handled if handled.get("id") else None
    try:
        normalize_auto_meta = _resolve_chat_dependency(
            "_normalize_auto_meta", _default_normalize_auto_meta
        )
        normalize_task_semantics = _resolve_chat_dependency(
            "normalize_task_semantics", _default_normalize_task_semantics
        )
        insert_automation = _resolve_chat_dependency(
            "insert_automation", _default_insert_automation
        )
        normalized_meta = normalize_auto_meta(auto_meta) or {}
        semantics = normalize_task_semantics({**normalized_meta, **parsed})
        if normalized_meta:
            semantics["source"] = "auto"
        else:
            semantics.setdefault("source", "proposal")
        semantics.setdefault("plan_type", "repeat")
        definition = {"schema_version": 1, **semantics}
        proposal_body = {
            "name": parsed["name"],
            "task_type": parsed["task_type"],
            "schedule_type": parsed["schedule_type"],
            "schedule_value": parsed["schedule_value"],
            "description": parsed["description"],
            "symbols": parsed["symbols"],
            "timezone": parsed["timezone"],
            **semantics,
        }
        created = insert_automation(
            user_id,
            name=parsed["name"],
            description=parsed["description"],
            task_type=parsed["task_type"],
            schedule_type=parsed["schedule_type"],
            schedule_value=parsed["schedule_value"],
            symbols=parsed["symbols"],
            enabled=False,
            status="pending_approval",
            proposal=proposal_body,
            clarification=parsed.get("clarification") or [],
            timezone=parsed["timezone"],
            definition=definition,
            bot_id=bot_id,
        )
        if created and session_id:
            try:
                ensure_chat_session_columns = _resolve_chat_dependency(
                    "_ensure_chat_session_columns"
                )
                with get_conn() as conn:
                    ensure_chat_session_columns(conn)
                    conn.execute(
                        "UPDATE chat_session SET automation_id = ? WHERE id = ?",
                        (created["id"], session_id),
                    )
            except Exception:
                pass
        return created
    except Exception:
        return None
