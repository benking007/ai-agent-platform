# -*- coding: utf-8 -*-
"""@auto command parsing, schedule/meta normalisation helpers."""

from __future__ import annotations

import json
import re
from typing import Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .automation import TASK_DRAFT_SEMANTIC_FIELDS, normalize_task_semantics
from .facade_compat import resolve_facade_dependency

ASK_USER_ANSWER_PREFIX = "【澄清回答】"


def format_ask_user_reply(answer: str, extra: str = "") -> str:
    """把澄清点选拼进下一条 user 消息；agent 侧按此前缀识别。"""
    wrapped = f"{ASK_USER_ANSWER_PREFIX}{str(answer or '').strip()}"
    extra_text = str(extra or "").strip()
    if extra_text and extra_text != str(answer or "").strip():
        if extra_text.startswith(ASK_USER_ANSWER_PREFIX):
            return extra_text
        return f"{wrapped}\n{extra_text}"
    return wrapped


# ``re.ASCII`` makes ``\b`` treat the Chinese task text after ``@auto`` as a
# boundary too, while still rejecting ASCII identifiers such as ``@autonomous``.
_AUTO_COMMAND_RE = re.compile(r"^@auto\b", re.IGNORECASE | re.ASCII)
_AUTO_COMMAND_PREFIX_RE = re.compile(r"^@auto\b\s*", re.IGNORECASE | re.ASCII)
_AUTO_META_SCHEDULE_TYPES = frozenset({"cron", "interval", "daily"})
_AUTO_META_DAILY_RE = re.compile(r"^(\d{1,2}):(\d{2})$")
_AUTO_META_INTERVAL_RE = re.compile(r"^[1-9]\d*[smhd]$", re.IGNORECASE)
_AUTO_META_CRON_RE = re.compile(r"^[0-9*/?,\-]+(?:\s+[0-9*/?,\-]+){4}$")
_AUTO_META_JOB_MARKER = "\n\n[myfund:auto_meta]"
_AUTO_META_FIELDS = {
    "task_type",
    "schedule_type",
    "schedule_value",
    "timezone",
    *TASK_DRAFT_SEMANTIC_FIELDS,
}
_ORIGINAL_AUTO_COMMAND_RE = _AUTO_COMMAND_RE
_ORIGINAL_AUTO_COMMAND_PREFIX_RE = _AUTO_COMMAND_PREFIX_RE


def _normalize_auto_meta(auto_meta: Optional[dict]) -> Optional[dict]:
    """校验前端确认的调度与 TaskDraft 草案；任一非法字段都拒绝整块元数据。"""
    if not isinstance(auto_meta, dict):
        return None
    raw = auto_meta.get("template_schedule")
    if isinstance(raw, dict):
        if set(auto_meta) != {"template_schedule"}:
            return None
    else:
        raw = auto_meta
    if set(raw) - _AUTO_META_FIELDS:
        return None

    schedule_type = raw.get("schedule_type")
    schedule_value = raw.get("schedule_value")
    if not isinstance(schedule_type, str) or not isinstance(schedule_value, str):
        return None
    schedule_type = schedule_type.strip().lower()
    schedule_value = schedule_value.strip()
    if schedule_type not in _AUTO_META_SCHEDULE_TYPES or not schedule_value:
        return None
    if len(schedule_value) > 256 or any(ord(ch) < 32 for ch in schedule_value):
        return None

    if schedule_type == "daily":
        match = _AUTO_META_DAILY_RE.fullmatch(schedule_value)
        if not match or int(match.group(1)) > 23 or int(match.group(2)) > 59:
            return None
        schedule_value = f"{int(match.group(1)):02d}:{int(match.group(2)):02d}"
    elif schedule_type == "interval":
        if not _AUTO_META_INTERVAL_RE.fullmatch(schedule_value):
            return None
        schedule_value = schedule_value.lower()
    elif not _AUTO_META_CRON_RE.fullmatch(schedule_value):
        return None

    timezone = raw.get("timezone")
    timezone = timezone.strip() if isinstance(timezone, str) else ""
    if not timezone or len(timezone) > 64:
        timezone = "Asia/Shanghai"
    else:
        try:
            ZoneInfo(timezone)
        except (TypeError, ValueError, ZoneInfoNotFoundError):
            timezone = "Asia/Shanghai"

    normalized = {
        "schedule_type": schedule_type,
        "schedule_value": schedule_value,
        "timezone": timezone,
    }
    task_type = raw.get("task_type")
    if isinstance(task_type, str):
        task_type = task_type.strip()
        if (
            task_type
            and len(task_type) <= 64
            and not any(ord(ch) < 32 for ch in task_type)
        ):
            normalized["task_type"] = task_type
    try:
        semantics = normalize_task_semantics(raw)
    except (TypeError, ValueError):
        return None
    normalized.update(semantics)
    normalized["source"] = "auto"
    normalized.setdefault("plan_type", "repeat")
    return normalized


def _template_schedule_confirmation(auto_meta: Optional[dict]) -> str:
    normalized = _normalize_auto_meta(auto_meta)
    if not normalized:
        return ""
    lines = [
        "模板预设："
        f"schedule_type={normalized['schedule_type']} "
        f"schedule_value={normalized['schedule_value']} "
        f"timezone={normalized['timezone']}，直接采用或澄清确认",
    ]
    if normalized.get("task_type"):
        lines.append(f"task_type={normalized['task_type']}")
    draft = {
        key: normalized[key] for key in TASK_DRAFT_SEMANTIC_FIELDS if key in normalized
    }
    if draft:
        lines.append(
            "TaskDraft 草案（proposal 中保留这些字段）："
            + json.dumps(draft, ensure_ascii=False, separators=(",", ":"))
        )
    return "\n\n" + "\n".join(lines)


def _job_prompt_with_auto_meta(prompt: str, auto_meta: Optional[dict]) -> str:
    normalized = _normalize_auto_meta(auto_meta)
    if not normalized:
        return prompt
    return (
        str(prompt or "")
        + _AUTO_META_JOB_MARKER
        + json.dumps(normalized, ensure_ascii=False, separators=(",", ":"))
    )


def _auto_meta_from_job_prompt(prompt: Optional[str]) -> Optional[dict]:
    text = str(prompt or "")
    index = text.rfind(_AUTO_META_JOB_MARKER)
    if index < 0:
        return None
    try:
        raw = json.loads(text[index + len(_AUTO_META_JOB_MARKER) :])
    except (TypeError, ValueError):
        return None
    return _normalize_auto_meta(raw)


def parse_auto_command(prompt: str) -> tuple[str, Optional[str]]:
    """解析消息开头的 ``@auto`` 命令，普通消息保持原文不变。"""
    raw = "" if prompt is None else str(prompt)
    stripped = raw.strip()
    command_re = resolve_facade_dependency(
        f"{__package__}.chat",
        "_AUTO_COMMAND_RE",
        _AUTO_COMMAND_RE,
        _ORIGINAL_AUTO_COMMAND_RE,
    )
    if not command_re.match(stripped):
        return raw, None
    prefix_re = resolve_facade_dependency(
        f"{__package__}.chat",
        "_AUTO_COMMAND_PREFIX_RE",
        _AUTO_COMMAND_PREFIX_RE,
        _ORIGINAL_AUTO_COMMAND_PREFIX_RE,
    )
    cleaned = prefix_re.sub("", stripped, count=1).strip()
    return cleaned, "auto"
