"""自动化任务执行：组装 prompt → 调 invoke_agent → 产物落盘 → 记 automation_run。

backend 语义与原先一致：flash/pro；role 透传 creator/executor/summarize/judge。
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import re
import threading
import time
from collections.abc import Mapping
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeoutError
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from . import config
from .agent_harness import (
    AgentExecutionMode,
    AgentRunIdentity,
    AgentRunSpec,
    AgentSurface,
    execute_sync_agent_run,
    read_agent_run_context,
)
from .agent_prompts import canonicalize_role
from .agent_runtime import (
    _CHINESE_REPORT_FEATURE_RE,
    _MARKDOWN_HEADING_RE,
    _PLAN_TEXT_RE,
    AgentError,
    _is_plan_like_content,
    run_agent_sync,
)
from .artifacts import write_artifact  # noqa: F401 - compatibility patch point
from .automation_public_text import strip_leading_process_preamble
from .db import get_conn, table_columns
from .points import (
    InsufficientPointsError,
    consume_points,
    estimate_usage_tokens_with_cache,
    get_balance,
    normalize_usage,
)
from .report_quality import strip_process_preamble_before_heading
from .time_semantics import (
    display_timezone,
    format_utc_storage,
    resolve_timezone,
    utc_now,
)
from .validation_contracts import ARTIFACT_TYPES, validation_contract_defaults

logger = logging.getLogger(__name__)

ERROR_SUMMARY_LEN = 500
_INVOKE_RETRY_BASE_BACKOFF = 2
_CANCEL_JOIN_GRACE_SEC = 0.25
_MA_PERIOD_RE = re.compile(r"\bMA\s*([1-9][0-9]{0,3})\b", re.IGNORECASE)
_KLINE_WINDOW_RE = re.compile(r"^([1-9][0-9]{0,3})d$", re.IGNORECASE)
# executor 写完整分析报告（穿透体检/盘前解读等），输出上限走 model 表 max_tokens
# （已配置为 DeepSeek v4 最大 384K=393216；此前硬编码 8192 会覆盖表值导致长报告截断）。
# 默认 4096（DeepSeek 服务端默认）会截断长报告 → 「无 answer」误判失败。


class _AutomationAgentTimeout(Exception):
    """自动化 Agent 阶段超过整体墙钟。"""


_PLACEHOLDER_RE = re.compile(
    r"本轮已被取消|未完成|可回[「\"]?重试|等待重试|无结论|无法生成摘要"
    r"|先读技能正文|技能已读|现在批量拉取|数据已确认[：:]|读技能正文",
    re.IGNORECASE,
)
_LEADING_PROCESS_RE = re.compile(
    r"^(?:"
    r"The\s+manifest\b|Let\s+me\b|Key\s+facts?\s*:|"
    r"I\s+have\s+(?:everything|sufficient|all\s+the\s+data|"
    r"confirmed|verified|checked|enough)\b|"
    r"I(?:'|’)ve\b|Writing\s+the\b|Here(?:'s| is)\s+the\s+report\b|"
    r"The\s+data\s+is\s+sufficient\b|"
    r"Now\s+I\b|I\s+(?:will|need|can|have\s+enough)\b|"
    r"数据已确认|让我|现在(?:我|开始|撰写|生成|整理)|接下来我|下面我|"
    r"我(?:已经|已|先|会|将|需要|拿到|获取到|获得了|注意|核对)"
    r")",
    re.IGNORECASE,
)
INVALID_REPORT_ERROR = (
    "产物无效：执行未产出有效报告（输出为过程文本、占位说明或缺少报告结构），"
    "本次不推送成功摘要"
)


def _artifact_validation_policy(value: Any = None) -> dict[str, Any]:
    defaults = validation_contract_defaults()["artifact_validation"]
    if not isinstance(value, Mapping):
        return defaults
    source = value.get("artifact_validation")
    source = source if isinstance(source, Mapping) else value
    for key in defaults:
        if key in source:
            try:
                defaults[key] = max(1, int(source[key]))
            except (TypeError, ValueError, OverflowError):
                logger.warning(
                    "invalid artifact validation policy %s=%r; using legacy default",
                    key,
                    source.get(key),
                )
    return defaults


def _has_markdown_table(value: str) -> bool:
    lines = value.splitlines()
    for index, line in enumerate(lines[1:], 1):
        if not re.fullmatch(r"\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*", line):
            continue
        header = lines[index - 1].strip().strip("|").split("|")
        separator = line.strip().strip("|").split("|")
        if len(header) >= 2 and len(header) == len(separator):
            return True
    return False


def _is_valid_report(
    text: str | None,
    task_type: str | None = None,
    *,
    output_contract: Mapping[str, Any] | None = None,
    validation_policy: Mapping[str, Any] | None = None,
) -> bool:
    """Validate the declared final-artifact type; legacy callers default to report."""

    value = str(text or "").strip()
    if not value:
        return False
    if _PLACEHOLDER_RE.search(value) and value.count("\n") < 6:
        return False
    _ = task_type
    contract = output_contract if isinstance(output_contract, Mapping) else {}
    artifact_type = str(contract.get("artifact_type") or "report").strip().lower()
    if artifact_type not in ARTIFACT_TYPES:
        logger.warning(
            "unsupported output_contract.artifact_type=%r; extension point "
            "app.validation_contracts.ARTIFACT_TYPES",
            artifact_type,
        )
        return False
    if artifact_type == "structured":
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return False
        return isinstance(parsed, (dict, list))
    if artifact_type == "rule_output":
        return True
    if artifact_type == "table":
        return _has_markdown_table(value)
    if _is_plan_like_content(value):
        return False
    is_structured = value.startswith(("{", "[")) and value.endswith(("}", "]"))
    if is_structured:
        return False
    return bool(
        _MARKDOWN_HEADING_RE.search(value) or _CHINESE_REPORT_FEATURE_RE.search(value)
    )


def _strip_leading_process_text(
    text: str | None,
    task_type: str | None = None,
    *,
    output_contract: Mapping[str, Any] | None = None,
    validation_policy: Mapping[str, Any] | None = None,
) -> str:
    """Remove only consecutive process paragraphs at the start of a valid report."""
    original = str(text or "").strip()
    if not original:
        return ""

    conservative = strip_leading_process_preamble(original)
    if not conservative:
        return ""
    original = conservative

    # The quality detector owns the cross-language process-preamble decision.
    # If it recognizes narration anywhere before the first Markdown heading,
    # remove that complete unheaded prefix before any legacy line fallback.
    quality_aligned = strip_process_preamble_before_heading(original)
    if quality_aligned != original:
        return quality_aligned

    # A valid Markdown document may be preceded by several paragraphs of
    # provider-visible reasoning (including a "Key facts" scratch list).  If
    # any explicit process marker occurs before the first heading, publish from
    # that heading rather than trying to classify every intervening bullet.
    first_heading = _MARKDOWN_HEADING_RE.search(original)
    if first_heading:
        leading = original[: first_heading.start()]
        if _LEADING_PROCESS_RE.search(leading.strip()):
            heading_candidate = original[first_heading.start() :].strip()
            if _is_valid_report(
                heading_candidate,
                task_type,
                output_contract=output_contract,
                validation_policy=validation_policy,
            ):
                return heading_candidate

    # Prefer line removal so a provider that omits a blank line before a Markdown
    # heading cannot make us discard the first report section.
    lines = original.splitlines()
    line_count = 0
    while line_count < len(lines):
        current = lines[line_count].strip()
        if not current and line_count:
            line_count += 1
            continue
        if _LEADING_PROCESS_RE.match(current):
            line_count += 1
            continue
        break
    if line_count:
        # Models often put a horizontal rule between process narration and the
        # requested Markdown document.  Once process text was removed, that
        # separator is framing rather than report content.
        if line_count < len(lines) and re.fullmatch(
            r"(?:-{3,}|\*{3,}|_{3,})", lines[line_count].strip()
        ):
            line_count += 1
            while line_count < len(lines) and not lines[line_count].strip():
                line_count += 1
        line_candidate = "\n".join(lines[line_count:]).lstrip()
        if line_candidate and _is_valid_report(
            line_candidate,
            task_type,
            output_contract=output_contract,
            validation_policy=validation_policy,
        ):
            return line_candidate

    paragraphs = re.split(r"\n\s*\n", original)
    removed = 0
    while removed < len(paragraphs):
        paragraph = paragraphs[removed].strip()
        first_line = paragraph.splitlines()[0].strip() if paragraph else ""
        if not first_line or not _LEADING_PROCESS_RE.match(first_line):
            break
        removed += 1
    candidate = "\n\n".join(paragraphs[removed:]).strip() if removed else original

    return (
        candidate
        if candidate
        and _is_valid_report(
            candidate,
            task_type,
            output_contract=output_contract,
            validation_policy=validation_policy,
        )
        else original
    )


def _distill_artifact(
    raw_answer: str,
    task_prompt: str,
    user_id: int,
    backend: str | None = None,
    task_type: str | None = None,
    context: dict | None = None,
    output_contract: Mapping[str, Any] | None = None,
    validation_policy: Mapping[str, Any] | None = None,
) -> str:
    """把 executor 原始输出当数据，结合原始任务提示词提炼最终产物（框架通用）。

    产物 = 提炼器（role=distill，无工具）按【原始任务提示词】要求生成的结论性文档；
    执行输出（可能含思考链/工具数据）只作为数据来源，不直接落盘。
    提炼失败（超时/无 answer/异常或提炼结果未过 gate）返回空串；
    调用方只有在原始内容本身过 gate 时才允许安全回退。
    """
    original_raw = str(raw_answer or "").strip()
    raw = _strip_leading_process_text(
        original_raw,
        task_type,
        output_contract=output_contract,
        validation_policy=validation_policy,
    )
    if not original_raw:
        return ""
    if not raw:
        # Process-only drafts are unqualified for publish, but distill still
        # regenerates from the original task prompt.
        raw = original_raw
    has_heading = bool(_MARKDOWN_HEADING_RE.search(raw))
    artifact_policy = _artifact_validation_policy(validation_policy)
    artifact_type = (
        str((output_contract or {}).get("artifact_type") or "report").strip().lower()
    )
    non_report = not _is_valid_report(
        raw,
        task_type,
        output_contract=output_contract,
        validation_policy=artifact_policy,
    ) or (
        artifact_type == "report"
        and not has_heading
        and (
            len(raw) < artifact_policy["report_min_chars_without_heading"]
            or bool(_PLAN_TEXT_RE.search(raw))
        )
    )
    if non_report:
        distill_prompt = (
            "【原始任务提示词】\n"
            f"{task_prompt}\n\n"
            "【执行分析原始内容】（无效草稿，仅供识别，勿引用）\n"
            f"{raw}\n\n"
            "注意：执行原始内容不是有效分析（可能是被截断的计划文本）。"
            "请忽略其内容，直接依据【原始任务提示词】生成完整报告。"
        )
    else:
        distill_prompt = (
            "【原始任务提示词】\n"
            f"{task_prompt}\n\n"
            "【执行分析原始内容】（数据/草稿，供提炼参考，勿原样照搬）\n"
            f"{raw}"
        )
    try:
        distilled = invoke_agent(
            distill_prompt,
            backend=backend,
            role="distill",
            user_id=user_id,
            context=context,
            tools_allowlist=(
                ["read_run_file"]
                if isinstance(context, dict) and context.get("_run_workspace")
                else []
            ),
        )
        if not distilled.get("ok"):
            logger.warning("distill failed: %s", distilled.get("error"))
            return ""
        answer = _strip_leading_process_text(
            distilled.get("answer"),
            task_type,
            output_contract=output_contract,
            validation_policy=artifact_policy,
        )
        if not answer or answer == "已达最大工具轮次":
            return ""
        if not _is_valid_report(
            answer,
            task_type,
            output_contract=output_contract,
            validation_policy=artifact_policy,
        ):
            logger.warning("distill returned invalid report task_type=%s", task_type)
            return ""
        return answer
    except Exception:
        logger.exception("distill artifact exception")
        return ""


def resolve_automation_backend(backend: str | None = None, engine_config=None) -> str:
    """显式 alias 优先；空值/auto 解析 model.is_default，失败回落 flash。"""
    value = str(backend or "").strip()
    if value and value != "auto":
        return value
    if engine_config is None:
        from .automation_config import get_automation_config

        engine_config = get_automation_config()
    configured_alias = str(engine_config.default_model_alias or "").strip()
    if configured_alias:
        return configured_alias
    from .llm import resolve_default_backend

    return resolve_default_backend("flash")


def effective_agent_wall_timeout(
    backend_key: str, timeout_sec: float | None = None, engine_config=None
) -> float:
    """返回 Agent 阶段硬墙钟；model.timeout_sec 不能把整体预算向上抬高。"""
    if engine_config is None:
        from .automation_config import get_automation_config

        engine_config = get_automation_config()
    configured = (
        float(timeout_sec)
        if timeout_sec is not None
        else float(engine_config.wall_timeout_sec)
    )
    # 显式调用方可使用亚秒级预算做取消/超时测试；生产默认值仍由 config
    # 保证为 600s。这里只要求正数；外层 future 的硬 deadline 会覆盖
    # run_agent 内 model.timeout_sec 的单轮 wait_for。
    _ = backend_key
    return max(0.001, configured)


def automation_config_snapshot(backend: str | None = None) -> dict:
    """当次解析后的 Agent 配置，供 run manifest / observability 留痕。"""
    from .automation_config import get_automation_config
    from .automation_orchestrator import _automation_fanout_policy
    from .llm import resolve_model_timeout_sec

    engine_config = get_automation_config()
    resolved = resolve_automation_backend(backend, engine_config)

    fanout = _automation_fanout_policy(engine_config)

    return {
        **engine_config.to_dict(),
        "backend": resolved,
        "max_iter": max(1, int(engine_config.max_rounds)),
        "wall_timeout_sec": effective_agent_wall_timeout(
            resolved, engine_config=engine_config
        ),
        "token_budget_input": int(engine_config.token_budget_input),
        "token_budget_output": int(engine_config.token_budget_output),
        "orchestrator_rounds": fanout["max_rounds"],
        "child_timeout_soft": float(engine_config.child_timeout_soft),
        "child_timeout_hard": float(engine_config.child_timeout_hard),
        "final_reserve_sec": float(engine_config.final_reserve_sec),
        "child_count": fanout["child_count"],
        "child_cap": fanout["child_cap"],
        "concurrency_cap": fanout["concurrency"],
        "single_llm_timeout_sec": resolve_model_timeout_sec(
            resolved, fallback=float(engine_config.llm_timeout_fallback_sec)
        ),
        "context_char_limit": int(engine_config.context_hard_limit_chars),
        "input_budget_chars": int(engine_config.context_input_budget_chars),
        "output_reserve_chars": int(engine_config.context_output_reserve_chars),
        "compress_threshold_chars": int(engine_config.compress_threshold_chars),
        "tool_result_file_threshold_chars": int(
            engine_config.tool_result_file_threshold_chars
        ),
        "cache_discount_percent": int(engine_config.cache_discount_percent),
        "retry_attempts": int(engine_config.retry_attempts),
        "tool_groups": dict(engine_config.tool_groups),
    }


def validate_automation_agent_config() -> dict:
    """启动期解析默认模型预算；实际调用仍以墙钟为不可突破的上限。"""
    snapshot = automation_config_snapshot()
    from .automation_config import get_automation_config

    if float(get_automation_config().wall_timeout_sec) < float(
        snapshot["single_llm_timeout_sec"]
    ):
        logger.warning(
            "configured automation wall timeout is below one LLM round; "
            "hard wall remains %ss and will cancel the in-flight LLM request",
            f"{snapshot['wall_timeout_sec']:g}",
        )
    return snapshot


def _request_agent_cancel(ctx: dict) -> None:
    """墙钟超时：置位 cancel_event + 取消孤儿线程内的 asyncio.Task（尽量中止 HTTP）。"""
    ev = ctx.get("_cancel_event")
    if ev is not None and hasattr(ev, "set"):
        ev.set()
    task = ctx.get("_agent_task")
    if task is None:
        return
    try:
        loop = task.get_loop()
        if loop.is_running():
            loop.call_soon_threadsafe(task.cancel)
    except Exception:
        logger.debug("cancel agent task failed", exc_info=True)


def _run_fence(ctx: dict) -> threading.Event:
    """Return the shared run fence used to reject post-timeout writes."""
    fence = ctx.get("_run_fence")
    if isinstance(fence, threading.Event):
        return fence
    fence = threading.Event()
    fence.set()
    ctx["_run_fence"] = fence
    return fence


def _cancel_join_and_revoke(
    ctx: dict, worker: threading.Thread, *, role_key: str
) -> None:
    """Request cooperative cancellation, wait briefly, then revoke write access."""
    _request_agent_cancel(ctx)
    worker.join(timeout=_CANCEL_JOIN_GRACE_SEC)
    _run_fence(ctx).clear()
    if worker.is_alive():
        logger.warning(
            "automation worker exceeded cancellation grace role=%s grace=%ss; "
            "run fence revoked",
            role_key,
            f"{_CANCEL_JOIN_GRACE_SEC:g}",
        )


class _IncrementalObservationSink:
    """Small thread-safe sink used when the runtime is cancelled mid-result."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tool_names: list[str] = []
        self._llm_round_ms: list[float] = []
        self._usage: dict = {}
        self._last_event_at = time.monotonic()

    def record_event(self, event) -> None:
        now = time.monotonic()
        kind = str(getattr(event, "kind", "") or "")
        label = str(getattr(event, "label", "") or "")
        with self._lock:
            if kind == "tool" and label and label not in self._tool_names:
                self._tool_names.append(label)
            if kind in {"thinking", "answer", "error"}:
                self._llm_round_ms.append(round((now - self._last_event_at) * 1000, 1))
            self._last_event_at = now

    def checkpoint(self, item) -> None:
        """Accept agent_runtime's structured incremental checkpoint protocol."""
        if not isinstance(item, dict):
            return
        event = str(item.get("event") or "")
        name = str(item.get("name") or "")
        normalized = normalize_usage(item.get("usage"))
        try:
            elapsed_ms = float(item.get("elapsed_ms"))
        except (TypeError, ValueError):
            elapsed_ms = None
        with self._lock:
            if event == "tool_started" and name and name not in self._tool_names:
                self._tool_names.append(name)
            if event in {"llm_completed", "llm_timeout"} and elapsed_ms is not None:
                self._llm_round_ms.append(elapsed_ms)
            if normalized is not None:
                self._usage = normalized
            terminal_tools = item.get("tool_names")
            if isinstance(terminal_tools, list):
                for tool_name in terminal_tools:
                    value = str(tool_name)
                    if value and value not in self._tool_names:
                        self._tool_names.append(value)

    def absorb_result(self, result) -> None:
        with self._lock:
            self._tool_names = list(
                getattr(result, "tool_calls", None) or self._tool_names
            )
            self._llm_round_ms = [
                float(item)
                for item in (
                    getattr(result, "llm_round_ms", None) or self._llm_round_ms
                )
            ]
            normalized = normalize_usage(getattr(result, "usage", None))
            if normalized is not None:
                self._usage = normalized

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "tool_names": list(self._tool_names),
                "fetch_calls": len(self._tool_names),
                "llm_round_ms": list(self._llm_round_ms),
                "usage": dict(self._usage),
            }


def _observation_snapshot(ctx: dict) -> dict:
    sink = ctx.get("_observation_sink")
    snapshot = getattr(sink, "snapshot", None)
    if callable(snapshot):
        try:
            value = snapshot()
        except Exception:
            logger.debug("snapshot incremental observation failed", exc_info=True)
        else:
            if isinstance(value, dict):
                usage = value.get("usage")
                usage = dict(usage) if isinstance(usage, dict) else {}
                if not any(
                    isinstance(item, (int, float)) and item > 0
                    for item in usage.values()
                ):
                    usage = {}
                return {
                    "tool_names": list(value.get("tool_names") or []),
                    "fetch_calls": int(value.get("fetch_calls") or 0),
                    "llm_round_ms": [
                        float(item) for item in value.get("llm_round_ms") or []
                    ],
                    "usage": usage,
                }
    return {"tool_names": [], "fetch_calls": 0, "llm_round_ms": [], "usage": {}}


def _run_async_sync_with_timeout(
    coroutine_factory,
    *,
    context: dict | None,
    timeout_sec: float,
    role_key: str,
):
    """Run an arbitrary async phase in the same cancellable daemon pattern."""
    # Keep one mutable control plane so cancellation, fences and incremental
    # observations remain visible to the caller that owns the run.
    ctx = context if isinstance(context, dict) else {}
    cancel_event = ctx.get("_cancel_event")
    if cancel_event is None or not hasattr(cancel_event, "set"):
        cancel_event = threading.Event()
        ctx["_cancel_event"] = cancel_event
    _run_fence(ctx)

    async def _once():
        ctx["_agent_task"] = asyncio.current_task()
        value = coroutine_factory(ctx)
        return await value if inspect.isawaitable(value) else value

    return _run_sync_with_timeout(
        lambda: asyncio.run(_once()),
        context=ctx,
        timeout_sec=timeout_sec,
        role_key=role_key,
    )


def _wait_for_agent_future(future, ctx, worker, timeout_sec, role_key):
    """Wake on cancellation even while the worker is awaiting HTTP or a tool."""
    deadline = time.monotonic() + max(0.001, float(timeout_sec))
    while True:
        if ctx["_cancel_event"].is_set():
            _cancel_join_and_revoke(ctx, worker, role_key=role_key)
            raise asyncio.CancelledError("自动化执行已取消")
        remaining = deadline - time.monotonic()
        try:
            return future.result(timeout=max(0, min(0.05, remaining)))
        except FutureTimeoutError:
            if future.done():
                return future.result()
            if remaining <= 0:
                _cancel_join_and_revoke(ctx, worker, role_key=role_key)
                raise _AutomationAgentTimeout from None


def _run_sync_with_timeout(callback, *, context, timeout_sec, role_key):
    """Run a synchronous phase with shared cancellation and bounded cleanup."""
    ctx = context
    if ctx["_cancel_event"].is_set():
        raise asyncio.CancelledError("自动化执行已取消")
    _run_fence(ctx)
    future: Future = Future()

    def _worker() -> None:
        if not future.set_running_or_notify_cancel():
            return
        try:
            result = callback()
        except BaseException as exc:  # noqa: BLE001 - preserve worker failure
            future.set_exception(exc)
        else:
            future.set_result(result)

    worker = threading.Thread(
        target=_worker,
        name=f"automation-agent-{role_key}",
        daemon=True,
    )
    worker.start()
    return _wait_for_agent_future(future, ctx, worker, timeout_sec, role_key)


def _run_agent_sync_with_timeout(
    backend_key: str,
    prompt: str,
    *,
    role_key: str,
    max_tokens,
    context: dict | None,
    timeout_sec: float,
    max_iter: int | None = None,
    tools_allowlist: list | None = None,
    mode: str | None = None,
    on_event=None,
):
    """在线程中执行同步 runtime；超时则取消并等待有界清理宽限。

    线程本身无法安全 kill。做法：
    1) 置位 context._cancel_event，下一轮/下一工具边界立刻收尾；
    2) call_soon_threadsafe 取消孤儿线程内的 asyncio.Task，
       从而取消 in-flight chat_completion（httpx 随 task cancel 中止）；
    3) 等待短暂 join 宽限后撤销 run fence，再由调用方按超时收尾。
    若请求卡在不可取消的阻塞调用，daemon worker 只能继续 unwind，但其后续
    orchestration 产物写入会被 fence 拒绝。
    """
    # Do not copy the control plane here.  A copied dict made timeout snapshots
    # lose the observation sink created by this worker and split cancellation
    # state between caller and runtime.
    ctx = context if isinstance(context, dict) else {}
    cancel_event = ctx.get("_cancel_event")
    if cancel_event is None or not hasattr(cancel_event, "set"):
        cancel_event = threading.Event()
        ctx["_cancel_event"] = cancel_event
    _run_fence(ctx)
    sink = ctx.get("_observation_sink")
    if sink is None:
        sink = _IncrementalObservationSink()
        ctx["_observation_sink"] = sink

    def _on_event(event) -> None:
        recorder = getattr(sink, "record_event", None)
        if callable(recorder):
            recorder(event)
        else:
            checkpoint = getattr(sink, "checkpoint", None)
            if callable(checkpoint):
                name = str(getattr(event, "label", "") or "")
                if str(getattr(event, "kind", "") or "") == "tool" and name:
                    checkpoint(tool_name=name)
        if callable(on_event):
            on_event(event)

    iter_limit = (
        int(max_iter)
        if max_iter is not None
        else max(1, int(config.AUTOMATION_AGENT_MAX_ITER))
    )
    future: Future = Future()

    def _worker() -> None:
        if not future.set_running_or_notify_cancel():
            return
        try:
            result = run_agent_sync(
                backend_key,
                prompt,
                role=role_key,
                max_iter=iter_limit,
                max_tokens=max_tokens,
                context=ctx,
                tools_allowlist=tools_allowlist,
                mode=mode,
                on_event=_on_event,
            )
            absorb = getattr(sink, "absorb_result", None)
            if callable(absorb):
                absorb(result)
        except BaseException as exc:  # noqa: BLE001 - 与 Executor 的传播语义一致
            future.set_exception(exc)
        else:
            future.set_result(result)

    # Python 的 ThreadPoolExecutor worker 不是 daemon；若底层第三方阻塞调用
    # 无法响应 asyncio task cancel，会反过来拖住进程退出。这里使用 daemon
    # worker，正常路径仍由 Future 同步返回，超时路径则立即交还调用方落库。
    worker = threading.Thread(
        target=_worker,
        name=f"automation-agent-{role_key}",
        daemon=True,
    )
    worker.start()
    try:
        return _wait_for_agent_future(future, ctx, worker, timeout_sec, role_key)
    except _AutomationAgentTimeout:
        logger.warning(
            "automation agent timeout role=%s timeout=%ss: "
            "cancel_event set, bounded cancellation join completed; "
            "run fence revoked",
            role_key,
            f"{timeout_sec:g}",
        )
        raise


# task_id → 开始运行的 unix 时间戳；模块级防抖。
_running: dict[int, float] = {}
_running_lock = threading.Lock()


@dataclass
class _RunControl:
    cancel_event: threading.Event
    user_cancel_requested: bool = False
    finishing: bool = False
    run_id: int | None = None


# Entries have the same lifetime as _running; all access uses _running_lock.
_run_controls: dict[int, _RunControl] = {}
_FINALIZATION_RETRY_LOCK = threading.Lock()
# 租约存到期时间。默认 2h，可用 MYFUND_AUTOMATION_LEASE_SEC 覆盖。
# executing 标志仍看 running 行，不跟租约窗口绑死。
_DEFAULT_LEASE_SECONDS = 2 * 3600


def _normalize_lease_seconds(value: object) -> int:
    try:
        return max(60, int(value))
    except (TypeError, ValueError):
        return _DEFAULT_LEASE_SECONDS


_LEASE_SECONDS = _normalize_lease_seconds(
    os.getenv("MYFUND_AUTOMATION_LEASE_SEC") or _DEFAULT_LEASE_SECONDS
)


def _now_local() -> datetime:
    """Compatibility name: runtime timestamps are now aware UTC."""
    return utc_now()


def _now_text(dt: datetime | None = None) -> str:
    return format_utc_storage(dt)


def _stamp(dt: datetime | None = None) -> str:
    value = dt or _now_local()
    if value.tzinfo is None:
        value = value.replace(tzinfo=display_timezone())
    else:
        value = value.astimezone(display_timezone())
    return value.strftime("%Y%m%d_%H%M")


def _summarize_error(err: str) -> str:
    text = (err or "").strip().replace("\n", " ")
    if len(text) > ERROR_SUMMARY_LEN:
        return text[: ERROR_SUMMARY_LEN - 1] + "…"
    return text


def invoke_agent(
    prompt: str,
    backend: str | None = None,
    role: str | None = None,
    *,
    user_id: int | None = None,
    context: dict | None = None,
    tools_allowlist: list | None = None,
    timeout_sec: float | None = None,
    max_iter: int | None = None,
    emit: str | None = None,
    mode: str | None = None,
) -> dict:
    """同步调用自建 runtime，透传模型别名与 token usage。

    ``role`` 空/None → invest（对齐原先不传 ``--role``）。
    backend 未指定/auto 时解析 model 表 is_default alias，失败回落 flash。
    executor 默认开只读行情面：有快照则补数，无快照则按策略取数。
    普通角色使用全局 max_rounds；子 Agent 使用独立可配的
    child_max_rounds，emit 不再压缩 Agent 轮次或墙钟。
    """
    from .automation_config import get_automation_config
    from .automation_policy import (
        AUTOMATION_PROMPT_FETCH_TOOLS,
        filter_executor_tools,
    )

    role_raw = str(role).strip() if role else ""
    role_key = canonicalize_role(role_raw or "invest")
    engine_config = get_automation_config()
    requested_backend = str(backend or "").strip()
    backend_key = (
        "pro"
        if role_key == "creator" and requested_backend in {"", "auto"}
        else resolve_automation_backend(backend, engine_config)
    )
    # executor 写完整分析报告，输出上限走 model 表 max_tokens（admin 可配）
    max_tokens = None
    # 旧 timeout_sec/max_iter/emit 参数只保留签名兼容。自动化 Agent 预算只有
    # 全局配置一个事实源，调用点不能再按角色/任务压小。
    _ = (timeout_sec, emit)
    wall_sec = effective_agent_wall_timeout(backend_key, engine_config=engine_config)
    iter_limit = max(1, int(engine_config.max_rounds))
    if role_key == "automation_child":
        iter_limit = max(4, int(engine_config.child_max_rounds))
    elif role_key == "automation_parent":
        iter_limit = max(1, min(6, int(max_iter or 3)))
    retry_attempts = max(1, int(engine_config.retry_attempts))
    if any(
        (context or {}).get(key)
        for key in (
            "_parent_supplement_token_budget",
            "_child_token_budget",
            "_regular_token_budget",
        )
    ):
        # A fresh runtime resets counters, so retries cannot share a hard allowance.
        retry_attempts = 1
    allowlist = tools_allowlist
    if allowlist is None and role_key == "executor":
        allowlist = [*AUTOMATION_PROMPT_FETCH_TOOLS, "dispatch_subagent"]
    if role_key == "executor" and allowlist is not None:
        requested_dispatch = "dispatch_subagent" in allowlist
        allowlist = filter_executor_tools(allowlist, engine_config.tool_groups)
        if requested_dispatch:
            allowlist.append("dispatch_subagent")
    ctx = dict(context or {})
    ctx["_automation_config"] = engine_config.to_dict()
    if user_id is not None:
        ctx.setdefault("user_id", user_id)
    parent_identity = read_agent_run_context(ctx)
    if (
        isinstance(parent_identity, dict)
        and str(parent_identity.get("surface") or "") == AgentSurface.AUTOMATION.value
        and str(parent_identity.get("role") or "") == role_key
    ):
        # A strategy may pre-bind the semantic run (notably one automation
        # child).  Reuse it instead of inventing an extra invisible nesting.
        run_identity = AgentRunIdentity.create(
            run_id=parent_identity.get("run_id"),
            trace_id=parent_identity.get("trace_id"),
            parent_run_id=parent_identity.get("parent_run_id"),
            session_id=parent_identity.get("session_id"),
            surface=AgentSurface.AUTOMATION,
            mode=parent_identity.get("mode") or AgentExecutionMode.SINGLE,
            role=role_key,
            backend=backend_key,
        )
    else:
        parent_run_id = (
            parent_identity.get("run_id")
            if isinstance(parent_identity, dict)
            else ctx.get("run_id") or ctx.get("task_id")
        )
        run_identity = AgentRunIdentity.create(
            surface=AgentSurface.AUTOMATION,
            mode=AgentExecutionMode.SINGLE,
            role=role_key,
            backend=backend_key,
            parent_run_id=parent_run_id,
        )
    deadline = time.monotonic() + wall_sec
    shared_deadline = ctx.get("_automation_deadline_monotonic")
    try:
        if shared_deadline is not None:
            deadline = min(deadline, float(shared_deadline))
    except (TypeError, ValueError, OverflowError):
        logger.warning(
            "ignored invalid automation deadline identity=%r value=%r",
            ctx.get("task_id") or ctx.get("task_name"),
            shared_deadline,
        )

    def _wall_timeout_response() -> dict:
        timeout_text = f"{wall_sec:g}"
        identity = ctx.get("task_id") or ctx.get("task_name")
        if identity is None:
            identity = re.sub(r"\s+", " ", str(prompt or "")).strip()[:120]
        logger.warning(
            "automation invoke timeout role=%s backend=%s timeout=%ss identity=%r",
            role_key,
            backend_key,
            timeout_text,
            identity,
        )
        incremental = _observation_snapshot(ctx)
        return {
            "ok": False,
            "answer": "",
            "error": f"执行超时（>{timeout_text} 秒），已中止本次运行",
            "model": backend_key,
            "usage": incremental.pop("usage", {}),
            "agent_run": {**run_identity.as_dict(), "status": "timeout"},
            **incremental,
        }

    for attempt in range(1, retry_attempts + 1):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return _wall_timeout_response()
        started = time.monotonic()
        try:
            harness_result = execute_sync_agent_run(
                AgentRunSpec(
                    identity=run_identity,
                    prompt=prompt,
                    context=ctx,
                    max_iter=iter_limit,
                    max_tokens=max_tokens,
                    tools_allowlist=allowlist,
                    timeout_sec=remaining,
                    runtime_mode=mode,
                ),
                invoke=lambda spec, run_context, event_callback, run_timeout=remaining: (
                    _run_agent_sync_with_timeout(
                        spec.identity.backend,
                        spec.prompt,
                        role_key=spec.identity.role,
                        max_tokens=spec.max_tokens,
                        context=run_context,
                        timeout_sec=run_timeout,
                        max_iter=spec.max_iter,
                        tools_allowlist=(
                            list(spec.tools_allowlist)
                            if spec.tools_allowlist is not None
                            else None
                        ),
                        mode=spec.runtime_mode,
                        on_event=event_callback,
                    )
                ),
            )
            result = harness_result.result
            usage = normalize_usage(result.usage)
            obs = _obs_from_result(result)
            if result.error:
                response = {
                    "ok": False,
                    "answer": "",
                    "error": _summarize_error(str(result.error)),
                    "model": backend_key,
                    "usage": usage,
                    "agent_run": harness_result.as_metadata(),
                    **obs,
                }
            else:
                answer = result.answer
                if not isinstance(answer, str) or not answer.strip():
                    logger.warning(
                        "automation invoke returned empty answer role=%s backend=%s "
                        "model=%s usage=%s attempt=%s/%s",
                        role_key,
                        backend_key,
                        backend_key,
                        usage,
                        attempt,
                        retry_attempts,
                    )
                    response = {
                        "ok": False,
                        "answer": "",
                        "error": "无 answer",
                        "model": backend_key,
                        "usage": usage,
                        "agent_run": harness_result.as_metadata(),
                        **obs,
                    }
                else:
                    response = {
                        "ok": True,
                        "answer": answer,
                        "error": "",
                        "model": backend_key,
                        "usage": usage,
                        "agent_run": harness_result.as_metadata(),
                        **obs,
                    }
        except _AutomationAgentTimeout:
            return _wall_timeout_response()
        except AgentError as exc:
            incremental = _observation_snapshot(ctx)
            response = {
                "ok": False,
                "answer": "",
                "error": _summarize_error(exc.message),
                "model": backend_key,
                "usage": incremental.pop("usage", None),
                "agent_run": {**run_identity.as_dict(), "status": "failed"},
                **incremental,
            }
        except Exception as exc:  # noqa: BLE001 - upstream/runtime failures are retryable
            incremental = _observation_snapshot(ctx)
            response = {
                "ok": False,
                "answer": "",
                "error": _summarize_error(f"进程异常: {exc}"),
                "model": backend_key,
                "usage": incremental.pop("usage", None),
                "agent_run": {**run_identity.as_dict(), "status": "failed"},
                **incremental,
            }

        elapsed = time.monotonic() - started
        if response["ok"] and response["answer"]:
            return response

        reason = response["error"] or "unknown"
        if attempt < retry_attempts:
            backoff = _INVOKE_RETRY_BASE_BACKOFF * (2 ** (attempt - 1))
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return _wall_timeout_response()
            logger.warning(
                "automation invoke retry role=%s backend=%s attempt=%s/%s "
                "reason=%s duration=%.3fs",
                role_key,
                backend_key,
                attempt,
                retry_attempts,
                reason,
                elapsed,
            )
            if backoff >= remaining:
                time.sleep(remaining)
                return _wall_timeout_response()
            time.sleep(backoff)
            continue

        logger.warning(
            "automation invoke final failure role=%s backend=%s attempt=%s/%s "
            "error=%s model=%s usage=%s duration=%.3fs",
            role_key,
            backend_key,
            attempt,
            retry_attempts,
            reason,
            response["model"],
            response["usage"],
            elapsed,
        )
        return response


def _charge_automation_run(
    user_id: int,
    run_id: int,
    model_key: str,
    usage,
    prompt: str,
    answer: str,
    *,
    usage_by_model: dict | None = None,
) -> int | None:
    """Charge one successful run, splitting orchestrated usage by model."""
    if isinstance(usage_by_model, dict) and usage_by_model:
        balance: int | None = None
        for current_model, model_usage in sorted(usage_by_model.items()):
            normalized = normalize_usage(model_usage)
            if normalized is None:
                continue
            balance = consume_points(
                user_id,
                str(current_model or model_key or "flash"),
                int(normalized["input_tokens"]),
                int(normalized["output_tokens"]),
                ref_id=f"automation:{run_id}:{current_model}",
                cached_input_tokens=int(normalized["cached_input_tokens"]),
                allow_overdraft=True,
            )
        return balance
    input_tokens, output_tokens, cached_input_tokens = estimate_usage_tokens_with_cache(
        usage, prompt, answer
    )
    return consume_points(
        user_id,
        model_key or "flash",
        input_tokens,
        output_tokens,
        ref_id=str(run_id),
        cached_input_tokens=cached_input_tokens,
        allow_overdraft=True,
    )


def charge_automation_run(
    user_id: int,
    run_id: int,
    model_key: str,
    usage,
    prompt: str,
    answer: str,
    *,
    usage_by_model: dict | None = None,
) -> int | None:
    """Charge one successful run, splitting orchestrated usage by model."""
    from .pending_charges import (
        KIND_AUTOMATION_RUN,
        automation_run_pending_ref,
        clear_pending_charge,
        record_pending_charge,
    )

    try:
        balance = _charge_automation_run(
            user_id,
            run_id,
            model_key,
            usage,
            prompt,
            answer,
            usage_by_model=usage_by_model,
        )
    except Exception:
        record_pending_charge(
            ref_id=automation_run_pending_ref(run_id),
            user_id=int(user_id),
            kind=KIND_AUTOMATION_RUN,
            run_id=int(run_id),
            payload={
                "user_id": int(user_id),
                "run_id": int(run_id),
                "model_key": model_key,
                "usage": usage,
                "prompt": prompt,
                "answer": answer,
                "usage_by_model": usage_by_model,
            },
        )
        raise
    clear_pending_charge(automation_run_pending_ref(run_id))
    return balance


def charge_llm_result(
    user_id: int | None,
    result: object,
    prompt: str,
    ref_id: str,
    *,
    raise_on_insufficient: bool = True,
    allow_overdraft: bool | None = None,
    estimate: int | None = None,
    release_reserved_ref: str | None = None,
) -> int | None:
    """对成功产出 answer 的 LLM 调用计费。

    aux 默认 ``raise_on_insufficient=True``：不足则 pending 后上抛。
    chat / automation 主收尾关 raise，并允许有上限超支入账。
    """
    from .pending_charges import KIND_AUX, clear_pending_charge, record_pending_charge

    overdraft = (
        (not raise_on_insufficient) if allow_overdraft is None else bool(allow_overdraft)
    )
    try:
        if user_id is None or not isinstance(result, dict):
            return None
        answer = result.get("answer")
        if not result.get("ok") or not answer:
            return None
        answer_text = str(answer)
        input_tokens, output_tokens, cached_input_tokens = (
            estimate_usage_tokens_with_cache(result.get("usage"), prompt, answer_text)
        )
        balance = consume_points(
            int(user_id),
            str(result.get("model") or "flash"),
            input_tokens,
            output_tokens,
            ref_id=ref_id,
            cached_input_tokens=cached_input_tokens,
            allow_overdraft=overdraft,
            estimate=estimate,
            release_reserved_ref=release_reserved_ref,
        )
        clear_pending_charge(str(ref_id))
        return balance
    except InsufficientPointsError:
        record_pending_charge(
            ref_id=str(ref_id),
            user_id=int(user_id),
            kind=KIND_AUX,
            payload={
                "user_id": int(user_id),
                "result": result,
                "prompt": prompt,
                "ref_id": str(ref_id),
            },
        )
        if raise_on_insufficient:
            raise
        logger.warning(
            "chat/automation charge pending user_id=%s ref_id=%s", user_id, ref_id
        )
        return None
    except Exception:
        logger.exception(
            "consume auxiliary points failed user_id=%s ref_id=%s", user_id, ref_id
        )
        return None


def _lease_seconds() -> int:
    return _normalize_lease_seconds(_LEASE_SECONDS)


def _lease_expiry_text(now: datetime | None = None, ttl_seconds: int | None = None) -> str:
    seconds = _lease_seconds() if ttl_seconds is None else max(30, int(ttl_seconds))
    return _now_text((now or _now_local()) + timedelta(seconds=seconds))


def _try_db_lease(task_id: int) -> bool:
    """跨进程抢锁：exec_lease_until 为空或已过期才写入到期时间。"""
    now = _now_text()
    expiry = _lease_expiry_text()
    try:
        with get_conn() as conn:
            cur = conn.execute(
                "UPDATE automation_task SET exec_lease_until = ? "
                "WHERE id = ? "
                "AND COALESCE(CAST(exec_lease_until AS CHAR), '') <= ?",
                (expiry, int(task_id), now),
            )
            return int(getattr(cur, "rowcount", 0) or 0) > 0
    except Exception as exc:  # noqa: BLE001 - DB 租约不可用时禁止无锁执行
        logger.warning("db lease acquire failed task_id=%s: %s", task_id, exc)
        return False


LEASE_HEARTBEAT_INTERVAL_SEC = 30.0
LEASE_HEARTBEAT_TTL_SEC = 90
AUTOMATION_RESTART_ERROR = "执行被服务重启中断"
AUTOMATION_RESTART_NOTIFIED_ERROR = (
    "执行被服务重启中断。通知可能已经发出，请到通知渠道核对，系统不会再次推送。"
)
_REQUEUE_BLOCKING_NOTIFY = ("sent", "outcome_unknown", "delivering")


def renew_task_lease(task_id: int, ttl_seconds: int | None = None) -> bool:
    """Extend a held lease; no-op when the row is not leased."""
    expiry = _lease_expiry_text(ttl_seconds=ttl_seconds)
    try:
        with get_conn() as conn:
            cur = conn.execute(
                "UPDATE automation_task SET exec_lease_until = ? "
                "WHERE id = ? AND exec_lease_until IS NOT NULL "
                "AND COALESCE(CAST(exec_lease_until AS CHAR), '') != ''",
                (expiry, int(task_id)),
            )
            return int(getattr(cur, "rowcount", 0) or 0) > 0
    except Exception as exc:  # noqa: BLE001
        logger.warning("db lease renew skipped task_id=%s: %s", task_id, exc)
        return False


def _release_db_lease(task_id: int) -> None:
    try:
        with get_conn() as conn:
            conn.execute(
                "UPDATE automation_task SET exec_lease_until = NULL WHERE id = ?",
                (int(task_id),),
            )
    except Exception as exc:  # noqa: BLE001
        logger.warning("db lease release skipped task_id=%s: %s", task_id, exc)


def try_acquire_task(task_id: int, cancel_event: threading.Event | None = None) -> bool:
    with _running_lock:
        if task_id in _running:
            return False
        if not _try_db_lease(task_id):
            return False
        _running[task_id] = time.time()
        _run_controls[task_id] = _RunControl(cancel_event or threading.Event())
        return True


def lease_heartbeat_loop(
    task_id: int,
    stop: threading.Event,
    interval: float = LEASE_HEARTBEAT_INTERVAL_SEC,
) -> None:
    """Renew the execution lease until the run asks the loop to stop."""
    while not stop.wait(interval):
        renew_task_lease(int(task_id), ttl_seconds=LEASE_HEARTBEAT_TTL_SEC)


def _start_lease_heartbeat(task_id: int) -> tuple[threading.Event, threading.Thread]:
    stop = threading.Event()
    thread = threading.Thread(
        target=lease_heartbeat_loop,
        args=(int(task_id), stop),
        name=f"automation-lease-{int(task_id)}",
        daemon=True,
    )
    thread.start()
    return stop, thread


def release_task(task_id: int) -> None:
    with _running_lock:
        # Keep the local guard until lease release, so an old run cannot clear
        # a new run's lease between popping the registry and writing the DB.
        _release_db_lease(task_id)
        _run_controls.pop(task_id, None)
        _running.pop(task_id, None)


def request_task_cancel(task_id: int) -> bool:
    """Idempotently signal this run, serialized with its terminal transition.

    None of the run/lease cleanup happens on the request thread. A remote
    process's DB lease is not evidence that its Event can be signalled here.
    """
    with _running_lock:
        control = _run_controls.get(task_id)
        if control is not None:
            if control.finishing:
                return False
            control.user_cancel_requested = True
            control.cancel_event.set()
            return True
    if is_task_running(task_id):
        raise RuntimeError("任务运行于其他进程，当前进程无法终止，请重试")
    return False


def _user_cancel_requested(task_id: int) -> bool:
    with _running_lock:
        control = _run_controls.get(task_id)
        return bool(control and control.user_cancel_requested)


def is_task_running(task_id: int) -> bool:
    with _running_lock:
        if task_id in _running:
            return True
    try:
        now = _now_text()
        with get_conn() as conn:
            row = conn.execute(
                "SELECT exec_lease_until FROM automation_task WHERE id = ?",
                (int(task_id),),
            ).fetchone()
        lease = (row["exec_lease_until"] if row is not None else None) or ""
        return bool(lease) and str(lease) > now
    except Exception:  # noqa: BLE001
        return False


def settle_stale_runs(task_id: int) -> None:
    """新执行开始前，把该任务遗留的 running 记录收口为 failed。

    覆盖进程崩溃 / 超时残留：保证同一任务任意时刻至多一条 running
    记录（executing 标志不失真），且不会出现两个"执行中"并存。
    """
    finished = _now_text()
    with get_conn() as conn:
        conn.execute(
            "UPDATE automation_run "
            "SET status = 'failed', finished_at = COALESCE(finished_at, ?), "
            "error = COALESCE(error, '执行中断：新的执行开始') "
            "WHERE task_id = ? AND status = 'running'",
            (finished, task_id),
        )


def _row_has(row, name: str) -> bool:
    try:
        keys = row.keys()
    except AttributeError:
        return False
    return name in keys


def _notification_blocks_requeue(conn, run_id: int) -> bool:
    """True when this run already sent, or may have sent, a notification.

    A missing ``automation_run_id`` column cannot prove the send did not happen,
    so requeue stays off until the column exists.
    """
    return _blocking_notification_status(conn, run_id) is not None


def _blocking_notification_status(conn, run_id: int) -> str | None:
    from .db import table_columns

    columns = table_columns(conn, "notification_outbox")
    if "automation_run_id" not in columns:
        return "unlinked"
    marks = ", ".join("?" for _ in _REQUEUE_BLOCKING_NOTIFY)
    found = conn.execute(
        "SELECT status FROM notification_outbox "
        f"WHERE automation_run_id = ? AND status IN ({marks}) LIMIT 1",
        (int(run_id), *_REQUEUE_BLOCKING_NOTIFY),
    ).fetchone()
    if found is None:
        return None
    return str(found["status"] or "")


def _arm_schedule_requeue(conn, task_id: int) -> None:
    from .db import table_columns

    if "schedule_requeue_pending" not in table_columns(conn, "automation_task"):
        return
    conn.execute(
        "UPDATE automation_task SET schedule_requeue_pending = 1 WHERE id = ?",
        (int(task_id),),
    )


def _lease_still_held(conn, task_id: int) -> bool:
    from .db import table_columns

    if "exec_lease_until" not in table_columns(conn, "automation_task"):
        return False
    row = conn.execute(
        "SELECT exec_lease_until FROM automation_task WHERE id = ?",
        (int(task_id),),
    ).fetchone()
    lease = (row["exec_lease_until"] if row is not None else None) or ""
    return bool(lease) and str(lease) > _now_text()


def finalize_orphaned_runs(
    conn,
    *,
    clear_all_leases: bool = False,
    only_unleased: bool = False,
) -> int:
    """Fail leftover running rows. Requeue a schedule slot once when nothing was sent.

    ``only_unleased`` is the in-process sweep: a live owner, or a lease that is
    still being heartbeated, is left alone. Startup passes ``only_unleased``
    false because this process owns no runs yet.
    """
    from .db import table_columns

    run_cols = table_columns(conn, "automation_run")
    if "status" not in run_cols or "id" not in run_cols:
        return 0
    selected = ["id"]
    for name in ("task_id", "trigger", "schedule_requeue"):
        if name in run_cols:
            selected.append(name)
    rows = conn.execute(
        f"SELECT {', '.join(selected)} FROM automation_run WHERE status = 'running'"
    ).fetchall()
    cleaned = 0
    locally_running: set[int] = set()
    if only_unleased:
        with _running_lock:
            locally_running = set(_running)
    for row in rows:
        run_id = int(row["id"])
        task_id = int(row["task_id"]) if _row_has(row, "task_id") and row["task_id"] else 0
        if only_unleased and task_id and task_id in locally_running:
            continue
        if only_unleased and task_id and _lease_still_held(conn, task_id):
            continue
        blocking = (
            _blocking_notification_status(conn, run_id) if task_id else None
        )
        error = (
            AUTOMATION_RESTART_NOTIFIED_ERROR
            if blocking not in (None, "unlinked")
            else AUTOMATION_RESTART_ERROR
        )
        cur = conn.execute(
            "UPDATE automation_run SET status = 'failed', error = ?, "
            "finished_at = COALESCE(finished_at, CURRENT_TIMESTAMP) "
            "WHERE id = ? AND status = 'running'",
            (error, run_id),
        )
        if int(getattr(cur, "rowcount", 0) or 0) <= 0:
            continue
        cleaned += 1
        trigger = row["trigger"] if _row_has(row, "trigger") else None
        already_requeued = bool(row["schedule_requeue"]) if _row_has(row, "schedule_requeue") else False
        if (
            task_id
            and trigger == "schedule"
            and not already_requeued
            and not _notification_blocks_requeue(conn, run_id)
        ):
            _arm_schedule_requeue(conn, task_id)
        if task_id and not clear_all_leases:
            try:
                conn.execute(
                    "UPDATE automation_task SET exec_lease_until = NULL WHERE id = ?",
                    (task_id,),
                )
            except Exception:  # noqa: BLE001 - older schemas may lack the column
                logger.debug("clear dead automation lease skipped", exc_info=True)
    if clear_all_leases:
        try:
            if "exec_lease_until" in table_columns(conn, "automation_task"):
                conn.execute("UPDATE automation_task SET exec_lease_until = NULL")
        except Exception:  # noqa: BLE001 - older schemas may lack the column
            logger.debug("clear automation leases on startup skipped", exc_info=True)
    return cleaned


def sweep_dead_automation_runs() -> int:
    """Fail runs whose lease heartbeat has stopped and this process is not running them."""
    try:
        with get_conn() as conn:
            cleaned = finalize_orphaned_runs(
                conn, clear_all_leases=False, only_unleased=True
            )
        if cleaned:
            logger.warning("swept dead automation runs count=%s", cleaned)
        return cleaned
    except Exception:
        logger.warning("sweep dead automation runs skipped", exc_info=True)
        return 0


def claim_schedule_requeue(task_id: int) -> bool:
    """Consume the one-time slot requeue flag. False when this start is not that retry."""
    from .db import table_columns

    try:
        with get_conn() as conn:
            if "schedule_requeue_pending" not in table_columns(conn, "automation_task"):
                return False
            cur = conn.execute(
                "UPDATE automation_task SET schedule_requeue_pending = 0 "
                "WHERE id = ? AND schedule_requeue_pending = 1",
                (int(task_id),),
            )
            return int(getattr(cur, "rowcount", 0) or 0) > 0
    except Exception:
        logger.warning("claim schedule requeue skipped task_id=%s", task_id, exc_info=True)
        return False


def _safe_artifact_stem(name: str) -> str:
    raw = (name or "任务").strip() or "任务"
    raw = re.sub(r"[\x00/\\]+", "_", raw)
    raw = raw.replace("..", "_")
    return raw[:80] or "任务"


def automation_artifact_stem(task_name: str, now: datetime | None = None) -> str:
    """Historical artifact naming contract: task name + YYYYMMDD_HHMM."""
    return f"{_safe_artifact_stem(task_name)}_{_stamp(now)}"


def _load_task(task_id: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM automation_task WHERE id = ?", (task_id,)
        ).fetchone()
        if row is None:
            return None
        from .strategy_platform import automation_task_for_run

        task = automation_task_for_run(conn, row)
    from .automation import hydrate_task_definition

    return hydrate_task_definition(task)


def extract_ask_user(content: str | None) -> dict | None:
    """从产物文本提取第一个 {"ask_user":{...}}。裸块或 ``` 围栏均可。失败返回 None。"""
    if not content or not isinstance(content, str):
        return None
    idx = content.find('{"ask_user"')
    if idx < 0:
        return None
    blob = _slice_balanced_object(content, idx)
    if not blob:
        return None
    try:
        obj = json.loads(blob)
    except (ValueError, TypeError):
        return None
    if not isinstance(obj, dict):
        return None
    inner = obj.get("ask_user")
    if not isinstance(inner, dict):
        return None
    question = inner.get("question")
    if question is None:
        question = ""
    elif not isinstance(question, str):
        question = str(question)
    raw_choices = inner.get("choices")
    if isinstance(raw_choices, list):
        choices = [c if isinstance(c, str) else str(c) for c in raw_choices]
    else:
        choices = []
    allow_custom = inner.get("allow_custom", True)
    if not isinstance(allow_custom, bool):
        allow_custom = bool(allow_custom)
    return {
        "question": question,
        "choices": choices,
        "allow_custom": allow_custom,
    }


def extract_proposal(content: str | None) -> dict | None:
    """从产物文本提取第一个 {"proposal":{...}}。裸块或 ``` 围栏均可。失败返回 None。"""
    if not content or not isinstance(content, str):
        return None
    idx = content.find('{"proposal"')
    if idx < 0:
        return None
    blob = _slice_balanced_object(content, idx)
    if not blob:
        return None
    try:
        obj = json.loads(blob)
    except (ValueError, TypeError):
        return None
    if not isinstance(obj, dict):
        return None
    inner = obj.get("proposal")
    if not isinstance(inner, dict):
        return None
    return inner


def _slice_balanced_object(text: str, start: int) -> str | None:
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


def _read_output_content(
    user_id: int,
    output_path: str | None,
    output_name: str | None,
) -> str:
    """output_path 相对 data/workspaces 根；实际文件在 {root}/{user_id}/artifacts/{name}。"""
    root = Path(config.ARTIFACTS_ROOT)
    name = (output_name or "").strip()
    rel = (output_path or "").strip()
    filename = name or (Path(rel).name if rel else "")
    candidates: list[Path] = []
    if filename:
        candidates.append(root / str(user_id) / "artifacts" / filename)
        candidates.append(root / str(user_id) / filename)
    if rel:
        candidates.append(root / str(user_id) / rel)
        candidates.append(root / str(user_id) / "artifacts" / Path(rel).name)
    user_root = (root / str(user_id)).resolve()
    seen: set[str] = set()
    for cand in candidates:
        key = str(cand)
        if key in seen:
            continue
        seen.add(key)
        try:
            resolved = cand.resolve()
            resolved.relative_to(user_root)
        except (OSError, ValueError):
            continue
        try:
            if resolved.is_file():
                return resolved.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
    return ""


def _pending_from_output(
    user_id: int,
    output_path: str | None,
    output_name: str | None,
) -> dict | None:
    return extract_ask_user(_read_output_content(user_id, output_path, output_name))


def build_confirm_extra_prompt(task_id: int) -> str:
    """按时间正序注入该任务最近最多 5 条确认（含刚写入的一条）。"""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT question, answer FROM automation_confirm "
            "WHERE task_id = ? ORDER BY id DESC LIMIT 5",
            (task_id,),
        ).fetchall()
    parts = []
    for row in reversed(list(rows)):
        parts.append(
            "【用户确认】问题：{q}\n答案：{a}\n"
            "以上确认已生效并写入任务。请按已确认参数直接执行分析并输出最终结论，不要再澄清或提问。".format(
                q=row["question"] or "",
                a=row["answer"] or "",
            )
        )
    return "\n\n".join(parts)


def _obs_from_result(result) -> dict:
    return {
        "tool_names": list(getattr(result, "tool_calls", None) or []),
        "fetch_calls": int(getattr(result, "fetch_calls", 0) or 0),
        "llm_round_ms": [
            float(x) for x in (getattr(result, "llm_round_ms", None) or [])
        ],
    }


def _is_status_check_error(exc: BaseException) -> bool:
    msg = str(exc).lower()
    return (
        "check" in msg
        or "constraint" in msg
        or "3819" in msg
        or "constraint failed" in msg
    )


def _write_run_observability(record: dict) -> None:
    """每 run 一行 jsonl；失败不影响主流程。不扩展 automation_run 表。"""
    try:
        root = Path(
            getattr(config, "OBSERVABILITY_DIR", None)
            or (config.SERVICE_DIR / "data" / "observability")
        )
        root.mkdir(parents=True, exist_ok=True)
        path = root / "runs.jsonl"
        line = json.dumps(record, ensure_ascii=False, default=str)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception:
        logger.exception(
            "write run observability failed run_id=%s", record.get("run_id")
        )


SILENT_STATUS = "silent"
SILENT_FALLBACK_STATUS = "failed"
SILENT_ERROR = "条件未达成（silent）：无任务包命中/无产物，不视为成功"
INSUFFICIENT_POINTS_STATUS = "insufficient_points"
INSUFFICIENT_POINTS_NOTIFY_KIND = "run_insufficient_points"
# 调度把这些状态当成「已经跑过」的终态，避免单次任务在闸门拒绝后每拍重入。
# 不放进 once completion：余额补上后，下一次到达点仍会再跑，任务不会被关掉。
_DUE_TERMINAL_STATUSES_SQL = (
    "'success', 'partial', 'silent', 'failed', 'no_hit', 'insufficient_points'"
)


def classify_report_outcome(
    *,
    status: str,
    final_action: str | None = None,
    finalization_method: str | None = None,
    quality_band: str | None = None,
    quality_to_outcome: bool = True,
) -> str | None:
    """Map a publishable legacy-success run to its truthful quality outcome."""
    if str(status or "").lower() != "success":
        return None
    method = str(finalization_method or "").strip().lower()
    if "emergency" in method:
        return "emergency"
    if str(final_action or "").strip().lower() == "finalize_partial":
        return "partial"
    band = str(quality_band or "").strip().lower()
    if quality_to_outcome and band and band != "pass":
        return "partial"
    return "success"


# 保留该兜底以兼容尚未放开 silent 的旧库/异常 CHECK 约束。
def _fallback_silent_status(status: str, error: str | None) -> tuple[str, str | None]:
    if status != SILENT_STATUS:
        return status, error
    note = (error or "").strip() or SILENT_ERROR
    return SILENT_FALLBACK_STATUS, note


def _insert_run(  # pylint: disable=too-many-arguments,too-many-locals
    *,
    task_id: int,
    user_id: int,
    status: str,
    trigger: str,
    started_at: str,
    finished_at: str | None,
    output_path: str | None,
    output_name: str | None,
    error: str | None,
    task_name: str | None = None,
    pending_question: str | None = None,
    pending_choices: str | None = None,
    pending_proposal: str | None = None,
    warning: str | None = None,
    outcome_status: str | None = None,
    report_quality_score: float | None = None,
    report_quality_band: str | None = None,
    schedule_requeue: int = 0,
) -> int:
    def _write(run_status: str, run_error: str | None) -> int:
        columns = [
            "task_id",
            "user_id",
            "task_name",
            "status",
            "trigger",
            "started_at",
            "finished_at",
            "output_path",
            "output_name",
            "error",
            "pending_question",
            "pending_choices",
            "pending_proposal",
            "warning",
            "outcome_status",
            "report_quality_score",
            "report_quality_band",
            "schedule_requeue",
        ]
        values: list = [
            task_id,
            user_id,
            task_name,
            run_status,
            trigger,
            started_at,
            finished_at,
            output_path,
            output_name,
            run_error,
            pending_question,
            pending_choices,
            pending_proposal,
            warning,
            outcome_status,
            report_quality_score,
            report_quality_band,
            int(schedule_requeue or 0),
        ]
        with get_conn() as conn:
            run_columns = table_columns(conn, "automation_run")
            supported = [
                (name, value)
                for name, value in zip(columns, values)
                if name in run_columns
            ]
            columns = [name for name, _value in supported]
            values = [value for _name, value in supported]
            identity: dict = {}
            identity_columns = {
                "strategy_id",
                "strategy_revision_id",
                "portfolio_snapshot_id",
                "strategy_hash",
            }
            if identity_columns.issubset(run_columns):
                from .strategy_platform import prepare_run_identity

                identity = prepare_run_identity(conn, task_id, user_id)
                for name in (
                    "strategy_id",
                    "strategy_revision_id",
                    "portfolio_snapshot_id",
                    "strategy_hash",
                ):
                    columns.append(name)
                    values.append(identity.get(name))
            placeholders = ", ".join("?" for _ in columns)
            sql = (
                f"INSERT INTO automation_run ({', '.join(columns)}) "
                f"VALUES ({placeholders})"
            )
            cur = conn.execute(sql, values)
            run_id = int(cur.lastrowid)
            if identity:
                from .strategy_platform import create_run_evaluations

                create_run_evaluations(conn, run_id, user_id, identity)
            return run_id

    try:
        return _write(status, error)
    except Exception as exc:
        if status == SILENT_STATUS and _is_status_check_error(exc):
            fb_status, fb_error = _fallback_silent_status(status, error)
            logger.warning(
                "automation_run CHECK rejected status=silent; fallback to %s",
                fb_status,
            )
            return _write(fb_status, fb_error)
        raise


def _update_run(  # pylint: disable=too-many-arguments,too-many-locals
    run_id: int,
    *,
    task_id: int,
    status: str,
    finished_at: str,
    output_path: str | None = None,
    output_name: str | None = None,
    error: str | None = None,
    user_id: int | None = None,
    task_name: str | None = None,
    pending_question: str | None = None,
    pending_choices: str | None = None,
    pending_proposal: str | None = None,
    warning: str | None = None,
    outcome_status: str | None = None,
    report_quality_score: float | None = None,
    report_quality_band: str | None = None,
) -> None:
    """收尾更新；不改 started_at（保持实际执行开始时间）。"""
    assignments = [
        "status = ?",
        "finished_at = ?",
        "output_path = ?",
        "output_name = ?",
        "error = ?",
        "pending_question = ?",
        "pending_choices = ?",
        "pending_proposal = ?",
        "warning = ?",
    ]
    params: list = [
        status,
        finished_at,
        output_path,
        output_name,
        error,
        pending_question,
        pending_choices,
        pending_proposal,
        warning,
    ]
    try:
        with get_conn() as conn:
            run_columns = table_columns(conn, "automation_run")
            for name, value in (
                ("outcome_status", outcome_status),
                ("report_quality_score", report_quality_score),
                ("report_quality_band", report_quality_band),
            ):
                if name in run_columns:
                    assignments.append(f"{name} = ?")
                    params.append(value)
            if user_id is not None and "user_id" in run_columns:
                assignments.append("user_id = ?")
                params.append(user_id)
            if task_name is not None and "task_name" in run_columns:
                assignments.append("task_name = ?")
                params.append(task_name)
            params.extend((run_id, int(task_id)))
            sql = (
                f"UPDATE automation_run SET {', '.join(assignments)} "
                "WHERE id = ? AND task_id = ? AND status = 'running'"
            )
            cur = conn.execute(sql, params)
        if int(getattr(cur, "rowcount", 0) or 0) == 0:
            logger.warning(
                "stale automation finalization ignored run_id=%s task_id=%s",
                run_id,
                task_id,
            )
    except Exception as exc:
        if status == SILENT_STATUS and _is_status_check_error(exc):
            fb_status, fb_error = _fallback_silent_status(status, error)
            logger.warning(
                "automation_run CHECK rejected status=silent on update; fallback to %s",
                fb_status,
            )
            params[0] = fb_status
            params[4] = fb_error
            with get_conn() as conn:
                cur = conn.execute(sql, params)
            if int(getattr(cur, "rowcount", 0) or 0) == 0:
                logger.warning(
                    "stale automation finalization ignored run_id=%s task_id=%s",
                    run_id,
                    task_id,
                )
            return
        raise


def _finalize_run(  # pylint: disable=too-many-arguments,too-many-locals
    run_id: int | None,
    *,
    task_id: int,
    user_id: int,
    status: str,
    trigger: str,
    started_at: str,
    finished_at: str,
    output_path: str | None,
    output_name: str | None,
    error: str | None,
    task_name: str | None = None,
    pending_question: str | None = None,
    pending_choices: str | None = None,
    pending_proposal: str | None = None,
    warning: str | None = None,
    tool_names: list | None = None,
    fetch_calls: int = 0,
    llm_round_ms: list | None = None,
    track: str | None = None,
    stage_failed: str | None = None,
    fallback_used: bool = False,
    spectrum: dict | None = None,
    orchestration: dict | None = None,
    usage_breakdown: dict | None = None,
    usage_by_model: dict | None = None,
    final_action: str | None = None,
    outcome_status: str | None = None,
    report_quality_score: float | None = None,
    report_quality_band: str | None = None,
) -> int:
    """有 run_id 则 update，否则 insert；同时写 jsonl。started_at 不覆盖。"""
    if run_id:
        _update_run(
            run_id,
            task_id=task_id,
            status=status,
            finished_at=finished_at,
            output_path=output_path,
            output_name=output_name,
            error=error,
            user_id=user_id,
            task_name=task_name,
            pending_question=pending_question,
            pending_choices=pending_choices,
            pending_proposal=pending_proposal,
            warning=warning,
            outcome_status=outcome_status,
            report_quality_score=report_quality_score,
            report_quality_band=report_quality_band,
        )
    else:
        run_id = _insert_run(
            task_id=task_id,
            user_id=user_id,
            status=status,
            trigger=trigger,
            started_at=started_at,
            finished_at=finished_at,
            output_path=output_path,
            output_name=output_name,
            error=error,
            task_name=task_name,
            pending_question=pending_question,
            pending_choices=pending_choices,
            pending_proposal=pending_proposal,
            warning=warning,
            outcome_status=outcome_status,
            report_quality_score=report_quality_score,
            report_quality_band=report_quality_band,
        )
    _write_run_observability(
        {
            "run_id": run_id,
            "task_id": task_id,
            "user_id": user_id,
            "task_name": task_name,
            "status": status,
            "trigger": trigger,
            "started_at": started_at,
            "finished_at": finished_at,
            "output_name": output_name,
            "error": error,
            "warning": warning,
            "tool_names": list(tool_names or []),
            "fetch_calls": int(fetch_calls or 0),
            "llm_round_ms": [float(x) for x in (llm_round_ms or [])],
            "track": track,
            "stage_failed": stage_failed,
            "fallback_used": bool(fallback_used),
            "spectrum": spectrum or {},
            "orchestration": orchestration or {},
            "usage_breakdown": usage_breakdown or {},
            "usage_by_model": usage_by_model or {},
            "final_action": final_action,
            "outcome_status": outcome_status,
            "report_quality_score": report_quality_score,
            "report_quality_band": report_quality_band,
            "config": automation_config_snapshot(),
        }
    )
    return int(run_id)


def _finalization_retry_path() -> Path:
    root = Path(
        getattr(config, "OBSERVABILITY_DIR", None)
        or (config.SERVICE_DIR / "data" / "observability")
    )
    return root / "automation_finalization_retry.jsonl"


def _enqueue_finalization_retry(payload: dict) -> None:
    """Persist a DB-finalization compensation record without storing secrets."""
    path = _finalization_retry_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {**payload, "_queued_at": _now_text()}
    line = json.dumps(record, ensure_ascii=False, default=str)
    with _FINALIZATION_RETRY_LOCK, path.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def _finalize_run_safely(run_id: int | None, **payload) -> int:
    """Retry a transient DB disconnect, then durably queue the final state."""
    with _running_lock:
        control = _run_controls.get(payload.get("task_id"))
        if control is not None and control.run_id == run_id and run_id is not None:
            # This is the linearization point for cancel versus completion.
            control.finishing = True
            if control.user_cancel_requested:
                payload.update(
                    status="failed",
                    error="用户终止",
                    output_path=None,
                    output_name=None,
                    stage_failed="user_cancel",
                    final_action="fail",
                    outcome_status=None,
                )
    payload = {"run_id": run_id, **payload}
    last_error: Exception | None = None
    for attempt in range(1, 3):
        try:
            return _finalize_run(**payload)
        except Exception as exc:  # noqa: BLE001 - terminal cleanup must not escape
            last_error = exc
            logger.warning(
                "automation run finalization attempt failed run_id=%s attempt=%s/2: %s",
                payload.get("run_id"),
                attempt,
                exc,
            )
            if attempt == 1:
                time.sleep(0.05)
    try:
        _enqueue_finalization_retry(dict(payload))
    except Exception:  # pragma: no cover - last-resort logging only
        logger.exception(
            "automation finalization retry persistence failed run_id=%s",
            payload.get("run_id"),
        )
    else:
        logger.error(
            "automation finalization queued run_id=%s error=%s",
            payload.get("run_id"),
            last_error,
        )
    return int(payload.get("run_id") or 0)


def _finalize_running_task_run_safely(
    task_id: int,
    *,
    error: str,
    trigger: str,
    run_id: int | None = None,
    fallback_user_id: int = 0,
    stage_failed: str = "runner",
) -> int | None:
    """Close the latest still-running row for a task without touching terminals."""
    try:
        with get_conn() as conn:
            if run_id is None:
                row = conn.execute(
                    "SELECT id, user_id, task_name, trigger, started_at "
                    "FROM automation_run WHERE task_id = ? AND status = 'running' "
                    "ORDER BY id DESC LIMIT 1",
                    (int(task_id),),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT id, user_id, task_name, trigger, started_at "
                    "FROM automation_run "
                    "WHERE id = ? AND task_id = ? AND status = 'running'",
                    (int(run_id), int(task_id)),
                ).fetchone()
    except Exception:
        logger.exception(
            "lookup running automation for finalization failed task_id=%s", task_id
        )
        if run_id is not None and fallback_user_id:
            # The owner already knows this run's identity. Retain the durable
            # retry path even if the preliminary SELECT itself lost the DB.
            # _update_run fences by task/run/status and preserves started_at.
            return _finalize_run_safely(
                run_id,
                task_id=int(task_id),
                user_id=int(fallback_user_id),
                status="failed",
                trigger=trigger,
                started_at=_now_text(),
                finished_at=_now_text(),
                output_path=None,
                output_name=None,
                error=_summarize_error(error),
                track="unified",
                stage_failed=stage_failed,
            )
        return None
    if row is None:
        return None
    current_run_id = int(row["id"])
    return _finalize_run_safely(
        current_run_id,
        task_id=int(task_id),
        user_id=int(row["user_id"] or fallback_user_id or 0),
        status="failed",
        trigger=str(row["trigger"] or trigger),
        started_at=str(row["started_at"] or _now_text()),
        finished_at=_now_text(),
        output_path=None,
        output_name=None,
        error=_summarize_error(error),
        task_name=(str(row["task_name"]) if row["task_name"] else None),
        track="unified",
        stage_failed=stage_failed,
    )


def _replay_finalization_retries() -> None:
    """Replay the local compensation queue; retain only records still failing."""
    path = _finalization_retry_path()
    with _FINALIZATION_RETRY_LOCK:
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return
        except OSError as exc:
            logger.warning("read automation finalization retry queue failed: %s", exc)
            return
        remaining: list[str] = []
        for line in lines:
            try:
                payload = json.loads(line)
                if not isinstance(payload, dict):
                    raise ValueError("retry payload must be an object")  # noqa: TRY004 - preserve the existing public error contract
                payload.pop("_queued_at", None)
                _finalize_run(**payload)
            except Exception as exc:  # noqa: BLE001 - keep for a later run
                logger.warning("replay automation finalization failed: %s", exc)
                remaining.append(line)
        if remaining:
            tmp = path.with_name(f".{path.name}.{threading.get_ident()}.tmp")
            tmp.write_text("\n".join(remaining) + "\n", encoding="utf-8")
            tmp.replace(path)
        else:
            try:
                path.unlink()
            except FileNotFoundError:
                pass


def _executor_data_hint(*, has_snapshot: bool, fetch: str = "") -> str:
    from .automation_policy import executor_data_hint

    return executor_data_hint(has_snapshot=has_snapshot, fetch=fetch)


# 兼容旧引用：无快照时的默认取数提示。
EXECUTOR_DATA_HINT = _executor_data_hint(has_snapshot=False)


def compose_final_prompt(
    task: dict, *, run_context: Mapping[str, object] | None = None
) -> str:
    """Return a two-layer Markdown prompt, wrapping legacy stored text lazily."""
    from .analysis_guidance import append_analysis_guidance
    from .automation import render_task_prompt
    from .automation_creator import bind_task_run_context, wrap_agent_prompt_markdown
    from .factor_catalog import inject_factor_tool_hint

    stored = (task.get("prompt") or "").strip()
    if stored:
        compiled = wrap_agent_prompt_markdown(
            render_task_prompt(
                task.get("task_type") or "",
                name=task.get("name") or "",
                description=task.get("description") or "",
                symbols=_symbols_of(task),
                template=stored,
            ),
            task,
        )
    else:
        compiled = wrap_agent_prompt_markdown(
            render_task_prompt(
                task.get("task_type") or "",
                name=task.get("name") or "",
                description=task.get("description") or "",
                symbols=_symbols_of(task),
            ),
            task,
        )
    if run_context:
        compiled = bind_task_run_context(compiled, run_context)
    routing_text = "\n".join(
        str(task.get(field) or "") for field in ("name", "description", "prompt")
    )
    request_text = str(
        task.get("description") or task.get("prompt") or task.get("name") or ""
    )
    final_prompt = append_analysis_guidance(
        compiled,
        request_text,
        _symbols_of(task),
        task=task,
    )
    return inject_factor_tool_hint(final_prompt, routing_message=routing_text)


def _symbols_of(task: dict) -> list[str]:
    raw = task.get("symbols")
    if isinstance(raw, list):
        return [str(s).strip() for s in raw if str(s).strip()]
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return []
    if not isinstance(parsed, list):
        return []
    return [str(s).strip() for s in parsed if str(s).strip()]


_STATUS_LABEL = {
    "success": "完成",
    "partial": "部分完成",
    "waiting_user": "待确认",
    "waiting_proposal": "待批准",
    "failed": "失败",
    "silent": "未达成",
    "running": "运行中",
    INSUFFICIENT_POINTS_STATUS: "积分不足",
}


def _is_valid_output(content: str | None, task_type: str | None = None) -> bool:
    """兼容旧调用名；新的自动化代码统一走 `_is_valid_report`。"""
    return _is_valid_report(content, task_type)


def _strip_md(text: str) -> str:
    """去除 markdown 符号与多余空白，保留可读文本。"""
    t = re.sub(r"[#*>`\[\]]+", " ", text or "")
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def _extract_human_summary(
    content: str | None, limit: int = 400, *, analysis_min_chars: int = 12
) -> str:
    """产物 → 人话摘要：优先「## 结论/总结」段；否则首个自然语言段落；剔除 JSON 块。"""
    if not content or not isinstance(content, str):
        return ""
    # 剔除 ask_user / proposal JSON 块（含围栏）
    cleaned = re.sub(
        r"```(?:json)?\s*\{[^{}]*\"(?:ask_user|proposal)\".*?```",
        "",
        content,
        flags=re.DOTALL,
    )
    cleaned = re.sub(
        r"\{\s*\"(?:ask_user|proposal)\".*?\}\s*\}?",
        "",
        cleaned,
        flags=re.DOTALL,
    )
    # 结论段
    m = re.search(
        r"#+\s*(?:结论|总结|要点|结论摘要)\s*[:：]?\s*\n(.+?)(?=\n\s*#|\Z)",
        cleaned,
        re.DOTALL,
    )
    if m:
        text = _strip_md(m.group(1))
        if text:
            return text[:limit]
    # 回退：首个达到 validation contract 最小长度的非标题非 JSON 行。
    for line in cleaned.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or line.startswith("{"):  # noqa: PIE810 - legacy channel predicate
            continue
        if len(line) < max(1, int(analysis_min_chars)):
            continue
        return _strip_md(line)[:limit]
    return ""


def _summarize_for_push(
    content: str | None,
    user_id: int | None = None,
    run_id: int | None = None,
) -> str:
    """调用 summarize 角色（大模型）从产物提炼 IM 推送摘要；失败回退截取。

    不再硬性截断——以完整传达结论为准（模型侧约束 ≤400 字）；仅剔除疑似 JSON 漏出。
    """
    from .automation_public_text import business_text

    text = business_text(content)
    if not text:
        return ""
    try:
        if user_id is not None and get_balance(int(user_id)) <= 0:
            res = {}
        else:
            summary_prompt = f"请根据以下分析报告生成推送摘要：\n\n{text[:6000]}"
            res = invoke_agent(
                summary_prompt,
                role="summarize",
                mode="automation_notification",
                user_id=user_id,
            )
        if res.get("ok") and res.get("answer"):
            if user_id is not None and run_id is not None:
                try:
                    charge_llm_result(
                        user_id,
                        res,
                        summary_prompt,
                        ref_id=f"sum:{run_id}",
                    )
                except InsufficientPointsError:
                    logger.warning(
                        "summarize pending charge user_id=%s run_id=%s",
                        user_id,
                        run_id,
                    )
                except Exception:
                    logger.exception(
                        "charge summarize points failed user_id=%s run_id=%s",
                        user_id,
                        run_id,
                    )
            txt = re.sub(r"\s+", " ", business_text(res["answer"])).strip()
            if txt and '{"ask_user"' not in txt and '{"proposal"' not in txt:
                return txt
    except Exception:
        logger.exception("summarize_for_push failed, fallback")
    try:
        from .automation_config import get_automation_config

        artifact_policy = _artifact_validation_policy(
            get_automation_config().validation_contract
        )
    except Exception:
        logger.warning(
            "automation validation contract unavailable for summary; "
            "using legacy default",
            exc_info=True,
        )
        artifact_policy = _artifact_validation_policy()
    return _extract_human_summary(
        text, analysis_min_chars=artifact_policy["analysis_min_chars"]
    )


def insufficient_points_local_day(task: dict, when: datetime | None = None) -> str:
    """任务时区里的日历日。同一任务同一天的积分不足通知共用这一天。"""
    tz = resolve_timezone(
        str((task or {}).get("timezone") or "").strip() or "Asia/Shanghai",
        fallback="Asia/Shanghai",
    )
    moment = when or datetime.now(tz)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=tz)
    return moment.astimezone(tz).date().isoformat()


def insufficient_points_idempotency_key(
    task: dict, when: datetime | None = None
) -> str:
    task_id = int((task or {}).get("id") or 0)
    day = insufficient_points_local_day(task or {}, when)
    return f"run-insufficient-points:{task_id}:{day}"


def format_insufficient_points_notice(
    task_name: str,
    *,
    estimated: int,
    balance: int,
    available: int,
) -> tuple[str, str]:
    """客户可见的积分不足说明：没执行、没扣费、余额、预估、充值后怎么处理。"""
    name = (task_name or "").strip() or "定时任务"
    title = f"【积分不足】{name}"
    lines = [
        f"定时任务「{name}」因积分不足，本次没有执行，也没有扣费。",
        f"当前余额 {int(balance)} 点，本次所需预估 {int(estimated)} 点。",
    ]
    if int(available) != int(balance):
        lines.append(
            f"当前可用 {int(available)} 点（账面余额已扣除尚未释放的预留）。"
        )
    lines.append(
        "请打开账户页充值。充值后，这个定时任务会在下一次到达点自动再跑，"
        "也可以在任务页手动再执行一次。"
    )
    return title, "\n".join(lines)


def notify_insufficient_points_run(
    task: dict,
    run_id: int | None,
    exc: InsufficientPointsError,
    *,
    when: datetime | None = None,
) -> dict | None:
    """有启用渠道时走 send_notification / outbox。同一任务同一天只投递一次。

    客户没有任何启用中的通知渠道时直接跳过：不调用 send_notification，
    因此不会写 outbox，也不会走静默 no_channel 返回。积分不足状态由任务
    卡片展示。渠道已配置时（含微信激活窗过期）仍交给 send_notification。
    """
    from .notify import resolve_channel, send_notification

    try:
        user_id = int(task["user_id"])
        channel_id, reason = resolve_channel(user_id, task.get("notify_channel"))
        if channel_id is None and reason == "no_channel":
            logger.info(
                "skip insufficient-points notification, no channel "
                "task_id=%s run_id=%s",
                task.get("id"),
                run_id,
            )
            return {"ok": False, "sent": [], "reason": "no_channel", "skipped": True}
        estimate = getattr(exc, "estimate", None)
        estimated = int(getattr(estimate, "points", 0) or 0)
        balance = int(getattr(estimate, "balance", 0) or 0)
        available = int(getattr(estimate, "available", balance) or 0)
        task_name = (task.get("name") or "").strip() or "定时任务"
        title, body = format_insufficient_points_notice(
            task_name,
            estimated=estimated,
            balance=balance,
            available=available,
        )
        payload = {
            "title": title,
            "body": body,
            "link": "",
            "task_name": task_name,
            "summary": body,
            "run_id": int(run_id) if run_id else None,
            "balance": balance,
            "available": available,
            "estimated_points": estimated,
            "status": INSUFFICIENT_POINTS_STATUS,
        }
        return send_notification(
            user_id,
            INSUFFICIENT_POINTS_NOTIFY_KIND,
            payload,
            task_notify_channel=task.get("notify_channel"),
            idempotency_key=insufficient_points_idempotency_key(task, when),
            automation_run_id=int(run_id) if run_id else None,
        )
    except Exception:
        logger.exception(
            "insufficient points notification failed task_id=%s run_id=%s",
            task.get("id"),
            run_id,
        )
        return None


def _notify_run_result(  # pylint: disable=too-many-arguments,too-many-locals,too-many-branches
    task: dict,
    status: str,
    run_id: int,
    output_path: str | None,
    output_name: str | None,
    error: str | None,
    pending_question: str | None = None,
    pending_proposal: str | None = None,
    warning: str | None = None,
    outcome_status: str | None = None,
    report_quality_score: float | None = None,
    report_quality_band: str | None = None,
) -> None:
    """任务收尾推送。失败不影响 run 结果。提案不推送 IM（用户到产物页批准）。

    status=success 且 warning 非空时走预警分支：标题【预警】，正文为摘要+预警说明。
    积分不足由 notify_insufficient_points_run 单独发送，这里不再走报告摘要。
    """
    from .automation_public_text import business_text
    from .notify import send_notification

    if status in (
        "waiting_proposal",
        SILENT_STATUS,
        "running",
        INSUFFICIENT_POINTS_STATUS,
    ):
        return
    task_name = (task.get("name") or "").strip() or "任务"
    label = _STATUS_LABEL.get(status, "通知")
    title = f"【{label}】{task_name}"
    warn = business_text(warning, "部分数据当日未能取得" if warning else "")
    outcome = str(outcome_status or "").strip().lower()
    warn_raw = str(warning or "").strip()
    gapish = (
        status == "partial"
        or outcome in {"partial", "emergency"}
        or (status == "success" and bool(warn_raw))
    )
    if gapish:
        from .gap_alert import claim_gap_alert

        fingerprint = warn_raw or f"{status}:{outcome or 'gap'}"
        scope = f"run:{task.get('user_id')}:{task.get('id')}"
        if not claim_gap_alert(scope, fingerprint):
            logger.info(
                "partial gap alert deduped task_id=%s user_id=%s",
                task.get("id"),
                task.get("user_id"),
            )
            return
    if status == "failed":
        from .automation_policy import format_failed_notify

        body = business_text(
            format_failed_notify(error), "本次未能形成结论，相关数据尚待补充。"
        )[:300]
    elif status == "waiting_user":
        q = str(pending_question or "").strip()
        body = f"任务需要你确认：{q[:80]}" if q else "任务需要你确认，请在产物页查看"
    elif status in {"success", "partial"} and outcome in {"partial", "emergency"}:
        outcome_label = "数据待补" if outcome == "emergency" else "部分完成"
        title = f"【{outcome_label}】{task_name}"
        content = _read_output_content(int(task["user_id"]), output_path, output_name)
        summary = (
            _summarize_for_push(content, int(task["user_id"]), run_id)
            or "部分数据尚待补充，详见报告"
        )
        note = warn[:300] if warn else "相关结论尚不能确认"
        body = f"{summary}\n{outcome_label}：{note}"
    elif status == "success" and warn:
        # 预警流：脚本失败但 executor 仍产出报告，标题改【预警】
        title = f"【预警】{task_name}"
        content = _read_output_content(int(task["user_id"]), output_path, output_name)
        summary = (
            _summarize_for_push(content, int(task["user_id"]), run_id)
            or "未能形成完整结论，请查看产物。"
        )
        note = warn[:300]
        body = f"{summary}\n预警：{note}"
    else:
        content = _read_output_content(int(task["user_id"]), output_path, output_name)
        body = (
            _summarize_for_push(content, int(task["user_id"]), run_id)
            or "未能形成完整结论，请查看产物。"
        )
    from .workflow_notifications import append_notification_footer

    body = append_notification_footer(body)
    payload = {
        "title": title,
        "body": body,
        # IM 链接不可达且干扰，不推送产物地址（产物页内获取）
        "link": "",
        "task_name": task_name,
        "summary": body,
        "pending": status in ("waiting_user", "waiting_proposal"),
        "outcome_status": outcome or None,
        "report_quality_score": report_quality_score,
        "report_quality_band": report_quality_band,
    }
    try:
        if str(task.get("notify_channel") or "").strip().lower() == "mybot":
            from .mybot_workflow_notify import deliver_mybot_workflow_summary

            result = deliver_mybot_workflow_summary(
                user_id=int(task["user_id"]),
                bot_id=int(task.get("bot_id") or 0),
                task_id=int(task["id"]),
                title=title,
                body=body,
            )
            if not result.get("ok"):
                logger.warning("mybot automation notification failed task_id=%s reason=%s", task.get("id"), result.get("reason"))
            return
        send_notification(
            int(task["user_id"]),
            f"run_{status}",
            payload,
            task_notify_channel=task.get("notify_channel"),
            automation_run_id=int(run_id),
        )
    except Exception:
        logger.exception(
            "send_notification failed task_id=%s status=%s",
            task.get("id"),
            status,
        )


def _moving_average_periods(task: dict) -> tuple[int, ...]:
    text = " ".join(
        str(task.get(key) or "") for key in ("name", "description", "prompt")
    )
    return tuple(sorted({int(value) for value in _MA_PERIOD_RE.findall(text)}))


def _snapshot_kline_options(
    task: dict, data_plan: dict | None
) -> tuple[int, tuple[int, ...], dict[str, str]]:
    plan = data_plan if isinstance(data_plan, dict) else {}
    kline = plan.get("kline") if isinstance(plan.get("kline"), dict) else {}
    if kline and not bool(kline.get("enabled", True)):
        return 0, (), {}
    match = _KLINE_WINDOW_RE.fullmatch(str(kline.get("window") or "").strip())
    requested_rows = int(match.group(1)) if match else 0
    quotes = plan.get("quotes") if isinstance(plan.get("quotes"), dict) else {}
    markets = quotes.get("markets")
    return (
        requested_rows,
        _moving_average_periods(task),
        dict(markets) if isinstance(markets, dict) else {},
    )


def _try_snapshot_injection(task: dict, run_id, data_plan: dict | None = None) -> str:
    """数据快照接入：预取任务 symbols 的 K线快照落盘，返回给 executor 的注入文本。

    快照链路任何异常都不阻塞主流程（返回空串 → 回退 EXECUTOR_DATA_HINT 旧行为）。
    """
    try:
        import sys

        _scripts_dir = str(Path(__file__).resolve().parent.parent / "scripts")
        if _scripts_dir not in sys.path:
            sys.path.insert(0, _scripts_dir)
        import fetch_snapshot

        from .snapshot import build_snapshot_injection, list_task_snapshots

        symbols = task.get("symbols") or []
        if isinstance(symbols, str):
            try:
                symbols = json.loads(symbols)
            except ValueError:
                symbols = [s.strip() for s in symbols.split(",") if s.strip()]
        if not symbols:
            return ""
        requested_rows, ma_periods, markets = _snapshot_kline_options(task, data_plan)
        kline_plan = (
            data_plan.get("kline")
            if isinstance(data_plan, dict) and isinstance(data_plan.get("kline"), dict)
            else {}
        )
        if kline_plan and not bool(kline_plan.get("enabled", True)):
            return ""
        run_id_s = str(run_id or "")
        task_id_s = str(task.get("id") or "adhoc")
        # 预取总预算 ~10s：数据源慢/不可达时快速放弃，回退 executor 自取数（守卫兜底）
        deadline = time.monotonic() + 10
        for sym in symbols:
            if time.monotonic() > deadline:
                logger.warning("snapshot prefetch over budget, fallback to executor")
                return ""
            try:
                fetch_kwargs = {
                    "symbol": str(sym),
                    "task_id": task_id_s,
                    "run_id": run_id_s,
                    "market": str(markets.get(str(sym)) or "a").lower(),
                    "requested_rows": requested_rows,
                    "moving_average_periods": ma_periods,
                    "user_id": task.get("user_id"),
                }
                fetch_snapshot.run_fetch(**fetch_kwargs)
            except Exception as exc:  # noqa: BLE001
                logger.warning("snapshot prefetch failed for %s: %s", sym, exc)
        # 没有真实文件就不注入「已预取」文案，避免锁死提示词任务的取数面
        try:
            files = list_task_snapshots(task_id_s, run_id_s or None)
        except Exception:  # noqa: BLE001
            files = []
        if not files:
            return ""
        return build_snapshot_injection({**task, "run_id": run_id_s})
    except Exception as exc:  # noqa: BLE001
        logger.warning("snapshot injection disabled: %s", exc)
        return ""


def _complete_one_off_task(task: dict | None, trigger: str, result: dict) -> None:
    """按任务定义的 completion policy 关闭单次计划。"""
    from .scheduler import once_completion_reached

    if not task or not once_completion_reached(task, result.get("status")):
        return
    from .workflow_sentinels import workflow_graph

    graph = workflow_graph(task.get("definition"))
    if graph and any(node.get("type") == "watch" for node in graph.get("nodes", [])):
        return
    try:
        with get_conn() as conn:
            conn.execute(
                "UPDATE automation_task SET status = 'completed', enabled = 0 "
                "WHERE id = ? AND IFNULL(status, 'active') IN ('active', 'paused')",
                (int(task["id"]),),
            )
    except Exception:
        logger.exception("complete one-off task failed task_id=%s", task.get("id"))


def _run_automation_task_unified(
    task_id: int,
    trigger: str = "schedule",
    extra_prompt: str | None = None,
    user_id: int | None = None,
    cancel_event: threading.Event | None = None,
    watch_node_id: str | None = None,
) -> dict:
    """统一执行入口：所有任务交给 scripts_runner 的单一管线。"""
    started = _now_local()
    started_at = _now_text(started)
    uid = int(user_id) if user_id is not None else 0
    task = None
    task_name = None
    run_id: int | None = None
    cancel_event = cancel_event or threading.Event()
    if not try_acquire_task(task_id, cancel_event):
        return {"skipped": True}
    stop_heartbeat, heartbeat_thread = _start_lease_heartbeat(task_id)
    schedule_requeue = 1 if claim_schedule_requeue(task_id) else 0
    try:
        _replay_finalization_retries()
        settle_stale_runs(task_id)
        from .scripts_runner import run_task_with_scripts

        task = _load_task(task_id)
        if task is not None:
            uid = int(task["user_id"])
            task_name = (task.get("name") or "").strip() or None
        run_id = _insert_run(
            task_id=task_id,
            user_id=uid,
            status="running",
            trigger=trigger,
            started_at=started_at,
            finished_at=None,
            output_path=None,
            output_name=None,
            error=None,
            task_name=task_name,
            schedule_requeue=schedule_requeue,
        )
        with _running_lock:
            control = _run_controls.get(task_id)
            if control is not None:
                control.run_id = run_id
        if cancel_event.is_set():
            raise asyncio.CancelledError("自动化执行已取消")
        runner = run_task_with_scripts
        workflow_kwargs = {}
        from .workflow_sentinels import workflow_graph

        if task is not None and (
            task.get("task_type") == "workflow"
            or workflow_graph(task.get("definition")) is not None
        ):
            from .workflow_runner import run_workflow_task

            runner = run_workflow_task
            workflow_kwargs["watch_node_id"] = watch_node_id
        result = runner(
            task_id,
            trigger,
            extra_prompt=extra_prompt,
            user_id=user_id,
            run_id=run_id,
            started=started,
            cancel_event=cancel_event,
            **workflow_kwargs,
        )
        if _user_cancel_requested(task_id):
            _finalize_running_task_run_safely(
                task_id,
                run_id=run_id,
                error="用户终止",
                trigger=trigger,
                fallback_user_id=uid,
                stage_failed="user_cancel",
            )
            return {
                **result,
                "status": "failed",
                "storage_status": "failed",
                "error": "用户终止",
                "output_path": None,
                "output_name": None,
            }
        _complete_one_off_task(
            task,
            trigger,
            {**result, "status": result.get("storage_status", result.get("status"))},
        )
        return result
    except asyncio.CancelledError as exc:
        user_cancelled = _user_cancel_requested(task_id)
        error = (
            "用户终止"
            if user_cancelled
            else _summarize_error(f"执行取消: {exc or '任务被取消'}")
        )
        if run_id is not None:
            _finalize_running_task_run_safely(
                task_id,
                run_id=run_id,
                error=error,
                trigger=trigger,
                fallback_user_id=uid,
                stage_failed="user_cancel" if user_cancelled else "runner",
            )
        else:
            run_id = _finalize_run_safely(
                None,
                task_id=task_id,
                user_id=uid,
                status="failed",
                trigger=trigger,
                started_at=started_at,
                finished_at=_now_text(),
                output_path=None,
                output_name=None,
                error=error,
                task_name=task_name,
                track="unified",
                stage_failed="runner",
            )
        result = {
            "skipped": False,
            "run_id": run_id,
            "status": "failed",
            "output_name": None,
            "output_path": None,
            "error": error,
        }
        if task is not None:
            try:
                from .scripts_runner import load_task_package, notify_enabled

                if notify_enabled(task, load_task_package(task_id)):
                    _notify_run_result(task, "failed", run_id, None, None, error)
            except Exception:
                logger.exception(
                    "notify cancelled unified run failed task_id=%s", task_id
                )
        if not user_cancelled:
            _complete_one_off_task(task, trigger, result)
        return result
    except Exception as exc:  # noqa: BLE001 - preserve the legacy failure boundary
        user_cancelled = _user_cancel_requested(task_id)
        error = "用户终止" if user_cancelled else _summarize_error(f"执行异常: {exc}")
        run_id = _finalize_run_safely(
            run_id,
            task_id=task_id,
            user_id=uid,
            status="failed",
            trigger=trigger,
            started_at=started_at,
            finished_at=_now_text(),
            output_path=None,
            output_name=None,
            error=error,
            task_name=task_name,
            track="unified",
            stage_failed="runner",
        )
        if task is not None:
            try:
                from .scripts_runner import load_task_package, notify_enabled

                if notify_enabled(task, load_task_package(task_id)):
                    _notify_run_result(task, "failed", run_id, None, None, error)
            except Exception:
                logger.exception(
                    "notify unified run failure failed task_id=%s", task_id
                )
        result = {
            "skipped": False,
            "run_id": run_id,
            "status": "failed",
            "output_name": None,
            "output_path": None,
            "error": error,
        }
        if not user_cancelled:
            _complete_one_off_task(task, trigger, result)
        return result
    finally:
        stop_heartbeat.set()
        heartbeat_thread.join(timeout=1)
        release_task(task_id)


def run_automation_task(
    task_id: int,
    trigger: str = "schedule",
    extra_prompt: str | None = None,
    user_id: int | None = None,
    cancel_event: threading.Event | None = None,
    watch_node_id: str | None = None,
) -> dict:
    """执行一条任务；有/无 task.json 均走统一管线。"""
    from .service_role import require_execution
    require_execution()
    return _run_automation_task_unified(
        task_id, trigger, extra_prompt, user_id, cancel_event, watch_node_id
    )


async def run_automation_task_async(
    task_id: int,
    trigger: str,
    extra_prompt: str | None = None,
    user_id: int | None = None,
    watch_node_id: str | None = None,
) -> dict:
    """在线程中运行自动化，并把协程取消转换为 runtime 协作取消信号。"""
    cancel_event = threading.Event()
    worker = asyncio.create_task(
        asyncio.to_thread(
            run_automation_task,
            task_id,
            trigger,
            extra_prompt,
            user_id,
            cancel_event,
            **({"watch_node_id": watch_node_id} if watch_node_id is not None else {}),
        ),
        name=f"automation-worker-{trigger}-{task_id}",
    )
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        cancel_event.set()
        done, _ = await asyncio.wait({worker}, timeout=2.0)
        if not done:
            logger.warning(
                "automation worker still stopping task_id=%s trigger=%s",
                task_id,
                trigger,
            )
            worker.add_done_callback(
                lambda task: task.exception() if not task.cancelled() else None
            )
        raise


async def execute_task(
    task_id: int,
    trigger: str,
    user_id: int,
    extra_prompt: str | None = None,
) -> int:
    """调度 / 手动 run / confirm-rerun 共用执行入口。返回 run_id；跳过时返回 0。"""
    result = await run_automation_task_async(task_id, trigger, extra_prompt, user_id)
    if result.get("skipped"):
        return 0
    return int(result["run_id"])


def schedule_execute_task(
    task_id: int,
    trigger: str,
    user_id: int,
    extra_prompt: str | None = None,
) -> None:
    """异步启动 execute_task。失败只记 run.failed，不向外抛。"""

    async def _job():
        try:
            await execute_task(task_id, trigger, user_id, extra_prompt)
        except Exception:
            logger.exception(
                "confirm-rerun execute_task failed task_id=%s trigger=%s",
                task_id,
                trigger,
            )

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        threading.Thread(target=lambda: asyncio.run(_job()), daemon=True).start()
        return
    from .background_tasks import spawn_background_task

    spawn_background_task(_job(), name=f"automation-{trigger}-{task_id}")


def generate_task_prompt(
    name: str,
    description: str = "",
    task_type: str | None = None,
    symbols: list[str] | None = None,
    user_id: int | None = None,
    request_id: str | None = None,
) -> str:
    """调 creator 生成自由任务 prompt；失败则本地建议模板降级。不落库。"""
    from .automation import render_task_prompt

    kind = task_type or "W6_SCHEDULED_REPORT"
    symbols = symbols or []
    symbols_text = "、".join(symbols) if symbols else "（未指定标的）"
    ask = (
        "请生成清晰、可执行的自动化任务提示词。"
        "建议简洁说明目标、标的、参数和完成判据，但不要求固定标题或长度。"
        "聚焦事件、对象、阈值、频率、通知和完成条件。\n\n"
        f"名称：{name}\n"
        f"说明：{description or '（无）'}\n"
        f"类型：{kind}\n"
        f"标的：{symbols_text}\n"
    )
    result = invoke_agent(ask, role="creator", user_id=user_id)
    answer = (result.get("answer") or "").strip() if result.get("ok") else ""
    if result.get("ok") and answer:
        try:
            from .automation_creator import generate_charge_ref

            charge_llm_result(
                user_id,
                result,
                ask,
                ref_id=generate_charge_ref(
                    user_id,
                    request_id=request_id,
                    name=name,
                    description=description,
                    task_type=kind,
                    symbols=symbols,
                ),
            )
        except InsufficientPointsError:
            logger.warning("legacy generate pending charge user_id=%s", user_id)
        except Exception:
            logger.exception("charge legacy generate points failed user_id=%s", user_id)
    if answer:
        return answer
    return render_task_prompt(kind, name=name, description=description, symbols=symbols)


def last_schedule_started_at(task_id: int) -> str | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT started_at FROM automation_run "
            "WHERE task_id = ? AND trigger = 'schedule' "
            "ORDER BY id DESC LIMIT 1",
            (task_id,),
        ).fetchone()
    if row is None:
        return None
    return row["started_at"]


def collect_due_tasks(now: datetime | None = None) -> list[dict]:
    """扫描 enabled=1 任务，返回本拍应触发的 {id, user_id}。"""
    from .scheduler import _plan_type, next_run_for

    now = now or _now_local()
    due: list[dict] = []
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT t.*, "
            "  (SELECT started_at FROM automation_run sr "
            "    WHERE sr.task_id = t.id AND sr.`trigger` = 'schedule' "
            "    ORDER BY sr.id DESC LIMIT 1) AS last_schedule_started_at, "
            "  (SELECT started_at FROM automation_run tr "
            "    WHERE tr.task_id = t.id "
            f"      AND tr.status IN ({_DUE_TERMINAL_STATUSES_SQL}) "
            "    ORDER BY tr.id DESC LIMIT 1) AS last_terminal_started_at, "
            "  (SELECT status FROM automation_run tr "
            "    WHERE tr.task_id = t.id "
            f"      AND tr.status IN ({_DUE_TERMINAL_STATUSES_SQL}) "
            "    ORDER BY tr.id DESC LIMIT 1) AS last_terminal_status "
            "FROM automation_task t "
            "WHERE t.enabled = 1 AND IFNULL(t.status, 'active') = 'active'"
        ).fetchall()
    for row in rows:
        try:
            from .workflow_sentinels import workflow_graph

            graph = workflow_graph(dict(row).get("definition"))
            from .workflow_runner import has_data_branch

            if (
                graph
                and not has_data_branch(graph)
                and any(node.get("type") == "watch" for node in graph.get("nodes", []))
            ):
                continue
            task_id = int(row["id"])
            last_key = (
                "last_terminal_started_at"
                if _plan_type(row) == "once"
                else "last_schedule_started_at"
            )
            last = row[last_key] if last_key in row.keys() else None  # noqa: SIM118 - sqlite Row membership requires keys()
            last_status = (
                row["last_terminal_status"]
                if _plan_type(row) == "once" and "last_terminal_status" in row.keys()  # noqa: SIM118 - sqlite Row membership requires keys()
                else None
            )
            nxt = next_run_for(row, last, now=now, last_run_status=last_status)
            if nxt is not None and now >= nxt:
                item = {"id": task_id, "user_id": int(row["user_id"] or 0)}
                if "bot_id" in row.keys() and row["bot_id"] is not None:  # noqa: SIM118 - sqlite Row membership requires keys()
                    item["bot_id"] = int(row["bot_id"])
                due.append(item)
        except Exception:  # noqa: S112, BLE001 - legacy scheduler skips malformed task rows
            continue
    due_ids = {int(item["id"]) for item in due}
    for item in _pending_schedule_requeues():
        if int(item["id"]) not in due_ids:
            due.append(item)
            due_ids.add(int(item["id"]))
    return due


def _pending_schedule_requeues() -> list[dict]:
    """Tasks whose interrupted schedule slot is waiting for its one retry."""
    from .db import table_columns

    try:
        with get_conn() as conn:
            if "schedule_requeue_pending" not in table_columns(conn, "automation_task"):
                return []
            columns = table_columns(conn, "automation_task")
            bot_sql = ", bot_id" if "bot_id" in columns else ""
            rows = conn.execute(
                f"SELECT id, user_id{bot_sql} FROM automation_task "
                "WHERE enabled = 1 AND IFNULL(status, 'active') = 'active' "
                "AND schedule_requeue_pending = 1"
            ).fetchall()
    except Exception:
        logger.warning("pending schedule requeue scan skipped", exc_info=True)
        return []
    items: list[dict] = []
    for row in rows:
        item = {
            "id": int(row["id"]),
            "user_id": int(row["user_id"] or 0),
            "schedule_requeue": True,
        }
        if "bot_id" in row.keys() and row["bot_id"] is not None:  # noqa: SIM118 - sqlite Row membership requires keys()
            item["bot_id"] = int(row["bot_id"])
        items.append(item)
    return items


def collect_due_task_ids(now: datetime | None = None) -> list[int]:
    """扫描 enabled=1 任务，JOIN 最近 schedule run，返回本拍应触发的 task_id。"""
    return [int(item["id"]) for item in collect_due_tasks(now)]
