# -*- coding: utf-8 -*-
"""深度分析编排：拆解 → flash 子代理并行研究 → pro 汇总 → flash 校验。

并发模型：同一事件循环内 asyncio.gather 多个 run_agent。llm.chat_completion
按 event loop 缓存 httpx.AsyncClient（同 loop 复用、跨 loop 不共享）。
不要在子代理之间调用 close_http_client（那是 run_agent_sync 在 asyncio.run
结束后清理「当前 loop」的 client）。

子代理角色选用 executor：跳过输入门禁、禁止 ask_user/proposal，且仍挂载
fin-data 工具（不在 NO_TOOLS_ROLES）。比 invest 更稳，避免任务构建者段干扰。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any

from .agent_runtime import (
    AgentEvent,
    AgentResult,
    EventCallback,
    _add_usage,
    _emit,
    _empty_usage,
    run_agent,
)
from .llm import chat_completion
from .orchestration_core import (
    build_child_complete_event,
    child_complete_events_enabled,
    extract_key_findings,
)
from .orchestration_core import (
    collect_numeric_tokens as _collect_numbers,
)

logger = logging.getLogger(__name__)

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
_DEEP_SUB_SEM: asyncio.Semaphore | None = None


def _deep_sub_sem() -> asyncio.Semaphore:
    global _DEEP_SUB_SEM
    if _DEEP_SUB_SEM is None:
        _DEEP_SUB_SEM = asyncio.Semaphore(2)
    return _DEEP_SUB_SEM


_JSON_ARRAY_RE = re.compile(r"\[.*\]", re.DOTALL)
_JSON_OBJECT_RE = re.compile(r"\{.*\}", re.DOTALL)


def should_deep_research(prompt: str) -> bool:
    """命中深度分析意图且含股票/基金/港股/美股等标的词。"""
    text = prompt or ""
    return bool(DEEP_INTENT_RE.search(text) and ASSET_RE.search(text))


def _strip_fence(raw: str) -> str:
    text = (raw or "").strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, re.IGNORECASE)
    return fence.group(1).strip() if fence else text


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


def _summarize_backend(backend_key: str) -> str:
    key = (backend_key or "").strip().lower()
    if key in {"pro", "vision"}:
        return key
    return "pro"


def _research_prompt(user_prompt: str, task: dict[str, str]) -> str:
    topic = task.get("topic") or "分项"
    hint = task.get("tools_hint") or ""
    return (
        f"研究目标：{topic}。围绕该分项收集内部数据源事实并写出简报。\n"
        f"工具提示：{hint}\n"
        f"用户原请求：{user_prompt}\n"
        "只覆盖本分项目标，不要写总报告，不要提问或提案。"
    )


def _build_research_block(pairs: list[tuple[str, AgentResult]]) -> str:
    parts = [
        "子研究结果（以下为并行子代理的分项调研，请综合后按投资顾问结构回答用户原问题；"
        "数字以内部数据源为准，不要编造）："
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
    )
    events.append(labeled)
    if on_event is None:
        return
    try:
        on_event(labeled)
    except Exception:
        logger.exception("deep_research on_event failed prefix=%s", prefix)


def _emit_child_complete_card(
    *,
    topic: str,
    result: AgentResult | None,
    elapsed_ms: int,
    events: list[AgentEvent],
    on_event: EventCallback | None,
    error: BaseException | None = None,
) -> None:
    """Emit the M2 card prototype only when its internal feature flag is on."""

    answer = str(result.answer or "") if result is not None else ""
    error_text = str(
        error or (result.error if result is not None else "子研究未返回结果") or ""
    )
    finish_reason = str(result.finish_reason or "") if result is not None else ""
    timed_out = bool(
        isinstance(error, asyncio.TimeoutError)
        or re.search(
            r"timeout|超时|deadline",
            f"{finish_reason} {error_text}",
            re.IGNORECASE,
        )
    )
    status = (
        "timeout"
        if timed_out
        else ("partial" if error_text or not answer else "success")
    )
    findings = extract_key_findings(answer)
    has_numbers = bool(_collect_numbers(*findings))
    if status == "success" and has_numbers and result and result.tool_calls:
        confidence = "high"
    elif answer and (result and result.tool_calls):
        confidence = "medium"
    else:
        confidence = "low"
    evidence_note = (
        f"已使用 {len(result.tool_calls)} 个工具；关键发现优先展示含数字材料。"
        if result and result.tool_calls
        else (error_text[:300] or "未取得可核验工具证据。")
    )
    card = build_child_complete_event(
        child_label=topic,
        objective_summary=f"完成「{topic}」分项研究",
        key_findings=findings,
        confidence=confidence,
        status=status,
        duration_ms=elapsed_ms,
        tool_calls=result.tool_calls if result is not None else [],
        token_usage=result.usage if result is not None else {},
        evidence_note=evidence_note,
    )
    event = AgentEvent(
        kind=card["kind"],
        text=card["objective_summary"],
        label=card["child_label"],
        items=card["key_findings"],
        duration_ms=card["duration_ms"],
        metadata={
            key: value
            for key, value in card.items()
            if key not in {"kind"}
        },
    )
    events.append(event)
    if on_event is None:
        return
    try:
        on_event(event)
    except Exception:
        logger.exception("child_complete on_event failed topic=%s", topic)


def _context_phase_timeout(
    context: dict | None,
    *,
    deadline_keys: tuple[str, ...],
) -> float | None:
    """深度分析辅助调用与工具共用 120s 外层上限及 chat 主墙钟。"""
    if not isinstance(context, dict):
        return None
    try:
        cap = max(0.01, float(context.get("_tool_timeout_sec", 120.0)))
    except (TypeError, ValueError, OverflowError):
        cap = 120.0
    values = [cap]
    now = time.monotonic()
    for key in deadline_keys:
        raw = context.get(key)
        if raw is None:
            continue
        try:
            values.append(max(0.0, float(raw) - now))
        except (TypeError, ValueError, OverflowError):
            continue
    return min(values)


async def _decompose_subtasks(
    user_prompt: str,
    usage: dict[str, int],
    context: dict | None = None,
) -> list[dict[str, str]]:
    try:
        request = chat_completion(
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
        request = chat_completion(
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
    events: list[AgentEvent] = []
    usage = _empty_usage()
    tool_names: list[str] = []

    _emit(
        events,
        "thinking",
        "正在把深度分析请求拆成并行子任务",
        label="拆解",
        on_event=on_event,
    )
    subtasks = await _decompose_subtasks(user_prompt, usage, context)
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

        def _on_sub(ev: AgentEvent) -> None:
            _forward_event(ev, prefix=prefix, events=events, on_event=on_event)

        try:
            async with _deep_sub_sem():
                result = await run_agent(
                    "flash",
                    _research_prompt(user_prompt, task),
                    role="executor",
                    persona=None,
                    symbols=symbols,
                    max_iter=SUB_MAX_ITER,
                    history=None,
                    context=context,
                    on_event=_on_sub,
                )
        except BaseException as exc:
            if child_complete_events_enabled(context):
                _emit_child_complete_card(
                    topic=topic,
                    result=None,
                    elapsed_ms=int((time.monotonic() - child_started) * 1000),
                    events=events,
                    on_event=on_event,
                    error=exc,
                )
            raise
        if child_complete_events_enabled(context):
            _emit_child_complete_card(
                topic=topic,
                result=result,
                elapsed_ms=int((time.monotonic() - child_started) * 1000),
                events=events,
                on_event=on_event,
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
            failed = AgentResult(answer="", error=str(item)[:300], finish_reason="error")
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

    main = await run_agent(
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
    verdict = await _judge_answer(answer, numbers, usage, context)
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

    return AgentResult(
        answer=answer,
        events=events,
        usage=usage,
        tool_calls=tool_names,
        finish_reason=main.finish_reason or "stop",
        error=None,
    )
