# -*- coding: utf-8 -*-
# pylint: disable=too-many-lines,too-many-locals,too-many-branches,too-many-statements
# pylint: disable=too-many-arguments,too-many-positional-arguments,import-outside-toplevel
# pylint: disable=missing-class-docstring,missing-function-docstring,line-too-long
# pylint: disable=broad-exception-caught,useless-return
"""Chat 快速诊断：自建 agent_runtime + jobs 后台执行 + 任务状态查询。

- POST /api/chat：进程内 asyncio 跑 run_agent，事件写入 data/jobs/{id}/log.txt，
  返回 {job_id, session_id, model}。
- GET /api/chat/jobs/{job_id}：读 jobs.job_status / job_tail，解析 [event] JSON。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import threading
import time
import uuid
from typing import Any, List, Literal, Optional, Union
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, File, HTTPException, Path, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import config
from .analysis_artifacts import detect_analysis_artifact, generate_analysis_artifacts
from .agent_harness import (
    AgentExecutionMode,
    AgentRunIdentity,
    AgentRunSpec,
    AgentSurface,
    bind_agent_run_context,
    execute_async_agent_run,
    subagent_runs_from_events,
)
from .auth import get_current_user
from .automation import (
    TASK_DRAFT_SEMANTIC_FIELDS,
    _row_to_dict,
    insert_automation,
    list_automations_summary,
    normalize_task_semantics,
)
from .automation_config import get_automation_config
from .chat_gate_config import ChatGateConfig, get_chat_gate_config
from .chat_trace import ChatResumeError, ChatTraceWriter, load_chat_resume_state
from .db import (
    ensure_chat_session_uuid_column,
    finish_chat_job,
    get_chat_job,
    get_conn,
    get_latest_chat_job,
    insert_chat_job,
)
from .factor_catalog import inject_factor_tool_hint, is_explicit_factor_lookup
from .jobs import JobOutcome, publish_job_progress
from .model_routing import (
    is_enabled_model,
    normalize_model_reference,
    resolve_model_route,
)
from .orchestration_core import (
    AdaptiveResearchDecision,
    decide_adaptive_research,
    detect_explicit_research_depth,
    retarget_research_decision,
    summarize_child_card_events,
)
from .points import get_balance, normalize_usage
from .session_store import default_store
from .uploads import (
    apply_attachments,
    attachments_have_image,
    message_has_image_marker,
    resolve_upload_path,
    save_bytes,
)

logger = logging.getLogger(__name__)
router = APIRouter(tags=["chat"])


class AttachmentIn(BaseModel):
    id: str = Field(min_length=8, max_length=64, pattern=r"^[0-9a-fA-F-]{8,64}$")
    kind: Literal["image", "file"] = "file"
    name: Optional[str] = Field(default=None, max_length=256)


class ChatIn(BaseModel):
    # Rolling compatibility: retired client-only controls are ignored, while
    # the published schema contains only server-supported request fields.
    model_config = ConfigDict(extra="ignore")

    # 长消息保护：PRD 未定义 message 长度上限（验收规范取 8000），超长返回 422
    # （Pydantic 自动校验），避免超长 prompt 打爆 harness / 拖垮任务日志。
    # 仅附件、无正文时允许空 message（由 attachments 补齐标记）。
    message: str = Field(default="", max_length=8000)
    model: str = Field(
        default="auto",
        max_length=64,
        description="支持 model 表中的任意 key/backend；auto=表默认模型，图片内容使用配置的视觉模型",
    )
    symbols: Optional[List[str]] = Field(
        default=None,
        max_length=32,
        description="关联标的，如 ['sh600519', '00700']",
    )
    session_id: Optional[Union[int, str]] = Field(
        default=None,
        description="复用 chat_session.session_uuid 续聊；兼容旧数字 id",
    )
    attachments: Optional[List[AttachmentIn]] = Field(
        default=None,
        max_length=8,
        description="已上传附件引用（id=uploads 目录 uuid，服务端映射绝对路径）",
    )
    ask_user_answer: Optional[str] = Field(
        default=None,
        max_length=1000,
        description="对上一轮 ask_user 澄清卡的点选/自定义回答",
    )
    auto_meta: Optional[dict] = Field(
        default=None,
        description=(
            "自动化模板确认参数与 TaskDraft 草案：调度、模板、维度、参数、"
            "universe、输出契约"
        ),
    )

    @model_validator(mode="after")
    def _require_message_or_attachments(self):
        if (
            not (self.message or "").strip()
            and not self.attachments
            and not (self.ask_user_answer or "").strip()
        ):
            raise ValueError("消息或附件至少提供一项")
        if self.auto_meta is not None:
            normalized = _normalize_auto_meta(self.auto_meta)
            if normalized is None:
                raise ValueError("auto_meta 调度或 TaskDraft 字段不合法")
            object.__setattr__(self, "auto_meta", normalized)
        return self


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
    if not _AUTO_COMMAND_RE.match(stripped):
        return raw, None
    cleaned = _AUTO_COMMAND_PREFIX_RE.sub("", stripped, count=1).strip()
    return cleaned, "auto"


def normalize_chat_model(model: Optional[str]) -> str:
    """前端/API 分层：auto 或 model 表中的任意 key/backend。"""
    return normalize_model_reference(model)


def normalize_backend(model: Optional[str]) -> str:
    """兼容旧调用；规范化由统一路由策略完成。"""
    return normalize_model_reference(model)


def resolve_effective_model(
    model: Optional[str],
    message: str = "",
    attachments=None,
    user_id: Optional[int] = None,
) -> str:
    """显式模型优先；仅 auto 根据图片内容升级到已配置 vision 模型。"""
    has_image = attachments_have_image(
        attachments, user_id
    ) or message_has_image_marker(message)
    return resolve_model_route(model, has_vision=has_image, prompt=message).key


class ChatSessionPatch(BaseModel):
    name: Optional[str] = Field(default=None, max_length=128)
    is_pinned: Optional[bool] = None
    is_archived: Optional[bool] = None


_JOB_STATUSES = frozenset({"running", "done", "failed", "stopped"})
_TERMINAL_SESSION_STATUSES = frozenset({"stopped", "done", "failed"})


_GATE_STRICT = re.compile(config.CHAT_GATE_STRICT_RE, re.IGNORECASE)
_GATE_FILE = re.compile(config.CHAT_GATE_FILE_RE, re.IGNORECASE)


def check_input_gate(message: str) -> Optional[str]:
    """命中高风险关键词返回拦截文案，否则 None。密码/密钥/验证码与删掉/rm 从严。"""
    text = message or ""
    if _GATE_STRICT.search(text) or _GATE_FILE.search(text):
        return config.CHAT_GATE_DENIED
    return None


_log_offsets: dict[str, int] = {}
_log_buffers: dict[str, str] = {}
_log_event_buffers: dict[str, list[dict]] = {}
_log_line_remainders: dict[str, str] = {}
_charged_jobs: set[str] = set()
_log_io_lock = threading.Lock()
_LOG_BUF_MAX_JOBS = 32
_LOG_BUF_MAX_CHARS = 8000
_user_chat_slots: dict[int, int] = {}
_user_chat_lock = threading.Lock()


def _trim_log_buffers() -> None:
    extra = len(_log_buffers) - _LOG_BUF_MAX_JOBS
    if extra > 0:
        for stale in list(_log_buffers)[:extra]:
            _log_buffers.pop(stale, None)
            _log_offsets.pop(stale, None)
            _log_event_buffers.pop(stale, None)
            _log_line_remainders.pop(stale, None)
    for job_id, text in list(_log_buffers.items()):
        if len(text) > _LOG_BUF_MAX_CHARS:
            tail = text[-_LOG_BUF_MAX_CHARS:]
            line_start = tail.find("\n")
            # 纯日志尾窗只保留完整行；结构化事件由 _log_event_buffers 独立保存。
            _log_buffers[job_id] = tail[line_start + 1 :] if line_start >= 0 else ""


def _safe_prompt_for_log(prompt: str) -> str:
    """脱敏附件绝对路径并截断，避免完整 prompt 落盘。"""
    text = re.sub(r"(?i)(/[^\s]+|[A-Za-z]:\\[^\s]+)", "[path]", prompt or "")
    text = re.sub(r"\[[^\]]{0,20}附件[^\]]{0,400}\]", "[附件]", text)
    if len(text) > 400:
        return text[:400] + "…"
    return text


_RETRYABLE_AGENT_ERROR_RE = re.compile(
    r"LLMError\s+(?:400|502|503|504)\b|请求超时|上游不可达|"
    r"connection(?: refused| reset| error)?|readtimeout",
    re.IGNORECASE,
)


def _is_retryable_agent_failure(result: Any) -> bool:
    """重试 provider/网络故障及 400 协议错误；确定性配置错误立即失败。"""
    if result is None:
        return True
    finish_reason = str(getattr(result, "finish_reason", "") or "").lower()
    error = str(getattr(result, "error", "") or "")
    if any(marker in error for marker in ("未配置", "未找到", "已禁用")):
        return False
    if finish_reason == "llm_timeout":
        return True
    return bool(_RETRYABLE_AGENT_ERROR_RE.search(error))


def _compact_partial_summary(
    events: list[dict],
    tool_calls: list[str],
    reason: str,
    *,
    user_prompt: str = "",
    elapsed_sec: float | None = None,
    attempt_count: int | None = None,
) -> str:
    """Delegate every degraded chat terminal to the runtime's deterministic summary."""
    from .agent_runtime import build_deterministic_chat_summary

    return build_deterministic_chat_summary(
        user_prompt,
        events=events,
        tool_calls=tool_calls,
        reason=reason,
        elapsed_sec=elapsed_sec,
        attempt_count=attempt_count,
    )


def _merge_chat_usage(primary: Any, extra: Any) -> dict[str, int]:
    """Merge main and explicitly delegated usage without changing old aliases."""

    left = normalize_usage(primary) or {}
    right = normalize_usage(extra) or {}
    merged = {
        key: max(0, int(left.get(key) or 0)) + max(0, int(right.get(key) or 0))
        for key in (
            "input_tokens",
            "output_tokens",
            "cached_input_tokens",
            "prompt_cache_miss_tokens",
        )
    }
    merged["prompt_tokens"] = merged["input_tokens"]
    merged["completion_tokens"] = merged["output_tokens"]
    merged["cached_tokens"] = merged["cached_input_tokens"]
    merged["prompt_cache_hit_tokens"] = merged["cached_input_tokens"]
    merged["total_tokens"] = merged["input_tokens"] + merged["output_tokens"]
    return merged


def _try_acquire_user_chat_slot(
    user_id: int, max_concurrent_jobs: int | None = None
) -> bool:
    cap = max(
        1,
        int(
            max_concurrent_jobs
            if max_concurrent_jobs is not None
            else get_chat_gate_config().max_concurrent_jobs
        ),
    )
    uid = int(user_id)
    with _user_chat_lock:
        n = _user_chat_slots.get(uid, 0)
        if n >= cap:
            return False
        _user_chat_slots[uid] = n + 1
        return True


def _release_user_chat_slot(user_id: int) -> None:
    uid = int(user_id)
    with _user_chat_lock:
        n = _user_chat_slots.get(uid, 0)
        if n <= 1:
            _user_chat_slots.pop(uid, None)
        else:
            _user_chat_slots[uid] = n - 1


def _ingest_log_event_lines(job_id: str, chunk: str) -> None:
    """增量解析完整事件行；不让结构化事件随纯日志尾窗滑出。"""
    pending = _log_line_remainders.get(job_id, "") + chunk
    lines = pending.split("\n")
    _log_line_remainders[job_id] = lines.pop()
    events = _log_event_buffers.setdefault(job_id, [])
    for line in lines:
        ev = _parse_event_line(line.rstrip("\r"))
        if ev:
            _upsert_activity_event(events, ev)


def _read_log_incremental(job_id: str, log_path: str) -> tuple[str, list[dict]]:
    """增量读取日志，返回完整行尾窗与独立累积的结构化事件。"""
    with _log_io_lock:
        offset = _log_offsets.get(job_id, 0)
        try:
            size = os.path.getsize(log_path)
        except OSError:
            return (
                _log_buffers.get(job_id, ""),
                list(_log_event_buffers.get(job_id, [])),
            )
        if size < offset:
            offset = 0
            _log_buffers[job_id] = ""
            _log_event_buffers[job_id] = []
            _log_line_remainders[job_id] = ""
        try:
            with open(log_path, "r", encoding="utf-8", errors="replace") as fh:
                fh.seek(offset)
                chunk = fh.read()
                _log_offsets[job_id] = fh.tell()
        except OSError:
            return (
                _log_buffers.get(job_id, ""),
                list(_log_event_buffers.get(job_id, [])),
            )
        if chunk:
            _ingest_log_event_lines(job_id, chunk)
            _log_buffers[job_id] = _log_buffers.get(job_id, "") + chunk
            _trim_log_buffers()
        return (
            _log_buffers.get(job_id, ""),
            list(_log_event_buffers.get(job_id, [])),
        )


# ---------------------------------------------------------------------------
# 自建 runtime 后台执行
# ---------------------------------------------------------------------------


def _agent_persona_from_user(user: dict) -> str:
    """从当前用户的 JSON 偏好中读取 invest 聊天 persona；缺失或非法值返回空串。"""
    raw = user.get("preferences")
    try:
        preferences = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError, json.JSONDecodeError):
        return ""
    persona = (
        preferences.get("agent_persona") if isinstance(preferences, dict) else None
    )
    return persona.strip() if isinstance(persona, str) else ""


def _resolve_log_path(job_id: str) -> str:
    """自建 jobs 日志路径：{MYFUND_JOB_DATA_DIR}/{job_id}/log.txt。"""
    from .jobs import JobError, job_paths

    try:
        log_path, _ = job_paths(job_id)
        return str(log_path)
    except JobError:
        return str(config.MYFUND_JOB_DATA_DIR / job_id / "log.txt")


def _write_event_lines(log_path, ev) -> None:
    """追加 ``[event] {json}`` 行；轮询端解析后放入 status.events。"""
    from .jobs import _append_log

    payload = json.dumps(
        ev.as_dict() if hasattr(ev, "as_dict") else ev, ensure_ascii=False
    )
    _append_log(log_path, f"[event] {payload}")


async def _run_chat_agent_job(  # pylint: disable=too-many-arguments,too-many-positional-arguments,too-many-locals
    handle,
    *,
    message: str,
    symbols: Optional[List[str]],
    model: str,
    persona: Optional[str],
    user_id: Optional[int],
    image_paths: Optional[List[str]],
    history: Optional[List[dict]] = None,
    mode: Optional[str] = None,
    auto_task: bool = False,
    auto_meta: Optional[dict] = None,
    shadow_request_text: Optional[str] = None,
    gate_config: ChatGateConfig | None = None,
    automation_config: dict[str, Any] | None = None,
    session_key: Optional[str] = None,
    research_decision: AdaptiveResearchDecision | None = None,
    trace_id: str = "",
    trace_writer: ChatTraceWriter | None = None,
    resume_state: dict[str, Any] | None = None,
    explicit_subagents: list[dict[str, Any]] | None = None,
) -> JobOutcome:
    from .agent_orchestrator import (
        run_deep_research,
        run_orchestrated_chat,
    )
    from .agent_prompts import AUTO_TASK_HINT
    from .agent_runtime import AgentEvent, run_agent
    from .automation_runner import charge_llm_result
    from .jobs import _append_log
    from .subagent_dispatch import (
        bind_subagent_dispatch_state,
        dispatch_explicit_subagents,
        reuse_subagent_dispatch_state,
        subagent_dispatch_snapshot,
    )

    trace_id = str(trace_id or f"trace-{uuid.uuid4().hex}")
    trace_writer = trace_writer or ChatTraceWriter(
        user_id=user_id,
        job_id=handle.job_id,
        trace_id=trace_id,
        session_id=session_key,
    )
    # Direct internal/test callers may omit the snapshot. Normal submissions resolve
    # it once in start_chat_job and keep all attempts of this job consistent.
    gate_config = gate_config or get_chat_gate_config()
    automation_config = (
        dict(automation_config)
        if isinstance(automation_config, dict)
        else get_automation_config().to_dict()
    )
    resume_state = dict(resume_state) if isinstance(resume_state, dict) else {}
    resume_observations = [
        dict(item)
        for item in resume_state.get("completed_tool_calls") or []
        if isinstance(item, dict)
    ]
    resume_metadata = (
        {
            "source_job_id": str(resume_state.get("source_job_id") or ""),
            "source_trace_id": str(resume_state.get("source_trace_id") or ""),
            "reused_tool_calls": len(resume_observations),
        }
        if resume_state
        else None
    )
    prompt = message
    raw_request = shadow_request_text if shadow_request_text is not None else message
    factor_lookup_intent = is_explicit_factor_lookup(raw_request)
    if auto_task:
        prompt += f"\n\n{AUTO_TASK_HINT}"
    prompt += _template_schedule_confirmation(auto_meta)
    if symbols:
        prompt += f"\n\n关联标的: {', '.join(symbols)}"
    runtime_key = resolve_model_route(
        model,
        has_vision=bool(image_paths),
        prompt=message,
    ).key
    resolved_mode = str(mode or "").strip().lower()
    # Normal chat enters ADAPTIVE. Private/internal callers may still force a
    # concrete legacy route through ``mode`` during the migration.
    forced_modes = {
        AgentExecutionMode.SINGLE.value: AgentExecutionMode.SINGLE,
        AgentExecutionMode.DEEP_RESEARCH.value: AgentExecutionMode.DEEP_RESEARCH,
        AgentExecutionMode.ORCHESTRATED.value: AgentExecutionMode.ORCHESTRATED,
    }
    execution_mode = forced_modes.get(resolved_mode, AgentExecutionMode.ADAPTIVE)
    route_decision = research_decision or decide_adaptive_research(
        message,
        symbols,
        {"task_creation": auto_task, "factor_lookup": factor_lookup_intent},
        wave_profile=automation_config.get("wave_profile"),
        child_cap=int(automation_config.get("child_cap") or 3),
    )
    research_decision_payload = route_decision.as_dict()
    if execution_mode is AgentExecutionMode.ADAPTIVE:
        effective_mode = route_decision.effective_mode.value
        requested_mode = AgentExecutionMode.ADAPTIVE.value
    else:
        effective_mode = execution_mode.value
        requested_mode = f"internal:{effective_mode}"
    trace_writer.set_enabled(effective_mode != AgentExecutionMode.SINGLE.value)
    run_identity = AgentRunIdentity.create(
        run_id=handle.job_id,
        trace_id=trace_id,
        surface=AgentSurface.CHAT,
        mode=execution_mode,
        role="invest",
        backend=runtime_key,
        session_id=(str(session_key).removeprefix("myfund-") if session_key else None),
    )
    trace_writer.record_start(
        run_identity.as_dict(),
        requested_mode=requested_mode,
        effective_mode=effective_mode,
        research_depth=route_decision.depth.value,
        resume=resume_metadata,
    )
    if resume_metadata is not None:
        trace_writer.record_event(
            {
                "kind": "resume_started",
                "text": "从原 trace 的已完成只读 Observation 继续",
                "trace_id": run_identity.trace_id,
                "resume": resume_metadata,
            }
        )
        for item in resume_observations:
            trace_writer.record_tool_call(
                name=str(item.get("tool") or "unknown"),
                arguments=item.get("arguments") or {},
                output=str(item.get("output") or ""),
                duration_ms=0,
                status="reused",
                agent_run=run_identity.as_dict(),
                round_no=(
                    int(item["round"])
                    if isinstance(item.get("round"), int)
                    else None
                ),
            )
            trace_writer.record_event(
                {
                    "kind": "resume_observation_reused",
                    "text": f"复用已完成 Observation：{item.get('tool') or 'unknown'}",
                    "trace_id": run_identity.trace_id,
                    "source_trace_id": resume_metadata["source_trace_id"],
                    "source_seq": item.get("source_seq"),
                    "tool": item.get("tool"),
                    "input_hash": item.get("input_hash"),
                    "output_hash": item.get("output_hash"),
                }
            )
    try:
        publish_job_progress(
            handle,
            {
                "agent_run": {
                    **run_identity.as_dict(),
                    "mode": effective_mode,
                    "requested_mode": requested_mode,
                    "research_depth": route_decision.depth.value,
                    "status": "running",
                },
                "research_decision": research_decision_payload,
                **({"resume": resume_metadata} if resume_metadata else {}),
            },
        )
    except Exception:
        logger.exception(
            "chat agent identity status write failed job=%s", handle.job_id
        )
    shadow_decision = decide_adaptive_research(
        raw_request,
        symbols,
        {"task_creation": auto_task, "factor_lookup": factor_lookup_intent},
        wave_profile=automation_config.get("wave_profile"),
        child_cap=int(automation_config.get("child_cap") or 3),
    )
    research_shadow = {
        "recommended_mode": shadow_decision.effective_mode.value,
        "score": shadow_decision.score,
        "reasons": list(shadow_decision.reasons),
        "effective_mode": effective_mode,
        "depth": route_decision.depth.value,
        "asset_research": route_decision.asset_research,
    }
    shadow_event = {
        "kind": "research_shadow",
        "research_shadow": research_shadow,
        "run_id": run_identity.run_id,
        "trace_id": run_identity.trace_id,
        "ts": int(time.time() * 1000),
    }
    # Intentionally omitted from ``streamed_events``: this is an audit event,
    # not a user-visible trace item.  Job status still exposes the nested field.
    handle_events = getattr(handle, "events", None)
    if not isinstance(handle_events, list):
        handle_events = []
        setattr(handle, "events", handle_events)
    handle_events.append(shadow_event)
    _write_event_lines(handle.log_path, shadow_event)
    trace_writer.record_event(shadow_event)
    _append_log(handle.log_path, "[myfund] diagnosis queued")
    _append_log(handle.log_path, f"job: {handle.job_id}")
    _append_log(handle.log_path, f"[myfund] model: {runtime_key}")
    _append_log(handle.log_path, f"[myfund] mode: {effective_mode}")
    _append_log(handle.log_path, f"prompt: {_safe_prompt_for_log(prompt)}")

    streamed_events: list[dict] = []
    event_seq = 0

    def on_event(ev: AgentEvent) -> None:
        nonlocal event_seq
        event_seq += 1
        seq = event_seq
        if hasattr(ev, "seq") and ev.seq is None:
            ev.seq = seq
        payload = ev.as_dict() if hasattr(ev, "as_dict") else dict(ev or {})
        payload.setdefault("seq", seq)
        payload.setdefault("ts", int(time.time() * 1000))
        if payload.get("kind") == "error":
            # Attempt failures belong to the execution trace.  The user-facing
            # terminal interaction is always the answer summary below.
            payload["kind"] = "thinking"
            payload.setdefault("label", "执行降级")
        live_only = payload.get("kind") in {"answer_delta", "answer_reset"}
        if not live_only:
            streamed_events.append(payload)
        handle.events.append(dict(payload))
        if not live_only:
            _write_event_lines(handle.log_path, payload)
            trace_writer.record_event(payload)
        if execution_mode is not AgentExecutionMode.SINGLE and payload.get("kind") in {
            "child_started",
            "child_complete",
        }:
            child_progress = summarize_child_card_events(streamed_events)
            try:
                publish_job_progress(
                    handle,
                    {
                        "orchestration": {
                            "requested_mode": requested_mode,
                            "effective_mode": effective_mode,
                            "status": "running",
                            **child_progress,
                        }
                    },
                )
            except Exception:
                logger.exception(
                    "chat progress status write failed job=%s", handle.job_id
                )

    max_attempts = max(1, int(gate_config.llm_error_400_max_attempts))
    backoff = max(1, int(config.CHAT_RETRY_BASE_BACKOFF))
    wall_timeout = max(1.0, float(gate_config.main_wall_timeout_sec))
    finalization_timeout = max(0.0, float(gate_config.finalization_timeout_sec))
    started_at = time.monotonic()
    main_deadline = started_at + wall_timeout
    final_deadline = main_deadline + finalization_timeout
    result = None
    orchestration_summary: dict[str, Any] | None = None
    last_error = ""
    attempts_run = 0
    explicit_results: list[dict[str, Any]] = []
    explicit_usage: dict[str, int] = {}
    explicit_material = ""
    explicit_dispatch_state = None
    last_context: dict[str, Any] = {}
    attempted_tools: list[str] = [
        str(item.get("tool") or "") for item in resume_observations if item.get("tool")
    ]
    for attempt in range(1, max_attempts + 1):
        attempts_run = attempt
        _append_log(
            handle.log_path,
            f"[myfund] attempt {attempt}/{max_attempts} starting",
        )
        try:
            main_remaining = main_deadline - time.monotonic()
            if main_remaining <= 0:
                raise asyncio.TimeoutError
            ctx = {
                "_hard_deadline_monotonic": main_deadline,
                "_final_deadline_monotonic": final_deadline,
                "_finalization_timeout_sec": finalization_timeout,
                "_tool_timeout_sec": max(0.1, float(gate_config.tool_timeout_sec)),
                "_tool_failure_streak_limit": max(
                    1, int(gate_config.tool_failure_streak_limit)
                ),
                "_chat_gate_config": gate_config.to_dict(),
                "_automation_config": dict(automation_config),
                "_trace_tool_call": trace_writer.record_tool_call,
                "_trace_writer": trace_writer,
                "_specialist_event_callback": on_event,
                "_answer_streaming_enabled": True,
                "_input_gate_text": (
                    shadow_request_text
                    if shadow_request_text is not None
                    else message
                ),
            }
            last_context = ctx
            if explicit_dispatch_state is not None:
                reuse_subagent_dispatch_state(ctx, explicit_dispatch_state)
            if resume_observations:
                ctx["_resume_tool_observations"] = resume_observations
                ctx["_resumed_from_trace_id"] = resume_metadata["source_trace_id"]
            if user_id is not None:
                ctx["user_id"] = user_id
            if effective_mode != AgentExecutionMode.SINGLE.value:
                ctx["_child_complete_events_enabled"] = True
            if explicit_subagents and not explicit_results:
                explicit_context = ctx
                bind_agent_run_context(explicit_context, run_identity)
                explicit_context["_agent_role"] = "invest"
                explicit_context["_dispatch_user_prompt"] = message
                explicit_context["_dispatch_parent_backend"] = runtime_key
                explicit_dispatch_state = bind_subagent_dispatch_state(
                    explicit_context, usage_target=explicit_usage
                )
                explicit_results = await dispatch_explicit_subagents(
                    explicit_subagents,
                    parent_context=explicit_context,
                )
                explicit_material = (
                    "以下是用户通过 @ 语法强制点名、已先行执行的专职子代理材料。"
                    "逐项核验后继续由主代理成稿；不得再次派发这些同名代理；"
                    "partial/failed 只披露缺口，不得中断回答：\n"
                    + json.dumps(explicit_results, ensure_ascii=False, default=str)
                )
                for item in explicit_results:
                    attempted_tools.extend(
                        str(name) for name in item.get("tool_calls") or [] if str(name)
                    )
                    summary = str(item.get("summary") or "").strip()
                    if summary:
                        on_event(
                            AgentEvent(
                                kind="answer_delta",
                                text=(
                                    f"{item.get('subagent') or 'subagent'}："
                                    f"{summary[:500]}\n\n"
                                ),
                                metadata={"source": "specialist_summary"},
                            )
                        )
            attempt_prompt = (
                f"{prompt}\n\n{explicit_material}" if explicit_material else prompt
            )
            # 主流程可完整使用 600s；仅当 runtime 进入最终化时，才使用额外一次
            # 独立收尾窗口。共享 harness 负责三类执行模式的统一分派和事件关联。
            attempt_timeout = max(0.001, final_deadline - time.monotonic())
            remaining_rounds = max(
                1,
                int(gate_config.max_rounds)
                - max(0, int(resume_state.get("completed_rounds") or 0)),
            )
            factor_only = (
                factor_lookup_intent
                and effective_mode == AgentExecutionMode.SINGLE.value
            )
            harness_result = await execute_async_agent_run(
                AgentRunSpec(
                    identity=run_identity,
                    prompt=attempt_prompt,
                    persona=persona,
                    symbols=symbols,
                    image_paths=image_paths,
                    history=history,
                    context=ctx,
                    max_iter=min(4, remaining_rounds)
                    if factor_only
                    else remaining_rounds,
                    tools_allowlist=["factor_insight"] if factor_only else None,
                    system_extra=(
                        "显式 #因子轻量查询：必须直接调用且仅调用 factor_insight；"
                        "依据其结构化 current、pct_rank_market、as_of、note 和 signal 回答，"
                        "不得改用 fin_data_query 拉取全市场长表，也不得扩展为深度研究。"
                        if factor_only
                        else None
                    ),
                    timeout_sec=attempt_timeout,
                ),
                run_single=run_agent,
                run_deep_research=run_deep_research,
                run_orchestrated=run_orchestrated_chat,
                select_mode=lambda _spec: route_decision,
                on_event=on_event,
            )
            result = harness_result.result
            effective_mode = harness_result.identity.mode.value
            if harness_result.orchestration is not None:
                orchestration_summary = harness_result.orchestration
                orchestration_summary["requested_mode"] = requested_mode
                orchestration_summary["effective_mode"] = effective_mode
        except asyncio.TimeoutError:
            last_error = f"对话总墙钟超时（>{wall_timeout:g} 秒）"
            logger.warning("chat agent timeout job=%s", handle.job_id)
            on_event(AgentEvent(kind="error", text=last_error))
            result = None
        except Exception as exc:
            last_error = str(exc)[:400]
            logger.exception("chat agent crashed job=%s", handle.job_id)
            on_event(AgentEvent(kind="error", text=last_error))
            result = None
        if result is not None:
            attempted_tools.extend(
                str(name) for name in result.tool_calls or [] if str(name)
            )
        if result is not None and not result.error and str(result.answer or "").strip():
            _append_log(
                handle.log_path,
                f"[myfund] attempt {attempt}/{max_attempts} ok",
            )
            break
        reason = (
            result.error if result is not None else last_error
        ) or "Agent 未产出可用最终正文"
        last_error = str(reason)[:400]
        if result is not None:
            if result.finish_reason == "gate":
                _append_log(handle.log_path, f"[myfund] gate denied: {reason}")
                break
            _append_log(
                handle.log_path,
                f"[myfund] attempt {attempt}/{max_attempts} failed, reason: {reason}",
            )
            if not _is_retryable_agent_failure(result):
                break
        else:
            _append_log(
                handle.log_path,
                f"[myfund] attempt {attempt}/{max_attempts} failed, reason: {reason}",
            )
        if attempt >= max_attempts:
            _append_log(
                handle.log_path,
                "[myfund] all attempts exhausted, using deterministic terminal summary",
            )
            break
        _append_log(
            handle.log_path,
            f"[myfund] retry attempt {attempt + 1} in {backoff}s (exponential backoff)",
        )
        remaining = main_deadline - time.monotonic()
        if remaining <= 0:
            last_error = f"对话总墙钟超时（>{wall_timeout:g} 秒）"
            break
        await asyncio.sleep(min(float(backoff), remaining))
        backoff *= 2

    if result is not None and explicit_usage:
        result.usage = _merge_chat_usage(result.usage, explicit_usage)
    attempted_tools = list(dict.fromkeys(attempted_tools))
    specialist_dispatch = subagent_dispatch_snapshot(last_context)
    if explicit_results:
        specialist_dispatch = {
            **specialist_dispatch,
            "explicit_results": [dict(item) for item in explicit_results],
        }

    if (
        effective_mode != AgentExecutionMode.SINGLE.value
        and orchestration_summary is None
    ):
        # The outer 600s + finalization window may cancel the orchestrator before
        # it can publish its normal summary.  Preserve a terminal audit envelope
        # from the already-streamed public cards so status.json/JSONL still carry
        # the required orchestration fields on every exit path.
        child_progress = summarize_child_card_events(streamed_events)
        usage = (
            result.usage
            if result is not None and isinstance(result.usage, dict)
            else {}
        )
        orchestration_summary = {
            "requested_mode": requested_mode,
            "effective_mode": effective_mode,
            **child_progress,
            "subagent_runs": subagent_runs_from_events(
                streamed_events,
                parent=run_identity,
                surface=AgentSurface.CHAT,
                role="executor",
                backend="flash",
            ),
            "partial": True,
            "usage": usage,
            "finalization_method": "deterministic_outer",
        }
    has_specialist_dispatch = bool(
        specialist_dispatch.get("dispatched")
        or specialist_dispatch.get("explicit_results")
    )
    if orchestration_summary is not None and has_specialist_dispatch:
        orchestration_summary["specialist_dispatch"] = specialist_dispatch

    answer = str(result.answer or "").strip() if result is not None else ""
    degraded = result is None or bool(result.error) or not answer
    if degraded:
        terminal_reason = (
            result.error if result is not None else last_error
        ) or "Agent 未产出可用最终正文"
        fallback_events = list(streamed_events)
        has_specialist_material_event = any(
            item.get("kind") == "subagent_terminal"
            and item.get("status") in {"success", "partial"}
            and (item.get("summary") or item.get("claims"))
            for item in fallback_events
        )
        if explicit_results and not has_specialist_material_event:
            fallback_events.extend(
                {
                    "kind": "subagent_terminal",
                    "subagent": item.get("subagent"),
                    "display_name": f"@{item.get('subagent') or 'subagent'}",
                    "status": item.get("status"),
                    "summary": item.get("summary"),
                    "claims": item.get("claims") or [],
                    "gaps": item.get("gaps") or [],
                    "tool_calls": item.get("tool_calls") or [],
                }
                for item in explicit_results
            )
        answer = _compact_partial_summary(
            fallback_events,
            attempted_tools,
            terminal_reason,
            user_prompt=message,
            elapsed_sec=time.monotonic() - started_at,
            attempt_count=attempts_run,
        )
        on_event(AgentEvent(kind="answer", text=answer))
        timeout_partial = bool(
            re.search(r"超时|timeout|deadline", str(terminal_reason), re.IGNORECASE)
        )
        finish_reason = (
            "attempts_exhausted_partial"
            if attempts_run >= max_attempts
            else ("timeout_partial" if timeout_partial else "degraded_partial")
        )
        payload = {
            "ok": True,
            "partial": True,
            "answer": answer,
            "degraded_reason": str(terminal_reason)[:400],
            "model": runtime_key,
            "usage": (
                result.usage
                if result is not None
                else (normalize_usage(explicit_usage) or {})
            ),
            "events": streamed_events,
            "tool_calls": attempted_tools,
            "finish_reason": finish_reason,
            "research_shadow": research_shadow,
            "research_decision": research_decision_payload,
            "agent_run": {
                **run_identity.as_dict(),
                "mode": effective_mode,
                "requested_mode": requested_mode,
                "research_depth": route_decision.depth.value,
                "status": "partial",
            },
        }
        if orchestration_summary is not None:
            payload["orchestration"] = orchestration_summary
        if has_specialist_dispatch:
            payload["specialist_dispatch"] = specialist_dispatch
        if resume_metadata is not None:
            payload["resume"] = resume_metadata
        payload["trace_id"] = run_identity.trace_id
        trace_writer.record_terminal(
            status="partial",
            duration_ms=(time.monotonic() - started_at) * 1000,
            usage=payload.get("usage"),
            answer=answer,
            error=str(terminal_reason),
            finish_reason=finish_reason,
            tool_calls=attempted_tools,
        )
        _append_log(handle.log_path, json.dumps(payload, ensure_ascii=False))
        return JobOutcome(exit_code=0, payload=payload)

    assert result is not None
    payload = {
        "ok": True,
        "answer": answer,
        "model": runtime_key,
        "usage": result.usage,
        "events": streamed_events or [e.as_dict() for e in result.events],
        "tool_calls": attempted_tools,
        "finish_reason": result.finish_reason,
        "research_shadow": research_shadow,
        "research_decision": research_decision_payload,
        "trace_id": run_identity.trace_id,
        "agent_run": {
            **run_identity.as_dict(),
            "mode": effective_mode,
            "requested_mode": requested_mode,
            "research_depth": route_decision.depth.value,
            "status": (
                "partial"
                if orchestration_summary and orchestration_summary.get("partial")
                else "completed"
            ),
        },
    }
    if orchestration_summary is not None:
        payload["orchestration"] = orchestration_summary
        if orchestration_summary.get("partial"):
            payload["partial"] = True
    if has_specialist_dispatch:
        payload["specialist_dispatch"] = specialist_dispatch
    if resume_metadata is not None:
        payload["resume"] = resume_metadata
    trace_writer.record_terminal(
        status=("partial" if payload.get("partial") else "completed"),
        duration_ms=(time.monotonic() - started_at) * 1000,
        usage=result.usage,
        answer=answer,
        error=result.error,
        finish_reason=result.finish_reason,
        tool_calls=attempted_tools,
    )
    _append_log(handle.log_path, json.dumps(payload, ensure_ascii=False))
    if user_id is not None and payload["ok"]:
        charge_llm_result(user_id, payload, prompt, handle.job_id)
        from .memory import schedule_turn_distill

        schedule_turn_distill(
            user_id, message, result.answer or "", source=handle.job_id
        )
    return JobOutcome(exit_code=0, payload=payload)


def start_chat_job(
    message: str,
    symbols: Optional[List[str]] = None,
    session_key: Optional[str] = None,
    model: str = "auto",
    persona: Optional[str] = None,
    user_id: Optional[int] = None,
    image_paths: Optional[List[str]] = None,
    history: Optional[List[dict]] = None,
    mode: Optional[str] = None,
    auto_meta: Optional[dict] = None,
    auto_task: bool = False,
    shadow_request_text: Optional[str] = None,
    research_decision: AdaptiveResearchDecision | None = None,
    resume_state: dict[str, Any] | None = None,
    explicit_subagents: list[dict[str, Any]] | None = None,
) -> dict:
    """注册进程内 agent 协程，立即返回 {job_id, log_path, model}。"""
    from .jobs import (
        JobError,
        JobOutcome,
        _append_log,
        chat_jobs_accepting,
        spawn_coro_job,
    )

    if not chat_jobs_accepting():
        raise HTTPException(status_code=503, detail="服务正在关闭，暂不接收新对话任务")

    # DB changes are hot-loaded at submission time. Existing jobs retain this
    # immutable snapshot; environment/process overrides remain authoritative.
    gate_config = get_chat_gate_config()
    automation_config = get_automation_config().to_dict()
    acquired = False
    if user_id is not None and not _try_acquire_user_chat_slot(
        int(user_id), gate_config.max_concurrent_jobs
    ):
        raise HTTPException(status_code=429, detail="对话任务过多，请等待当前任务完成")
    acquired = user_id is not None

    slug = f"myfund-dx-{uuid.uuid4().hex}"
    trace_id = f"trace-{uuid.uuid4().hex}"
    model_norm = normalize_backend(model)

    async def _factory(handle):
        factory_started_at = time.monotonic()
        trace_writer = ChatTraceWriter(
            user_id=user_id,
            job_id=handle.job_id,
            trace_id=trace_id,
            session_id=session_key,
            enabled=False,
        )
        try:
            try:
                return await _run_chat_agent_job(
                    handle,
                    message=message,
                    symbols=symbols,
                    model=model_norm,
                    persona=persona,
                    user_id=user_id,
                    image_paths=image_paths,
                    history=history,
                    mode=mode,
                    auto_task=auto_task,
                    auto_meta=auto_meta,
                    shadow_request_text=shadow_request_text,
                    gate_config=gate_config,
                    automation_config=automation_config,
                    session_key=session_key,
                    research_decision=research_decision,
                    trace_id=trace_id,
                    trace_writer=trace_writer,
                    explicit_subagents=explicit_subagents,
                    resume_state=resume_state,
                )
            except Exception as exc:  # terminal answer is mandatory
                logger.exception("chat job boundary degraded job=%s", handle.job_id)
                reason = str(exc)[:400] or exc.__class__.__name__
                forced = str(mode or "").strip().lower()
                boundary_mode = {
                    "single": AgentExecutionMode.SINGLE,
                    "deep_research": AgentExecutionMode.DEEP_RESEARCH,
                    "orchestrated": AgentExecutionMode.ORCHESTRATED,
                }.get(forced)
                boundary_decision = research_decision or decide_adaptive_research(
                    message,
                    symbols,
                    {"task_creation": auto_task},
                    wave_profile=automation_config.get("wave_profile"),
                    child_cap=int(automation_config.get("child_cap") or 3),
                )
                if boundary_mode is None:
                    boundary_mode = AgentExecutionMode(
                        boundary_decision.effective_mode.value
                    )
                boundary_identity = AgentRunIdentity.create(
                    run_id=handle.job_id,
                    trace_id=trace_id,
                    surface=AgentSurface.CHAT,
                    mode=boundary_mode,
                    role="invest",
                    backend=model_norm,
                    session_id=(
                        str(session_key).removeprefix("myfund-")
                        if session_key
                        else None
                    ),
                )
                trace_writer.set_enabled(
                    boundary_mode != AgentExecutionMode.SINGLE
                )
                trace_writer.record_start(
                    boundary_identity.as_dict(),
                    effective_mode=boundary_mode.value,
                    boundary_recovery=True,
                )
                answer = _compact_partial_summary(
                    list(handle.events),
                    [],
                    reason,
                    user_prompt=message,
                    elapsed_sec=time.monotonic() - factory_started_at,
                    attempt_count=1,
                )
                event = {
                    "kind": "answer",
                    "text": answer,
                    "run_id": boundary_identity.run_id,
                    "trace_id": boundary_identity.trace_id,
                    "seq": len(handle.events) + 1,
                    "ts": int(time.time() * 1000),
                }
                handle.events.append(event)
                _write_event_lines(handle.log_path, event)
                payload = {
                    "ok": True,
                    "partial": True,
                    "answer": answer,
                    "degraded_reason": reason,
                    "model": model_norm,
                    "usage": {},
                    "events": list(handle.events),
                    "tool_calls": [],
                    "finish_reason": "boundary_partial",
                    "research_decision": boundary_decision.as_dict(),
                    "trace_id": boundary_identity.trace_id,
                    "agent_run": {
                        **boundary_identity.as_dict(),
                        "research_depth": boundary_decision.depth.value,
                        "status": "partial",
                    },
                }
                if boundary_mode is AgentExecutionMode.ORCHESTRATED:
                    payload["orchestration"] = {
                        "effective_mode": "orchestrated",
                        "requested_mode": "orchestrated",
                        "child_total": 0,
                        "child_running": 0,
                        "running_children": [],
                        "subagent_runs": [],
                        "child_terminal_counts": {},
                        "partial": True,
                        "usage": {},
                        "finalization_method": "deterministic_boundary",
                    }
                trace_writer.record_terminal(
                    status="partial",
                    duration_ms=(time.monotonic() - factory_started_at) * 1000,
                    usage={},
                    answer=answer,
                    error=reason,
                    finish_reason="boundary_partial",
                    tool_calls=[],
                )
                _append_log(handle.log_path, json.dumps(payload, ensure_ascii=False))
                return JobOutcome(exit_code=0, payload=payload)
        finally:
            if acquired:
                _release_user_chat_slot(int(user_id))

    try:
        handle = spawn_coro_job(slug, _factory, heartbeat=True)
    except JobError as exc:
        if acquired:
            _release_user_chat_slot(int(user_id))
        raise HTTPException(status_code=502, detail=f"任务启动失败: {exc}") from exc
    except RuntimeError as exc:
        if acquired:
            _release_user_chat_slot(int(user_id))
        raise HTTPException(status_code=502, detail=f"任务启动失败: {exc}") from exc

    return {
        "job_id": handle.job_id,
        "slug": slug,
        "log_path": str(handle.log_path),
        "model": model_norm,
        "session_key": session_key,
        "trace_id": trace_id,
        **(
            {
                "resume": {
                    "source_job_id": resume_state.get("source_job_id"),
                    "source_trace_id": resume_state.get("source_trace_id"),
                    "reused_tool_calls": len(
                        resume_state.get("completed_tool_calls") or []
                    ),
                }
            }
            if isinstance(resume_state, dict)
            else {}
        ),
    }


# ---------------------------------------------------------------------------
# 路由
# ---------------------------------------------------------------------------

_NAME_MAX = 24
_AUTOMATION_HINTS = ("盯住", "监控")
# 摘要注入比会话启发式更宽：创建/改/停/恢复/删/查看自动化，以及盯盘/提醒检查。
_AUTOMATION_INTENT_HINTS = _AUTOMATION_HINTS + ("盯盘", "自动化", "提醒检查")
_AUTOMATION_INTENT_VERB_RE = re.compile(
    r"(创建|修改|暂停|恢复|删除|查看).{0,16}(自动化|监控|任务)"
)
_AUTOMATION_ACTIVE = frozenset({"pending_approval", "active", "pending"})


def _clip_text(text: Optional[str], n: int = _NAME_MAX) -> str:
    s = " ".join((text or "").split())
    return s[:n] if s else ""


def _default_session_name(message: str) -> str:
    return _clip_text(message) or "新会话"


def _ensure_chat_session_columns(conn) -> None:
    """运行时兜底：会话管理列用 ALTER 补齐（有 chat_message 外键，不 DROP）。"""
    from .db import _migrate_chat_session_columns

    _migrate_chat_session_columns(conn)
    ensure_chat_session_uuid_column(conn)


def _ensure_chat_message_table(conn) -> None:
    from .db import is_mysql, table_columns

    if is_mysql() and table_columns(conn, "chat_message"):
        return
    conn.execute(
        "CREATE TABLE IF NOT EXISTS chat_message ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "session_id INTEGER NOT NULL REFERENCES chat_session(id) ON DELETE CASCADE,"
        "role TEXT NOT NULL,"
        "content TEXT NOT NULL,"
        "events TEXT,"
        "created_at TEXT NOT NULL DEFAULT (datetime('now')))"
    )


def _insert_chat_message(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    conn,
    session_id: int,
    role: str,
    content: str,
    events=None,
    *,
    session_uuid: Optional[str] = None,
    job_id: Optional[str] = None,
    user_id: Optional[int] = None,
    orchestration: Optional[dict] = None,
    research_decision: Optional[dict] = None,
) -> None:
    """只写 SessionStore jsonl；MySQL chat_message 仅存量回退，不再 INSERT。"""
    sid = session_uuid or _lookup_session_uuid(conn, session_id)
    if not sid:
        return
    try:
        default_store().append_message(
            sid,
            role,
            content,
            events=events if isinstance(events, list) else None,
            job_id=job_id,
            user_id=user_id,
            orchestration=orchestration,
            research_decision=research_decision,
        )
    except (OSError, TypeError, ValueError):
        logger.exception("session_store append failed session=%s", sid)


HISTORY_FETCH_LIMIT = 20
HISTORY_CHAR_LIMIT = 24 * 1024
_CONTINUE_HINTS = re.compile(
    r"(继续|未完成|请继续|接着做|接着写|接着分析)",
    re.IGNORECASE,
)


def _lookup_session_uuid(conn, session_pk: int) -> Optional[str]:
    """数字主键 → session_uuid；列不存在或空则 None。"""
    try:
        row = conn.execute(
            "SELECT session_uuid FROM chat_session WHERE id = ?",
            (session_pk,),
        ).fetchone()
    except Exception:  # pylint: disable=broad-exception-caught
        return None
    if row is None:
        return None
    value = row["session_uuid"] if "session_uuid" in row.keys() else None
    return str(value) if value else None


def _session_store_messages(
    session_uuid: Optional[str],
    *,
    limit: int = 500,
    include_events: bool = True,
) -> Optional[list[dict[str, Any]]]:
    """jsonl 有文件返回消息（可空列表）；缺失/非法 id 返回 None。"""
    if not session_uuid:
        return None
    try:
        return default_store().read_messages(
            session_uuid, limit=limit, include_events=include_events
        )
    except (OSError, TypeError, ValueError):
        return None


def _last_preview_from_records(records: list[dict[str, Any]]) -> Optional[str]:
    """取最近一条 user/assistant 正文。"""
    for rec in reversed(records):
        role = str(rec.get("role") or "").strip()
        content = rec.get("content")
        if (
            role in ("user", "assistant")
            and isinstance(content, str)
            and content.strip()
        ):
            return content
    return None


def _mysql_message_preview(conn, session_pk: int) -> Optional[str]:
    """存量回退：旧会话消息仍在 chat_message。"""
    _ensure_chat_message_table(conn)
    last = conn.execute(
        "SELECT content FROM chat_message "
        "WHERE session_id = ? AND role IN ('user', 'assistant') "
        "ORDER BY id DESC LIMIT 1",
        (session_pk,),
    ).fetchone()
    return last["content"] if last is not None else None


def _session_preview_text(conn, row, user_id: int) -> Optional[str]:
    """列表/补丁预览：jsonl 优先（校验 session 头 user_id），空或缺失回退 MySQL。"""
    public_id = _session_public_id(row)
    stored = _session_store_messages(public_id, include_events=False)
    if stored:
        head = default_store().get_session_head(public_id)
        if head is None or head.get("user_id") in (None, user_id):
            preview = _last_preview_from_records(stored)
            if preview is not None:
                return preview
    return _mysql_message_preview(conn, int(row["id"]))


def _parse_stored_events(raw) -> list:
    """把 jsonl/MySQL events 规范成 list。"""
    if isinstance(raw, list):
        return raw
    if not raw:
        return []
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError):
            return []
        return parsed if isinstance(parsed, list) else []
    return []


def _mysql_assistant_event_rows(conn, session_pk: int) -> list[tuple[str, list]]:
    """存量回退：chat_message 助理 events（新→旧）。"""
    _ensure_chat_message_table(conn)
    rows = conn.execute(
        "SELECT id, events FROM chat_message WHERE session_id = ? AND role = 'assistant' "
        "ORDER BY id DESC",
        (session_pk,),
    ).fetchall()
    return [(str(row["id"]), _parse_stored_events(row["events"])) for row in rows]


def _assistant_event_rows(conn, session_pk: int) -> list[tuple[str, list]]:
    """助理 events：jsonl 优先；文件缺失回退 MySQL。"""
    sid = _lookup_session_uuid(conn, session_pk)
    stored = _session_store_messages(sid, include_events=True) if sid else None
    if stored is not None:
        rows: list[tuple[str, list]] = []
        for rec in reversed(stored):
            if rec.get("role") != "assistant":
                continue
            rows.append(
                (str(rec.get("id") or ""), _parse_stored_events(rec.get("events")))
            )
        return rows
    return _mysql_assistant_event_rows(conn, session_pk)


def _session_public_id(row) -> str:
    """对外 session_id：优先 session_uuid，缺省回退数字主键字符串。"""
    keys = row.keys() if hasattr(row, "keys") else []
    if "session_uuid" in keys and row["session_uuid"]:
        return str(row["session_uuid"])
    return str(row["id"])


def _is_int_session_ref(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return value > 0
    text = str(value or "").strip()
    return text.isdigit() and int(text) > 0


def _resolve_owned_session(conn, session_ref, user_id: int):
    """按 session_uuid 或旧数字 id 取本人会话；找不到 404。"""
    _ensure_chat_session_columns(conn)
    if _is_int_session_ref(session_ref):
        row = conn.execute(
            "SELECT * FROM chat_session WHERE id = ? AND user_id = ?",
            (int(session_ref), user_id),
        ).fetchone()
        if row is not None:
            return row
    row = conn.execute(
        "SELECT * FROM chat_session WHERE session_uuid = ? AND user_id = ?",
        (str(session_ref).strip(), user_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    return row


def _coerce_session_pk(conn, session_ref) -> Optional[int]:
    """uuid / 数字 → chat_session.id。"""
    if session_ref is None or session_ref == "":
        return None
    if _is_int_session_ref(session_ref):
        return int(session_ref)
    row = conn.execute(
        "SELECT id FROM chat_session WHERE session_uuid = ?",
        (str(session_ref).strip(),),
    ).fetchone()
    return int(row["id"]) if row is not None else None


def _coerce_uuid_or_400(raw: Any) -> str:
    """前端预生成（延迟创建）的 session_uuid：非法格式直接 400。"""
    try:
        parsed = uuid.UUID(str(raw).strip())
    except (ValueError, AttributeError, TypeError):
        raise HTTPException(status_code=400, detail="session_id 格式非法")
    return str(parsed)


def _is_continue_message(message: str) -> bool:
    return bool(_CONTINUE_HINTS.search((message or "").strip()))


def _events_to_summary(events) -> str:
    """把 events 压成短文本，供续投注入。"""
    if not events:
        return ""
    if isinstance(events, str):
        try:
            events = json.loads(events)
        except (ValueError, TypeError):
            return events[:800]
    if not isinstance(events, list):
        return ""
    parts: list[str] = []
    for ev in events:
        if not isinstance(ev, dict):
            continue
        kind = str(ev.get("kind") or "").strip()
        text = str(ev.get("text") or ev.get("question") or "").strip()
        name = str(ev.get("name") or ev.get("title") or "").strip()
        line = " ".join(p for p in (kind, name, text) if p)
        if line:
            parts.append(line[:400])
    return "\n".join(parts)


def _load_continue_events_text(session_uuid: str) -> str:
    """最近 5 条带 events 的摘要，总量不超过 HISTORY_CHAR_LIMIT。"""
    if not session_uuid:
        return ""
    try:
        rows = default_store().read_messages(session_uuid, limit=5, include_events=True)
    except ValueError:
        return ""
    if not rows:
        return ""
    chunks: list[str] = []
    used = 0
    for rec in rows:
        text = _events_to_summary(rec.get("events"))
        if not text:
            continue
        if used + len(text) > HISTORY_CHAR_LIMIT:
            remain = HISTORY_CHAR_LIMIT - used
            if remain > 0:
                chunks.append(text[:remain])
            break
        chunks.append(text)
        used += len(text)
    return "\n".join(chunks)


def _read_status_json_error(job_id: str) -> Optional[str]:
    """status.json 里的失败原因（chat_job.error 为空时兜底）。"""
    if not job_id:
        return None
    try:
        from .jobs import _read_status_file

        data = _read_status_file(job_id)
    except Exception:  # pylint: disable=broad-exception-caught
        return None
    if not data:
        return None
    for key in ("error", "message", "detail"):
        val = data.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()[:800]
    return None


def _decode_research_decision(value: Any) -> Optional[dict[str, Any]]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return None
    if not isinstance(value, dict):
        return None
    depth = str(value.get("depth") or "")
    if depth not in {"quick", "focused", "comprehensive"}:
        return None
    if value.get("asset_research") is not True:
        return None
    return dict(value)


def _research_decision_from_payload(value: Any) -> Optional[dict[str, Any]]:
    if not isinstance(value, dict):
        return _decode_research_decision(value)
    candidates = [
        value.get("research_context"),
        value.get("research_decision"),
        (value.get("orchestration") or {}).get("research_decision")
        if isinstance(value.get("orchestration"), dict)
        else None,
        value.get("research_shadow"),
        value,
    ]
    for candidate in candidates:
        decoded = _decode_research_decision(candidate)
        if decoded is not None:
            return decoded
    return None


def _load_previous_research_decision(
    last_job: dict[str, Any], session_uuid: Optional[str]
) -> Optional[dict[str, Any]]:
    """Read the latest durable decision with rolling fallbacks for old runs."""

    decision = _research_decision_from_payload(last_job)
    if decision is not None:
        return decision
    job_id = str(last_job.get("job_id") or "")
    if job_id:
        from .jobs import JobError, _read_status_file

        try:
            status_payload = _read_status_file(job_id)
        except (JobError, OSError, TypeError, ValueError):
            status_payload = None
        decision = _research_decision_from_payload(status_payload)
        if decision is not None:
            return decision
    stored = _session_store_messages(session_uuid, include_events=True)
    for record in reversed(stored or []):
        if record.get("role") != "assistant":
            continue
        if job_id and record.get("job_id") not in (None, job_id):
            continue
        decision = _research_decision_from_payload(record)
        if decision is not None:
            return decision
    if job_id:
        log_path = _resolve_log_path(job_id)
        try:
            with open(log_path, "r", encoding="utf-8") as handle:
                parsed = _extract_payload_from_log(handle.read())
        except OSError:
            parsed = None
        decision = _research_decision_from_payload(parsed)
        if decision is not None:
            return decision
    return None


def _resolve_session_mode(
    conn,
    session_uuid: Optional[str],
    user_message: str,
    *,
    routing_message: Optional[str] = None,
    symbols: Optional[List[str]] = None,
    auto_task: bool = False,
    explicit_subagents: bool = False,
) -> tuple[str, str, AdaptiveResearchDecision]:
    """Keep continuation evidence and bind the adaptive decision for this turn."""

    last = get_latest_chat_job(conn, session_uuid) if session_uuid else None
    is_continuation = _is_continue_message(user_message)
    extra = ""
    if last and is_continuation:
        err = (last.get("error") or "") if last.get("error") else None
        if not err:
            err = _read_status_json_error(str(last.get("job_id") or ""))
        if err:
            extra += f"\n\n【续投】上次未完成原因：{err}"
        ev_text = _load_continue_events_text(session_uuid) if session_uuid else ""
        if ev_text:
            extra += f"\n\n【上次事件摘要】\n{ev_text}"
    automation_config = get_automation_config()
    current = decide_adaptive_research(
        routing_message if routing_message is not None else user_message,
        symbols,
        {
            "task_creation": auto_task,
            "factor_lookup": is_explicit_factor_lookup(user_message),
        },
        wave_profile=automation_config.wave_profile,
        child_cap=automation_config.child_cap,
    )
    if auto_task or is_automation_intent(user_message) or last is None:
        return AgentExecutionMode.ADAPTIVE.value, extra, current
    explicit_depth = detect_explicit_research_depth(user_message)
    if not is_continuation and explicit_depth is None and not explicit_subagents:
        return AgentExecutionMode.ADAPTIVE.value, extra, current
    previous = _load_previous_research_decision(last, session_uuid)
    if previous is None:
        return AgentExecutionMode.ADAPTIVE.value, extra, current
    selected_depth = explicit_depth or previous.get("depth")
    inherited = retarget_research_decision(
        previous,
        selected_depth,
        explicit=explicit_depth is not None,
        wave_profile=automation_config.wave_profile,
        child_cap=automation_config.child_cap,
    )
    return AgentExecutionMode.ADAPTIVE.value, extra, inherited or current


def _load_session_history(
    conn,
    session_id: int,
    limit: int = HISTORY_FETCH_LIMIT,
    session_uuid: Optional[str] = None,
) -> list:
    """取该 session 最近 N 条 user/assistant 文本轮。

    先读 jsonl（include_events=False）；文件不存在回退 MySQL chat_message。
    当前 user 消息在 start_chat_job 之后才入库，因此此处天然不含本轮。
    """
    sid = session_uuid or _lookup_session_uuid(conn, session_id)
    if sid:
        stored = default_store().read_messages(
            sid, limit=max(1, int(limit)), include_events=False
        )
        if stored is not None:
            history = []
            for rec in stored:
                role = str(rec.get("role") or "").strip()
                content = rec.get("content")
                if role not in ("user", "assistant"):
                    continue
                if not isinstance(content, str) or not content.strip():
                    continue
                history.append({"role": role, "content": content})
            return history
    _ensure_chat_message_table(conn)
    rows = conn.execute(
        "SELECT role, content FROM chat_message "
        "WHERE session_id = ? AND role IN ('user', 'assistant') "
        "ORDER BY id DESC LIMIT ?",
        (session_id, max(1, int(limit))),
    ).fetchall()
    history = []
    for row in reversed(rows):
        role = str(row["role"] or "").strip()
        content = row["content"]
        if role not in ("user", "assistant"):
            continue
        if not isinstance(content, str) or not content.strip():
            continue
        history.append({"role": role, "content": content})
    return history


@router.post("/api/chat/upload", status_code=200)
async def chat_upload(
    file: UploadFile = File(...),
    user: dict = Depends(get_current_user),
):
    """multipart 上传对话附件：校验类型/大小后以 uuid 文件名落盘。"""
    chunks: list[bytes] = []
    total = 0
    limit = int(config.UPLOAD_MAX_BYTES)
    while True:
        piece = await file.read(1024 * 1024)
        if not piece:
            break
        total += len(piece)
        if total > limit:
            raise HTTPException(status_code=413, detail="文件超过 20MB 上限")
        chunks.append(piece)
    return save_bytes(b"".join(chunks), file.filename, file.content_type, user["id"])


@router.get("/api/chat/uploads/{file_id}")
def chat_upload_file(
    file_id: str = Path(
        ..., min_length=8, max_length=64, pattern=r"^[0-9a-fA-F-]{8,64}$"
    ),
    user: dict = Depends(get_current_user),
):
    """按 uuid 取回已上传文件（鉴权；id 不可猜测）。"""
    path = resolve_upload_path(file_id, user["id"])
    if path is None:
        raise HTTPException(status_code=404, detail="附件不存在")
    return FileResponse(path, filename=path.name)


@router.get("/api/chat/subagents")
def chat_enabled_subagents(user: dict = Depends(get_current_user)):
    """Expose the enabled invest-chat mention names without admin-only config."""

    del user
    from .subagent_registry import get_enabled_subagents

    return {
        "items": [
            {
                "name": str(item.get("name") or ""),
                "display_name": str(item.get("display_name") or ""),
                "description": str(item.get("description") or ""),
            }
            for item in get_enabled_subagents()
            if item.get("name")
        ]
    }


@router.post("/api/chat", status_code=202)
async def chat(body: ChatIn, user: dict = Depends(get_current_user)):
    """发起快速诊断（进程内 agent，立即返回 job id / 日志路径 / session_id）。"""
    from .jobs import chat_jobs_accepting

    if not chat_jobs_accepting():
        raise HTTPException(status_code=503, detail="服务正在关闭，暂不接收新对话任务")
    if get_balance(user["id"]) <= 0:
        raise HTTPException(status_code=402, detail="点数不足，请联系管理员或稍后再试")
    denied = check_input_gate(body.message) or check_input_gate(
        body.ask_user_answer or ""
    )
    if denied:
        raise HTTPException(status_code=400, detail=denied)

    att_payload = [a.model_dump() for a in (body.attachments or [])]
    seed_message = body.message
    if not (seed_message or "").strip() and (body.ask_user_answer or "").strip():
        seed_message = body.ask_user_answer.strip()
    stored_message, has_image = apply_attachments(seed_message, att_payload, user["id"])
    stored_message, command_marker = parse_auto_command(stored_message)
    auto_task = command_marker == "auto"
    if not has_image:
        has_image = attachments_have_image(att_payload, user["id"])
    symbols_s = ",".join(body.symbols) if body.symbols else None
    session_pk: Optional[int] = None
    session_uuid: Optional[str] = None
    history: list = []
    prior_symbols: list[str] = []
    with get_conn() as conn:
        _ensure_chat_session_columns(conn)
        if body.session_id is not None:
            try:
                row = _resolve_owned_session(conn, body.session_id, user["id"])
                session_pk = int(row["id"])
                session_uuid = _session_public_id(row)
                try:
                    prior_symbols = [
                        item.strip()
                        for item in str(row["symbols"] or "").split(",")
                        if item.strip()
                    ]
                except (KeyError, IndexError, TypeError):
                    prior_symbols = []
                history = _load_session_history(
                    conn, session_pk, session_uuid=session_uuid
                )
            except HTTPException:
                # 前端「新任务」预生成 uuid 尚未落库（延迟创建：没说话不建档）。
                # 未知但格式合法的 uuid → 按该 uuid 建档；非法格式 → 400。
                session_uuid = _coerce_uuid_or_400(body.session_id)
                cur = conn.execute(
                    "INSERT INTO chat_session "
                    "(user_id, session_uuid, job_id, message, symbols, status, "
                    "name, is_pinned, is_archived, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, datetime('now'))",
                    (
                        user["id"],
                        session_uuid,
                        None,
                        "",
                        None,
                        "pending",
                        _default_session_name(stored_message or body.message),
                    ),
                )
                session_pk = int(cur.lastrowid)
        else:
            session_uuid = str(uuid.uuid4())
            cur = conn.execute(
                "INSERT INTO chat_session "
                "(user_id, session_uuid, job_id, message, symbols, status, "
                "name, is_pinned, is_archived, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, datetime('now'))",
                (
                    user["id"],
                    session_uuid,
                    None,
                    stored_message,
                    symbols_s,
                    "running",
                    _default_session_name(stored_message or body.message),
                ),
            )
            session_pk = int(cur.lastrowid)

    if (body.ask_user_answer or "").strip():
        stored_message = format_ask_user_reply(body.ask_user_answer, body.message)
        if session_pk:
            mark_ask_user_answered(session_pk, body.ask_user_answer.strip())

    from .subagent_dispatch import parse_explicit_subagent_requests

    explicit_subagents = parse_explicit_subagent_requests(
        stored_message,
        symbols=[*(body.symbols or []), *prior_symbols],
        history=history,
    )

    session_key = f"myfund-{session_uuid or session_pk}"
    prompt_message = _with_automations_context(user["id"], stored_message)
    with get_conn() as conn:
        chat_mode, mode_extra, research_decision = _resolve_session_mode(
            conn,
            session_uuid,
            stored_message,
            routing_message=prompt_message,
            symbols=body.symbols,
            auto_task=auto_task,
            explicit_subagents=bool(explicit_subagents),
        )
    prompt_message = inject_factor_tool_hint(prompt_message)
    if mode_extra:
        prompt_message = f"{prompt_message}{mode_extra}"
    chat_model = resolve_effective_model(
        body.model, stored_message, att_payload, user_id=user["id"]
    )
    if not is_enabled_model(chat_model):
        from .llm import LLMError, _load_model

        try:
            _load_model(chat_model)
        except LLMError as exc:
            if exc.status_code in (403, 404):
                raise HTTPException(
                    status_code=400,
                    detail=f"模型不存在或已禁用: {chat_model}",
                ) from exc
            raise
    persona = _agent_persona_from_user(user)
    from .agent_runtime import extract_image_paths

    image_paths = extract_image_paths(stored_message)
    diagnosis_kwargs = {
        "session_key": session_key,
        "model": chat_model,
        "user_id": user["id"],
        "image_paths": image_paths or None,
        "history": history or None,
        "mode": chat_mode,
        "auto_task": auto_task,
        "shadow_request_text": stored_message,
        "research_decision": research_decision,
        "explicit_subagents": explicit_subagents or None,
    }
    if body.auto_meta is not None:
        diagnosis_kwargs["auto_meta"] = body.auto_meta
    if persona:
        diagnosis_kwargs["persona"] = persona
    result = start_chat_job(prompt_message, body.symbols, **diagnosis_kwargs)
    with get_conn() as conn:
        # 不再写 job_id；读取优先 chat_job，chat_session.job_id 仅存量回退。
        conn.execute(
            "UPDATE chat_session SET message = ?, symbols = ?, "
            "status = ?, updated_at = datetime('now') WHERE id = ?",
            (stored_message, symbols_s, "running", session_pk),
        )
        insert_chat_job(
            conn,
            session_uuid or str(session_pk),
            result["job_id"],
            _job_prompt_with_auto_meta(
                prompt_message, body.auto_meta if auto_task else None
            ),
            result.get("model") or chat_model,
            chat_mode,
            user_id=user["id"],
            research_decision=research_decision.as_dict(),
        )
        _insert_chat_message(
            conn,
            session_pk,
            "user",
            stored_message,
            session_uuid=session_uuid,
            job_id=result["job_id"],
            user_id=user["id"],
        )
    return {
        "job_id": result["job_id"],
        "session_id": session_uuid or str(session_pk),
        "model": result.get("model") or chat_model,
        "trace_id": result.get("trace_id"),
    }


@router.post("/api/chat/jobs/{job_id}/resume", status_code=202)
async def resume_chat_job(
    job_id: str = Path(
        ..., min_length=8, max_length=128, pattern=r"^[A-Za-z0-9_.\-]+$"
    ),
    user: dict = Depends(get_current_user),
):
    """Resume an interrupted read-only chat run from persisted Observations."""

    from .jobs import chat_jobs_accepting, has_live_job, job_status

    if not chat_jobs_accepting():
        raise HTTPException(status_code=503, detail="服务正在关闭，暂不接收新对话任务")
    if get_balance(user["id"]) <= 0:
        raise HTTPException(status_code=402, detail="点数不足，请联系管理员或稍后再试")

    with get_conn() as conn:
        _ensure_chat_session_columns(conn)
        job_row = get_chat_job(conn, job_id, user_id=user["id"])
        if job_row is None:
            raise HTTPException(status_code=404, detail="诊断任务不存在")
        session = conn.execute(
            "SELECT id, session_uuid, symbols FROM chat_session "
            "WHERE session_uuid = ? AND user_id = ?",
            (job_row.get("session_id"), user["id"]),
        ).fetchone()
    if session is None:
        raise HTTPException(status_code=404, detail="诊断任务不存在")

    meta = await job_status(job_id)
    live = has_live_job(job_id)
    runtime_status = str(meta.get("status") or "not_found")
    durable_status = str(job_row.get("status") or "")
    if live or runtime_status == "running" or (
        runtime_status == "not_found" and durable_status == "running"
    ):
        raise HTTPException(status_code=409, detail="运行中的任务不能 resume")
    finish_reason = str(meta.get("finish_reason") or "")
    interrupted_partial = bool(meta.get("partial")) and bool(
        re.search(
            r"timeout|cancel|degraded|attempts_exhausted|boundary_partial|wall",
            finish_reason,
            re.IGNORECASE,
        )
    )
    if (
        runtime_status not in {"failed", "stopped"}
        and durable_status not in {"failed", "stopped"}
        and not interrupted_partial
    ):
        raise HTTPException(status_code=409, detail="只有中断或失败终态可以 resume")

    try:
        resume_state = load_chat_resume_state(job_id, user_id=int(user["id"]))
    except ChatResumeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    prompt = str(job_row.get("prompt") or "").strip()
    if not prompt:
        raise HTTPException(status_code=409, detail="原任务 prompt 缺失，无法 resume")
    model = str(job_row.get("model") or "auto")
    if not is_enabled_model(model):
        raise HTTPException(status_code=409, detail=f"原任务模型已禁用: {model}")
    symbols = [
        item.strip()
        for item in str(session["symbols"] or "").split(",")
        if item.strip()
    ]
    session_uuid = _session_public_id(session)
    persona = _agent_persona_from_user(user) or None
    result = start_chat_job(
        prompt,
        symbols or None,
        session_key=f"myfund-{session_uuid}",
        model=model,
        persona=persona,
        user_id=user["id"],
        mode=str(job_row.get("mode") or "") or None,
        shadow_request_text=prompt,
        resume_state=resume_state,
    )
    with get_conn() as conn:
        conn.execute(
            "UPDATE chat_session SET status = 'running', updated_at = CURRENT_TIMESTAMP "
            "WHERE id = ? AND user_id = ?",
            (int(session["id"]), user["id"]),
        )
        insert_chat_job(
            conn,
            session_uuid,
            result["job_id"],
            prompt,
            result.get("model") or model,
            str(job_row.get("mode") or "") or None,
            user_id=user["id"],
        )
    return {
        "job_id": result["job_id"],
        "session_id": session_uuid,
        "model": result.get("model") or model,
        "trace_id": result.get("trace_id"),
        "resume": result.get("resume"),
    }


@router.get("/api/chat/jobs/{job_id}")
async def chat_job_status(
    job_id: str = Path(
        ..., min_length=8, max_length=128, pattern=r"^[A-Za-z0-9_.\-]+$"
    ),
    user: dict = Depends(get_current_user),
):
    """查询自建 jobs 后台任务状态（job_status + 日志尾部）。

    任务归属校验前置——按 chat_session.user_id 与当前登录用户比对，
    非本人一律 404（与「任务不存在」同文案，不泄露存在性）。
    """
    from .jobs import has_live_job, job_status, job_tail

    session_message = ""
    with get_conn() as conn:
        _ensure_chat_session_columns(conn)
        row = None
        job_row = get_chat_job(conn, job_id, user_id=user["id"])
        if job_row and job_row.get("session_id"):
            row = conn.execute(
                "SELECT id, session_uuid, message, status FROM chat_session "
                "WHERE session_uuid = ? AND user_id = ?",
                (job_row["session_id"], user["id"]),
            ).fetchone()
        if row is None:
            # 存量回退：旧会话仍可能只有 chat_session.job_id。
            row = conn.execute(
                "SELECT id, session_uuid, message, status FROM chat_session "
                "WHERE job_id = ? AND user_id = ?",
                (job_id, user["id"]),
            ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="诊断任务不存在")
    session_id = int(row["id"])
    session_public_id = _session_public_id(row)
    session_message = row["message"] or ""
    session_status = row["status"] if "status" in row.keys() else None
    meta = await job_status(job_id)
    status = str(meta.get("status") or "not_found")
    terminal_partial = bool(meta.get("partial"))
    if status not in _JOB_STATUSES:
        status = "not_found"

    if status == "running" and not has_live_job(job_id):
        from .chat_job_recovery import (
            CHAT_JOB_LOST_ERROR,
            finalize_orphan_chat_jobs,
            heartbeat_is_expired,
        )

        heartbeat_at = job_row.get("heartbeat_at") if job_row else None
        if heartbeat_is_expired(heartbeat_at):
            fallbacks = {job_id: session_id} if job_row is None else None
            await asyncio.to_thread(
                finalize_orphan_chat_jobs,
                CHAT_JOB_LOST_ERROR,
                job_ids=[job_id],
                fallback_session_ids=fallbacks,
            )
            meta = await job_status(job_id)
            status = str(meta.get("status") or "failed")
            session_status = status

    if status == "not_found":
        resolved = await _resolve_missing_job(
            job_id, session_id, session_status, session_public_id=session_public_id
        )
        if resolved is None:
            raise HTTPException(status_code=404, detail="诊断任务不存在")
        return resolved

    # 用户已显式停止：即使磁盘 status.json 仍为 running（重启残留），对外一律终态 stopped
    if session_status == "stopped":
        status = "stopped"

    # job 进入终态时回写 chat_session.status（done/failed），不再停留在创建时快照。
    if status in ("done", "failed"):
        with get_conn() as conn:
            row = conn.execute(
                "SELECT id, status FROM chat_session WHERE id = ? AND user_id = ?",
                (session_id, user["id"]),
            ).fetchone()
            if row is None:
                # 存量回退：旧会话仍可能只有 chat_session.job_id。
                row = conn.execute(
                    "SELECT id, status FROM chat_session WHERE job_id = ? AND user_id = ?",
                    (job_id, user["id"]),
                ).fetchone()
            if row is not None and row["status"] != status:
                conn.execute(
                    "UPDATE chat_session SET status = ? WHERE id = ?",
                    (status, row["id"]),
                )
    first_done = bool(
        status == "done"
        and session_status != "done"
        and job_id not in _charged_jobs
        and not terminal_partial
    )

    log_path = meta.get("log_path") or _resolve_log_path(job_id)
    log_tail = job_tail(job_id, n=20) or None
    answer = None
    events = []
    job_model = None
    usage = None
    terminal_error = None
    finish_reason = None
    tool_calls = []
    research_shadow = None
    research_decision = None
    orchestration = None
    specialist_dispatch = None
    agent_run = (
        dict(meta.get("agent_run")) if isinstance(meta.get("agent_run"), dict) else None
    )
    structured_terminal = status in ("done", "failed", "stopped") and any(
        key in meta
        for key in ("answer", "error", "finish_reason", "usage", "tool_calls")
    )
    if status == "running" and isinstance(meta.get("events"), list):
        # 当前进程内任务直接返回 JobHandle 中的结构化事件；日志不是实时协议。
        research_shadow = _research_shadow_from_events(meta["events"])
        research_decision = (
            dict(meta["research_decision"])
            if isinstance(meta.get("research_decision"), dict)
            else None
        )
        events = _compact_activity_events(meta["events"])
    elif structured_terminal:
        answer = meta.get("answer") if isinstance(meta.get("answer"), str) else None
        terminal_error = (
            meta.get("error") if isinstance(meta.get("error"), str) else None
        )
        events = (
            _compact_activity_events(meta.get("events"))
            if isinstance(meta.get("events"), list)
            else []
        )
        job_model = meta.get("model") if isinstance(meta.get("model"), str) else None
        usage = normalize_usage(meta.get("usage"))
        finish_reason = (
            meta.get("finish_reason")
            if isinstance(meta.get("finish_reason"), str)
            else None
        )
        tool_calls = (
            meta.get("tool_calls") if isinstance(meta.get("tool_calls"), list) else []
        )
        research_shadow = _normalize_research_shadow(meta.get("research_shadow"))
        research_decision = (
            dict(meta["research_decision"])
            if isinstance(meta.get("research_decision"), dict)
            else None
        )
        orchestration = (
            dict(meta.get("orchestration"))
            if isinstance(meta.get("orchestration"), dict)
            else None
        )
        specialist_dispatch = (
            dict(meta.get("specialist_dispatch"))
            if isinstance(meta.get("specialist_dispatch"), dict)
            else None
        )
        agent_run = (
            dict(meta.get("agent_run"))
            if isinstance(meta.get("agent_run"), dict)
            else None
        )
        if research_shadow is None:
            research_shadow = _research_shadow_from_events(meta.get("events"))
    elif log_path and os.path.isfile(log_path):
        try:
            full_log, buffered_events = _read_log_incremental(job_id, log_path)
            parsed = _extract_payload_from_log(full_log)
            answer = parsed.get("answer")
            events = (
                _compact_activity_events(buffered_events)
                if buffered_events
                else parsed.get("events") or []
            )
            job_model = parsed.get("model") or _extract_model_from_log(full_log)
            usage = parsed.get("usage")
            terminal_error = parsed.get("error")
            finish_reason = parsed.get("finish_reason")
            tool_calls = parsed.get("tool_calls") or []
            research_shadow = parsed.get("research_shadow")
            research_decision = parsed.get("research_decision")
            orchestration = parsed.get("orchestration")
            specialist_dispatch = parsed.get("specialist_dispatch")
            agent_run = parsed.get("agent_run")
        except OSError:
            pass

    if first_done and answer:
        from .automation_runner import charge_llm_result

        _charged_jobs.add(job_id)
        charge_llm_result(
            user["id"],
            {
                "ok": True,
                "answer": answer,
                "usage": usage,
                "model": job_model or "flash",
            },
            session_message,
            job_id,
        )

    proposal_id = None
    proposal = None
    if status == "done" and answer and config.PROPOSAL_ENABLED:
        persisted = persist_proposal_from_answer(
            user["id"],
            answer,
            session_id=session_id,
            auto_meta=_auto_meta_from_job_prompt(
                job_row.get("prompt") if job_row else None
            ),
        )
        if persisted:
            proposal_id = persisted.get("id")
            proposal = persisted
            events = list(events or [])
            events.append(
                {
                    "kind": "proposal",
                    "proposal_id": proposal_id,
                    "status": persisted.get("status") or "pending_approval",
                    "proposal": _proposal_view(persisted),
                    "text": f"提案已生成：{persisted.get('name') or ''}（待批准）",
                }
            )

    ask_user = None
    if status == "done" and answer:
        parsed_ask = extract_ask_user(answer)
        if parsed_ask:
            persisted_ask = _session_ask_user_event(session_id) if session_id else None
            same_question = bool(
                persisted_ask
                and persisted_ask.get("question") == parsed_ask.get("question")
            )
            ask_user = _ask_user_view(
                parsed_ask,
                answered=bool(same_question and (persisted_ask or {}).get("answered")),
            )
            events = list(events or [])
            existing_clar = next(
                (
                    ev
                    for ev in events
                    if isinstance(ev, dict)
                    and ev.get("kind") in ("clarification", "ask_user")
                ),
                None,
            )
            if existing_clar is None:
                events.append(
                    {
                        "kind": "clarification",
                        "question": ask_user["question"],
                        "choices": ask_user["choices"],
                        "allow_custom": ask_user["allow_custom"],
                        "answered": ask_user["answered"],
                        "text": ask_user["question"],
                    }
                )
            else:
                existing_clar["answered"] = ask_user["answered"]
                existing_clar.setdefault("question", ask_user["question"])
                existing_clar.setdefault("choices", ask_user["choices"])
                existing_clar.setdefault("allow_custom", ask_user["allow_custom"])
    if ask_user is None and session_id:
        latest_ask = _session_ask_user_event(session_id)
        # 当前 job 没有自己的 ask_user 时，只回传尚未回答的卡片，避免已答状态贴到新消息
        if latest_ask and not latest_ask.get("answered"):
            ask_user = latest_ask
    clarification = (
        {
            "question": ask_user["question"],
            "choices": ask_user["choices"],
            "allow_custom": ask_user["allow_custom"],
        }
        if ask_user
        else None
    )

    artifact = _session_artifact_event(session_id)
    if (
        artifact is None
        and status == "done"
        and answer
        and detect_analysis_artifact(answer, events)
    ):
        try:
            artifact = generate_analysis_artifacts(
                user["id"], session_id, session_message, answer
            )
        except Exception:
            # 产物是回答的增强能力，生成失败不应让已完成的 chat 变成失败。
            artifact = None
    if artifact is not None:
        events = list(events or [])
        if _artifact_from_events(events) is None:
            events.append({"kind": "artifact", **artifact})

    display_answer = strip_display_json(answer) if answer else answer

    persist_content = display_answer or ""
    if status == "failed" and not persist_content:
        persist_content = f"诊断失败：{terminal_error or '任务未成功完成。'}"
    if status in ("done", "failed") and (persist_content or events or clarification):
        _persist_assistant_if_needed(
            session_id,
            persist_content or ((clarification or {}).get("question") or ""),
            events,
            job_id=job_id,
            orchestration=orchestration,
            research_decision=research_decision,
        )
    if status in ("done", "failed", "stopped"):
        with get_conn() as conn:
            finish_chat_job(
                conn,
                job_id,
                status,
                result=display_answer,
                error=None if status == "done" else (terminal_error or status),
            )

    payload = {
        "job_id": job_id,
        "session_id": session_public_id,
        "status": status,
        "log_tail": log_tail,
        "answer": display_answer,
        "events": events,
    }
    if status == "running":
        answer_stream = _answer_stream_from_events(events)
        if answer_stream["started"]:
            payload.update(
                {
                    "answer_so_far": answer_stream["answer_so_far"],
                    "answer_delta_seq": answer_stream["answer_delta_seq"],
                    "answer_generation": answer_stream["answer_generation"],
                    "answer_streaming": True,
                }
            )
    if terminal_partial:
        payload["partial"] = True
    if terminal_error:
        payload["error"] = terminal_error
    if finish_reason:
        payload["finish_reason"] = finish_reason
    if tool_calls:
        payload["tool_calls"] = tool_calls
    if usage is not None:
        payload["usage"] = usage
    if job_model:
        payload["model"] = job_model
    if research_shadow:
        payload["research_shadow"] = research_shadow
    if research_decision:
        payload["research_decision"] = research_decision
    if orchestration:
        payload["orchestration"] = orchestration
    if specialist_dispatch:
        payload["specialist_dispatch"] = specialist_dispatch
    if agent_run:
        payload["agent_run"] = agent_run
    if clarification:
        payload["clarification"] = clarification
    if ask_user:
        payload["ask_user"] = ask_user
    if artifact:
        payload["artifact"] = artifact
    if proposal_id is not None:
        payload["proposal_id"] = proposal_id
        payload["proposal"] = proposal
        payload["proposal_status"] = (proposal or {}).get(
            "status"
        ) or "pending_approval"
    else:
        existing = _session_proposal_event(session_id)
        if existing:
            payload["proposal_id"] = existing.get("proposal_id")
            payload["proposal"] = existing.get("proposal")
            payload["proposal_status"] = existing.get("status")
    return payload


def _is_automation_session(row, conn=None) -> bool:
    """是否「盯住」类自动化会话。

    优先看 automation_id 是否指向 pending/active 任务；
    暂无关联时按 name/message 含「盯住」/「监控」启发式（见需求注释）。
    """
    keys = row.keys() if hasattr(row, "keys") else []
    aid = row["automation_id"] if "automation_id" in keys else None
    if aid and conn is not None:
        task = conn.execute(
            "SELECT status FROM automation_task WHERE id = ?",
            (int(aid),),
        ).fetchone()
        if task is not None:
            return (task["status"] or "") in _AUTOMATION_ACTIVE
    name = (row["name"] if "name" in keys else "") or ""
    message = (row["message"] if "message" in keys else "") or ""
    blob = f"{name} {message}"
    return any(hint in blob for hint in _AUTOMATION_HINTS)


def _session_list_item(row, preview: Optional[str], conn=None) -> dict:
    name = (row["name"] if "name" in row.keys() else None) or None
    message = row["message"] or ""
    title = (name or "").strip() or _clip_text(message) or "新会话"
    pinned = int(row["is_pinned"] or 0) if "is_pinned" in row.keys() else 0
    archived = int(row["is_archived"] or 0) if "is_archived" in row.keys() else 0
    updated = None
    if "updated_at" in row.keys():
        updated = row["updated_at"]
    updated = updated or row["created_at"]
    status = row["status"] if "status" in row.keys() else None
    return {
        "id": _session_public_id(row),
        "name": name,
        "title": title,
        "updated_at": updated,
        "is_pinned": bool(pinned),
        "is_archived": bool(archived),
        "last_message_preview": _clip_text(preview or message),
        "is_automation": _is_automation_session(row, conn),
        "status": status,
    }


def _get_owned_session(conn, session_id, user_id: int):
    return _resolve_owned_session(conn, session_id, user_id)


def _mark_session_and_job_terminal(
    session_id: int,
    *,
    status: str,
    job_id: str | None = None,
    error: str | None = None,
) -> None:
    if status not in _TERMINAL_SESSION_STATUSES:
        raise ValueError(f"invalid chat terminal status: {status!r}")
    with get_conn() as conn:
        conn.execute(
            "UPDATE chat_session SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (status, session_id),
        )
        if job_id:
            finish_chat_job(
                conn,
                job_id,
                status,
                error=None if status == "done" else (error or status),
            )


def _missing_job_payload(
    job_id: str,
    session_id,
    status: str,
    *,
    stopped_by: Optional[str] = None,
    error: Optional[str] = None,
) -> dict:
    payload = {
        "job_id": job_id,
        "session_id": session_id,
        "status": status,
        "log_tail": None,
        "answer": None,
        "events": [],
    }
    if stopped_by:
        payload["stopped_by"] = stopped_by
    if error:
        payload["error"] = error
    return payload


async def _resolve_missing_job(
    job_id: str,
    session_id: int,
    session_status: Optional[str],
    session_public_id: Optional[str] = None,
) -> Optional[dict]:
    """Resolve a missing running job as failed; stopped remains user-owned semantics."""
    public_id = session_public_id or str(session_id)
    if session_status == "running":
        from .chat_job_recovery import CHAT_JOB_LOST_ERROR, finalize_orphan_chat_jobs

        await asyncio.to_thread(
            finalize_orphan_chat_jobs,
            CHAT_JOB_LOST_ERROR,
            job_ids=[job_id],
            fallback_session_ids={job_id: session_id},
        )
        return _missing_job_payload(
            job_id,
            public_id,
            "failed",
            error=CHAT_JOB_LOST_ERROR,
        )
    if session_status in _TERMINAL_SESSION_STATUSES:
        stopped_by = "zombie" if session_status == "stopped" else None
        return _missing_job_payload(
            job_id, public_id, session_status, stopped_by=stopped_by
        )
    return None


@router.get("/api/chat/sessions")
def chat_sessions_list(user: dict = Depends(get_current_user)):
    """当前用户会话列表：默认排除已归档，置顶优先、再按更新时间倒序。"""
    with get_conn() as conn:
        _ensure_chat_session_columns(conn)
        rows = conn.execute(
            "SELECT s.* FROM chat_session s "
            "WHERE s.user_id = ? AND COALESCE(s.is_archived, 0) = 0 "
            "ORDER BY COALESCE(s.is_pinned, 0) DESC, "
            "COALESCE(s.updated_at, s.created_at) DESC, s.id DESC",
            (user["id"],),
        ).fetchall()
        items = []
        for row in rows:
            preview = _session_preview_text(conn, row, user["id"])
            items.append(_session_list_item(row, preview, conn))
    return items


@router.post("/api/chat/sessions", status_code=201)
def chat_sessions_create(user: dict = Depends(get_current_user)):
    """为当前用户创建一个空会话。"""
    with get_conn() as conn:
        _ensure_chat_session_columns(conn)
        session_uuid = str(uuid.uuid4())
        cur = conn.execute(
            "INSERT INTO chat_session "
            "(user_id, session_uuid, job_id, message, symbols, status, "
            "name, is_pinned, is_archived, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, datetime('now'))",
            (user["id"], session_uuid, None, "", None, "pending", None),
        )
        session_pk = int(cur.lastrowid)
    return {"session_id": session_uuid, "id": session_pk}


@router.patch("/api/chat/sessions/{session_id}")
def chat_session_patch(
    body: ChatSessionPatch,
    session_id: str = Path(..., min_length=1, max_length=64),
    user: dict = Depends(get_current_user),
):
    """部分更新会话：name / is_pinned / is_archived。"""
    patch = body.model_dump(exclude_unset=True)
    if not patch:
        raise HTTPException(status_code=400, detail="没有可更新的字段")
    sets = ["updated_at = datetime('now')"]
    args: list = []
    if "name" in patch:
        name = (patch["name"] or "").strip()
        sets.append("name = ?")
        args.append(name[:128] if name else None)
    if "is_pinned" in patch:
        sets.append("is_pinned = ?")
        args.append(1 if patch["is_pinned"] else 0)
    if "is_archived" in patch:
        sets.append("is_archived = ?")
        args.append(1 if patch["is_archived"] else 0)
    with get_conn() as conn:
        owned = _get_owned_session(conn, session_id, user["id"])
        pk = int(owned["id"])
        args.append(pk)
        conn.execute(
            f"UPDATE chat_session SET {', '.join(sets)} WHERE id = ?",
            args,
        )
        row = conn.execute("SELECT * FROM chat_session WHERE id = ?", (pk,)).fetchone()
        preview = _session_preview_text(conn, row, user["id"])
        return _session_list_item(row, preview, conn)


@router.delete("/api/chat/sessions/{session_id}", status_code=204)
def chat_session_delete(
    session_id: str = Path(..., min_length=1, max_length=64),
    user: dict = Depends(get_current_user),
):
    """硬删除会话（chat_message ON DELETE CASCADE）。归档请用 PATCH is_archived。"""
    with get_conn() as conn:
        owned = _get_owned_session(conn, session_id, user["id"])
        conn.execute("DELETE FROM chat_session WHERE id = ?", (int(owned["id"]),))
    return None


@router.post("/api/chat/sessions/{session_id}/stop")
async def chat_session_stop(
    session_id: str = Path(..., min_length=1, max_length=64),
    user: dict = Depends(get_current_user),
):
    """停止会话：尽力取消进程内 job，并幂等同步 DB 与磁盘终态。"""
    from .jobs import job_stop

    with get_conn() as conn:
        row = _get_owned_session(conn, session_id, user["id"])
        pk = int(row["id"])
        public_id = _session_public_id(row)
        latest = get_latest_chat_job(conn, public_id)
        job_id = latest.get("job_id") if latest else None
        if not job_id:
            # 存量回退：旧会话仍可能只有 chat_session.job_id。
            job_id = row["job_id"] if "job_id" in row.keys() else None

    job_stopped = False
    if job_id:
        try:
            job_stopped = bool(await job_stop(str(job_id)))
        except Exception:
            logger.exception(
                "job_stop failed session_id=%s job_id=%s", public_id, job_id
            )
            job_stopped = False

    terminal_status = "stopped"
    terminal_error: str | None = "stopped"
    if job_id:
        from .chat_job_recovery import write_chat_job_terminal_status

        terminal_status, terminal_error, _rewrote = await asyncio.to_thread(
            write_chat_job_terminal_status,
            str(job_id),
            "stopped",
            error="stopped",
        )
    _mark_session_and_job_terminal(
        pk,
        status=terminal_status,
        job_id=str(job_id) if job_id else None,
        error=terminal_error,
    )
    return {
        "ok": True,
        "session_id": public_id,
        "status": terminal_status,
        "job_stopped": job_stopped,
    }


@router.get("/api/chat/status")
async def chat_job_status_query(
    job_id: str = Query(
        ..., min_length=8, max_length=128, pattern=r"^[A-Za-z0-9_.\-]+$"
    ),
    user: dict = Depends(get_current_user),
):
    """轮询别名：GET /api/chat/status?job_id=…，与 GET /api/chat/jobs/{job_id} 同契约。"""
    return await chat_job_status(job_id, user)


@router.get("/api/chat/sessions/{session_id}")
def chat_session_history(
    session_id: str = Path(..., min_length=1, max_length=64),
    user: dict = Depends(get_current_user),
):
    """按 session_uuid（兼容旧数字 id）返回多轮消息（仅本人）。"""
    with get_conn() as conn:
        row = _resolve_owned_session(conn, session_id, user["id"])
        pk = int(row["id"])
        public_id = _session_public_id(row)
        try:
            latest_job = conn.execute(
                "SELECT job_id FROM chat_job WHERE session_id = ? ORDER BY id DESC LIMIT 1",
                (public_id,),
            ).fetchone()
            job_id = latest_job["job_id"] if latest_job else None
        except Exception:
            job_id = None
        if not job_id:
            job_id = row["job_id"] if "job_id" in row.keys() else None
        stored = _session_store_messages(public_id, include_events=True)
        if stored:
            return {
                "session_id": public_id,
                "status": row["status"],
                "job_id": job_id,
                "messages": [
                    {
                        "role": rec.get("role"),
                        "content": rec.get("content"),
                        "events": rec.get("events")
                        if isinstance(rec.get("events"), list)
                        else [],
                        "artifact": _artifact_from_events(
                            rec.get("events")
                            if isinstance(rec.get("events"), list)
                            else []
                        ),
                        "created_at": rec.get("timestamp"),
                    }
                    for rec in stored
                ],
            }
        _ensure_chat_message_table(conn)
        rows = conn.execute(
            "SELECT role, content, events, created_at FROM chat_message "
            "WHERE session_id = ? ORDER BY id ASC",
            (pk,),
        ).fetchall()
    messages = []
    for m in rows:
        ev = None
        if m["events"]:
            try:
                ev = json.loads(m["events"])
            except (ValueError, TypeError):
                ev = None
        messages.append(
            {
                "role": m["role"],
                "content": m["content"],
                "events": ev or [],
                "artifact": _artifact_from_events(ev if isinstance(ev, list) else []),
                "created_at": m["created_at"],
            }
        )
    return {
        "session_id": public_id,
        "status": row["status"],
        "job_id": job_id,
        "messages": messages,
    }


def _extract_answer_from_log(log_text: str) -> Optional[str]:
    """兼容旧调用：只取 answer 文本。"""
    return _extract_payload_from_log(log_text).get("answer")


_PLACEHOLDER_REASON_RE = re.compile(r"^(?:分析[:：]\s*(?:思考(?:研究)?)?|思考)$")
_TRACE_PREFIX_RE = re.compile(r"^(?:推理|操作)\s*[·•.\-—]?\s*")
_TRACE_ICON_RE = re.compile(r"^[💭🔍📚🌐🔄📰📈]\s*")
_MEANINGFUL_CHAR_RE = re.compile(r"[\s\W_]+", re.UNICODE)


def _reason_core_text(text: str) -> str:
    s = str(text or "").strip()
    s = _TRACE_PREFIX_RE.sub("", s)
    s = _TRACE_ICON_RE.sub("", s)
    return s.strip()


def _is_meaningful_reason_text(text: str) -> bool:
    core = _reason_core_text(text)
    if not core or _PLACEHOLDER_REASON_RE.match(core):
        return False
    chars = _MEANINGFUL_CHAR_RE.sub("", core)
    return len(chars) >= 6


def _reason_texts_related(a: str, b: str) -> bool:
    x = _reason_core_text(a)
    y = _reason_core_text(b)
    if not x or not y:
        return False
    return x == y or x.startswith(y) or y.startswith(x)


def _is_reason_event(ev: dict) -> bool:
    kind = str((ev or {}).get("kind") or (ev or {}).get("type") or "")
    if kind in (
        "op",
        "tool",
        "skill",
        "agent",
        "proposal",
        "clarification",
        "ask_user",
        "todo",
        "todo_step",
        "todo_clear",
        "denied",
        "answer",
        "answer_delta",
        "answer_reset",
        "answer_stream_fallback",
        "error",
    ):
        return False
    if kind in ("reason", "reflect", "status", "think", "thinking"):
        return True
    text = str((ev or {}).get("text") or "")
    return bool(text) and not (
        text.startswith("操作")
        or "查询行情" in text
        or "检索资讯" in text
        or "查询基金" in text
    )


def _is_placeholder_event(ev: dict) -> bool:
    if not isinstance(ev, dict):
        return True
    if not _is_reason_event(ev):
        return False
    blob = ev.get("text") or ev.get("detail") or ev.get("label") or ""
    return not _is_meaningful_reason_text(str(blob))


def _merge_reason_event(prev: dict, ev: dict) -> dict:
    prev_text = str(prev.get("text") or "")
    ev_text = str(ev.get("text") or "")
    keep = ev if len(ev_text) >= len(prev_text) else prev
    other = prev if keep is ev else ev
    if keep is not prev:
        prev.clear()
        prev.update(keep)
    other_detail = str(other.get("detail") or "")
    if len(other_detail) > len(str(prev.get("detail") or "")):
        prev["detail"] = other_detail
    return prev


def _upsert_activity_event(events: list, ev: dict) -> None:
    if not isinstance(ev, dict):
        return
    kind = str(ev.get("kind") or ev.get("type") or "")
    if kind in {"answer_delta", "answer_reset"}:
        events.append(ev)
        return
    if _is_placeholder_event(ev):
        return
    if kind == "answer":
        return
    last = events[-1] if events else None
    if (
        isinstance(last, dict)
        and _is_reason_event(last)
        and _is_reason_event(ev)
        and _reason_texts_related(
            str(last.get("text") or ""), str(ev.get("text") or "")
        )
    ):
        _merge_reason_event(last, ev)
        return
    events.append(ev)


def _compact_activity_events(events) -> list:
    out: list = []
    for ev in events or []:
        if isinstance(ev, dict):
            _upsert_activity_event(out, ev)
        else:
            out.append(ev)
    return out


def _answer_stream_from_events(events: Any) -> dict[str, Any]:
    """Fold ordered delta/reset events into an additive running-status snapshot."""

    answer = ""
    last_seq = 0
    generation = 0
    started = False
    seen: set[tuple[Any, ...]] = set()
    for event in events if isinstance(events, list) else []:
        if not isinstance(event, dict):
            continue
        kind = str(event.get("kind") or event.get("type") or "")
        if kind not in {"answer_delta", "answer_reset"}:
            continue
        seq = event.get("seq")
        key = (
            seq if isinstance(seq, int) else None,
            kind,
            event.get("stream_id"),
            event.get("text"),
        )
        if key in seen:
            continue
        seen.add(key)
        started = True
        try:
            last_seq = max(last_seq, int(seq or 0))
            generation = max(generation, int(event.get("generation") or 0))
        except (TypeError, ValueError, OverflowError):
            pass
        if kind == "answer_reset":
            answer = ""
        else:
            answer += str(event.get("text") or "")
    return {
        "started": started,
        "answer_so_far": answer,
        "answer_delta_seq": last_seq,
        "answer_generation": generation,
    }


def _normalize_research_shadow(value: Any) -> Optional[dict]:
    if not isinstance(value, dict):
        return None
    recommended = str(value.get("recommended_mode") or "")
    effective = str(value.get("effective_mode") or "")
    if recommended not in {"single", "orchestrated"}:
        return None
    if effective not in {"single", "deep_research", "orchestrated"}:
        return None
    score = value.get("score")
    if isinstance(score, bool):
        return None
    try:
        safe_score = max(0, int(score))
    except (TypeError, ValueError, OverflowError):
        return None
    raw_reasons = value.get("reasons")
    if not isinstance(raw_reasons, list):
        return None
    reasons = [str(item)[:120] for item in raw_reasons if str(item).strip()][:16]
    normalized = {
        "recommended_mode": recommended,
        "score": safe_score,
        "reasons": reasons,
        "effective_mode": effective,
    }
    depth = str(value.get("depth") or "")
    if depth in {"quick", "focused", "comprehensive"}:
        normalized["depth"] = depth
    if isinstance(value.get("asset_research"), bool):
        normalized["asset_research"] = value["asset_research"]
    return normalized


def _research_shadow_from_events(events: Any) -> Optional[dict]:
    if not isinstance(events, list):
        return None
    for event in reversed(events):
        if isinstance(event, dict):
            shadow = _normalize_research_shadow(event.get("research_shadow"))
            if shadow:
                return shadow
    return None


def _parse_event_line(raw: str) -> Optional[dict]:
    text = (raw or "").strip()
    if not text.startswith("[event] "):
        return None
    payload = text[len("[event] ") :].strip()
    if not payload:
        return None
    if payload.startswith("{"):
        try:
            obj = json.loads(payload)
        except ValueError:
            obj = None
        if isinstance(obj, dict) and (obj.get("text") or obj.get("kind")):
            return obj
    return {"kind": "status", "text": payload}


_MODEL_LOG_RE = re.compile(
    r"\[myfund\] model:\s*(pro|flash|auto|vision)\b", re.IGNORECASE
)


def _extract_model_from_log(log_text: str) -> Optional[str]:
    last = None
    for match in _MODEL_LOG_RE.finditer(log_text or ""):
        last = match.group(1).lower()
    return last


def _extract_payload_from_log(log_text: str) -> dict:
    """从旧 jobs 日志中提取最后一个成功或失败终态对象及 events。

    实时阶段：解析 [event] JSON，过滤占位思考，合并连续前缀重复。
    终态：若有完整 payload.events，以其为准再压一遍。
    """
    answer = None
    events: list = []
    model = _extract_model_from_log(log_text)
    usage = None
    error = None
    finish_reason = None
    tool_calls = []
    research_shadow = None
    research_decision = None
    orchestration = None
    specialist_dispatch = None
    agent_run = None
    for line in (log_text or "").splitlines():
        raw = line.strip()
        if raw.startswith("[event] "):
            ev = _parse_event_line(raw)
            if ev:
                event_shadow = _normalize_research_shadow(ev.get("research_shadow"))
                if event_shadow:
                    research_shadow = event_shadow
                _upsert_activity_event(events, ev)
            continue
        if not raw.startswith("{"):
            continue
        try:
            obj = json.loads(raw)
        except ValueError:
            continue
        if isinstance(obj, dict) and isinstance(obj.get("ok"), bool):
            if isinstance(obj.get("answer"), str):
                answer = obj["answer"]
            if isinstance(obj.get("error"), str):
                error = obj["error"]
            if isinstance(obj.get("events"), list):
                events = _compact_activity_events(obj["events"])
            usage = normalize_usage(obj.get("usage"))
            if isinstance(obj.get("finish_reason"), str):
                finish_reason = obj["finish_reason"]
            if isinstance(obj.get("tool_calls"), list):
                tool_calls = obj["tool_calls"]
            terminal_shadow = _normalize_research_shadow(obj.get("research_shadow"))
            if terminal_shadow:
                research_shadow = terminal_shadow
            if isinstance(obj.get("research_decision"), dict):
                research_decision = dict(obj["research_decision"])
            if isinstance(obj.get("orchestration"), dict):
                orchestration = dict(obj["orchestration"])
            if isinstance(obj.get("specialist_dispatch"), dict):
                specialist_dispatch = dict(obj["specialist_dispatch"])
            if isinstance(obj.get("agent_run"), dict):
                agent_run = dict(obj["agent_run"])
            alias = obj.get("model")
            if isinstance(alias, str) and alias.strip() and len(alias) <= 64:
                model = alias.strip()
    return {
        "answer": answer,
        "events": _compact_activity_events(events),
        "model": model,
        "usage": usage,
        "error": error,
        "finish_reason": finish_reason,
        "tool_calls": tool_calls,
        "research_shadow": research_shadow,
        "research_decision": research_decision,
        "orchestration": orchestration,
        "specialist_dispatch": specialist_dispatch,
        "agent_run": agent_run,
    }


_PROPOSAL_MARK = re.compile(r'\{\s*"proposal"\s*:')
_ASK_USER_MARK = re.compile(r'\{\s*"ask_user"\s*:')
_SCHEDULE_TYPES = {"cron", "interval", "daily"}


def _extract_json_object(text: str, start: int) -> Optional[str]:
    """从 start（须为 '{'）起做括号匹配，返回完整 JSON 对象字符串。"""
    if start < 0 or start >= len(text) or text[start] != "{":
        return None
    depth = 0
    in_str = False
    escape = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return None


def _ask_user_view(block: dict, *, answered: bool = False) -> dict:
    return {
        "question": str(block.get("question") or "").strip(),
        "choices": list(block.get("choices") or []),
        "allow_custom": block.get("allow_custom", True) is not False,
        "answered": bool(answered or block.get("answered")),
    }


def _ask_user_from_events(events) -> Optional[dict]:
    for ev in reversed(events or []):
        if not isinstance(ev, dict):
            continue
        if ev.get("kind") not in ("clarification", "ask_user") and not ev.get(
            "question"
        ):
            continue
        question = str(ev.get("question") or ev.get("text") or "").strip()
        if not question:
            continue
        return _ask_user_view(
            {
                "question": question,
                "choices": ev.get("choices") or [],
                "allow_custom": ev.get("allow_custom", True),
                "answered": ev.get("answered"),
            }
        )
    return None


def _session_ask_user_event(session_id: int) -> Optional[dict]:
    """从会话助理消息 events 取最近一条 ask_user / clarification。"""
    try:
        with get_conn() as conn:
            rows = _assistant_event_rows(conn, session_id)
    except Exception:
        return None
    for _mid, evs in rows:
        found = _ask_user_from_events(evs)
        if found:
            return found
    return None


def _mark_events_answered(evs: list, reply: str) -> bool:
    """就地标记 clarification / ask_user 为已答。"""
    changed = False
    for ev in evs:
        if not isinstance(ev, dict):
            continue
        if ev.get("kind") in ("clarification", "ask_user") or ev.get("question"):
            ev["answered"] = True
            ev["answer"] = reply
            changed = True
    return changed


def _mark_ask_user_answered_mysql(conn, pk: int, reply: str) -> bool:
    """存量回退：旧会话 events 仍在 chat_message。"""
    for mid, evs in _mysql_assistant_event_rows(conn, pk):
        if not evs:
            continue
        if _mark_events_answered(evs, reply):
            conn.execute(
                "UPDATE chat_message SET events = ? WHERE id = ?",
                (json.dumps(evs, ensure_ascii=False), mid),
            )
            return True
    return False


def mark_ask_user_answered(session_id, answer: str) -> bool:
    """把最近一条未答/已答澄清事件标为 answered。找不到则返回 False。"""
    if not session_id:
        return False
    reply = str(answer or "").strip()[:1000]
    try:
        with get_conn() as conn:
            pk = _coerce_session_pk(conn, session_id)
            if not pk:
                return False
            sid = _lookup_session_uuid(conn, pk)
            stored = _session_store_messages(sid, include_events=True) if sid else None
            if stored is not None:
                for rec in reversed(stored):
                    if rec.get("role") != "assistant":
                        continue
                    evs = _parse_stored_events(rec.get("events"))
                    if not evs:
                        continue
                    if _mark_events_answered(
                        evs, reply
                    ) and default_store().update_message_events(
                        sid, str(rec.get("id") or ""), evs
                    ):
                        return True
            return _mark_ask_user_answered_mysql(conn, pk, reply)
    except Exception:
        return False


def extract_ask_user(answer: str) -> Optional[dict]:
    """提取 answer 中最后一块 {"ask_user": {...}}。无 question 则返回 None。"""
    if not answer:
        return None
    last = None
    for match in _ASK_USER_MARK.finditer(answer):
        blob = _extract_json_object(answer, match.start())
        if not blob:
            continue
        try:
            obj = json.loads(blob)
        except (ValueError, TypeError):
            continue
        if not isinstance(obj, dict):
            continue
        block = obj.get("ask_user")
        if not isinstance(block, dict):
            continue
        question = str(block.get("question") or "").strip()
        if not question:
            continue
        raw_choices = block.get("choices")
        choices = []
        if isinstance(raw_choices, list):
            for item in raw_choices:
                label = str(item).strip()
                if label:
                    choices.append(label[:80])
        allow = block.get("allow_custom")
        if allow is None:
            allow = True
        last = {
            "question": question[:1000],
            "choices": choices[:9],
            "allow_custom": bool(allow),
        }
    return last


def extract_proposal(answer: str) -> Optional[dict]:
    """提取 answer 中最后一块 {"proposal": {...}}，校验必填字段。失败返回 None。"""
    if not answer:
        return None
    last = None
    for match in _PROPOSAL_MARK.finditer(answer):
        blob = _extract_json_object(answer, match.start())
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
        or schedule_type not in _SCHEDULE_TYPES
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


def _strip_marked_json(answer: str, mark: re.Pattern) -> str:
    """去掉答案中最后一块匹配 mark 的 JSON 对象（及尾部 markdown 围栏）。"""
    if not answer:
        return answer or ""
    last = None
    for match in mark.finditer(answer):
        last = match
    if last is None:
        return answer
    blob = _extract_json_object(answer, last.start())
    if not blob:
        return answer
    before = answer[: last.start()]
    after = answer[last.start() + len(blob) :]
    text = (before + after).strip()
    text = re.sub(r"```(?:json)?\s*$", "", text, flags=re.IGNORECASE).strip()
    text = re.sub(r"```(?:json)?\s*$", "", text, flags=re.IGNORECASE).strip()
    return text


def strip_proposal_json(answer: str) -> str:
    """去掉答案末尾的 proposal JSON（及包裹它的 markdown 围栏），供展示。"""
    return _strip_marked_json(answer, _PROPOSAL_MARK)


def strip_ask_user_json(answer: str) -> str:
    """去掉答案末尾的 ask_user JSON，供展示。"""
    return _strip_marked_json(answer, _ASK_USER_MARK)


def strip_display_json(answer: str) -> str:
    """去掉供展示的 proposal / ask_user JSON 块。"""
    return strip_proposal_json(strip_ask_user_json(answer or ""))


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
    if any(hint in text for hint in _AUTOMATION_INTENT_HINTS):
        return True
    return bool(_AUTOMATION_INTENT_VERB_RE.search(text))


def _with_automations_context(user_id: int, message: str) -> str:
    """仅在自动化意图时注入精简摘要（任务名/状态/类型/频率，不含标的）。"""
    if not is_automation_intent(message):
        return message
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
    try:
        with get_conn() as conn:
            rows = _assistant_event_rows(conn, session_id)
    except Exception:
        return None
    for _mid, evs in rows:
        for ev in reversed(evs):
            if isinstance(ev, dict) and ev.get("proposal_id"):
                return ev
    return None


def _artifact_from_events(events) -> Optional[dict]:
    """从消息/状态事件中取规范化的分析产物元数据。"""
    for event in reversed(events or []):
        if not isinstance(event, dict) or event.get("kind") != "artifact":
            continue
        md_rel = str(event.get("md_rel") or "").strip()
        html_rel = str(event.get("html_rel") or "").strip()
        if not md_rel or not html_rel:
            continue
        return {
            "title": str(event.get("title") or "分析报告").strip() or "分析报告",
            "md_rel": md_rel,
            "html_rel": html_rel,
        }
    return None


def _session_artifact_event(session_id: int) -> Optional[dict]:
    """从已落库的助理消息中取已有产物，避免轮询重复生成。"""
    try:
        with get_conn() as conn:
            rows = _assistant_event_rows(conn, session_id)
    except Exception:
        return None
    for _mid, evs in rows:
        artifact = _artifact_from_events(evs)
        if artifact:
            return artifact
    return None


def persist_proposal_from_answer(
    user_id: int,
    answer: str,
    session_id: Optional[int] = None,
    auto_meta: Optional[dict] = None,
) -> Optional[dict]:
    """解析 answer 中的 proposal JSON 并落库 pending_approval。失败静默返回 None。

    同一 session 已有提案则直接返回已有任务，不重复建。
    """
    if not config.PROPOSAL_ENABLED:
        return None
    if session_id:
        existing_ev = _session_proposal_event(session_id)
        if existing_ev and existing_ev.get("proposal_id"):
            try:
                with get_conn() as conn:
                    row = conn.execute(
                        "SELECT * FROM automation_task WHERE id = ? AND user_id = ?",
                        (existing_ev["proposal_id"], user_id),
                    ).fetchone()
                if row is not None:
                    return _row_to_dict(row)
            except Exception:
                return existing_ev.get("proposal")
    parsed = extract_proposal(answer)
    if parsed is None:
        return None
    try:
        normalized_meta = _normalize_auto_meta(auto_meta) or {}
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
        )
        if created and session_id:
            try:
                with get_conn() as conn:
                    _ensure_chat_session_columns(conn)
                    conn.execute(
                        "UPDATE chat_session SET automation_id = ? WHERE id = ?",
                        (created["id"], session_id),
                    )
            except Exception:
                pass
        return created
    except Exception:
        return None


def _append_artifact_if_missing(events_list: list, artifact: dict) -> Optional[list]:
    """已有产物则 None；否则返回追加 artifact 后的新列表。"""
    if _artifact_from_events(events_list) is not None:
        return None
    updated = list(events_list)
    updated.append({"kind": "artifact", **artifact})
    return updated


def _persist_duplicate_assistant_jsonl(
    session_uuid: str, last: dict[str, Any], events
) -> None:
    """jsonl 末条已是相同助理正文时，仅补 artifact。"""
    artifact = _artifact_from_events(events)
    if not artifact:
        return
    stored_events = _parse_stored_events(last.get("events"))
    updated = _append_artifact_if_missing(stored_events, artifact)
    if updated is not None:
        default_store().update_message_events(
            session_uuid, str(last.get("id") or ""), updated
        )


def _persist_duplicate_assistant_mysql(conn, session_id: int, events) -> None:
    """存量回退：旧会话助理正文相同，仅补 chat_message.events。"""
    artifact = _artifact_from_events(events)
    if not artifact:
        return
    stored = conn.execute(
        "SELECT id, events FROM chat_message WHERE session_id = ? "
        "AND role = 'assistant' ORDER BY id DESC LIMIT 1",
        (session_id,),
    ).fetchone()
    if stored is None:
        return
    stored_events = _parse_stored_events(stored["events"])
    updated = _append_artifact_if_missing(stored_events, artifact)
    if updated is not None:
        conn.execute(
            "UPDATE chat_message SET events = ? WHERE id = ?",
            (json.dumps(updated, ensure_ascii=False), stored["id"]),
        )


def _persist_assistant_if_needed(
    session_id: int,
    content: str,
    events,
    job_id: Optional[str] = None,
    orchestration: Optional[dict] = None,
    research_decision: Optional[dict] = None,
) -> None:
    """终态时写入一条助理消息；同一 session 已有相同内容则跳过。"""
    if not content and not events:
        return
    content = content or ""
    try:
        with get_conn() as conn:
            sid = _lookup_session_uuid(conn, session_id)
            stored = (
                _session_store_messages(sid, limit=1, include_events=True)
                if sid
                else None
            )
            if stored:
                last = stored[-1]
                if last.get("role") == "assistant" and last.get("content") == content:
                    _persist_duplicate_assistant_jsonl(sid, last, events)
                    return
            elif stored is None:
                _ensure_chat_message_table(conn)
                last = conn.execute(
                    "SELECT role, content FROM chat_message WHERE session_id = ? "
                    "ORDER BY id DESC LIMIT 1",
                    (session_id,),
                ).fetchone()
                if (
                    last is not None
                    and last["role"] == "assistant"
                    and last["content"] == content
                ):
                    _persist_duplicate_assistant_mysql(conn, session_id, events)
                    return
            _insert_chat_message(
                conn,
                session_id,
                "assistant",
                content,
                events,
                session_uuid=sid,
                job_id=job_id,
                orchestration=orchestration,
                research_decision=research_decision,
            )
            try:
                _ensure_chat_session_columns(conn)
                conn.execute(
                    "UPDATE chat_session SET updated_at = datetime('now') WHERE id = ?",
                    (session_id,),
                )
            except Exception:
                pass
    except OSError:
        pass
