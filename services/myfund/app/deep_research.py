# -*- coding: utf-8 -*-
"""旧「深度分析」路径：拆解 → 并行子研究 → 主代理汇总 → 数字自洽校验。

从 agent_orchestrator 提取的独立模块，agent_orchestrator 通过 re-export 保持
外部接口不变。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sys
import threading
import time
import weakref
from collections.abc import Mapping
from typing import Any

from .agent_harness import (
    AgentExecutionMode,
    AgentRunIdentity,
    AgentSurface,
    bind_agent_run_context,
    build_subagent_run,
    correlated_event_callback,
    read_agent_run_context,
    subagent_runs_from_events,
)
from .agent_prompt_templates import build_analysis_subagent_prompt
from .agent_runtime import (
    AgentEvent,
    AgentResult,
    EventCallback,
    _add_usage,
    _emit,
    _empty_usage,
    ensure_child_execution_registry,
    run_agent,
)
from .llm import chat_completion
from .orchestration_core import (
    child_complete_events_enabled,
    summarize_child_card_events,
)
from .orchestration_core import (
    collect_numeric_tokens as _collect_numbers,
)
from .orchestration_shared import (
    _assess_child_result,
    _child_material_contract,
    _context_phase_timeout,
    _emit_child_complete_card,
    _emit_child_started_card,
    _extract_json_object,
    _public_label,
    _public_text,
    _strip_fence,
    _summarize_backend,
    _with_specialist_terminal_counts,
)
from .subagent_dispatch import (
    bind_subagent_dispatch_state,
    subagent_dispatch_snapshot,
)

logger = logging.getLogger(f"{__package__}.agent_orchestrator")

_ORIGINAL_CHAT_COMPLETION = chat_completion
_ORIGINAL_RUN_AGENT = run_agent


def _compat_callable(name: str, current: Any, original: Any) -> Any:
    """Honor patches on either the implementation or legacy façade module."""
    facade = sys.modules.get(f"{__package__}.agent_orchestrator")
    candidate = getattr(facade, name, original) if facade is not None else original
    return candidate if candidate is not original else current

# ---------------------------------------------------------------------------
# Constants – deep-research path
# ---------------------------------------------------------------------------

DEEP_INTENT_RE = re.compile(r"全面分析|深度分析|完整分析报告|详细分析")
ASSET_RE = re.compile(
    r"股票|个股|基金|港股|美股|A股|a股|沪深|ETF|etf|"
    r"(?<![0-9])[0-9]{5,6}(?![0-9])|"
    r"\b[A-Za-z]{1,5}\b"
)

DEFAULT_SUBTASKS: list[dict[str, str]] = [
    {"topic": "公告", "tools_hint": "announcements / news / corporate_events"},
    {"topic": "研报", "tools_hint": "research / web_quote"},
    {"topic": "资金", "tools_hint": "moneyflow / flow_trade / quote_*_realtime"},
]

DECOMPOSE_SYSTEM = (
    "把用户的深度分析请求拆成 2-4 个并行研究子任务"
    "（如公告事件、研报观点、资金动向、一致预期），"
    "每项一句话研究目标，严格 JSON "
    '[{"topic":"..","tools_hint":".."}]'
)

JUDGE_SYSTEM = (
    "任务：核对终稿中引用的数字是否内部自洽"
    "（同一指标前后矛盾、明显数量级错误；仅依据给定终稿与关键数字）。"
    "要求：1) 只输出一行 JSON，不要 markdown 围栏、不要解释性前后文；"
    '2) 格式固定为 {"hit": true/false, "reason": "..."};'
    "3) hit 必须是布尔，true 表示数字自洽可接受，false 表示发现矛盾；"
    "4) reason 用中文简述依据；5) 禁止编造终稿或关键数字列表中没有的数字。"
)

RESEARCH_CONTEXT_LIMIT = 20_000
SUB_MAX_ITER = 6
_DEEP_SUB_SEMS: dict[int, asyncio.Semaphore] = {}
_DEEP_SUB_LOOP_REFS: dict[
    int, weakref.ReferenceType[asyncio.AbstractEventLoop]
] = {}
_DEEP_SUB_SEMS_LOCK = threading.Lock()

_JSON_ARRAY_RE = re.compile(r"\[.*\]", re.DOTALL)
_JSON_OBJECT_RE = re.compile(r"\{.*\}", re.DOTALL)


# ---------------------------------------------------------------------------
# Deep-research–specific functions
# ---------------------------------------------------------------------------


def _deep_sub_sem() -> asyncio.Semaphore:
    """Return a shared concurrency gate scoped to the current event loop."""
    loop = asyncio.get_running_loop()
    key = id(loop)
    with _DEEP_SUB_SEMS_LOCK:
        for stale_key, loop_ref in list(_DEEP_SUB_LOOP_REFS.items()):
            cached_loop = loop_ref()
            if cached_loop is None or cached_loop.is_closed():
                _DEEP_SUB_LOOP_REFS.pop(stale_key, None)
                _DEEP_SUB_SEMS.pop(stale_key, None)
        sem = _DEEP_SUB_SEMS.get(key)
        loop_ref = _DEEP_SUB_LOOP_REFS.get(key)
        if sem is None or loop_ref is None or loop_ref() is not loop:
            sem = asyncio.Semaphore(2)
            _DEEP_SUB_SEMS[key] = sem
            _DEEP_SUB_LOOP_REFS[key] = weakref.ref(loop)
        return sem


def should_deep_research(prompt: str) -> bool:
    """命中深度分析意图且含股票/基金/港股/美股等标的词。"""
    text = prompt or ""
    return bool(DEEP_INTENT_RE.search(text) and ASSET_RE.search(text))


def parse_subtasks_json(text: str) -> list[dict[str, str]]:
    """解析拆解 JSON；不足 2 项或非法则返回空列表（由调用方退化默认任务）。"""
    raw = _strip_fence(text)
    if not raw:
        return []
    data: Any
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        match = _JSON_ARRAY_RE.search(raw)
        if not match:
            return []
        try:
            data = json.loads(match.group(0))
        except (TypeError, ValueError):
            return []
    if not isinstance(data, list):
        return []
    out: list[dict[str, str]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        topic = str(item.get("topic") or "").strip()
        if not topic:
            continue
        hint = str(item.get("tools_hint") or item.get("tools") or "").strip()
        out.append({"topic": topic[:40], "tools_hint": hint})
        if len(out) >= 4:
            break
    return out if len(out) >= 2 else []


def parse_judge_json(text: str) -> dict[str, Any]:
    """解析 {"hit","reason"}；失败视为 hit=true（不误伤终稿）。"""
    raw = _strip_fence(text)
    data: Any = None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        match = _JSON_OBJECT_RE.search(raw)
        if match:
            try:
                data = json.loads(match.group(0))
            except (TypeError, ValueError):
                data = None
    if not isinstance(data, dict):
        return {"hit": True, "reason": "校验跳过"}
    hit = data.get("hit")
    if isinstance(hit, str):
        hit = hit.strip().lower() in {"1", "true", "yes"}
    reason = str(data.get("reason") or "").strip() or "未给出原因"
    return {"hit": bool(hit), "reason": reason[:300]}


def _research_prompt(user_prompt: str, task: dict[str, str]) -> str:
    topic = task.get("topic") or "分项"
    hint = task.get("tools_hint") or ""
    legacy_prompt = (
        f"研究目标：{topic}。围绕该分项收集内部数据源事实并写出简报。\n"
        f"工具提示：{hint}\n"
        f"用户原请求：{user_prompt}\n"
        "只覆盖本分项目标，不要写总报告，不要提问或提案。"
    )
    return build_analysis_subagent_prompt(
        variables={
            "background": f"主代理正在处理以下用户请求：\n{user_prompt}",
            "objective": f"围绕“{topic}”收集内部数据源事实并形成可复用分项简报。",
            "non_goals": "不写总报告，不代替主代理作最终综合，不创建任务或向用户提问。",
            "data_sources": (
                f"| 内部金融数据源 | 核验“{topic}”相关事实 | "
                "以端点返回的 as_of / 更新时间为准 |"
            ),
            "tool_allowlist": (
                "以运行时实际挂载的只读工具为准。优先工具提示："
                f"{hint or '按研究目标选择内部数据工具'}。"
            ),
            "endpoint_notes": "不得把工具提示当成授权；端点为空或失败时记录失败原因并换用获准来源。",
            "scope": f"仅分析“{topic}”以及它对用户原请求的直接影响。",
            "prohibited": "禁止写总报告、编造数据、请求写操作、提问、提案或二次派发。",
            "timeliness": "对价格、资金和事件数据写明 as_of；无法确认最新状态时显式标注。",
            "trust_baseline": "内部结构化数据优先；事实、推断和缺口必须分开表达。",
            "checkpoints": [
                "确认分项目标与用户问题的对应关系。",
                "调用获准工具并记录关键数据的时间口径。",
                "交叉检查数字、主体和日期是否一致。",
                "把未覆盖内容写成证据缺口后收尾。",
            ],
            "report_structure": "中文 Markdown 分项简报：结论、关键证据、时效与缺口。",
            "completion_criteria": "分项目标已有可核验结论，关键数据含时间口径，缺口已如实披露。",
            "exception_handling": "数据为空或工具不可用时换用获准来源；仍失败则报告原因和最小补证建议。",
            "token_budget": "由父代理共享预算控制；证据足够后立即停止。",
            "deadline": "由父代理运行时硬截止控制。",
            "priority": "先覆盖目标，再补充背景；结论和证据优先于过程描述。",
            "api_call_limit": f"最多 {SUB_MAX_ITER} 个 Agent 循环内按需调用。",
            "max_rounds": SUB_MAX_ITER,
            "artifact_budget": "由父代理共享输出预算控制",
            "acknowledgement": "直接执行；最终回执给出完整分项简报与未解决缺口。",
        },
        legacy_prompt=legacy_prompt,
        fixed_contract=(
            "只覆盖本分项目标，不写总报告，不提问或提案；"
            "最终用中文返回完整分项简报。"
        ),
    )


def _build_research_block(pairs: list[tuple[str, AgentResult]]) -> str:
    parts = [
        (
            "子研究结果（以下为并行子代理的分项调研，请综合后按投资顾问结构回答用户原问题；"
            "数字以内部数据源为准，不要编造）："
        )
    ]
    for topic, result in pairs:
        if result.error and not result.answer:
            body = f"（子研究失败）{result.error}"
        else:
            body = (result.answer or "（无产出）").strip()
        parts.append(f"\n## {topic}\n{body}")
    text = "\n".join(parts)
    if len(text) > RESEARCH_CONTEXT_LIMIT:
        text = text[:RESEARCH_CONTEXT_LIMIT] + "\n…[已截断]"
    return text


def _prefixed_label(original: str | None, prefix: str) -> str:
    raw = (original or "").strip()
    if raw.startswith("子研究:"):
        return raw
    return prefix


def _forward_event(
    ev: AgentEvent,
    *,
    prefix: str,
    events: list[AgentEvent],
    on_event: EventCallback | None,
) -> None:
    labeled = AgentEvent(
        kind=ev.kind,
        text=ev.text,
        icon=ev.icon,
        label=_prefixed_label(ev.label, prefix),
        items=ev.items,
        index=ev.index,
        total=ev.total,
        ts=ev.ts,
        duration_ms=ev.duration_ms,
        metadata=ev.metadata,
        status=ev.status,
    )
    events.append(labeled)
    if on_event is None:
        return
    try:
        on_event(labeled)
    except Exception:
        logger.exception("deep_research on_event failed prefix=%s", prefix)


async def _decompose_subtasks(
    user_prompt: str,
    usage: dict[str, int],
    context: dict | None = None,
) -> list[dict[str, str]]:
    try:
        completion = _compat_callable(
            "chat_completion", chat_completion, _ORIGINAL_CHAT_COMPLETION
        )
        request = completion(
            "flash",
            [
                {"role": "system", "content": DECOMPOSE_SYSTEM},
                {"role": "user", "content": user_prompt},
            ],
            stream=False,
            tools=None,
            max_tokens=1024,
        )
        timeout = _context_phase_timeout(
            context,
            deadline_keys=("_hard_deadline_monotonic",),
        )
        resp = (
            await request
            if timeout is None
            else await asyncio.wait_for(request, timeout)
        )
        if isinstance(resp, dict):
            _add_usage(usage, resp.get("usage"))
            content = str(resp.get("content") or "")
        else:
            content = ""
        parsed = parse_subtasks_json(content)
        if parsed:
            return parsed
    except Exception as exc:
        logger.warning("deep_research decompose failed: %s", exc)
    return [dict(item) for item in DEFAULT_SUBTASKS]


async def _judge_answer(
    answer: str,
    numbers: list[str],
    usage: dict[str, int],
    context: dict | None = None,
) -> dict[str, Any]:
    blob = f"终稿：\n{answer}\n\n关键数字：\n" + (
        "\n".join(numbers) if numbers else "（无）"
    )
    try:
        completion = _compat_callable(
            "chat_completion", chat_completion, _ORIGINAL_CHAT_COMPLETION
        )
        request = completion(
            "flash",
            [
                {"role": "system", "content": JUDGE_SYSTEM},
                {"role": "user", "content": blob},
            ],
            stream=False,
            tools=None,
            max_tokens=512,
        )
        timeout = _context_phase_timeout(
            context,
            deadline_keys=("_hard_deadline_monotonic",),
        )
        resp = (
            await request
            if timeout is None
            else await asyncio.wait_for(request, timeout)
        )
        if isinstance(resp, dict):
            _add_usage(usage, resp.get("usage"))
            content = str(resp.get("content") or "")
        else:
            content = ""
        return parse_judge_json(content)
    except Exception as exc:
        logger.warning("deep_research judge failed: %s", exc)
        return {"hit": True, "reason": "校验跳过"}


_ORIGINAL_DECOMPOSE_SUBTASKS = _decompose_subtasks
_ORIGINAL_JUDGE_ANSWER = _judge_answer


async def run_deep_research(
    backend_key: str,
    user_prompt: str,
    *,
    history: list[dict] | None = None,
    context: dict | None = None,
    role: str = "invest",
    persona: str | None = None,
    symbols: list[str] | None = None,
    max_iter: int | None = None,
    on_event: EventCallback | None = None,
) -> AgentResult:
    """拆解 → gather 子研究 → 主代理汇总 → flash judge。"""
    ctx: dict[str, Any] = context if isinstance(context, dict) else {}
    if read_agent_run_context(ctx) is None:
        bind_agent_run_context(
            ctx,
            AgentRunIdentity.create(
                run_id=ctx.get("run_id"),
                parent_run_id=ctx.get("parent_run_id"),
                surface=AgentSurface.CHAT,
                mode=AgentExecutionMode.DEEP_RESEARCH,
                role=role or "invest",
                backend=backend_key,
            ),
        )
    ctx["_child_complete_events_enabled"] = True
    ensure_child_execution_registry(ctx)
    context = ctx
    events: list[AgentEvent] = []
    usage = _empty_usage()
    tool_names: list[str] = []
    bind_subagent_dispatch_state(ctx, usage_target=usage)
    agent_runner = _compat_callable("run_agent", run_agent, _ORIGINAL_RUN_AGENT)

    _emit(
        events,
        "thinking",
        "正在把深度分析请求拆成并行子任务",
        label="拆解",
        on_event=on_event,
    )
    decompose = _compat_callable(
        "_decompose_subtasks",
        _decompose_subtasks,
        _ORIGINAL_DECOMPOSE_SUBTASKS,
    )
    subtasks = await decompose(user_prompt, usage, context)
    topics = "、".join(t["topic"] for t in subtasks)
    _emit(
        events,
        "thinking",
        f"已拆成 {len(subtasks)} 项：{topics}",
        label="拆解",
        on_event=on_event,
    )

    async def _one(task: dict[str, str]) -> tuple[str, AgentResult]:
        topic = task["topic"]
        prefix = f"子研究:{topic}"
        child_started = time.monotonic()
        objective_summary = _public_text(
            task.get("objective") or f"完成「{topic}」分项研究"
        )
        card_key: str | None = None
        start_ts: int | None = None
        if child_complete_events_enabled(context):
            card_key, start_ts = _emit_child_started_card(
                topic=topic,
                objective_summary=objective_summary,
                events=events,
                on_event=on_event,
            )

        def _on_sub(ev: AgentEvent) -> None:
            _forward_event(ev, prefix=prefix, events=events, on_event=on_event)

        child_context = dict(ctx)
        child_context.pop("_agent_task", None)
        child_context.pop("_agent_thread", None)
        child_record = build_subagent_run(
            parent=read_agent_run_context(ctx),
            child_key=card_key or topic,
            surface=AgentSurface.CHAT,
            objective=objective_summary,
            status="running",
            role="executor",
            backend="flash",
        )
        parent_identity = read_agent_run_context(ctx) or {}
        child_identity = AgentRunIdentity.create(
            run_id=child_record["run_id"],
            trace_id=child_record["trace_id"],
            parent_run_id=parent_identity.get("run_id"),
            session_id=parent_identity.get("session_id"),
            surface=AgentSurface.CHAT,
            mode=AgentExecutionMode.SINGLE,
            role="executor",
            backend="flash",
        )
        bind_agent_run_context(child_context, child_identity)
        try:
            async with _deep_sub_sem():
                result = await agent_runner(
                    "flash",
                    _research_prompt(user_prompt, task),
                    role="executor",
                    persona=None,
                    symbols=symbols,
                    max_iter=SUB_MAX_ITER,
                    history=None,
                    context=child_context,
                    on_event=correlated_event_callback(child_identity, _on_sub),
                )
                result.trace_id = child_identity.trace_id
        except BaseException as exc:
            if child_complete_events_enabled(context):
                _emit_child_complete_card(
                    topic=topic,
                    result=None,
                    elapsed_ms=int((time.monotonic() - child_started) * 1000),
                    events=events,
                    on_event=on_event,
                    error=exc,
                    objective_summary=objective_summary,
                    card_key=card_key,
                    start_ts=start_ts,
                )
            raise
        if child_complete_events_enabled(context):
            _emit_child_complete_card(
                topic=topic,
                result=result,
                elapsed_ms=int((time.monotonic() - child_started) * 1000),
                events=events,
                on_event=on_event,
                objective_summary=objective_summary,
                card_key=card_key,
                start_ts=start_ts,
            )
        return topic, result

    gathered = await asyncio.gather(
        *[_one(task) for task in subtasks],
        return_exceptions=True,
    )
    pairs: list[tuple[str, AgentResult]] = []
    for task, item in zip(subtasks, gathered):
        if isinstance(item, BaseException):
            logger.warning("deep_research subtask %s failed: %s", task["topic"], item)
            failed = AgentResult(
                answer="", error=str(item)[:300], finish_reason="error"
            )
            pairs.append((task["topic"], failed))
            _emit(
                events,
                "thinking",
                f"子研究失败：{failed.error}",
                label=f"子研究:{task['topic']}",
                on_event=on_event,
            )
            continue
        topic, result = item
        pairs.append((topic, result))
        _add_usage(usage, result.usage)
        tool_names.extend(result.tool_calls)

    research_block = _build_research_block(pairs)
    _emit(
        events,
        "thinking",
        "正在汇总各子研究结果",
        label="汇总",
        on_event=on_event,
    )

    def _on_main(ev: AgentEvent) -> None:
        events.append(ev)
        if on_event is None:
            return
        try:
            on_event(ev)
        except Exception:
            logger.exception("deep_research summarize on_event failed")

    main = await agent_runner(
        _summarize_backend(backend_key),
        user_prompt,
        role=role or "invest",
        persona=persona,
        symbols=symbols,
        history=history,
        context=context,
        max_iter=max(1, int(max_iter)) if max_iter is not None else 12,
        system_extra=research_block,
        on_event=_on_main,
    )
    _add_usage(usage, main.usage)
    tool_names.extend(main.tool_calls)

    answer = main.answer or ""
    if main.error and not answer:
        child_events = [event.as_dict() for event in events]
        child_progress = summarize_child_card_events(child_events)
        specialist_dispatch = subagent_dispatch_snapshot(ctx)
        generic_runs = subagent_runs_from_events(
            child_events,
            parent=read_agent_run_context(ctx),
            surface=AgentSurface.CHAT,
            role="executor",
            backend="flash",
        )
        specialist_runs = list(specialist_dispatch.get("subagent_runs") or [])
        ctx["_orchestration_summary"] = {
            "effective_mode": "deep_research",
            "requested_mode": "deep_research",
            **child_progress,
            "child_total": int(child_progress.get("child_total") or 0)
            + len(specialist_runs),
            "child_terminal_counts": _with_specialist_terminal_counts(
                child_progress.get("child_terminal_counts"), specialist_dispatch
            ),
            "subagent_runs": [*generic_runs, *specialist_runs],
            "specialist_dispatch": specialist_dispatch,
            "partial": True,
            "usage": dict(usage),
            "finalization_method": "parent_failed",
        }
        return AgentResult(
            answer="",
            events=events,
            usage=usage,
            tool_calls=tool_names,
            finish_reason=main.finish_reason or "error",
            error=main.error,
        )

    number_texts = [answer, *(r.answer or "" for _, r in pairs)]
    numbers = _collect_numbers(*number_texts)
    _emit(
        events,
        "thinking",
        "正在校验终稿数字是否自洽",
        label="校验",
        on_event=on_event,
    )
    judge = _compat_callable("_judge_answer", _judge_answer, _ORIGINAL_JUDGE_ANSWER)
    verdict = await judge(answer, numbers, usage, context)
    reason = str(verdict.get("reason") or "").strip()
    if not verdict.get("hit"):
        hint = f"数据校验提示：{reason or '发现不一致'}"
        if hint not in answer:
            answer = f"{answer.rstrip()}\n\n{hint}"
        _emit(events, "thinking", hint, label="校验", on_event=on_event)
    else:
        _emit(
            events,
            "thinking",
            reason or "数字自洽",
            label="校验",
            on_event=on_event,
        )

    child_events = [event.as_dict() for event in events]
    child_progress = summarize_child_card_events(child_events)
    subagent_runs = subagent_runs_from_events(
        child_events,
        parent=read_agent_run_context(ctx),
        surface=AgentSurface.CHAT,
        role="executor",
        backend="flash",
    )
    specialist_dispatch = subagent_dispatch_snapshot(ctx)
    specialist_runs = list(specialist_dispatch.get("subagent_runs") or [])
    all_subagent_runs = [*subagent_runs, *specialist_runs]
    ctx["_orchestration_summary"] = {
        "effective_mode": "deep_research",
        "requested_mode": "deep_research",
        **child_progress,
        "child_total": int(child_progress.get("child_total") or 0)
        + len(specialist_runs),
        "child_terminal_counts": _with_specialist_terminal_counts(
            child_progress.get("child_terminal_counts"), specialist_dispatch
        ),
        "subagent_runs": all_subagent_runs,
        "specialist_dispatch": specialist_dispatch,
        "partial": any(
            item.get("status") != "completed" for item in all_subagent_runs
        ),
        "usage": dict(usage),
        "finalization_method": "parent_harness",
    }

    return AgentResult(
        answer=answer,
        events=events,
        usage=usage,
        tool_calls=list(
            dict.fromkeys([*tool_names, *(specialist_dispatch.get("tool_calls") or [])])
        ),
        finish_reason=main.finish_reason or "stop",
        error=None,
    )
