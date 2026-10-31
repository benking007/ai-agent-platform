# -*- coding: utf-8 -*-
"""Expert 派发前任务简报：由本 bot LLM 写成结构化交接，而不是转发用户原话。

只在 live destination=expert（含投递到 peer_bot 的同一 ExpertCall 路径）调用。
模型报错仍降级为带本轮标的和真实问题的模板，不阻断派发。
墙钟超时不再回退五段固定模板：用已经生成的正文整理后发出；
完全没有可用文本时，才用带当前标的和用户问题的短简报。
不改 MYBOT_DECISION_ROUTING 语义。
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from .agent_runtime import run_agent
from .db import get_conn, table_columns
from .mybot_history import FOCUS_MAX, FocusSymbol, focus_items_from_texts

logger = logging.getLogger(__name__)

BRIEF_VERSION = "v1"
# 旧默认 12s 包不住一次写简报的模型调用，超时后大量简报掉进固定模板。
DEFAULT_BRIEF_TIMEOUT_SEC = 120.0
_BRIEF_MAX_CHARS = 12_000
_BRIEF_MAX_TOKENS = 4096
_PARTIAL_BRIEF_CHARS = 1_800
_RECENT_TURN_LIMIT = 4
_RECENT_SNIPPET = 240
_BRIEF_MARKERS = ("需求背景", "目标", "需求内容", "实现指引", "交付要求")
_CANNED_FALLBACK_GOAL = "请专家接手完成本轮深度分析，并给出可核验的结论。"
_HANDOFF_HINTS = (
    "分析深度不够",
    "深度不够",
    "派专家",
    "请专家",
    "找专家",
    "交给专家",
    "这该专家",
    "该专家",
    "专家来分析",
    "升级专家",
    "走专家",
)
_CORRECTION_TAIL_RE = re.compile(r"\n*（用户纠偏：.*?）\s*$", re.S)
# 与分流侧港股形态一致。历史包不再提供焦点行；这里只补本轮文本里的 5 位港股。
_HK_CODE_RE = re.compile(
    r"(?<![0-9A-Za-z])((?:hk)?\d{5}(?:\.HK)?)(?![0-9A-Za-z])",
    re.IGNORECASE,
)
_DEFAULT_SYSTEM_EXTRA = (
    "你是用户在 mybot 里创建的一个 bot，只服务当前这条对话。"
    "解释和盯盘，不替用户下单，不承诺收益。"
)


@dataclass(frozen=True)
class DispatchBrief:
    """派发给专家的任务简报 + 审计字段。"""

    text: str
    fallback: bool
    version: str = BRIEF_VERSION
    user_text: str = ""
    exec_text: str = ""
    symbols: tuple[str, ...] = ()
    symbol_labels: tuple[str, ...] = ()
    user_question: str = ""
    analysis_guides: tuple[dict[str, str], ...] = ()
    timed_out: bool = False
    partial: bool = False


@dataclass(frozen=True)
class _BriefFacts:
    codes: tuple[str, ...]
    labels: tuple[str, ...]
    question: str
    guides: tuple[dict[str, str], ...]


def brief_timeout_sec() -> float:
    raw = os.getenv("MYBOT_BRIEF_TIMEOUT_SEC")
    if raw is None or not str(raw).strip():
        return DEFAULT_BRIEF_TIMEOUT_SEC
    try:
        return max(0.05, float(raw))
    except (TypeError, ValueError):
        logger.warning("invalid MYBOT_BRIEF_TIMEOUT_SEC=%r; using default", raw)
        return DEFAULT_BRIEF_TIMEOUT_SEC


def brief_request_meta(brief: DispatchBrief) -> dict[str, object]:
    """写入 expert_call.request_json 的审计旁路，不进用户主会话气泡。

    真正发出的简报正文由 ``create_expert_call`` 以 ``input_text`` 写入同一 JSON，
    供 pill 内只读对话流读取。主会话仍不展示简报全文。
    """

    meta: dict[str, object] = {
        "user_text": brief.user_text,
        "exec_text": brief.exec_text,
        "brief_version": brief.version,
        "brief_fallback": 1 if brief.fallback else 0,
        "symbols": list(brief.symbols),
        "user_question": brief.user_question,
    }
    if brief.symbol_labels:
        meta["symbol_labels"] = list(brief.symbol_labels)
    if brief.analysis_guides:
        meta["analysis_guides"] = [dict(item) for item in brief.analysis_guides]
    if brief.timed_out:
        meta["brief_timeout"] = 1
    if brief.partial:
        meta["brief_partial"] = 1
    return meta


def expert_dispatch_system_extra(base: str, brief: DispatchBrief) -> str:
    """专家 system 里补本轮标的和框架指针，不把指南全文塞进提示词。"""

    extra = (base or "").strip()
    lines: list[str] = []
    shown = "、".join(brief.symbol_labels or brief.symbols)
    if shown:
        lines.append(f"本轮标的：{shown}。只分析这些标的，不要改写到其他证券。")
    for guide in brief.analysis_guides:
        filename = str(guide.get("file") or "").strip()
        tool = str(guide.get("tool") or "").strip()
        guide_type = str(guide.get("guide_type") or "").strip()
        if not filename and not tool:
            continue
        lines.append(
            f"分析框架指针：{filename or guide_type}。"
            f"先调用 {tool or 'load_analysis_guide'} 读取框架后再作答，"
            "不要把框架全文当作已经在上下文里。"
        )
    if not lines:
        return extra
    block = "\n".join(lines)
    return f"{extra}\n{block}" if extra else block


def load_recent_turns(
    *,
    bot_id: int,
    user_id: int,
    before_run_id: int,
    limit: int = _RECENT_TURN_LIMIT,
) -> tuple[str, ...]:
    """同一 bot/用户、本轮之前最近几条，仅取已有 mybot_run 窗口。"""

    cap = max(0, int(limit))
    if cap <= 0:
        return ()
    try:
        with get_conn() as conn:
            cols = table_columns(conn, "mybot_run") or set()
            origin_sql = ", origin" if "origin" in cols else ""
            rows = conn.execute(
                "SELECT id,user_message,answer,status"
                f"{origin_sql} FROM mybot_run "
                "WHERE bot_id = ? AND user_id = ? AND id < ? "
                "AND status IN ('succeeded','partial') "
                "ORDER BY id DESC LIMIT ?",
                (int(bot_id), int(user_id), int(before_run_id), cap),
            ).fetchall()
    except Exception:  # noqa: BLE001 - 近窗失败不得挡派发
        logger.exception(
            "load recent turns failed bot_id=%s run_id=%s", bot_id, before_run_id
        )
        return ()
    from .mybot_wake import wake_origin_stays_local
    from .library_page import split_library_page_marker
    from .mybot_page_context import hydrate_turn_page_context, mark_partial_history

    lines: list[str] = []
    for row in reversed(list(rows or ())):
        origin = ""
        try:
            origin = str(row["origin"] or "")
        except (KeyError, IndexError, TypeError):
            origin = ""
        # 专家简报里的「用户：」只保留真人发过的话。唤醒说明仍在本轮模型提示里。
        user = ""
        if not wake_origin_stays_local(origin):
            user = _clip_snippet(str(row["user_message"] or "").strip())
        if user:
            lines.append(f"用户：{user}")
        answer = str(row["answer"] or "").strip()
        partial = str(row["status"] or "") == "partial"
        # Ordinary briefs keep their single history SELECT. Only a compact
        # partial Page card needs this bounded recovery; the marker cannot
        # select a file (the reader rechecks the run and owned source_ref).
        if partial and split_library_page_marker(answer)[1] is not None:
            page = hydrate_turn_page_context(user_id=user_id, bot_id=bot_id,
                run_id=int(row["id"]), max_chars=1200)
            if page is not None:
                answer = page
        if partial:
            answer = mark_partial_history(answer)
        answer = _clip_snippet(answer)
        if answer:
            lines.append(f"助手：{answer}")
    return tuple(lines)


def fallback_dispatch_brief(
    *,
    user_text: str,
    exec_text: str = "",
    recent_context: Sequence[str] = (),
    persona: str = "",
    bot_name: str = "",
    symbols: Sequence[str] | None = None,
    symbol_labels: Sequence[str] | None = None,
) -> DispatchBrief:
    """LLM 失败时的轻量模板。需求内容写本轮标的和真实问题，不只扔交接套话。"""

    raw = (user_text or "").strip()
    work = (exec_text or "").strip() or raw
    recent = tuple(str(item).strip() for item in recent_context if str(item).strip())
    facts = _collect_facts(
        user_text=raw,
        exec_text=work,
        recent=recent,
        symbols=symbols,
        symbol_labels=symbol_labels,
    )
    title = (bot_name or "").strip() or "Bot"
    background = _background_from_recent(recent)
    extra = (persona or "").strip()
    persona_line = f"人设：{extra}\n" if extra else ""
    quoted = _quote_block(work)
    original = ""
    if raw and raw != work:
        original = f"\n用户原话：\n{_quote_block(raw)}\n"
    demand = _demand_block(facts, user_text=raw)
    guide_text = _guide_block(facts.guides)
    text = (
        f"## 需求背景\n{background}\n\n"
        f"## 目标\n{_CANNED_FALLBACK_GOAL}\n\n"
        f"## 需求内容\n上游 Bot「{title}」将下列用户需求交给你。\n"
        f"{demand}\n"
        f"{quoted}{original}\n"
        f"## 实现指引\n"
        f"{guide_text}"
        f"{persona_line}"
        "根据已有数据与工具作答，禁止编造行情或财报数字。"
        "解释和盯盘，不替用户下单，不承诺收益。\n\n"
        "## 交付要求\n用中文作答；结论先行；必要时列出假设与失效条件。不要复述本简报。"
    )
    return _brief_from_facts(
        text=_clip_brief(text),
        facts=facts,
        user_text=raw,
        exec_text=work,
        fallback=True,
    )


async def compose_dispatch_brief(
    *,
    user_text: str,
    exec_text: str = "",
    persona: str = "",
    bot_name: str = "",
    bot_id: int | None = None,
    user_id: int | None = None,
    run_id: int | None = None,
    recent_context: Sequence[str] | None = None,
    system_extra: str | None = None,
    symbols: Sequence[str] | None = None,
    symbol_labels: Sequence[str] | None = None,
) -> DispatchBrief:
    """用本 bot 的 ``run_agent`` 写结构化中文简报。

    超时用已流出的正文整理后发出，不设 ``brief_fallback``。
    其他失败仍走模板，模板里同样写上本轮标的和真实问题。
    """

    raw = (user_text or "").strip()
    work = (exec_text or "").strip() or raw
    if recent_context is None and bot_id is not None and user_id is not None and run_id is not None:
        recent = load_recent_turns(
            bot_id=int(bot_id), user_id=int(user_id), before_run_id=int(run_id)
        )
    else:
        recent = tuple(str(item).strip() for item in (recent_context or ()) if str(item).strip())
    facts = _collect_facts(
        user_text=raw,
        exec_text=work,
        recent=recent,
        symbols=symbols,
        symbol_labels=symbol_labels,
    )
    partial_chunks: list[str] = []
    try:
        drafted = await asyncio.wait_for(
            _llm_compose_brief(
                user_text=raw,
                exec_text=work,
                persona=persona,
                bot_name=bot_name,
                bot_id=bot_id,
                user_id=user_id,
                recent_context=recent,
                system_extra=system_extra,
                facts=facts,
                partial_chunks=partial_chunks,
            ),
            timeout=brief_timeout_sec(),
        )
    except TimeoutError:
        logger.warning(
            "compose_dispatch_brief timed out; using partial run_id=%s chars=%s",
            run_id,
            sum(len(part) for part in partial_chunks),
        )
        return _brief_after_timeout(
            partial="".join(partial_chunks),
            facts=facts,
            user_text=raw,
            exec_text=work,
            persona=persona,
        )
    except Exception:  # noqa: BLE001 - 简报失败不得阻断专家派发
        logger.warning(
            "compose_dispatch_brief failed; using fallback run_id=%s",
            run_id,
            exc_info=True,
        )
        return fallback_dispatch_brief(
            user_text=raw,
            exec_text=work,
            recent_context=recent,
            persona=persona,
            bot_name=bot_name,
            symbols=facts.codes,
            symbol_labels=facts.labels,
        )
    if not _usable_brief(drafted, raw, work):
        logger.info("compose_dispatch_brief unusable; using fallback run_id=%s", run_id)
        return fallback_dispatch_brief(
            user_text=raw,
            exec_text=work,
            recent_context=recent,
            persona=persona,
            bot_name=bot_name,
            symbols=facts.codes,
            symbol_labels=facts.labels,
        )
    text = _ensure_brief_facts(
        drafted,
        labels=facts.labels,
        question=facts.question,
        user_text=raw,
        guides=facts.guides,
    )
    return _brief_from_facts(
        text=_clip_brief(text),
        facts=facts,
        user_text=raw,
        exec_text=work,
        fallback=False,
    )


def _brief_after_timeout(
    *,
    partial: str,
    facts: _BriefFacts,
    user_text: str,
    exec_text: str,
    persona: str,
) -> DispatchBrief:
    trimmed = _trim_partial_brief(partial)
    if _partial_usable(trimmed):
        body = _ensure_brief_facts(
            trimmed,
            labels=facts.labels,
            question=facts.question,
            user_text=user_text,
            guides=facts.guides,
        )
        if not _looks_finished(trimmed, partial):
            body = f"（时限内未写完，以下为已生成内容整理。）\n\n{body}"
        return _brief_from_facts(
            text=_clip_brief(body),
            facts=facts,
            user_text=user_text,
            exec_text=exec_text,
            fallback=False,
            timed_out=True,
            partial=True,
        )
    logger.info("compose_dispatch_brief timeout produced no usable text")
    return _minimal_timeout_brief(
        facts=facts,
        user_text=user_text,
        exec_text=exec_text,
        persona=persona,
    )


def _minimal_timeout_brief(
    *,
    facts: _BriefFacts,
    user_text: str,
    exec_text: str,
    persona: str,
) -> DispatchBrief:
    """超时且一个字都没生成时的短简报。不是五段固定模板。"""

    extra = (persona or "").strip()
    persona_line = f"人设：{extra}\n" if extra else ""
    demand = _demand_block(facts, user_text=user_text)
    guide_text = _guide_block(facts.guides)
    text = (
        "## 需求内容\n"
        f"{demand}\n\n"
        "## 实现指引\n"
        f"{guide_text}"
        f"{persona_line}"
        "根据已有数据与工具作答，禁止编造行情或财报数字。"
        "解释和盯盘，不替用户下单，不承诺收益。\n\n"
        "## 交付要求\n用中文作答；结论先行；必要时列出假设与失效条件。"
    )
    return _brief_from_facts(
        text=_clip_brief(text),
        facts=facts,
        user_text=user_text,
        exec_text=exec_text,
        fallback=False,
        timed_out=True,
        partial=False,
    )


async def _llm_compose_brief(
    *,
    user_text: str,
    exec_text: str,
    persona: str,
    bot_name: str,
    bot_id: int | None,
    user_id: int | None,
    recent_context: Sequence[str],
    system_extra: str | None,
    facts: _BriefFacts,
    partial_chunks: list[str],
) -> str:
    from .mybot_models import resolve_mybot_model

    model = resolve_mybot_model(None)
    title = (bot_name or "").strip() or "Bot"
    extra = (persona or "").strip()
    compliance = (system_extra or "").strip() or _DEFAULT_SYSTEM_EXTRA
    writer = (
        f"你是用户的上游 Bot「{title}」，正在把工作交给专家同事。"
        "不要直接回答用户，不要写给用户看的气泡。"
        "只输出一份简报 Markdown，按需要裁剪章节，空节省略，不要注水。"
        "章节顺序：需求背景、目标、需求内容、实现指引、交付要求。"
        "需求背景：从近窗提炼会话焦点 / 标的 / 约束；没有就写「无更多上下文」。"
        "只写本轮标的，不要把摘要里更早出现过的其他证券写进来。"
        "目标：这一跳要达成什么。"
        "需求内容：写明本轮标的和用户真实问题；可以引用原话，但不能只扔交接套话。"
        "实现指引：写出分析框架指针（文件名和 load_analysis_guide 调用），"
        "建议数据 / 工具 / 分析角度；禁止编造；解释和盯盘，不给买卖指令，不承诺收益。"
        "交付要求：结构、篇幅、语言；必要时写失效条件。"
        f"\n合规与身份：{compliance}"
    )
    if extra:
        writer = f"{writer}\n人设：{extra}"
    prompt = _brief_user_prompt(
        user_text=user_text,
        exec_text=exec_text,
        recent_context=recent_context,
        facts=facts,
    )
    context: dict[str, object] = {
        "surface": "mybot_dispatch_brief",
        "_accept_short_final": True,
        "_answer_streaming_enabled": True,
        "_skip_todo_plan": True,
        "_agent_run": {"surface": "mybot_dispatch_brief"},
        "_input_gate_text": exec_text or user_text,
    }
    if user_id is not None:
        context["user_id"] = int(user_id)
    if bot_id is not None:
        context["bot_id"] = int(bot_id)

    def on_event(event: Any) -> None:
        _remember_partial(partial_chunks, event)

    result = await run_agent(
        model.key,
        prompt,
        role="invest",
        persona=extra or None,
        symbols=list(facts.codes) or None,
        context=context,
        system_extra=writer,
        max_iter=1,
        max_tokens=_BRIEF_MAX_TOKENS,
        thinking={"type": "disabled"},
        tools_allowlist=[],
        on_event=on_event,
        image_paths=[],
    )
    answer = str(getattr(result, "answer", "") or "").strip()
    if answer:
        return answer
    error = str(getattr(result, "error", "") or "").strip()
    reason = str(getattr(result, "finish_reason", "") or "").strip()
    raise RuntimeError(error or reason or "empty_brief")


def _remember_partial(chunks: list[str], event: Any) -> None:
    if isinstance(event, Mapping):
        kind = str(event.get("kind") or "")
        text = str(event.get("text") or "")
    else:
        kind = str(getattr(event, "kind", "") or "")
        text = str(getattr(event, "text", "") or "")
    if kind == "answer_reset":
        chunks.clear()
        return
    if kind == "answer_delta" and text:
        chunks.append(text)
        return
    if kind == "answer" and text:
        chunks.clear()
        chunks.append(text)


def _brief_user_prompt(
    *,
    user_text: str,
    exec_text: str,
    recent_context: Sequence[str],
    facts: _BriefFacts,
) -> str:
    parts = [
        "请根据下列材料写任务简报，不要直接回答用户。",
        "需求内容必须写本轮标的和用户真实问题，不要只复述交接套话。",
    ]
    if facts.labels:
        parts.append("本轮标的：" + "、".join(facts.labels))
    elif facts.codes:
        parts.append("本轮标的：" + "、".join(facts.codes))
    if facts.question:
        parts.append(f"用户真实问题：\n{facts.question}")
    if user_text and _looks_like_handoff(user_text) and user_text.strip() != facts.question:
        parts.append(f"交接套话（不要把它当成需求本身）：\n{user_text.strip()}")
    if facts.guides:
        pointer = "\n".join(
            f"- {item.get('file') or item.get('guide_type')}："
            f"{item.get('tool') or 'load_analysis_guide'}"
            for item in facts.guides
        )
        parts.append(f"分析框架指针（写入实现指引，不要粘贴框架全文）：\n{pointer}")
    if recent_context:
        parts.append("近窗：\n" + "\n".join(f"- {item}" for item in recent_context))
    else:
        parts.append("近窗：无更多上下文")
    parts.append(f"本轮执行文本：\n{exec_text}")
    if user_text and user_text != exec_text:
        parts.append(f"用户原话：\n{user_text}")
    return "\n\n".join(parts)


def _usable_brief(text: str, user_text: str, exec_text: str) -> bool:
    body = (text or "").strip()
    if len(body) < 24:
        return False
    if body == (user_text or "").strip() or body == (exec_text or "").strip():
        return False
    if any(marker in body for marker in _BRIEF_MARKERS):
        return True
    return len(body) >= 80


def _partial_usable(text: str) -> bool:
    compact = re.sub(r"\s+", "", text or "")
    return len(compact) >= 8


def _looks_finished(trimmed: str, original: str) -> bool:
    body = (trimmed or "").strip()
    raw = (original or "").strip()
    if not body:
        return False
    if len(raw) > len(body) + 8:
        return False
    last = body.splitlines()[-1].strip()
    return bool(re.search(r"[。！？.!?]$", last))


def _trim_partial_brief(text: str, *, limit: int = _PARTIAL_BRIEF_CHARS) -> str:
    """超时后的整理：保留已写成的前半，切掉半截的尾巴。不再叫一次模型。"""

    body = (text or "").strip()
    if not body:
        return ""
    if len(body) <= limit:
        return body
    clipped = body[:limit]
    for sep in ("\n\n", "。", "！", "？", "\n"):
        idx = clipped.rfind(sep)
        if idx >= min(80, limit // 5):
            clipped = clipped[: idx + len(sep)].rstrip()
            break
    return clipped.rstrip() + "\n…(已按已生成内容截断)"


def _collect_facts(
    *,
    user_text: str,
    exec_text: str,
    recent: Sequence[str],
    symbols: Sequence[str] | None,
    symbol_labels: Sequence[str] | None,
) -> _BriefFacts:
    """标的和框架只认本轮真实问题、纠偏后的执行文本。

    ``symbols`` / ``symbol_labels`` / 近窗「焦点：」可能是整份自选，或更早的
    灵宝黄金。本轮文本已经点出标的时，这些都不进入 symbols，也不参与选 guide。
    本轮没点名时，才回退到调用方给出的这一轮焦点。
    """

    question = _real_user_question(user_text, exec_text, recent)
    turn_texts = _turn_focus_texts(question, user_text, exec_text)
    items = _focus_from_texts(turn_texts)
    if not items:
        items = _explicit_run_focus(symbols, symbol_labels, recent)
    codes = tuple(item.code for item in items if item.code)
    labels = tuple(item.label() for item in items if item.label())
    return _BriefFacts(
        codes=codes,
        labels=labels,
        question=question,
        guides=_analysis_guide_pointers(
            _guide_request_text(
                question=question,
                user_text=user_text,
                exec_text=exec_text,
                codes=codes,
            ),
            codes,
        ),
    )


def _real_user_question(user_text: str, exec_text: str, recent: Sequence[str]) -> str:
    raw = (user_text or "").strip()
    work = _CORRECTION_TAIL_RE.sub("", (exec_text or "").strip()).strip()
    if raw and not _looks_like_handoff(raw):
        return raw
    if work and work != raw and not _looks_like_handoff(work):
        return work
    for line in reversed(tuple(recent)):
        text = str(line).strip()
        if not text.startswith("用户："):
            continue
        question = text.split("：", 1)[1].strip()
        if question and not _looks_like_handoff(question):
            return question
    return raw or work


def _looks_like_handoff(text: str) -> bool:
    body = re.sub(r"\s+", "", (text or "").strip())
    if not body or not any(hint in body for hint in _HANDOFF_HINTS):
        return False
    stripped = body
    for hint in _HANDOFF_HINTS:
        stripped = stripped.replace(hint, "")
    stripped = re.sub(r"[，,。.!！？?、的了吧呢啊]+", "", stripped)
    return len(stripped) < 8


def _turn_focus_texts(question: str, user_text: str, exec_text: str) -> tuple[str, ...]:
    """本轮主语：真实问题 + 纠偏后的执行文本。交接套话和近窗不进标的扫描。"""

    work = _CORRECTION_TAIL_RE.sub("", (exec_text or "").strip()).strip()
    texts: list[str] = []
    for item in (question, work, user_text):
        text = (item or "").strip()
        if not text or text in texts or _looks_like_handoff(text):
            continue
        texts.append(text)
    return tuple(texts)


def _guide_request_text(
    *,
    question: str,
    user_text: str,
    exec_text: str,
    codes: Sequence[str],
) -> str:
    """选框架只用本轮问句和已经认定的代码。

    不把简称标签拼进去。「灵宝黄金」这类历史简称里的「黄金」会抢在权益代码之前
    命中贵金属框架。代码本身足够让 ``select_framed_guide_type`` 落到 stock。
    """

    work = _CORRECTION_TAIL_RE.sub("", (exec_text or "").strip()).strip()
    parts: list[str] = []
    for item in (question, work, user_text, *codes):
        text = str(item or "").strip()
        if text and text not in parts:
            parts.append(text)
    return "\n".join(parts)


def _explicit_run_focus(
    symbols: Sequence[str] | None,
    symbol_labels: Sequence[str] | None,
    recent: Sequence[str],
) -> tuple[FocusSymbol, ...]:
    """本轮问句没有标的时，回退调用方传入的焦点和近窗「焦点：」行。

    不从摘要或其它近窗句子里再抠代码。本轮已经点名时不会走到这里。
    """

    sources: list[str] = []
    for label in symbol_labels or ():
        text = str(label or "").strip()
        if text:
            sources.append(text)
    for code in symbols or ():
        text = str(code or "").strip()
        if text:
            sources.append(text)
    for line in recent:
        text = str(line).strip()
        if not text.startswith("焦点："):
            continue
        body = text.split("：", 1)[1].strip()
        if body:
            sources.append(body)
    return _focus_from_texts(sources)


# 只用于本轮问句 / 调用方显式传入的标的，不扫历史近窗。
_UTTERANCE_NAME_TO_CODE: tuple[tuple[str, str], ...] = (
    ("贵州茅台", "600519"),
    ("恒生电子", "600570"),
    ("宁德时代", "300750"),
    ("比亚迪", "002594"),
    ("五粮液", "000858"),
    ("茅台", "600519"),
)


def _focus_from_texts(texts: Sequence[str]) -> tuple[FocusSymbol, ...]:
    """抽出调用方已经选定的文本里的标的。

    港股 5 位补成 ``00100.HK``。简称表只服务本轮问句，不用来改写历史在谈什么。
    """

    cleaned = [str(text).strip() for text in texts if str(text or "").strip()]
    items = list(focus_items_from_texts(cleaned))
    seen = {item.code for item in items}
    for text in cleaned:
        for name, code in _UTTERANCE_NAME_TO_CODE:
            if name not in text or code in seen:
                continue
            seen.add(code)
            items.append(FocusSymbol(code=code, name=name))
        for match in _HK_CODE_RE.finditer(text):
            bare = re.sub(r"[^0-9]", "", match.group(1) or "")
            if not bare:
                continue
            bare = bare.zfill(5)
            canonical = f"{bare}.HK"
            if bare in seen or canonical in seen:
                continue
            seen.add(bare)
            seen.add(canonical)
            items.append(FocusSymbol(code=canonical))
    if len(items) > FOCUS_MAX:
        items = items[-FOCUS_MAX:]
    return tuple(items)


def _analysis_guide_pointers(
    request_text: str, symbols: Sequence[str]
) -> tuple[dict[str, str], ...]:
    """跟 ``select_framed_guide_type`` 选同一份框架，只留指针，不内联正文。"""

    try:
        from .analysis_framework_prompt import select_framed_guide_type
        from .asset_registry import configured_guides

        guide_type = str(
            select_framed_guide_type(request_text, list(symbols)) or ""
        ).strip()
        filename = str(configured_guides().get(guide_type) or "").strip()
    except Exception:  # noqa: BLE001 - 框架指针失败不得挡派发
        logger.warning("analysis guide pointer skipped", exc_info=True)
        return ()
    if not guide_type or not filename:
        return ()
    return (
        {
            "guide_type": guide_type,
            "file": filename,
            "tool": f'load_analysis_guide({{"guide":"{guide_type}"}})',
        },
    )


def _demand_block(facts: _BriefFacts, *, user_text: str) -> str:
    lines: list[str] = []
    if facts.labels:
        lines.append("标的：" + "、".join(facts.labels))
    elif facts.codes:
        lines.append("标的：" + "、".join(facts.codes))
    if facts.question:
        lines.append(f"用户问题：{facts.question}")
    handoff = (user_text or "").strip()
    if handoff and handoff != facts.question and _looks_like_handoff(handoff):
        lines.append(f"交接说明：{handoff}")
    return "\n".join(lines)


def _guide_block(guides: Sequence[Mapping[str, str]]) -> str:
    lines = []
    for guide in guides:
        filename = str(guide.get("file") or "").strip()
        tool = str(guide.get("tool") or "").strip()
        if not filename and not tool:
            continue
        lines.append(
            f"分析框架：先调用 {tool or 'load_analysis_guide'} 读取 {filename}，"
            "不要凭记忆替代框架。\n"
        )
    return "".join(lines)


def _ensure_brief_facts(
    text: str,
    *,
    labels: Sequence[str],
    question: str,
    user_text: str,
    guides: Sequence[Mapping[str, str]],
) -> str:
    body = (text or "").strip()
    inserts: list[str] = []
    for label in labels:
        cleaned = str(label or "").strip()
        if not cleaned:
            continue
        code = cleaned.split()[0]
        name = cleaned[len(code) :].strip() if cleaned.startswith(code) else cleaned
        present = (code and code in body) or (name and name in body) or cleaned in body
        if not present:
            inserts.append(f"标的：{cleaned}")
    if question and question not in body:
        inserts.append(f"用户问题：{question}")
    handoff = (user_text or "").strip()
    if (
        handoff
        and handoff != question
        and _looks_like_handoff(handoff)
        and handoff not in body
    ):
        inserts.append(f"交接说明：{handoff}")
    if inserts:
        block = "\n".join(inserts)
        if "## 需求内容" in body:
            body = body.replace("## 需求内容", "## 需求内容\n" + block, 1)
        else:
            body = f"## 需求内容\n{block}\n\n{body}".strip()
    guide_lines = []
    for guide in guides:
        filename = str(guide.get("file") or "").strip()
        tool = str(guide.get("tool") or "").strip()
        if filename and filename not in body and filename not in "\n".join(guide_lines):
            guide_lines.append(
                f"分析框架：先调用 {tool or 'load_analysis_guide'} 读取 {filename}，"
                "不要凭记忆替代框架。"
            )
    if guide_lines:
        block = "\n".join(guide_lines)
        if "## 实现指引" in body:
            body = body.replace("## 实现指引", "## 实现指引\n" + block, 1)
        else:
            body = f"{body}\n\n## 实现指引\n{block}".strip()
    return body.strip()


def _brief_from_facts(
    *,
    text: str,
    facts: _BriefFacts,
    user_text: str,
    exec_text: str,
    fallback: bool,
    timed_out: bool = False,
    partial: bool = False,
) -> DispatchBrief:
    return DispatchBrief(
        text=text,
        fallback=fallback,
        version=BRIEF_VERSION,
        user_text=user_text,
        exec_text=exec_text,
        symbols=facts.codes,
        symbol_labels=facts.labels,
        user_question=facts.question,
        analysis_guides=facts.guides,
        timed_out=timed_out,
        partial=partial,
    )


def _background_from_recent(recent_context: Sequence[str]) -> str:
    lines = [str(item).strip() for item in recent_context if str(item).strip()]
    if not lines:
        return "无更多上下文"
    return "近窗：\n" + "\n".join(f"- {item}" for item in lines)


def _quote_block(text: str) -> str:
    body = (text or "").strip() or "（空）"
    return "\n".join(f"> {line}" if line else ">" for line in body.splitlines())


def _clip_snippet(text: str) -> str:
    if len(text) <= _RECENT_SNIPPET:
        return text
    return text[: _RECENT_SNIPPET - 1] + "…"


def _clip_brief(text: str) -> str:
    body = (text or "").strip()
    if len(body) <= _BRIEF_MAX_CHARS:
        return body
    return body[: _BRIEF_MAX_CHARS - 12] + "\n…(已截断)"
